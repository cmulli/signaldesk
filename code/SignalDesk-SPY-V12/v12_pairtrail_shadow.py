"""PAIRED EXIT SHADOW 'pairtrail' (2026-12-21 morning; log only).
LOG ONLY: nothing here sells, cancels, blocks or changes a live exit, entry, trigger or order, calls the AI, writes engine
state or requests quotes. It reads the desk's own 'buy' / 'sell' events and the option/SPY quotes already in memory and appends
rows to webull_v12_data/pairtrail-shadow-YYYY-MM-DD.jsonl.

Rule under test (Dec 18 close review replay: +$838 over 20 days, +$516 without Dec 16, +$524 Dec 16-18), on every REAL trade:
  * SPY 1.0-point trail: arms once the held option's peak bid reaches entry x (1 + 0.30); then sells at the last option bid when
    SPY (mid) is 1.0 point off its best price since arming (best = SPY mid at arming). No option backstop.
  * Profit lock 40/50: once the peak bid reaches entry x 1.40, sells if the bid gives back 50% of the gain (peak - entry).
  * Shared host exits: -50% option stop, SPY structure stop, 15:45 session exit (12:45 early close).
Continuation model (same as the review shadows / Dec 18 replay hybrid):
  * while the real trade is open the shadow tracks its own exits; if it would have sold first, that is logged (pairtrail_would_exit).
  * if the real trade exits on the live TRAIL or the live PROFIT LOCK before the shadow fired, the shadow keeps holding
    (pairtrail_continue) with its own exits until one fires.
  * any other real exit (structure stop, AI exit, -50%, session) ends the shadow the same way as live.
Rows: pairtrail_init, pairtrail_would_exit, pairtrail_continue, one pairtrail_compare per trade (real_pl, shadow_pl, delta_vs_live,
plain gross dollars, 1 contract). Limit: a longer shadow hold would in reality have blocked later entries (not modelled live;
score one position at a time after the close).
Switch: v12_local_rules.SHADOW_PAIRTRAIL_ENABLED (missing = on). Parameters: SHADOW_PAIRTRAIL_SPY_ARM 0.30,
SHADOW_PAIRTRAIL_PTS 1.0, SHADOW_PAIRTRAIL_LOCK_ARM 0.40, SHADOW_PAIRTRAIL_LOCK_GIVEBACK 0.50.
"""
import datetime as dt, json, os, threading, time

LIVE_REACHABLE = False            # never True: there is no order, AI or decision path in this module
KIND = 'pairtrail'
_LOCK = threading.Lock()
QUOTE_FRESH_S = 5.0
SPY_FRESH_S = 3.0
DEFAULTS = {'enabled': True, 'spy_arm': 0.30, 'spy_pts': 1.0, 'lock_arm': 0.40, 'lock_give': 0.50, 'estop': 0.50}


def _num(x): return isinstance(x, (int, float)) and not isinstance(x, bool)
def _et():
    from v11_rules import ET
    return ET
def et_day(ts): return dt.datetime.fromtimestamp(ts, _et()).date().isoformat()
def et_text(ts):
    try: return dt.datetime.fromtimestamp(ts, _et()).strftime('%H:%M:%S')
    except Exception: return str(ts)
def et_minute(ts):
    d = dt.datetime.fromtimestamp(ts, _et()); return d.hour * 60 + d.minute
def mid_of(spy):
    if isinstance(spy, dict) and _num(spy.get('bid')) and _num(spy.get('ask')) and spy['bid'] > 0 and spy['ask'] > 0:
        return (spy['bid'] + spy['ask']) / 2
    return None
def qtime(q): return (q.get('received') or q.get('ts') or 0) if isinstance(q, dict) else 0
def side_of(symbol):
    try: return {'C': 'CALL', 'P': 'PUT'}[str(symbol)[-9]]
    except (KeyError, IndexError): return None
def pl(px, entry, qty=1):
    return round((px - entry) * 100 * (qty or 1), 2) if _num(px) and _num(entry) else None


def exit_due(now):
    """Same session clock as the live exits (15:45 / 12:45 early close)."""
    try:
        from v11_ai_features import session
        return bool(session(now)['exit_due'])
    except Exception:
        return et_minute(now) >= 945


def config():
    c = dict(DEFAULTS)
    try:
        import v12_local_rules as lr
        g = lambda n, d: getattr(lr, n, d)
        c.update(enabled=bool(g('SHADOW_PAIRTRAIL_ENABLED', True)), spy_arm=float(g('SHADOW_PAIRTRAIL_SPY_ARM', 0.30)),
                 spy_pts=float(g('SHADOW_PAIRTRAIL_PTS', 1.0)), lock_arm=float(g('SHADOW_PAIRTRAIL_LOCK_ARM', 0.40)),
                 lock_give=float(g('SHADOW_PAIRTRAIL_LOCK_GIVEBACK', 0.50)))
    except Exception:
        c['enabled'] = False
    return c


class Track:
    """Shadow version of one REAL trade. feed(now, mid, q) -> None or exit dict."""
    def __init__(self, row, cfg, now):
        self.cfg = cfg
        self.buy_id = row.get('buy_id'); self.sym = row.get('symbol'); self.side = row.get('side') or side_of(self.sym)
        self.sg = 1 if self.side == 'CALL' else -1
        self.entry = row.get('entry'); self.qty = row.get('qty') or 1; self.t0 = row.get('time') or now
        self.stop = row.get('stop_spy')
        self.peak = self.entry if _num(self.entry) else 0
        self.armed = False; self.best = None; self.bid = None; self.last_q = None
        self.phase = 'live'; self.fired = None; self.real = {}

    def _fire(self, now, px, how, mid):
        return {'time': now, 'bid': px, 'how': how, 'spy': round(mid, 3) if _num(mid) else None, 'peak': self.peak,
                'best_spy': round(self.best, 3) if _num(self.best) else None}

    def feed(self, now, mid, q):
        if self.phase == 'done' or self.fired or not _num(self.entry) or self.entry <= 0: return None
        c = self.cfg; ghost = self.phase == 'ghost'
        q = q if isinstance(q, dict) else {}
        fresh = (_num(q.get('bid')) and q['bid'] > 0 and q.get('delay') in (0, 0.0, None) and (q.get('bid_size') is None or q['bid_size'] >= 1)
                 and qtime(q) != self.last_q and now - qtime(q) <= QUOTE_FRESH_S)
        if fresh:
            bid = q['bid']; self.last_q = qtime(q); self.bid = bid
            self.peak = max(self.peak or 0, bid)
            if bid <= self.entry * (1 - c['estop']) + 1e-9:
                return self._fire(now, bid, 'Broker -50% stop', mid)
            if not self.armed and self.peak >= self.entry * (1 + c['spy_arm']) - 1e-9:
                self.armed = True
                if _num(mid): self.best = mid
            if self.peak >= self.entry * (1 + c['lock_arm']) - 1e-9 and bid <= self.peak - c['lock_give'] * (self.peak - self.entry) + 1e-9:
                return self._fire(now, bid, 'Profit lock +%d/%d' % (round(100 * c['lock_arm']), round(100 * c['lock_give'])), mid)
        if _num(mid):
            if self.armed:
                if self.best is None or self.sg * (mid - self.best) > 0: self.best = mid
                if self.sg * (self.best - mid) >= c['spy_pts'] - 1e-9 and _num(self.bid):
                    return self._fire(now, self.bid, 'SPY %.2f pt off best %.2f' % (c['spy_pts'], self.best), mid)
            if ghost and _num(self.stop) and self.sg * (mid - self.stop) <= 0 and _num(self.bid):
                return self._fire(now, self.bid, 'SPY structure stop %.2f' % self.stop, mid)
        if ghost and exit_due(now) and _num(self.bid):
            return self._fire(now, self.bid, 'Session exit', mid)
        return None


class PairTrailShadow:
    def __init__(self, root, market=None, engine=None, clock=time.time, data_dir=None):
        self.root, self.market, self.engine, self.clock = root, market, engine, clock
        self.data_dir = data_dir or os.path.join(root, 'webull_v12_data')
        self.tracks = []; self.errors = 0; self.day = None
        now = clock()
        if config()['enabled']:
            self.log({'event': 'pairtrail_init', 'time': now, 'time_et': et_text(now), 'identity': identity()})

    def log(self, rec):
        try:
            p = os.path.join(self.data_dir, '%s-shadow-%s.jsonl' % (KIND, et_day(rec.get('time') or self.clock())))
            with _LOCK, open(p, 'a', encoding='utf-8') as f: f.write(json.dumps(rec, default=str) + '\n')
        except Exception:
            pass

    def _mid(self, now):
        spy = (self.market or {}).get('spy'); mid = mid_of(spy); t = qtime(spy)
        return mid if mid is not None and (not t or now - t <= SPY_FRESH_S) else None

    def _roll(self, now):
        d = et_day(now)
        if d != self.day:
            for g in self.tracks:
                if g.phase == 'ghost': self._compare(g, now, None, None, 'unresolved: day rolled before the shadow trade closed')
            self.tracks = []; self.day = d

    def observe(self, row):
        try:
            if not isinstance(row, dict) or not config()['enabled']: return None
            ev = row.get('event'); now = row.get('time') or self.clock(); self._roll(now)
            if ev == 'buy': self._on_buy(row, now)
            elif ev == 'sell': self._on_sell(row, now)
        except Exception:
            self.errors += 1
        return None

    def _on_buy(self, row, now):
        bid_id = row.get('buy_id')
        if not bid_id or any(g.buy_id == bid_id for g in self.tracks): return
        self.tracks.append(Track(row, config(), now))

    def step(self, now=None):
        try:
            if not config()['enabled']: return None
            now = now or self.clock(); self._roll(now); mid = self._mid(now)
            opts = (self.market or {}).get('options') or {}
            for g in list(self.tracks):
                if g.phase == 'done' or (g.fired and g.phase == 'live'): continue
                f = g.feed(now, mid, opts.get(g.sym))
                if not f: continue
                if g.phase == 'live':
                    g.fired = f
                    self.log({'event': 'pairtrail_would_exit', 'time': now, 'time_et': et_text(now), 'buy_id': g.buy_id, 'contract': g.sym,
                              'entry': g.entry, 'bid': f['bid'], 'how': f['how'], 'spy': f['spy'], 'peak_bid': f['peak'], 'best_spy': f['best_spy'],
                              'hypo_pl_1_contract': pl(f['bid'], g.entry, g.qty), 'note': 'LOG ONLY - the real trade is still open'})
                else:
                    self._compare(g, f['time'], f['bid'], f['how'], 'shadow held past the real exit')
            self.tracks = [g for g in self.tracks if g.phase != 'done']
        except Exception:
            self.errors += 1
        return None

    def _compare(self, g, now, px, how, note):
        real = g.real or {}
        rpl = real.get('real_pl')
        spl = pl(px, g.entry, g.qty) if px is not None else (rpl if note.startswith('same as live') else None)
        g.phase = 'done'
        self.log({'event': 'pairtrail_compare', 'time': now, 'time_et': et_text(now), 'buy_id': g.buy_id, 'side': g.side, 'contract': g.sym,
                  'entry': g.entry, 'entry_et': et_text(g.t0), 'real_exit': real.get('real_exit'), 'real_exit_et': real.get('real_exit_et'),
                  'real_reason': real.get('real_reason'), 'real_pl': rpl, 'shadow_exit_bid': px,
                  'shadow_exit_et': et_text(now) if px is not None else None, 'shadow_how': how, 'shadow_pl': spl,
                  'delta_vs_live': round(spl - rpl, 2) if _num(spl) and _num(rpl) else None, 'peak_bid': g.peak, 'note': note})

    def _on_sell(self, row, now):
        bid_id = row.get('buy_id'); gross = row.get('gross'); qty = row.get('qty') or 1
        if not _num(gross) and _num(row.get('exit')) and _num(row.get('entry')):
            gross = pl(row['exit'], row['entry'], qty)
        reason = str(row.get('reason') or row.get('exit_reason') or '')
        real = {'real_pl': gross, 'real_exit': row.get('exit'), 'real_exit_et': et_text(now), 'real_reason': reason}
        for g in [g for g in self.tracks if g.buy_id == bid_id and g.phase == 'live']:
            g.real = real
            if _num(row.get('peak_bid')): g.peak = max(g.peak or 0, row['peak_bid'])
            if _num(row.get('stop_spy')): g.stop = row['stop_spy']
            if g.fired:
                f = g.fired
                self._compare(g, f['time'], f['bid'], f['how'], 'shadow sold first (while the real trade was open)')
                continue
            if reason.startswith(('Trail', 'Profit lock')):
                g.phase = 'ghost'
                if not g.armed and _num(g.entry) and g.peak >= g.entry * (1 + g.cfg['spy_arm']) - 1e-9: g.armed = True
                if g.armed and g.best is None and _num(self._mid(now)): g.best = self._mid(now)
                self.log({'event': 'pairtrail_continue', 'time': now, 'time_et': et_text(now), 'buy_id': bid_id, 'contract': g.sym,
                          'real_reason': reason, 'real_pl': gross, 'shadow_stop_spy': g.stop, 'peak_bid': g.peak,
                          'note': 'real trade closed; shadow keeps holding (log only)'})
            else:
                self._compare(g, now, None, None, 'same as live (real exit was not the live trail or profit lock)')
        self.tracks = [g for g in self.tracks if g.phase != 'done']


def identity():
    c = config()
    return {'pairtrail': c['enabled'],
            'pairtrail_rule': 'SPY %.1f-pt trail arms at +%d%% option peak (no backstop) + profit lock +%d/%d' % (
                c['spy_pts'], round(100 * c['spy_arm']), round(100 * c['lock_arm']), round(100 * c['lock_give'])),
            'live_reachable': LIVE_REACHABLE, 'mode': 'shadow (log only; no AI call, no order, no quote request)'}
