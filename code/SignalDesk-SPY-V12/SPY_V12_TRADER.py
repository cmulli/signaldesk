"""SignalDesk SPY V12: Webull PAPER (sandbox) orders only; live trading is locked.

Data: Webull push stream (MQTT) for SPY quotes/ticks -> local 1-minute bars and
VWAP on every tick; REST history at start/reconnect plus a once-a-minute REST
reconcile; REST depth only as a fallback when the stream is stale. Option quotes
use REST snapshots (Webull's stream does not carry options).
AI: event-driven (live chart watcher, position triggers, 15 s held heartbeat), 15 s deadline;
slow/failed replies mean HOLD. Broker-held emergency stop at -50% premium.
"""
import atexit, copy, json, logging, os, socket, sys, tempfile, threading, time, uuid
from datetime import datetime, timedelta
from pathlib import Path
from v11_ai_engine import Engine
from v11_ai_features import context as chart_context, parse_history
from v11_ai_config import load as load_ai
from v11_ai_worker import Worker as AIWorker
from v11_transmission import validate as validate_transmission
from v11_account import manual_action
from v11_history import Recorder
from v12_stream import StreamSupervisor, feed_hours
from v12_bars import LocalBars
from v12_ext_bars import ext_need, parse_ext, ext_view, EXT_SESSIONS
from v12_ollama_guard import read_status as read_ollama_status
from v12_logs import EventLog, ErrorLog, write_health
from v113_quote_feed import DepthReader, newer_quote
from v113_storage_health import inspect as storage_inspect, startup_check, StorageError
from v11_timing import OPTION_POLL_SECONDS, poll_delay, RequestBudget
from v11_desktop_support import safe_to_stop, identity
from v11_rules import ET, fresh, number, quote
from v11_indicators import parse_bars, session_close_price, vwap_bands
from v11_broker import Gateway, Worker, BrokerError, HOST
from paper_credentials import load_keys, ensure_local_keys
from v11_storage import atomic_json, diagnostic, read_bytes_shared
from v112_checkpoints import CheckpointStore
from v112_diagnostics import write_failure

VERSION = 'SPY V12'
ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'webull_v12_data'; DATA.mkdir(exist_ok=True)
assert HOST == 'api.sandbox.webull.com', 'V12 is paper-only'
TRADER_PORT, DESK_PORT = 18781, 8780
LOCK = threading.RLock()
market = {'spy': None, 'options': {}, 'contracts': [], 'errors': {}, 'stream_messages': 0, 'stream_health': {},
          'rest_health': {}, 'bars': [], 'bars_received': 0, 'ai_context': {}, 'last_trade': None}
stop = threading.Event()
engine_wake = threading.Event()
worker_failures = []
EVENTS = EventLog(DATA)
ERRORS = ErrorLog(DATA / 'errors.log')
CHECKPOINT_SECONDS, DESK_SECONDS, HEALTH_SECONDS, TELEMETRY_SECONDS = 5.0, 2.0, 15.0, 30.0
REST_FALLBACK_STALE, REST_FALLBACK_SECONDS = 5.0, 5.0


def log(row):
    try:
        EVENTS.write(row)
    except OSError as exc:
        ERRORS.write('event_log', diagnostic(exc))


def error(label, exc):
    # Never log exception text from SDK requests (may echo headers); type names only.
    message = type(exc).__name__ if isinstance(exc, Exception) else str(exc)
    with LOCK:
        market['errors'][label] = message
    ERRORS.write(label, message)


def clear_error(label):
    with LOCK:
        market['errors'].pop(label, None)


def publish_view(view):
    try:
        atomic_json(DATA / 'desk.json', view)
    except OSError as exc:
        error('desk_write', diagnostic(exc))
        return False
    clear_error('desk_write')
    return True


def start_worker(target):
    def run():
        while not stop.is_set():
            try:
                target()
                if not stop.is_set():
                    error('worker_' + target.__name__, 'Worker returned; restarting in 5 seconds')
            except Exception as exc:
                error('worker_' + target.__name__, exc)
                log({'event': 'data_worker_retry', 'time': time.time(), 'worker': target.__name__,
                     'error_type': type(exc).__name__})
            if stop.wait(5):
                return
    thread = threading.Thread(target=run, daemon=True, name=target.__name__)
    thread.start()
    return thread


def rows(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        return payload.get('data', []) if isinstance(payload.get('data'), list) else []
    return []


def et_minute(now):
    dt = datetime.fromtimestamp(now, ET)
    return dt, dt.hour * 60 + dt.minute


def _csv_num(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return ''
    if value != value or value in (float('inf'), float('-inf')):
        return ''
    return '%.6f' % value


def spy_mid(spy):
    if not spy:
        return None
    bid, ask = spy.get('bid'), spy.get('ask')
    try:
        bid, ask = float(bid), float(ask)
    except (TypeError, ValueError):
        return None
    if bid != bid or ask != ask:
        return None
    return (bid + ask) / 2.0


def rest_session_vwap(local_bars):
    """VWAP from REST Webull bars only (no stream/gap fill)."""
    rest = getattr(local_bars, 'rest', None) or {}
    rows = sorted(rest.values(), key=lambda b: b['ts'])
    if not rows:
        return None
    bands = vwap_bands(rows, multipliers=())
    return bands[-1]['vwap'] if bands else None


def add_ma200(view_bars, prior, n=200):
    """Display-only 200-period simple MA of M1 closes (prior RTH sessions + today) on view bars."""
    closes = [b['close'] for b in prior if isinstance(b.get('close'), (int, float))]
    total = sum(closes[-(n - 1):]) if closes else 0.0
    window = closes[-(n - 1):]
    for bar in view_bars:
        c = bar.get('close')
        if not isinstance(c, (int, float)):
            continue
        window.append(c); total += c
        if len(window) > n:
            total -= window.pop(0)
        if len(window) == n:
            bar['ma200'] = round(total / n, 4)
    return view_bars


def decorate_view(view, market, now, local_bars=None):
    """Add display-only session fields. Never writes back into engine state."""
    full = list(market.get('bars') or [])
    rows = vwap_bands(full)
    by_ts = {row['ts']: row for row in rows}
    for bar in view.get('bars') or []:
        row = by_ts.get(bar.get('ts'))
        if not row:
            continue
        if row.get('upper_1') is not None:
            bar['upper_1'] = row['upper_1']
            bar['lower_1'] = row['lower_1']
    latest = rows[-1] if rows else None
    vwap = dict(view.get('vwap') or {})
    if latest and latest.get('vwap') is not None:
        vwap['upper_1'] = latest.get('upper_1')
        vwap['lower_1'] = latest.get('lower_1')
        vwap['upper_2'] = latest.get('upper_2')
        vwap['lower_2'] = latest.get('lower_2')
        vwap['stdev'] = latest.get('stdev')
        if latest.get('vwap') is not None and vwap.get('value') is None:
            vwap['webull_value'] = latest['vwap']
    if latest and latest.get('vwap') is not None:
        vwap['bar_vwap'] = latest['vwap']
    view['vwap'] = vwap
    prior = ((market.get('ai_context') or {}).get('prior_session') or {}).get('close')
    view['prior_close'] = prior
    close = session_close_price(full, now)
    if close is not None:
        market['session_close'] = close
    day = datetime.fromtimestamp(now, ET).date().isoformat()
    if market.get('session_close_day') != day:
        market['session_close'] = close
        market['session_close_day'] = day
    view['session_close'] = market.get('session_close')
    try:   # HNI-38 display only: day-type tag + breakout levels
        import v12_local_rules as _lr
        view['day_tag'] = _lr.chop_day_display(local_bars.bars(now) if local_bars is not None else full, now)
    except Exception:
        view['day_tag'] = None
    view['ext_bars'] = ext_view(market.get('ext_bars'), now)   # display only (pre 7:30-9:30, post 16:00-18:00)
    add_ma200(view.get('bars') or [], market.get('m1_prior') or [])   # display only: subtle chart line
    return view


def append_vwap_log(path, now, spy_price, desk_vwap, webull_vwap, latest):
    header = 'timestamp,spy_price,desk_vwap,webull_bar_vwap,upper_1,lower_1,upper_2,lower_2' + chr(10)
    stamp = datetime.fromtimestamp(now, ET).strftime('%Y-%m-%d %H:%M:%S')
    latest = latest or {}
    line = ','.join([
        stamp,
        _csv_num(spy_price),
        _csv_num(desk_vwap),
        _csv_num(webull_vwap),
        _csv_num(latest.get('upper_1')),
        _csv_num(latest.get('lower_1')),
        _csv_num(latest.get('upper_2')),
        _csv_num(latest.get('lower_2')),
    ]) + chr(10)
    def write():
        fresh = not path.exists() or path.stat().st_size == 0
        with path.open('a', encoding='utf-8', newline='') as handle:
            if fresh:
                handle.write(header)
            handle.write(line)
    from v11_storage import retry_permission
    retry_permission(write, attempts=8, cap=0.5)


def main(dry_run=False, seconds=0):
    from webull.core.client import ApiClient
    from webull.data.data_client import DataClient
    guard = socket.socket(); guard.bind(('127.0.0.1', TRADER_PORT)); guard.listen(1)
    storage_status = startup_check(DATA)
    started_at = time.time()
    print(VERSION + (' - DRY RUN (no orders, no AI inference)' if dry_run else ' - WEBULL PAPER') +
          '. Live trading is locked. Stopping does not close positions.', flush=True)
    key, secret = load_keys(ROOT)
    if not key or not secret:
        raise ValueError('Missing keys')
    logging.disable(logging.CRITICAL)
    cache = tempfile.TemporaryDirectory(prefix='spy-v12-token-'); atexit.register(cache.cleanup)

    def client():
        c = ApiClient(key, secret, 'us', connect_timeout=8, timeout=15, auto_retry=False)
        c.add_endpoint('us', HOST); c.set_token_dir(cache.name)
        c.set_stream_logger(log_level=logging.CRITICAL)
        return c
    data = DataClient(client())
    checkpoints = CheckpointStore(DATA)
    state = checkpoints.load()

    def checkpoint():
        checkpoints.commit(engine.s)
        engine.s['persistence'] = checkpoints.status()

    def record_event(row):
        checkpoint()
        log(row)
        try: review.observe(row)   # V12.10 review shadows tap (log only): trend stop, quiet tape, SPY trail, 1-min close trail
        except Exception: pass
        try: early_trigger.observe(row)   # V12.9 earlier-trigger shadow tap (log only): notes when the live AI was asked
        except Exception: pass
        try: tight_range.observe(row)   # 2026-12-07 afternoon tight-range entry shadow tap (log only, never blocks)
        except Exception: pass
        try: gex_shadow.observe(row)   # 2026-12-08 GEX wall entry shadow tap (log only, never blocks)
        except Exception: pass
        try: day_tag.observe(row)   # 2026-12-08 expected-move day tag shadow tap (log only, never changes the live tag)
        except Exception: pass
        try: alt_trail.observe(row)   # 2026-12-08 evening trail30 / cheaptrail exit shadows tap (log only)
        except Exception: pass
        try: fast_tag.observe(row)   # 2026-12-08 evening fast day tag shadow tap (log only, never changes the live tag)
        except Exception: pass
        try: entryq.observe(row)   # 2026-12-09 evening entry-quality shadows tap (chop reversal exemption, quality bar, re-entry check, quote age; log only, never blocks)
        except Exception: pass
        try: pair_trail.observe(row)   # 2026-12-21 paired SPY-trail + 40/50 lock exit shadow tap (log only, never changes an exit)
        except Exception: pass
    gateway = Gateway(client(), secrets=(key, secret))
    gateway.dry_run = dry_run

    def before_send(command, now):
        with LOCK:
            if command.get('kind') == 'buy' and command['op'] in ('place', 'replace'):
                engine.s['storage_health'] = storage_inspect(DATA)
            try: entryq.probe_transmit(command, time.time(), market)   # 2026-12-09 log-only quote-age probe at the actual transmit (reads only; no I/O here)
            except Exception: pass
            validate_transmission(engine, command, time.time(), market['spy'], market['options'])
    broker_worker = Worker(gateway, stop, before_send=before_send, wake=engine_wake)
    engine = Engine(state, record_event, worker=broker_worker)
    # V12.1 local rules (chop guard, profit lock, optional AI-exit min hold, daily lock): switches in v12_local_rules.py
    import v12_local_rules
    # 2026-12-06: the V12.5 bounce/rev2 shadow and the V12.8 trackers (50/10 trail, 2-pt stretch, band tag-and-turn) were retired (Cole OK).
    try:   # V12.10 review shadows (log only; no AI call, no order, no quote request; any failure leaves review = None)
        import v12_review_shadows; review = v12_review_shadows.ReviewShadows(str(ROOT), market=market, engine=engine)
    except Exception:
        review = None
    try:   # V12.9 earlier entry trigger SHADOW (log only; no AI call, no order; any failure leaves early_trigger = None)
        import v12_early_trigger_shadow; early_trigger = v12_early_trigger_shadow.EarlyTriggerShadow(str(ROOT), market=market, engine=engine)
    except Exception:
        early_trigger = None
    try:   # 2026-12-07 afternoon tight-range entry SHADOW (log only; never blocks or changes a live entry)
        import v12_tightrange_shadow; tight_range = v12_tightrange_shadow.TightRangeShadow(str(ROOT), market=market, engine=engine)
    except Exception:
        tight_range = None
    try:   # 2026-12-08 GEX wall entry SHADOW (log only; Cboe open interest fetched in a background thread; never blocks or changes a live entry)
        import v12_gex_shadow; gex_shadow = v12_gex_shadow.GexShadow(str(ROOT), market=market, engine=engine)
    except Exception:
        gex_shadow = None
    try:   # 2026-12-08 expected-move day tag SHADOW (log only; reads option-flow log + bars in memory; never changes the live day tag/chop filter)
        import v12_daytag_shadow; day_tag = v12_daytag_shadow.DayTagShadow(str(ROOT), market=market, engine=engine)
    except Exception:
        day_tag = None
    try:   # 2026-12-08 evening alternative trail exit SHADOWS: trail30 (+30/15) and cheaptrail (entry < $1.50: 30/25); log only
        import v12_alttrail_shadow; alt_trail = v12_alttrail_shadow.AltTrailShadows(str(ROOT), market=market, engine=engine)
    except Exception:
        alt_trail = None
    try:   # 2026-12-08 evening wall-bounce entry SHADOW (pretend trades off the 0DTE GEX walls; log only)
        import v12_wallbounce_shadow; wall_bounce = v12_wallbounce_shadow.WallBounceShadow(str(ROOT), market=market, engine=engine, gex=gex_shadow)
    except Exception:
        wall_bounce = None
    try:   # 2026-12-08 evening FAST day tag SHADOW (5-minute EM-pace re-checks from 09:45 + premarket gap; log only)
        import v12_fasttag_shadow; fast_tag = v12_fasttag_shadow.FastTagShadow(str(ROOT), market=market, engine=engine)
    except Exception:
        fast_tag = None
    try:   # 2026-12-21 paired exit SHADOW: SPY 1.0-pt trail arming at +30% + profit lock 40/50; log only (v12_pairtrail_shadow.py)
        import v12_pairtrail_shadow; pair_trail = v12_pairtrail_shadow.PairTrailShadow(str(ROOT), market=market, engine=engine)
    except Exception:
        pair_trail = None
    try:   # 2026-12-09 evening entry-quality SHADOWS (chop reversal exemption, quality bar, re-entry check, quote age at transmit; log only; never blocks, delays or changes an order)
        import v12_entryq_shadow; entryq = v12_entryq_shadow.EntryQShadow(str(ROOT), market=market, engine=engine)
    except Exception:
        entryq = None
    engine.local_rules_active = True
    engine.scheduler.chop_skip_enabled = v12_local_rules.CHOP_GUARD_ENABLED
    engine.s['storage_health'] = storage_status
    engine.s['dry_run'] = dry_run
    if state is None:
        checkpoint()
    restored = {n: bool(l.get('position')) for n, l in engine.s['lanes'].items()}
    import hashlib
    log({'event': 'release_identity', 'time': time.time(), 'release': '12.1', 'dry_run': dry_run,
         'restored_positions': restored,
         'local_rules': {'chop_guard': v12_local_rules.CHOP_GUARD_ENABLED, 'chop_failed_breaks': v12_local_rules.CHOP_FAILED_BREAKS,
                         'profit_lock': v12_local_rules.PROFIT_LOCK_ENABLED, 'profit_lock_activate': v12_local_rules.PROFIT_LOCK_ACTIVATE,
                         'profit_lock_giveback': v12_local_rules.PROFIT_LOCK_GIVEBACK,
                                'option_trail': v12_local_rules.OPTION_TRAIL_ENABLED, 'option_trail_arm': v12_local_rules.OPTION_TRAIL_ARM, 'option_trail_giveback': v12_local_rules.OPTION_TRAIL_GIVEBACK,
                         'ai_exit_min_hold_seconds': v12_local_rules.AI_EXIT_MIN_HOLD_SECONDS,
                         'ai_bar_settle_delay': v12_local_rules.AI_BAR_SETTLE_DELAY_ENABLED, 'ai_bar_settle_seconds': v12_local_rules.AI_BAR_SETTLE_SECONDS,
                         'ai_bar_settle_early_wake': getattr(v12_local_rules, 'AI_BAR_SETTLE_EARLY_WAKE_ENABLED', False),
                         'shadow_early_trigger': getattr(v12_local_rules, 'SHADOW_EARLY_TRIGGER_ENABLED', False),
                         'early_trigger_live': getattr(v12_local_rules, 'EARLY_TRIGGER_LIVE', False), 'early_trigger_burst_min': getattr(v12_local_rules, 'EARLY_TRIGGER_BURST_MIN', None),
                         'shadow_gex': getattr(v12_local_rules, 'SHADOW_GEX_ENABLED', True),
                         'entry_zone_tolerance': v12_local_rules.ENTRY_ZONE_TOLERANCE_ENABLED, 'entry_zone_favorable_tol': v12_local_rules.ENTRY_ZONE_FAVORABLE_TOL,
                         'entry_zone_adverse_tol': v12_local_rules.ENTRY_ZONE_ADVERSE_TOL, 'entry_zone_cap_adjust': v12_local_rules.ENTRY_ZONE_CAP_ADJUST,
                         'reversal_exit': v12_local_rules.REVERSAL_EXIT_ENABLED, 'reversal_exit_arm': v12_local_rules.REVERSAL_EXIT_ARM,
                         'reversal_exit_atr': v12_local_rules.REVERSAL_EXIT_ATR,
                         'ai_exit_evidence': v12_local_rules.AI_EXIT_EVIDENCE_ENABLED, 'ai_fast_reviews': v12_local_rules.AI_FAST_REVIEWS_ENABLED,
                         'ai_fast_heartbeat_seconds': v12_local_rules.AI_FAST_HEARTBEAT_SECONDS, 'ai_fast_min_gap_seconds': v12_local_rules.AI_FAST_MIN_GAP_SECONDS,
                         'ai_flat_monitor': v12_local_rules.AI_FLAT_MONITOR_ENABLED, 'ai_flat_monitor_seconds': v12_local_rules.AI_FLAT_MONITOR_SECONDS,
                         'ai_reask_after_miss': v12_local_rules.AI_REASK_AFTER_MISS_ENABLED,
                         'day_lock': v12_local_rules.DAY_LOCK_ENABLED, 'day_lock_percent': v12_local_rules.DAY_LOCK_PERCENT,
                         'day_lock_enforce': v12_local_rules.DAY_LOCK_ENFORCE},
         'entry_filters': v12_local_rules.public_entry_filters(),   # live entry filters (chop-day, chase, fill-fix, ...)
         'review_shadows': v12_review_shadows.identity() if review else {'error': 'review shadows not started'},
         'tightrange_shadow': v12_tightrange_shadow.identity() if tight_range else {'error': 'tight-range shadow not started'},
         'gex_shadow': v12_gex_shadow.identity() if gex_shadow else {'error': 'gex shadow not started'},
         'daytag_shadow': v12_daytag_shadow.identity() if day_tag else {'error': 'day tag shadow not started'},
         'fasttag_shadow': v12_fasttag_shadow.identity() if fast_tag else {'error': 'fast day tag shadow not started'},
         'entryq_shadow': v12_entryq_shadow.identity() if entryq else {'error': 'entry-quality shadows not started'},
         'source_sha256': {p.name: hashlib.sha256(p.read_bytes()).hexdigest()[:16] for p in ROOT.glob('*.py')}})

    # ---------------- SPY data: push stream -> local bars ----------------
    bars = LocalBars()
    stream_generation = {'value': 0}

    def on_quote(q):
        now = time.time()
        with LOCK:
            market['stream_messages'] += 1
            bars.add_quote(q, now)
            if newer_quote(market['spy'], q, now):
                market['spy'] = q
                engine_wake.set()

    def on_tick(t):
        now = time.time()
        with LOCK:
            market['stream_messages'] += 1
            bars.add_tick(t, now)
            market['last_trade'] = {'price': t['price'], 'ts': t['ts'], 'received': t['received']}

    def stream_status(status):
        with LOCK:
            market['stream_health'] = status
            stream_generation['value'] = status.get('generation', 0)
            code = status.get('subscription_http')
            if code is not None and code != 200:
                market['errors']['stream_subscription'] = 'HTTP ' + str(code)
            else:
                market['errors'].pop('stream_subscription', None)   # 200 OK is not an error (V11.3 bug)
    supervisor = StreamSupervisor(key, secret, str(Path(cache.name) / 'stream'), stop, on_quote, on_tick, log)
    last_stream_status = {'t': 0}

    def streaming():
        def status(s):
            if time.time() - last_stream_status['t'] >= 1:
                last_stream_status['t'] = time.time(); stream_status(s)
        supervisor.run(on_status=status)
    atexit.register(supervisor.close)
    stream_thread = start_worker(streaming)

    # REST depth: fallback only when the stream quote is stale (and as realtime cross-check once a minute).
    def accept_rest_quote(q):
        with LOCK:
            bars.add_quote(q, time.time())   # keeps local bars current if the stream is down or delayed
            if newer_quote(market['spy'], q, time.time()):
                market['spy'] = q
                engine_wake.set()

    def rest_status(status):
        with LOCK:
            market['rest_health'] = status

    def depth_fallback():
        dc = DataClient(client())
        reader = DepthReader(dc.market_data, stop, accept_rest_quote, rest_status, log)
        last_check = 0
        while not stop.is_set():
            now = time.time(); dt, minute = et_minute(now)
            if dt.weekday() < 5 and 420 <= minute < 960:
                with LOCK:
                    spy = market['spy']
                stale = not spy or now - spy.get('received', 0) > REST_FALLBACK_STALE
                if stale or now - last_check >= 60:
                    reader.next_start = 0
                    reader.poll(); last_check = now
                    stop.wait(REST_FALLBACK_SECONDS if stale else 1)
                    continue
            stop.wait(1)
    start_worker(depth_fallback)

    def request(label, call):
        try:
            res = call()
            code = int(res.status_code)
            if code == 200:
                clear_error(label)
                return res.json()
            error(label, 'HTTP ' + str(code))
            if code == 429:
                stop.wait(60)
            return None
        except Exception as exc:
            error(label, exc)
            return None

    # Contract discovery (unchanged from V11.3, every 300 s).
    def discovery():
        dc = DataClient(client())
        while not stop.is_set():
            snap = request('SPY snapshot', lambda: dc.market_data.get_snapshot('SPY', 'US_ETF'))
            spot = number(rows(snap)[0].get('price')) if rows(snap) else 0
            with LOCK:
                if fresh(market['spy'], time.time(), 3):
                    spot = (market['spy']['bid'] + market['spy']['ask']) / 2
                market['reference_spy'] = spot
            found = []; today = datetime.now(ET).date(); future_found = False
            if spot > 0:
                for offset in range(10):
                    date = today + timedelta(days=offset)
                    if date.weekday() >= 5:
                        continue
                    token = None
                    for page in range(8):
                        payload = request('contracts', lambda: dc.instrument.list_option_contracts(
                            underlying_symbols='SPY', status='LISTING', start_date=date.isoformat(),
                            strike_price_gte=str(round(spot - 15)), strike_price_lte=str(round(spot + 15)),
                            pagination_key=token))
                        for c in rows(payload):
                            if (c.get('expiration_date') == date.isoformat() and c.get('root_symbol') == 'SPY'
                                    and number(c.get('multiplier')) == 100 and c.get('def_type') == 'STANDARD'
                                    and c.get('option_type') in ('CALL', 'PUT')):
                                found.append(c)
                        token = payload.get('pagination_key') if isinstance(payload, dict) else None
                        stop.wait(2.5)
                        if not token:
                            break
                    if offset > 0 and any(c['expiration_date'] == date.isoformat() for c in found):
                        future_found = True; break
                with LOCK:
                    market['contracts'] = found
                log({'event': 'contract_refresh', 'time': time.time(), 'count': len(found),
                     'next_expiry_found': future_found})
            stop.wait(300)
    start_worker(discovery)

    # History (M1/M5/M15 + premarket) once at start, on stream reconnect, at day change,
    # and when short; 1-minute REST reconcile ~3 s after each minute; local context every 1 s.
    def bars_worker():
        bc = DataClient(client())
        history = {}; history_day = ''; history_gen = -1; last_history = 0
        next_reconcile = 0; last_logged = {}; last_vwap_log = [None]
        ext_state = {'day': '', 'next': 0.0, 'loaded': set(), 'tries': {}}   # display-only extended-hours bars
        while not stop.is_set():
            now = time.time(); day = datetime.now(ET).date().isoformat()
            with LOCK:
                gen = stream_generation['value']
            if history_gen <= 0 and history_day:
                history_gen = gen   # first stream connection is not a reconnect
            short = any(len(history.get(f, [])) < 200 for f in ('M1', 'M5', 'M15'))
            if day != history_day or (gen != history_gen and now - last_history >= 60) or (short and now - last_history >= 120):
                if day != history_day:
                    history.pop('PRE', None); history.pop('_pre_final', None)
                    with LOCK:
                        market['session_close'] = None
                        market['session_close_day'] = day
                history_day, history_gen, last_history = day, gen, now
                for frame, secs in (('M1', 60), ('M5', 300), ('M15', 900)):
                    payload = request('AI history ' + frame, lambda frame=frame: bc.market_data.get_batch_history_bar(
                        ['SPY'], 'US_ETF', frame, count=500, real_time_required=True, trading_sessions='RTH'))
                    if payload is not None:
                        try:
                            history[frame] = parse_history(payload, time.time(), secs)
                        except Exception as exc:
                            error('ai_history_' + frame, exc)
                    if stop.wait(2.1):
                        return
                log({'event': 'history_loaded', 'time': time.time(),
                     'bars': {f: len(history.get(f, [])) for f in ('M1', 'M5', 'M15')}, 'stream_generation': gen})
                prior_m1 = [{'ts': b['ts'], 'close': b['close']} for b in history.get('M1', [])
                            if datetime.fromtimestamp(b['ts'], ET).date().isoformat() < day][-199:]
                with LOCK:
                    market['m1_prior'] = prior_m1   # display only: chart 200-MA line
            dt, minute = et_minute(now)
            if 'PRE' not in history or (dt.hour >= 9 and not history.get('_pre_final') and now - history.get('_pre_checked', 0) >= 60):
                payload = request('AI premarket', lambda: bc.market_data.get_batch_history_bar(
                    ['SPY'], 'US_ETF', 'M1', count=500, real_time_required=True, trading_sessions='PRE'))
                try:
                    history['PRE'] = parse_history(payload, time.time(), 60, 'PRE') if payload is not None else []
                except Exception as exc:
                    error('ai_premarket', exc); history['PRE'] = []
                history['_pre_final'] = minute >= 570; history['_pre_checked'] = now
                if stop.wait(2.1):
                    return
            in_rth = dt.weekday() < 5 and 570 <= minute < 961
            # After the close (or a post-close restart), load today's completed
            # RTH bars once so VWAP, 1x bands, the chart, and session_close exist.
            need_closed_session = (dt.weekday() < 5 and minute >= 960 and not bars.rest)
            if (in_rth or need_closed_session) and now >= next_reconcile:
                start = dt.replace(hour=9, minute=30, second=0, microsecond=0)
                payload = request('SPY 1m bars', lambda: bc.market_data.get_batch_history_bar(
                    ['SPY'], 'US_ETF', 'M1', count=500, real_time_required=True, trading_sessions='RTH',
                    start_time=int(start.timestamp() * 1000)))
                if payload is not None:
                    try:
                        rest_bars = parse_bars(payload, time.time())
                        with LOCK:
                            bars.set_rest(rest_bars)
                        clear_error('bars_parse')
                    except Exception as exc:
                        error('bars_parse', exc)
                # next reconcile 3 s after the next minute boundary (1 request/min).
                # After the close the session is complete; no further bar polls.
                if datetime.now(ET).hour * 60 + datetime.now(ET).minute >= 960:
                    next_reconcile = time.time() + 24 * 3600
                else:
                    next_reconcile = (int(time.time() // 60) + 1) * 60 + 3
            # Display-only premarket/after-hours chart bars. Never merged into `bars`, VWAP, bands,
            # signals or the AI packet; a failure here only leaves the shaded areas empty.
            now = time.time()
            if ext_state['day'] != day:
                ext_state.update(day=day, next=0.0, loaded=set(), tries={})
                with LOCK:
                    market['ext_bars'] = {}
            need = ext_need(now, ext_state['loaded'], ext_state['tries']) if now >= ext_state['next'] else None
            if need:
                try:
                    res = bc.market_data.get_batch_history_bar(['SPY'], 'US_ETF', 'M1', count=200, real_time_required=True,
                                                               trading_sessions=EXT_SESSIONS[need])
                    code = int(res.status_code)
                    if code == 200:
                        parsed = parse_ext(res.json(), time.time(), need)
                        with LOCK:
                            market.setdefault('ext_bars', {})[need] = parsed
                        ext_state['loaded'].add(need)
                    ext_state['next'] = time.time() + 60 if code == 429 else (int(time.time() // 60) + 1) * 60 + 5
                except Exception:
                    ext_state['next'] = time.time() + 60
                if stop.wait(1.0):
                    return
            now = time.time()
            with LOCK:
                current = bars.bars(now)
            try:
                context = chart_context(history, current, now, now)
                with LOCK:
                    market['ai_context'] = context
                    market['bars'] = current; market['bars_received'] = now
                    engine_wake.set()
                clear_error('bars_context')
            except Exception as exc:
                error('bars_context', exc)
            new = [b for b in current[-3:] if last_logged.get(b['ts']) != (b['close'], b['volume'])]
            if new:
                log({'event': 'SPY_bars', 'time': now, 'bars': new})
                for b in new:
                    last_logged[b['ts']] = (b['close'], b['volume'])
                if len(last_logged) > 600:
                    last_logged = dict(list(last_logged.items())[-400:])
            minute_key = int(now // 60)
            if minute_key != last_vwap_log[0]:
                last_vwap_log[0] = minute_key
                with LOCK:
                    mid = spy_mid(market['spy'])
                    desk_vwap = (engine.s.get('vwap') or {}).get('value')
                    current_bars = list(market.get('bars') or [])
                    if desk_vwap is None and current_bars:
                        desk_vwap = current_bars[-1].get('vwap')
                    webull_vwap = rest_session_vwap(bars)
                    band_rows = vwap_bands(current_bars)
                try:
                    append_vwap_log(DATA / ('vwap-bands-' + datetime.fromtimestamp(now, ET).date().isoformat() + '.csv'),
                                    now, mid, desk_vwap, webull_vwap, band_rows[-1] if band_rows else None)
                except OSError as exc:
                    error('vwap_log', diagnostic(exc))
            stop.wait(1.0)
    start_worker(bars_worker)

    # Option quotes: REST snapshot (one request for held + candidates), <=30/min.
    # Spacing leaves one slot per 60.1 s window so a failed snapshot can be retried
    # once after OPTION_RETRY_DELAY without exceeding the 30-per-60s quota.
    OPTION_RETRY_DELAY = 0.5
    OPTION_POLL_SPACING = max(OPTION_POLL_SECONDS, round(60.1 / 29 + .005, 2))  # 2.08 s
    snapshot_budget = RequestBudget(30, 60.1)

    def option_snapshot(symbols):
        wait = snapshot_budget.delay('option snapshots', time.monotonic())
        if wait > 0:
            stop.wait(wait)
        snapshot_budget.record('option snapshots', time.monotonic())
        return request('option snapshots', lambda: data.option_market_data.get_option_snapshot(
            ','.join(symbols[:20]), 'US_OPTION'))

    import v12_option_watch; option_planner = v12_option_watch.Planner()  # V12.6 wide strike pricing
    try:   # 2026-12-08 option flow LOG (log only; reuses the snapshot rows already polled, no extra API call)
        import v12_option_flow_log; option_flow = v12_option_flow_log.OptionFlowLog(str(ROOT))
    except Exception:
        option_flow = None
    def option_poll():
        last_log = 0
        while not stop.is_set():
            poll_started = time.monotonic()
            with LOCK:
                cs = list(market['contracts']); spot = market.get('reference_spy', 0); spy = market['spy']
                if fresh(spy, time.time(), 3):
                    spot = (spy['bid'] + spy['ask']) / 2
                positions = [l['position']['symbol'] for l in engine.s['lanes'].values() if l['position']]
                pending = [l['pending']['contract']['symbol'] for l in engine.s['lanes'].values()
                           if l['pending'] and l['pending'].get('contract')]
                watched = [s for s, until in engine.s.get('watch_quotes', {}).items() if until > time.time()]
            dt, minute = et_minute(time.time())
            active = dt.weekday() < 5 and 565 <= minute < 961
            # V12.6 (2026-11-21): 0DTE strikes 10 each way + nearest in-band strikes kept fresh; batches of <=20 (v12_option_watch.py)
            with LOCK:
                known = {k: {'ask': v.get('ask'), 'received': v.get('received')} for k, v in market['options'].items()}
            plan_kind, plan = option_planner.plan(cs, spot, dt.date().isoformat(), positions + pending, watched, known, time.time())
            symbols = [s for b in plan for s in b]
            if symbols and (active or positions):
                polled_rows = []
                for batch in plan:
                    attempt_started = time.monotonic()
                    payload = option_snapshot(batch)
                    if (payload is None and not stop.is_set() and time.monotonic() - attempt_started < 5
                            and snapshot_budget.delay('option snapshots', time.monotonic() + OPTION_RETRY_DELAY) == 0):
                        stop.wait(OPTION_RETRY_DELAY)
                        if not stop.is_set():
                            payload = option_snapshot(batch)
                            log({'event': 'option_snapshot_retry', 'time': time.time(), 'ok': payload is not None})
                    now = time.time()
                    with LOCK:
                        for row in rows(payload):
                            q = quote(row, now); market['options'][q['symbol']] = q
                        engine_wake.set()
                    polled_rows += rows(payload)
                    if stop.is_set():
                        break
                try: option_flow.record(polled_rows, spot, time.time())   # 2026-12-08 option flow log (log only, <=1 line / 30 s)
                except Exception: pass
                held = set(positions + pending)
                # compact: held/pending every poll, full set every 30 s
                if polled_rows and (held or now - last_log >= 30):
                    chosen = [quote(r, now) for r in polled_rows if (now - last_log >= 30 or r.get('symbol') in held)]
                    log({'event': 'option_quotes', 'time': now, 'quotes': chosen})
                    if now - last_log >= 30:
                        last_log = now
                stop.wait(poll_delay(poll_started, time.monotonic(), OPTION_POLL_SPACING))
            else:
                stop.wait(5)
    start_worker(option_poll)

    # ---------------- AI ----------------
    ai_config, ai_note = load_ai(ROOT)
    from v12_ai_provider import cloud_allowed, DISABLED_NOTE, AI_PROVIDER
    from v12_ai_provider import LOCAL_DECISIONS_ENABLED
    local_ai = (AI_PROVIDER == 'local' and LOCAL_DECISIONS_ENABLED)
    if not cloud_allowed():
        ai_config, ai_note = None, DISABLED_NOTE + ' (provider=' + AI_PROVIDER + ')'
    if local_ai:  # 2026-11-20: free local Ollama decisions (v12_local_ai); OpenAI never used
        from v12_local_ai import LocalWorker, MODEL as LOCAL_AI_MODEL
        ai_config = {'provider': 'local', 'model': LOCAL_AI_MODEL, 'max_daily_requests': 10**9}
        ai_note = 'Local AI (' + LOCAL_AI_MODEL + ' via Ollama, free): gate-v1 + anti-chase + local must agree to enter; host exits'
    log({'event': 'ai_provider', 'time': time.time(), 'provider': AI_PROVIDER, 'cloud_enabled': cloud_allowed(), 'note': ai_note})
    ai_probe = None
    if dry_run:
        if ai_config and not local_ai:
            from v11_ai_client import probe_access
            ai_probe = probe_access(ai_config['key'], ai_config['model'])
            ai_note = 'DRY RUN: OpenAI access check ' + ('passed' if ai_probe.get('ok') else 'FAILED') + '; no inference'
            log({'event': 'ai_access_probe', 'time': time.time(), **{k: v for k, v in ai_probe.items() if k != 'body'}})
        ai_worker = None
        engine.configure(False, ai_note)
    else:
        ai_worker = (LocalWorker(root=str(ROOT)) if local_ai else
                     AIWorker(ai_config['key'], ai_config['model'], root=str(ROOT),
                              max_requests=ai_config['max_daily_requests'])) if ai_config else None
        engine.configure(bool(ai_config), ai_note)
    if not ai_config:
        ERRORS.write('ai_config', ai_note)
    ai_config_checked = time.time()
    from v11_ai_budget import Ledger
    api_ledger = Ledger(ROOT); api_budget_view = api_ledger.snapshot(); api_budget_checked = time.time()
    ai_last = {'call_at': None, 'result': None, 'latency': None}
    print('Desk: http://127.0.0.1:%d  (Tailscale: same address via tailscale serve)' % DESK_PORT, flush=True)
    history_rec = Recorder(DATA / 'history')
    last_save = last_view = last_log = last_health = 0

    def health(now):
        with LOCK:
            sh = dict(market['stream_health']); spy = market['spy']; s = engine.s
            positions = []
            for name, l in s['lanes'].items():
                p = l.get('position')
                if p:
                    q = market['options'].get(p['symbol']) or {}
                    e = p.get('estop') or {}
                    positions.append({'lane': name, 'symbol': p['symbol'], 'side': p.get('side'), 'entry': p.get('entry'),
                                      'bid': q.get('bid'), 'ai_stop_spy': p.get('stop_spy'),
                                      'last_review_age': round(now - p.get('ai_review_at', now), 1),
                                      'emergency_stop': {'state': e.get('state'), 'price': e.get('price'),
                                                         'id': e.get('id')}})
            pending = {n: (l['pending'] or {}).get('kind') for n, l in s['lanes'].items() if l.get('pending')}
            budget = s.get('ai', {}).get('budget') or {}
            feed = sh.get('feed') or {}
            last_trade = market.get('last_trade') or {}
            live = read_ollama_status(now) if local_ai else {}
            h = {'version': VERSION, 'time': now, 'time_et': datetime.fromtimestamp(now, ET).strftime('%Y-%m-%d %H:%M:%S ET'),
                 'pid': os.getpid(), 'alive': True, 'dry_run': dry_run, 'uptime_seconds': round(now - started_at),
                 'stream': {'process_alive': sh.get('alive'), 'connected': sh.get('connected'), 'status': sh.get('status'),
                            'subscription_http': sh.get('subscription_http'), 'feed': feed,
                            'median_source_lag_seconds': sh.get('median_source_lag_seconds'),
                            'last_data_age': sh.get('last_data_age'), 'restarts': sh.get('restarts'),
                            'counts': sh.get('counts'), 'last_error': sh.get('last_error')},
                 'spy': {'bid': (spy or {}).get('bid'), 'ask': (spy or {}).get('ask'), 'source': (spy or {}).get('source'),
                         'quote_age': round(now - spy['received'], 1) if spy else None,
                         'last_trade_age': round(now - last_trade['received'], 1) if last_trade else None},
                 'rest_fallback': {k: market['rest_health'].get(k) for k in ('status', 'http', 'requests', 'accepted')},
                 'bars': {'count': len(market['bars']), 'vwap_ready': s.get('vwap', {}).get('ready'),
                          'vwap': s.get('vwap', {}).get('value')},
                 'ai': {'configured': bool(ai_config),
                        # 2026-11-25: 'ready' needs a proven live Ollama reply (guard), not just config
                        'ready': bool(engine.ai_ready and (live.get('ollama_up') is True if local_ai else True)),
                        'ollama_up': live.get('ollama_up') if local_ai else None,
                        'ollama_checked_at': live.get('last_checked_at'), 'ollama_checked_et': live.get('last_checked_et'),
                        'last_real_reply_at': live.get('last_reply_at'), 'last_real_reply_et': live.get('last_reply_et'),
                        'last_real_reply': live.get('last_reply'), 'ollama_down_since_et': live.get('down_since_et'),
                        'ollama_restarts': live.get('restarts'), 'ollama_error': live.get('error'),
                        'status': s.get('ai', {}).get('status'),
                        'last_call_at': ai_last['call_at'], 'last_result': ai_last['result'], 'last_latency': ai_last['latency'],
                        'last_trigger': s.get('ai', {}).get('last_review_trigger'),
                        'next_trigger_note': s.get('ai', {}).get('next_trigger_note'),
                        'calls_today': budget.get('requests'), 'spend_today_dollars': budget.get('budget_used_dollars'),
                        'daily_cap_dollars': budget.get('limit_dollars'), 'probe': ai_probe},
                 'positions': positions, 'pending_orders': pending,
                 'emergency_stops': engine.estop_summary(),
                 'review_required': s.get('review'), 'execution_alert': s.get('execution_alert'),
                 'day_lock': {k: (s.get('day_lock') or {}).get(k) for k in ('text', 'enforce', 'percent', 'threshold', 'realized', 'hit', 'hit_at', 'after_trades', 'after_pl', 'equity_source')},
                 'broker': {k: s.get('broker', {}).get(k) for k in ('positions', 'open_orders', 'positions_at', 'open_orders_at')},
                 'errors_now': dict(market['errors']), 'last_error': ERRORS.tail(1)}
        write_health(DATA / 'health.json', h)
        if dry_run:
            write_health(DATA / 'dry-run-feed.json', {'time_et': h['time_et'], 'stream': h['stream'], 'spy': h['spy'],
                                                      'rest_fallback': h['rest_fallback'], 'ai_probe': ai_probe})
        return h

    try:
        while not stop.is_set():
            engine_wake.wait(.2); engine_wake.clear()
            if stop.is_set():
                break
            now = time.time()
            if (DATA / 'stop-now.request').exists():
                print('Stop requested (stop-now.request).', flush=True)
                log({'event': 'stop_requested', 'time': now})
                break
            if dry_run and seconds and now - started_at >= seconds:
                print('Dry run finished after %ds.' % seconds, flush=True)
                break
            ai_result = ai_worker.poll() if ai_worker else None
            if ai_result is not None:
                ai_last.update(call_at=now, result=('ok' if ai_result.get('ok') else (ai_result.get('error') or 'failed'))[:120],
                               latency=ai_result.get('latency_seconds'))
            if not dry_run and now - ai_config_checked >= 30:
                next_config, next_note = load_ai(ROOT); ai_config_checked = now
                if local_ai:
                    next_config, next_note = ai_config, ai_note
                elif not cloud_allowed():
                    next_config, next_note = None, DISABLED_NOTE
                if bool(next_config) != bool(ai_config):
                    if ai_worker:
                        ai_worker.close()
                    ai_config = next_config
                    ai_worker = AIWorker(ai_config['key'], ai_config['model'], root=str(ROOT),
                                         max_requests=ai_config['max_daily_requests']) if ai_config else None
                    with LOCK:
                        engine.pending_packet = None; engine.configure(bool(ai_config), next_note)
            if now - api_budget_checked >= 1:
                api_budget_view = api_ledger.snapshot(now); api_budget_checked = now
            packet_to_send = None; view_to_publish = None
            with LOCK:
                now = time.time()
                engine.s['stop_when_flat'] = (DATA / 'stop-when-flat.request').exists()
                if now - engine.s['storage_health']['checked_at'] >= 2:
                    engine.s['storage_health'] = storage_inspect(DATA, now)
                action_path = DATA / 'account-action.request'
                if action_path.exists():
                    try:
                        action = json.loads(read_bytes_shared(action_path))
                        manual_action(engine.s, action, now)
                        engine.event('account_action', now, action=action)
                        engine.s['account_action_result'] = 'Account instruction recorded'
                    except Exception as exc:
                        engine.s['account_action_result'] = ('Account instruction refused: ' + str(exc)) if isinstance(exc, ValueError) else 'Account instruction unreadable'
                    action_path.unlink(missing_ok=True)
                engine.api_budget = ({**api_budget_view, 'available': True, 'entry_allowed': True, 'provider': 'local'} if local_ai else api_budget_view)  # local AI costs $0
                engine.api_budget_at = api_budget_checked
                engine.s['ai']['budget'] = api_budget_view
                engine.context = market['ai_context']
                from v111_runtime import evaluate_market
                now = evaluate_market(engine, market, ai_result)
                try:   # 2026-12-06 bar_settle_wake rows from the scheduler (log only, never raises into the loop)
                    for _row in engine.scheduler.drain_settle_events():
                        log(_row)
                except Exception:
                    pass
                try: review.step(now)  # V12.10 review shadows (log only, never orders): v12_review_shadows.py
                except Exception: pass
                try: early_trigger.step(now)  # V12.9 earlier entry trigger shadow (log only; no AI call, never orders): v12_early_trigger_shadow.py
                except Exception: pass
                try: alt_trail.step(now)  # 2026-12-08 evening trail30 / cheaptrail exit shadows (log only)
                except Exception: pass
                try: pair_trail.step(now)  # 2026-12-21 paired SPY-trail + 40/50 lock exit shadow (log only)
                except Exception: pass
                try: wall_bounce.step(now)  # 2026-12-08 evening wall-bounce entry shadow (log only)
                except Exception: pass
                try: fast_tag.step(now)  # 2026-12-08 evening fast day tag shadow: 5-minute checks (log only)
                except Exception: pass
                if ai_worker and not ai_worker.active and time.monotonic() >= ai_worker.blocked_until:
                    if local_ai or (api_budget_view.get('available') and api_budget_view.get('requests', 0) < ai_config['max_daily_requests']):
                        packet_to_send = engine.make_packet(now, market['spy'], market['options'], market['contracts'])
                    else:
                        engine.s['ai']['status'] = 'API budget unavailable/exhausted; positions held with broker emergency stop'
                if now - last_save >= CHECKPOINT_SECONDS:
                    checkpoint(); last_save = now
                if now - last_view >= DESK_SECONDS:
                    view_to_publish = copy.deepcopy({**engine.s, 'now': now, 'installation': identity(ROOT), 'version': VERSION,
                                                     'spy': market['spy'], 'reference_spy': market.get('reference_spy'),
                                                     'quotes': market['options'], 'contracts': len(market['contracts']),
                                                     'rest_health': market['rest_health'], 'stream_health': market['stream_health'],
                                                     'errors': market['errors'], 'stream_messages': market['stream_messages'],
                                                     'bars': list(market['bars'])})
                    from v12_local_rules import public_exit_rules
                    from v12_local_ai import desk_thinking
                    view_to_publish['exit_rules'] = public_exit_rules()
                    view_to_publish['entry_filters'] = v12_local_rules.public_entry_filters()
                    view_to_publish['review_shadows'] = v12_review_shadows.identity() if review else None
                    view_to_publish['ai_thinking'] = desk_thinking(engine.s, market, now)
                    if local_ai:
                        view_to_publish['local_ai_health'] = read_ollama_status(now)
                    decorate_view(view_to_publish, market, now, bars)
                    last_view = now
                if engine.s.get('stop_when_flat') and safe_to_stop(engine.s, now, engine.inflight):
                    stop.set()
                if now - last_log >= TELEMETRY_SECONDS:
                    log({'event': 'telemetry', 'time': now, 'spy': market['spy'], 'status': engine.s['status'],
                         'vwap': {k: engine.s['vwap'].get(k) for k in ('ready', 'value', 'bars')},
                         'stream': {k: market['stream_health'].get(k) for k in ('status', 'feed', 'last_data_age', 'restarts')},
                         'ai': {k: engine.s['ai'].get(k) for k in ('status', 'last_review_trigger', 'next_trigger_note')},
                         'emergency_stops': engine.estop_summary()})
                    last_log = now
            if packet_to_send is not None:
                ai_last['call_at'] = time.time(); ai_last['result'] = 'in_flight'
                try:
                    if not ai_worker.submit(packet_to_send):
                        with LOCK:
                            engine.model_failure(time.time(), 'AI worker busy; snapshot retired')
                except Exception:
                    with LOCK:
                        engine.model_failure(time.time(), 'AI worker submission failed')
            if view_to_publish is not None:
                publish_view(view_to_publish)
                try:
                    history_rec.record(view_to_publish, now, identity(ROOT))
                except OSError as exc:
                    error('history_write', exc)
            if now - last_health >= HEALTH_SECONDS:
                try:
                    health(now)
                except Exception as exc:
                    ERRORS.write('health', type(exc).__name__)
                last_health = now
        if worker_failures:
            raise worker_failures[0]
    finally:
        stop.set()
        if ai_worker:
            ai_worker.close()
        try:
            with LOCK:
                checkpoint()
                log({'event': 'trader_shutdown', 'time': time.time(),
                     'open_positions': sum(bool(l['position']) for l in engine.s['lanes'].values()),
                     'pending_orders': sum(bool(l['pending']) for l in engine.s['lanes'].values())})
            h = health(time.time()); h['alive'] = False; h['stopped_at'] = time.time()
            write_health(DATA / 'health.json', h)
        except Exception as save_error:
            write_failure(DATA, save_error, 'final_checkpoint')
        try:
            stream_thread.join(3); supervisor.close()
        except Exception:
            pass


def preflight():
    try:
        from webull.core.client import ApiClient  # noqa: F401
        from webull.data.data_streaming_client import DataStreamingClient  # noqa: F401
        startup_check(DATA)
        if not ensure_local_keys(ROOT):
            print('Saved Webull paper keys (.env) not found in the V12 folder.'); return 1
        for port in (TRADER_PORT, DESK_PORT):
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', port))
        return 0
    except StorageError as exc:
        print(str(exc)); return 1
    except OSError:
        print('Another SignalDesk trader or desk is running (ports 18781/8780 busy). Stop it first.'); return 1
    except Exception as exc:
        print('V12 startup check: ' + type(exc).__name__); return 1


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--check', action='store_true')
    ap.add_argument('--dry-run', action='store_true', help='no orders transmitted, no AI inference')
    ap.add_argument('--seconds', type=int, default=0, help='dry run: exit after N seconds')
    a = ap.parse_args()
    if a.check:
        raise SystemExit(preflight())
    try:
        main(dry_run=a.dry_run, seconds=a.seconds)
    except KeyboardInterrupt:
        print('V12 stopped. Stopping does not close positions; broker emergency stops stay at Webull.')
    except Exception as exc:
        if isinstance(exc, OSError) and getattr(exc, 'errno', None) == 28:
            print('DISK FULL: free space on the SignalDesk drive.', flush=True)
        write_failure(DATA, exc, 'trader_stopped')
        ERRORS.write('trader_stopped', type(exc).__name__ + ': ' + (str(exc)[:200] if isinstance(exc, (StorageError, ValueError)) else ''))
        print('Trader stopped: ' + (str(exc) if isinstance(exc, StorageError) else diagnostic(exc)), flush=True)
        raise SystemExit(1)
