"""WALL-BOUNCE ENTRY SHADOW (2026-12-08 evening; log only).
LOG ONLY: no order, no AI call, no quote request, no engine-state write. Once per completed M1 bar (clock tick) it looks at the
0DTE GEX walls the GEX shadow already fetched (v12_gex_shadow.GexShadow.levels, read-only; falls back to the cached
webull_v12_data/gex-levels-YYYY-MM-DD.json), and at the option quotes already in memory. Pretend trades are logged to
webull_v12_data/wallbounce-shadow-YYYY-MM-DD.jsonl.

Signal (same as the Dec 8 replay, +$52 on 6 pretend trades): on a completed regular-session M1 bar, with walls as of the bar close,
  CALL  if low <= put wall + 0.05, close > put wall + 0.10 and open > put wall      (bounce off the put wall)
  PUT   if high >= call wall - 0.05, close < call wall - 0.10 and open < call wall   (rejection at the call wall)
Contract: 0DTE, calls strike = int(close) + 1, puts strike = int(close). Entry = first logged ask within 60 s after the bar close.
SPY stop = wall -/+ 0.30. Exits = live trail 20/15, profit lock 40/35, -50% stop, SPY stop, 15:45 session exit.
One pretend trade at a time; no new signals 15:00-16:00 ET.
Rows: wallbounce_signal, wallbounce_entry, wallbounce_exit, wallbounce_compare (real_pl 0, shadow_pl = pretend P/L).
Score after the close:  python review_shadows_summary.py [YYYY-MM-DD ...]
Switch: v12_local_rules.SHADOW_WALLBOUNCE_ENABLED (missing = on).
"""
import datetime as dt, json, os, threading, time

LIVE_REACHABLE = False
KIND = 'wallbounce'
_LOCK = threading.Lock()
NEAR, BACK, STOP_BUF = 0.05, 0.10, 0.30
MAX_ENTRY_LAG = 60.0
BAR_SETTLE_S = 5.0             # bars can be revised a few seconds after the close (stream 719.97 -> rest 720.02, 3 s later, Dec 8 10:43)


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


def enabled():
    try:
        import v12_local_rules as lr
        return bool(getattr(lr, 'SHADOW_WALLBOUNCE_ENABLED', True))
    except Exception:
        return True


def exit_cfg():
    c = {'trail_arm': 0.20, 'trail_give': 0.15, 'lock_arm': 0.40, 'lock_give': 0.35, 'estop': 0.50}
    try:
        import v12_local_rules as lr
        g = lambda n, d: getattr(lr, n, d)
        c.update(trail_arm=float(g('OPTION_TRAIL_ARM', 0.20)), trail_give=float(g('OPTION_TRAIL_GIVEBACK', 0.15)),
                 lock_arm=float(g('PROFIT_LOCK_ACTIVATE', 0.40)), lock_give=float(g('PROFIT_LOCK_GIVEBACK', 0.35)))
    except Exception:
        pass
    return c


def exit_due(now):
    try:
        from v11_ai_features import session
        return bool(session(now)['exit_due'])
    except Exception:
        return et_minute(now) >= 945


def session_bars(bars, now):
    try:
        import v12_local_rules as lr
        return lr._chop_a_session(bars, now)
    except Exception:
        return []


def signal(bar, put_wall, call_wall):
    """Pure. Returns ('CALL', put_wall) / ('PUT', call_wall) / None."""
    try:
        o, h, l, c = bar.get('open'), bar.get('high'), bar.get('low'), bar.get('close')
        if not all(_num(x) for x in (o, h, l, c)): return None
        if _num(put_wall) and l <= put_wall + NEAR and c > put_wall + BACK and o > put_wall: return ('CALL', put_wall)
        if _num(call_wall) and h >= call_wall - NEAR and c < call_wall - BACK and o < call_wall: return ('PUT', call_wall)
    except Exception:
        pass
    return None


def contract_for(side, close, day):
    k = int(close) + (1 if side == 'CALL' else 0)
    return 'SPY%s%s%08d' % (day[2:4] + day[5:7] + day[8:10], 'C' if side == 'CALL' else 'P', k * 1000), k


def exit_reason(entry, peak, bid, c):
    if not (_num(entry) and _num(peak) and _num(bid)) or entry <= 0: return ''
    if peak >= entry * (1 + c['trail_arm']) - 1e-9 and bid <= peak * (1 - c['trail_give']) + 1e-9:
        return 'Trail +%d/%d' % (round(100 * c['trail_arm']), round(100 * c['trail_give']))
    if peak >= entry * (1 + c['lock_arm']) and bid <= peak - c['lock_give'] * (peak - entry) + 1e-9: return 'Profit lock'
    if bid <= entry * (1 - c['estop']) + 1e-9: return 'Broker -50% stop'
    return ''


class WallBounceShadow:
    def __init__(self, root, market=None, engine=None, clock=time.time, data_dir=None, gex=None):
        self.root, self.market, self.engine, self.clock, self.gex = root, market, engine, clock, gex
        self.data_dir = data_dir or os.path.join(root, 'webull_v12_data')
        self.last_bar = None; self.pending = None; self.pos = None; self.errors = 0; self.n = 0
        self._cache = (None, 0, None)   # (day, read_at, levels)
        if enabled():
            now = clock(); self.log({'event': 'wallbounce_init', 'time': now, 'time_et': et_text(now), 'identity': identity()})

    def log(self, rec):
        try:
            p = os.path.join(self.data_dir, '%s-shadow-%s.jsonl' % (KIND, et_day(rec.get('time') or self.clock())))
            with _LOCK, open(p, 'a', encoding='utf-8') as f: f.write(json.dumps(rec, default=str) + '\n')
        except Exception:
            pass

    def walls(self, now):
        """0DTE (put_wall, call_wall), read-only."""
        lv = None
        try:
            lv = getattr(self.gex, 'levels', None)
        except Exception:
            lv = None
        if not lv:
            day = et_day(now); cd, at_, cl = self._cache
            if cd == day and now - at_ < 60: lv = cl
            else:
                try:
                    with open(os.path.join(self.data_dir, 'gex-levels-%s.json' % day), encoding='utf-8') as f: lv = json.load(f).get('levels')
                except Exception:
                    lv = None
                self._cache = (day, now, lv)
        z = (lv or {}).get('zero_dte') or {}
        return z.get('put_wall'), z.get('call_wall')

    def _opt(self, sym):
        q = ((self.market or {}).get('options') or {}).get(sym)
        return q if isinstance(q, dict) else None

    def step(self, now=None):
        try:
            if not enabled(): return None
            now = now or self.clock()
            if self.pos: self._manage(now)
            if self.pending: self._try_entry(now)
            self._scan(now)
        except Exception:
            self.errors += 1
        return None

    def _scan(self, now):
        rows = session_bars((self.market or {}).get('bars') or [], now)
        if not rows: return
        if self.last_bar is None:   # first tick: only the newest completed bar, never a look-back over the morning
            self.last_bar = rows[-2]['ts'] if len(rows) > 1 else rows[-1]['ts'] - 60
        new = [r for r in rows if r['ts'] > self.last_bar and r['ts'] + 60 + BAR_SETTLE_S <= now]   # let the bar settle (stream -> rest revision)
        if not new: return
        self.last_bar = new[-1]['ts']
        for bar in new:
            if self.pos or self.pending: return
            self._check_bar(bar)

    def _check_bar(self, bar):
        end = bar['ts'] + 60
        if not 570 <= et_minute(bar['ts']) < 900: return
        pw, cw = self.walls(end)
        sig = signal(bar, pw, cw)
        if not sig: return
        side, wall = sig; day = et_day(end); sym, k = contract_for(side, bar['close'], day)
        self.n += 1
        self.pending = {'id': 'wb%d-%d' % (int(end), self.n), 'side': side, 'wall': wall, 'sym': sym, 'strike': k, 'signal_t': end,
                        'stop': round(wall - STOP_BUF, 3) if side == 'CALL' else round(wall + STOP_BUF, 3)}
        self.log({'event': 'wallbounce_signal', 'time': end, 'time_et': et_text(end), 'buy_id': self.pending['id'], 'side': side, 'contract': sym,
                  'wall': wall, 'put_wall': pw, 'call_wall': cw, 'bar_et': et_text(bar['ts']), 'bar_open': bar.get('open'), 'bar_high': bar.get('high'),
                  'bar_low': bar.get('low'), 'bar_close': bar.get('close'), 'stop_spy': self.pending['stop']})

    def _try_entry(self, now):
        p = self.pending; q = self._opt(p['sym']); a = (q or {}).get('ask')
        if _num(a) and a > 0 and qtime(q) >= p['signal_t'] - 5:
            self.pending = None
            self.pos = dict(p, entry=float(a), t0=now, peak=float(a), last_q=qtime(q))
            self.log({'event': 'wallbounce_entry', 'time': now, 'time_et': et_text(now), 'buy_id': p['id'], 'side': p['side'], 'contract': p['sym'],
                      'entry_ask': float(a), 'wall': p['wall'], 'stop_spy': p['stop']})
        elif now - p['signal_t'] > MAX_ENTRY_LAG:
            self.pending = None
            self.log({'event': 'wallbounce_skip', 'time': now, 'time_et': et_text(now), 'buy_id': p['id'], 'contract': p['sym'], 'note': 'no option quote within 60 s'})

    def _manage(self, now):
        g = self.pos; c = exit_cfg(); q = self._opt(g['sym']); why = None; px = None
        b = (q or {}).get('bid')
        if _num(b) and b > 0 and qtime(q) != g['last_q']:
            g['last_q'] = qtime(q); g['bid'] = b; g['peak'] = max(g['peak'], b)
            why = exit_reason(g['entry'], g['peak'], b, c)
            if why: px = b
        if not why:
            mid = mid_of((self.market or {}).get('spy'))
            if _num(mid) and _num(g.get('bid')) and ((g['side'] == 'CALL' and mid <= g['stop']) or (g['side'] == 'PUT' and mid >= g['stop'])):
                why, px = 'SPY stop %.2f' % g['stop'], g['bid']
            elif exit_due(now) and _num(g.get('bid')):
                why, px = 'Session exit', g['bid']
        if not why: return
        self.pos = None
        pnl = round((px - g['entry']) * 100, 2)
        self.log({'event': 'wallbounce_compare', 'time': now, 'time_et': et_text(now), 'buy_id': g['id'], 'side': g['side'], 'contract': g['sym'],
                  'entry_et': et_text(g['t0']), 'entry': g['entry'], 'wall': g['wall'], 'exit_bid': px, 'shadow_exit_et': et_text(now), 'shadow_how': why,
                  'real_pl': 0.0, 'shadow_pl': pnl, 'delta_vs_live': pnl, 'peak_bid': g['peak'], 'note': 'pretend trade (log only)'})


def identity():
    return {'wallbounce': enabled(), 'rule': 'CALL on bounce off 0DTE put wall (+0.05 touch, +0.10 close back); PUT on rejection at 0DTE call wall',
            'stop_buffer': STOP_BUF, 'live_reachable': LIVE_REACHABLE, 'file': 'webull_v12_data/wallbounce-shadow-YYYY-MM-DD.jsonl',
            'mode': 'shadow (log only; pretend trades, never orders)'}

import sys
from v12_fixed_flags import lock
lock(sys.modules[__name__], {
    'LIVE_REACHABLE': False,
})
