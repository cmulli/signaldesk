"""ALTERNATIVE TRAIL EXIT SHADOWS (2026-12-08 evening; log only).
LOG ONLY: nothing here sells, cancels, blocks or changes a live exit, entry or order, calls the AI, writes engine state or
requests quotes. It reads the desk's own 'buy' / 'sell' events and the option/SPY quotes already in memory and appends rows to
webull_v12_data/trail30-shadow-YYYY-MM-DD.jsonl and webull_v12_data/cheaptrail-shadow-YYYY-MM-DD.jsonl.

Two shadows, each on every REAL trade:
  trail30    : option trail arms at +30% instead of the live +20%, same 15% giveback. Profit lock unchanged (live +40 / 35%).
  cheaptrail : contracts with entry < $1.50 use trail 30/25; $1.50 and up = live trail (always 'same as live').
Same continuation model as the Dec 8 replay (trail30 +$99 Nov 17-Dec 8, Dec +$134, 3 days better / 3 worse;
cheaptrail +$15 all, Dec +$73, Dec 8 +$39):
  * while the real trade is open the shadow only tracks its own trail/lock; if it would have sold first it is logged.
  * if the real trade exits on the live TRAIL (or profit lock) before the shadow fired, the shadow keeps holding with its own
    trail + the shared host exits (profit lock, SPY structure stop, -50% stop, session exit) until one fires.
  * any other real exit (structure stop, AI exit, session) ends the shadow the same way as live.
Rows: <kind>_would_exit, <kind>_continue, one <kind>_compare per trade (real_pl, shadow_pl, delta_vs_live).
Score after the close:  python review_shadows_summary.py [YYYY-MM-DD ...]
Switches: v12_local_rules.SHADOW_TRAIL30_ENABLED / SHADOW_CHEAPTRAIL_ENABLED (missing = on).
"""
import datetime as dt, json, os, threading, time

LIVE_REACHABLE = False
KINDS = ('trail30', 'cheaptrail')
_LOCK = threading.Lock()
QUOTE_FRESH_S = 5.0
FILL_DELAY_S = 2.0      # median-ish live sell-fill delay after the exit trigger
SAME_MOMENT_S = 2.0     # shadow trigger within ~2s of live's exit_trigger / sell fill = same exit moment -> same fill price
FILL_MAX_WAIT_S = 10.0  # no logged bid within 10s after trigger + delay -> use the trigger bid
SPY_FRESH_S = 3.0
TRAIL30 = (0.30, 0.15)
CHEAP = (1.50, 0.30, 0.25)     # entry < $1.50 -> trail 30/25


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
def side_of(symbol):
    try: return {'C': 'CALL', 'P': 'PUT'}[str(symbol)[-9]]
    except (KeyError, IndexError): return None
def qtime(q): return (q.get('received') or q.get('ts') or 0) if isinstance(q, dict) else 0
def mid_of(spy):
    if isinstance(spy, dict) and _num(spy.get('bid')) and _num(spy.get('ask')) and spy['bid'] > 0 and spy['ask'] > 0:
        return (spy['bid'] + spy['ask']) / 2
    return None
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
    c = {'trail30': True, 'cheaptrail': True, 'lock_arm': 0.40, 'lock_give': 0.35, 'estop': 0.50, 'live_arm': 0.20, 'live_give': 0.15}
    try:
        import v12_local_rules as lr
        g = lambda n, d: getattr(lr, n, d)
        c.update(trail30=bool(g('SHADOW_TRAIL30_ENABLED', True)), cheaptrail=bool(g('SHADOW_CHEAPTRAIL_ENABLED', True)),
                 lock_arm=float(g('PROFIT_LOCK_ACTIVATE', 0.40)), lock_give=float(g('PROFIT_LOCK_GIVEBACK', 0.35)),
                 live_arm=float(g('OPTION_TRAIL_ARM', 0.20)), live_give=float(g('OPTION_TRAIL_GIVEBACK', 0.15)))
    except Exception:
        pass
    return c


def trail_params(kind, entry, cfg):
    """(arm, giveback, applies). applies False = identical to the live trail."""
    if kind == 'trail30': return TRAIL30[0], TRAIL30[1], (TRAIL30 != (cfg['live_arm'], cfg['live_give']))
    if _num(entry) and entry < CHEAP[0]: return CHEAP[1], CHEAP[2], True
    return cfg['live_arm'], cfg['live_give'], False


def trail_or_lock(entry, peak, bid, arm, give, cfg, trail_on=True):
    if not (_num(entry) and _num(peak) and _num(bid)) or entry <= 0: return ''
    if trail_on and peak >= entry * (1 + arm) - 1e-9 and bid <= peak * (1 - give) + 1e-9:
        return 'Trail +%d/%d: bid %.2f fell %d%% from peak %.2f (entry %.2f)' % (round(100 * arm), round(100 * give), bid, round(100 * (peak - bid) / peak), peak, entry)
    if peak >= entry * (1 + cfg['lock_arm']) and bid <= peak - cfg['lock_give'] * (peak - entry) + 1e-9:
        return 'Profit lock: bid %.2f gave back %d%% of the gain from peak %.2f (entry %.2f)' % (bid, round(100 * (peak - bid) / (peak - entry)), peak, entry)
    return ''


class Track:
    def __init__(self, kind, row, now, cfg):
        self.kind, self.cfg = kind, cfg
        self.buy_id = row.get('buy_id'); self.sym = row.get('symbol'); self.side = row.get('side') or side_of(self.sym)
        self.sg = 1 if self.side == 'CALL' else -1
        self.entry = row.get('entry'); self.qty = row.get('qty') or 1; self.t0 = row.get('time') or now
        self.stop = row.get('stop_spy')
        self.arm, self.give, self.applies = trail_params(kind, self.entry, cfg)
        self.peak = self.entry if _num(self.entry) else 0
        self.last_q = None; self.bid = None; self.phase = 'live'; self.fired = None; self.real = {}
        self.bids = []          # recent eligible bids [(t, bid)] of this contract, for realistic fill pricing
        self.live_trig = None   # live exit_trigger time


class AltTrailShadows:
    def __init__(self, root, market=None, engine=None, clock=time.time, data_dir=None):
        self.root, self.market, self.engine, self.clock = root, market, engine, clock
        self.data_dir = data_dir or os.path.join(root, 'webull_v12_data')
        self.tracks = []; self.errors = 0; self.day = None
        now = clock(); c = config()
        for k in KINDS:
            if c[k]: self.log(k, {'event': k + '_init', 'time': now, 'time_et': et_text(now), 'identity': identity()})

    def log(self, kind, rec):
        try:
            p = os.path.join(self.data_dir, '%s-shadow-%s.jsonl' % (kind, et_day(rec.get('time') or self.clock())))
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

    # ---- quotes -----------------------------------------------------------------
    def _quote(self, sym, now):
        q = ((self.market or {}).get('options') or {}).get(sym)
        if not isinstance(q, dict): return None
        b = q.get('bid')
        ok = _num(b) and b > 0 and q.get('delay') in (0, 0.0, None) and (q.get('bid_size') is None or q['bid_size'] >= 1)
        if not ok or now - qtime(q) > QUOTE_FRESH_S: return None
        return q

    def _feed(self, g, now, mid):
        q = self._quote(g.sym, now)
        if q is not None and qtime(q) != g.last_q:
            g.last_q = qtime(q); bid = q['bid']; g.bid = bid; g.peak = max(g.peak or 0, bid)
            g.bids.append((qtime(q) or now, bid)); g.bids = [b for b in g.bids if now - b[0] <= 600]
            why = trail_or_lock(g.entry, g.peak, bid, g.arm, g.give, g.cfg, trail_on=g.applies)
            if why: return {'time': now, 'bid': bid, 'how': why}
            if g.phase == 'ghost':
                if bid <= g.entry * (1 - g.cfg['estop']) + 1e-9: return {'time': now, 'bid': bid, 'how': 'Broker -50% stop'}
        if g.phase == 'ghost':
            if _num(mid) and _num(g.stop) and _num(g.bid) and g.sg * (mid - g.stop) <= 0:
                return {'time': now, 'bid': g.bid, 'how': 'SPY structure stop %.2f' % g.stop}
            if exit_due(now) and _num(g.bid): return {'time': now, 'bid': g.bid, 'how': 'Session exit'}
        return None

    # ---- taps ---------------------------------------------------------------------
    def observe(self, row):
        try:
            if not isinstance(row, dict): return None
            ev = row.get('event'); now = row.get('time') or self.clock(); self._roll(now)
            if ev == 'buy': self._on_buy(row, now)
            elif ev == 'sell': self._on_sell(row, now)
            elif ev == 'exit_trigger':
                for g in self.tracks:
                    if g.sym == row.get('symbol') and g.phase == 'live' and g.live_trig is None and now >= g.t0: g.live_trig = now
        except Exception:
            self.errors += 1
        return None

    def _on_buy(self, row, now):
        bid_id = row.get('buy_id')
        if not bid_id: return
        c = config()
        for k in KINDS:
            if c[k] and not any(g.kind == k and g.buy_id == bid_id for g in self.tracks):
                self.tracks.append(Track(k, row, now, c))

    def step(self, now=None):
        try:
            now = now or self.clock(); self._roll(now); mid = self._mid(now)
            for g in list(self.tracks):
                if getattr(g, 'pending_exit', None) or (g.fired and g.phase == 'live'):
                    q = self._quote(g.sym, now)
                    if q is not None and qtime(q) != g.last_q:
                        g.last_q = qtime(q); g.bids.append((qtime(q) or now, q['bid'])); g.bids = [b for b in g.bids if now - b[0] <= 600]
                    continue
                f = self._feed(g, now, mid)
                if not f: continue
                if g.phase == 'live':
                    g.fired = f
                    self.log(g.kind, {'event': g.kind + '_would_exit', 'time': now, 'time_et': et_text(now), 'buy_id': g.buy_id, 'contract': g.sym,
                                      'entry': g.entry, 'bid': f['bid'], 'how': f['how'], 'peak_bid': g.peak,
                                      'hypo_pl_1_contract': pl(f['bid'], g.entry, g.qty), 'note': 'LOG ONLY - the real trade is still open'})
                else:
                    g.pending_exit = f
            for g in list(self.tracks):
                pe = getattr(g, 'pending_exit', None)
                if pe and g.phase == 'ghost':   # live already closed here: price at the trigger bid, like the Dec 8 sim
                    g.pending_exit = None; self._compare(g, pe['time'], pe['bid'], pe['how'], 'shadow held past the real exit')
            self.tracks = [g for g in self.tracks if g.phase != 'done']
        except Exception:
            self.errors += 1
        return None

    def _fill_price(self, g, trig):
        """Realistic fill for a shadow exit that fired at `trig` while the live trade was still open.
        Same moment as the live exit (live exit_trigger or live sell within SAME_MOMENT_S) -> live's fill price.
        Else the first eligible logged bid at/after trig + FILL_DELAY_S. Returns (price, how) or (None, why)."""
        real = g.real or {}
        lt = [x for x in (g.live_trig, real.get('real_sell_t')) if _num(x)]
        if lt and _num(real.get('real_exit')) and min(abs(x - trig) for x in lt) <= SAME_MOMENT_S:
            return real['real_exit'], 'live fill (same exit moment)'
        px, fh = self._bid_after(g, trig)
        return (px, 'trigger bid (' + fh + ')') if px is None else (px, fh)

    def _bid_after(self, g, trig):
        """First eligible logged bid of this contract at/after trig + FILL_DELAY_S (within FILL_MAX_WAIT_S of the trigger)."""
        for bt, b in g.bids:
            if trig + FILL_DELAY_S <= bt <= trig + FILL_MAX_WAIT_S: return b, 'bid at trigger +%gs' % FILL_DELAY_S
        return None, 'no bid logged %g-%gs after trigger' % (FILL_DELAY_S, FILL_MAX_WAIT_S)

    def _compare(self, g, now, px, how, note):
        real = g.real or {}
        rpl = real.get('real_pl')
        spl = pl(px, g.entry, g.qty) if px is not None else (rpl if note.startswith('same as live') else None)
        g.phase = 'done'
        self.log(g.kind, {'event': g.kind + '_compare', 'time': now, 'time_et': et_text(now), 'buy_id': g.buy_id, 'side': g.side, 'contract': g.sym,
                          'entry': g.entry, 'entry_et': et_text(g.t0), 'trail_arm': g.arm, 'trail_give': g.give, 'applies': g.applies,
                          'real_exit': real.get('real_exit'), 'real_exit_et': real.get('real_exit_et'), 'real_reason': real.get('real_reason'),
                          'real_pl': rpl, 'shadow_exit_bid': px, 'shadow_exit_et': et_text(now) if px is not None else None, 'shadow_how': how,
                          'shadow_pl': spl, 'delta_vs_live': round(spl - rpl, 2) if _num(spl) and _num(rpl) else None, 'peak_bid': g.peak, 'note': note})

    def _on_sell(self, row, now):
        bid_id = row.get('buy_id'); gross = row.get('gross')
        if not _num(gross) and _num(row.get('exit')) and _num(row.get('entry')): gross = pl(row['exit'], row['entry'], row.get('qty') or 1)
        reason = str(row.get('reason') or row.get('exit_reason') or '')
        for g in [g for g in self.tracks if g.buy_id == bid_id and g.phase == 'live']:
            g.real = {'real_pl': gross, 'real_exit': row.get('exit'), 'real_exit_et': et_text(now), 'real_reason': reason}
            if _num(row.get('peak_bid')): g.peak = max(g.peak or 0, row['peak_bid'])
            if _num(row.get('stop_spy')): g.stop = row['stop_spy']
            if g.fired:
                f = g.fired; g.real['real_sell_t'] = now
                px, fh = self._fill_price(g, f['time'])
                if px is None: px = f['bid']
                self._compare(g, f['time'], px, f['how'], 'shadow sold first (while the real trade was open); fill: %s' % fh); continue
            if g.applies and reason.startswith(('Trail', 'Profit lock')):
                g.phase = 'ghost'
                self.log(g.kind, {'event': g.kind + '_continue', 'time': now, 'time_et': et_text(now), 'buy_id': bid_id, 'contract': g.sym,
                                  'real_reason': reason, 'real_pl': gross, 'peak_bid': g.peak, 'note': 'real trade closed; shadow keeps holding (log only)'})
            else:
                self._compare(g, now, None, None, 'same as live (%s)' % ('shadow trail = live trail' if not g.applies else 'real exit was not the live trail'))
        self.tracks = [g for g in self.tracks if g.phase != 'done']


def identity():
    c = config()
    return {'trail30': c['trail30'], 'trail30_rule': 'trail arms +30%, giveback 15%', 'cheaptrail': c['cheaptrail'],
            'cheaptrail_rule': 'entry < $1.50: trail 30/25', 'lock': '%d/%d' % (round(100 * c['lock_arm']), round(100 * c['lock_give'])),
            'live_reachable': LIVE_REACHABLE, 'mode': 'shadow (log only; no AI call, no order, no quote request)'}

import sys
from v12_fixed_flags import lock
lock(sys.modules[__name__], {
    'LIVE_REACHABLE': False,
})
