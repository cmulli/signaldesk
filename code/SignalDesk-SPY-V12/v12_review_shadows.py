"""V12.10 REVIEW SHADOWS (2026-12-06, the owner OK 4:10 PM ET: "If this is the best direction you think, that's fine").
LOG ONLY: nothing here asks the AI, places, cancels or changes an order, writes engine state, or changes a live entry,
exit, trigger or filter. It never calls an API and never writes watch_quotes. It only reads the SPY quote, M1 bars and
option quotes the desk already holds in memory, plus the desk's own 'buy' / 'sell' events, and appends rows to
webull_v12_data/<kind>-shadow-YYYY-MM-DD.jsonl.

Four shadows from the Dec 6 review, each behind its own switch in v12_local_rules.py (False = off at the next start):
1. trendstop  (SHADOW_TREND_STOP_ENABLED, SHADOW_TREND_STOP_BUFFER_PTS 0.5)
   Trend-day wider structure stop. At each REAL entry the live day tag is read (chop_day_break_eval, read-only). If it is a
   TREND day and the trade is WITH the trend (CALL on an up day, PUT on a down day) and the real trade later exits on the
   SPY structure stop, the shadow keeps holding with the stop 0.5 SPY point further away and the live host exits
   (+20/15 trail, +40/50 lock, -50% stop, 3:45 session exit) until one fires. Every other trade = same as live.
2. quiettape  (SHADOW_QUIET_TAPE_ENABLED, SHADOW_QUIET_TAPE_PCT 0.6)
   No new entries while the day's range since 09:30 (completed M1 bars + live SPY) is under 0.6% of price. Each REAL
   entry is tagged would_block; its real P/L is scored at the sell (blocked trade -> shadow P/L $0). The quiet/active
   state is also logged each time it flips.
3. spytrail   (SHADOW_SPY_TRAIL_ENABLED, SHADOW_SPY_TRAIL_PTS 1.0, SHADOW_SPY_TRAIL_BACKSTOP 0.25)
   Instead of the 15% option giveback: arms at the same +20% option peak, then sells when SPY retraces 1.0 point from its
   best price since arming, or the option bid falls 25% from its peak (backstop).
4. closetrail (SHADOW_CLOSE_TRAIL_ENABLED, SHADOW_CLOSE_TRAIL_FLOOR 0.25)
   The live 15% trail level, but it only sells when the LAST option bid of a minute is at/below it (1-minute close
   confirmation), or at once if the bid falls 25% from its peak (floor).
For 3 and 4: the first moment the shadow would have sold while the real trade is open is logged. If the real trade exits
on the live trail before the shadow fired, the shadow keeps holding with its own trail plus the shared host exits (SPY
structure stop, +40/50 lock, -50% stop, 3:45 session exit). Any other real exit (structure stop, AI exit, lock, -50%,
session) ends the shadow trade the same way as live.

Rows per trade: <kind>_entry (trendstop/quiettape), <kind>_would_exit, <kind>_continue, and one <kind>_compare with real_pl,
shadow_pl and delta_vs_live (plain dollars, gross, 1 contract). Score after the close with:
    python review_shadows_summary.py [YYYY-MM-DD ...]
Limits: after the real exit the contract is only priced from the desk's normal chain polling (no extra quote requests),
so post-exit option prices are coarser; AI exits after a real exit cannot be simulated; a longer shadow hold would in
reality have blocked later entries (not modelled).
"""
import datetime as dt, json, os, threading, time

LIVE_REACHABLE = False            # never True: there is no order, AI or decision path in this module
KINDS = ('trendstop', 'quiettape', 'spytrail', 'closetrail')
_LOCK = threading.Lock()
QUOTE_FRESH_S = 5.0
SPY_FRESH_S = 3.0
DEFAULTS = {'trendstop': True, 'trend_buffer': 0.5, 'quiettape': True, 'quiet_pct': 0.6,
            'spytrail': True, 'spy_pts': 1.0, 'spy_backstop': 0.25, 'closetrail': True, 'close_floor': 0.25,
            'trail_arm': 0.20, 'trail_give': 0.15, 'lock_arm': 0.40, 'lock_give': 0.50, 'estop': 0.50}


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
def qtime(q): return q.get('received') or q.get('ts') or 0
def side_of(symbol):
    try: return {'C': 'CALL', 'P': 'PUT'}[str(symbol)[-9]]
    except (KeyError, IndexError): return None
def pl(px, entry, qty=1):
    return round((px - entry) * 100 * (qty or 1), 2) if _num(px) and _num(entry) else None


def exit_due(now):
    """Same session clock as the live exits (v11_ai_features.session: 15 min before the close, 15:45 / 12:45 early close)."""
    try:
        from v11_ai_features import session
        return bool(session(now)['exit_due'])
    except Exception:
        return et_minute(now) >= 945


def config():
    """Switches from v12_local_rules (read at every call, safe defaults if missing). Live trail/lock values are mirrored so
    the shadows always compare against the rules the desk is really running."""
    c = dict(DEFAULTS)
    try:
        import v12_local_rules as lr
        g = lambda n, d: getattr(lr, n, d)
        c.update(trendstop=bool(g('SHADOW_TREND_STOP_ENABLED', False)), trend_buffer=float(g('SHADOW_TREND_STOP_BUFFER_PTS', 0.5)),
                 quiettape=bool(g('SHADOW_QUIET_TAPE_ENABLED', False)), quiet_pct=float(g('SHADOW_QUIET_TAPE_PCT', 0.6)),
                 spytrail=bool(g('SHADOW_SPY_TRAIL_ENABLED', False)), spy_pts=float(g('SHADOW_SPY_TRAIL_PTS', 1.0)),
                 spy_backstop=float(g('SHADOW_SPY_TRAIL_BACKSTOP', 0.25)),
                 closetrail=bool(g('SHADOW_CLOSE_TRAIL_ENABLED', False)), close_floor=float(g('SHADOW_CLOSE_TRAIL_FLOOR', 0.25)),
                 trail_arm=float(g('OPTION_TRAIL_ARM', 0.20)), trail_give=float(g('OPTION_TRAIL_GIVEBACK', 0.15)),
                 lock_arm=float(g('PROFIT_LOCK_ACTIVATE', 0.40)), lock_give=float(g('PROFIT_LOCK_GIVEBACK', 0.50)))
    except Exception:
        for k in ('trendstop', 'quiettape', 'spytrail', 'closetrail'): c[k] = False
    return c


def session_range(bars, now, mid=None):
    """(range %, hi, lo, n bars) of today's regular session so far: completed M1 bars (+ live mid). None if no bar yet."""
    import v12_local_rules as lr
    rows = lr._chop_a_session(bars, now)
    if not rows: return None
    hi = max(r['high'] for r in rows); lo = min(r['low'] for r in rows)
    if _num(mid): hi = max(hi, mid); lo = min(lo, mid)
    px = mid if _num(mid) else rows[-1]['close']
    return (100.0 * (hi - lo) / px if px else None), hi, lo, len(rows)


class Ghost:
    """One shadow version of one REAL trade. Pure state machine: feed(now, mid, q) -> None or an exit dict."""
    def __init__(self, kind, row, cfg, now, gate=None):
        self.kind, self.cfg = kind, cfg
        self.buy_id = row.get('buy_id'); self.sym = row.get('symbol'); self.side = row.get('side') or side_of(self.sym)
        self.sg = 1 if self.side == 'CALL' else -1
        self.entry = row.get('entry'); self.qty = row.get('qty') or 1; self.t0 = row.get('time') or now
        self.stop = row.get('stop_spy'); self.gate = gate
        self.peak = self.entry if _num(self.entry) else 0; self.armed = False; self.best = None
        self.bid = None; self.last_q = None; self.cur_min = None; self.min_bid = None; self.min_lvl = None
        self.phase = 'live'; self.fired = None; self.done = False

    def _arm_level(self): return self.entry * (1 + self.cfg['trail_arm']) - 1e-9

    def _fire(self, now, px, how, mid):
        return {'time': now, 'bid': px, 'how': how, 'spy': round(mid, 3) if _num(mid) else None, 'peak': self.peak,
                'best_spy': round(self.best, 3) if _num(self.best) else None}

    def feed(self, now, mid, q):
        """Returns an exit dict the first time this shadow would sell, else None."""
        if self.done or self.fired or not _num(self.entry) or self.entry <= 0: return None
        c = self.cfg; ghost = self.phase == 'ghost'; k = self.kind
        q = q or {}
        fresh = (_num(q.get('bid')) and q['bid'] > 0 and q.get('delay') in (0, 0.0, None) and (q.get('bid_size') is None or q['bid_size'] >= 1)
                 and qtime(q) != self.last_q and now - qtime(q) <= QUOTE_FRESH_S)
        if fresh:
            bid = q['bid']; m = int(qtime(q) // 60)
            # closetrail: a new minute started -> judge the previous minute's LAST bid against its trail level
            if k == 'closetrail' and self.cur_min is not None and m > self.cur_min and self.armed and _num(self.min_bid) and self.min_bid <= self.min_lvl + 1e-9:
                self.last_q = qtime(q); self.bid = bid
                return self._fire(now, bid, '1-min close %.2f <= trail %.2f' % (self.min_bid, self.min_lvl), mid)
            self.last_q = qtime(q); self.bid = bid
            self.peak = max(self.peak or 0, bid)
            if not self.armed and self.peak >= self._arm_level():
                self.armed = True
                if k == 'spytrail' and _num(mid): self.best = mid
            if k == 'closetrail':
                self.cur_min = m; self.min_bid = bid; self.min_lvl = self.peak * (1 - c['trail_give'])
            if self.armed:
                if k == 'spytrail' and bid <= self.peak * (1 - c['spy_backstop']) + 1e-9:
                    return self._fire(now, bid, 'backstop: bid %.2f fell %d%% from peak %.2f' % (bid, round(100 * c['spy_backstop']), self.peak), mid)
                if k == 'closetrail' and bid <= self.peak * (1 - c['close_floor']) + 1e-9:
                    return self._fire(now, bid, 'floor: bid %.2f fell %d%% from peak %.2f' % (bid, round(100 * c['close_floor']), self.peak), mid)
                if k == 'trendstop' and ghost and bid <= self.peak * (1 - c['trail_give']) + 1e-9:
                    return self._fire(now, bid, 'Trail +20/15', mid)
            if ghost:   # shared host exits, only needed once the real trade is gone
                if bid <= self.entry * (1 - c['estop']) + 1e-9: return self._fire(now, bid, 'Broker -50% stop', mid)
                if self.peak >= self.entry * (1 + c['lock_arm']) and bid <= self.peak - c['lock_give'] * (self.peak - self.entry) + 1e-9:
                    return self._fire(now, bid, 'Profit lock +40/50', mid)
        if _num(mid):
            if k == 'spytrail' and self.armed:
                if self.best is None or self.sg * (mid - self.best) > 0: self.best = mid
                if self.sg * (self.best - mid) >= c['spy_pts'] - 1e-9 and _num(self.bid):
                    return self._fire(now, self.bid, 'SPY %.2f pt off best %.2f' % (c['spy_pts'], self.best), mid)
            if ghost and _num(self.stop) and self.sg * (mid - self.stop) <= 0 and _num(self.bid):
                return self._fire(now, self.bid, 'SPY structure stop %.2f%s' % (self.stop, ' (wider)' if k == 'trendstop' else ''), mid)
        if ghost and exit_due(now) and _num(self.bid):
            return self._fire(now, self.bid, 'Session exit', mid)
        return None


class ReviewShadows:
    def __init__(self, root, market=None, engine=None, clock=time.time, data_dir=None):
        self.root, self.market, self.engine, self.clock = root, market, engine, clock
        self.data_dir = data_dir or os.path.join(root, 'webull_v12_data')
        self.day = None; self.errors = 0; self._reset()
        now = clock(); cfg = config()
        for k in KINDS:
            if cfg.get(k): self.log(k, {'event': 'review_shadow_init', 'time': now, 'time_et': et_text(now), 'shadow': k, 'identity': identity()})

    def _reset(self):
        self.ghosts = []; self.quiet = {}; self.qstate = None; self.qmin = None

    def log(self, kind, rec):
        try:
            p = os.path.join(self.data_dir, '%s-shadow-%s.jsonl' % (kind, et_day(rec.get('time') or self.clock())))
            with _LOCK, open(p, 'a', encoding='utf-8') as f: f.write(json.dumps(rec, default=str) + '\n')
        except Exception:
            pass

    def _roll(self, now):
        d = et_day(now)
        if d != self.day:
            for g in self.ghosts:
                if g.phase == 'ghost' and not g.done:
                    self._compare(g, now, None, None, 'unresolved: day rolled before the shadow trade closed')
            self.day = d; self._reset()

    def _mid(self, now):
        spy = (self.market or {}).get('spy')
        mid = mid_of(spy)
        t = qtime(spy) if isinstance(spy, dict) else 0
        return mid if mid is not None and (not t or now - t <= SPY_FRESH_S) else None

    # ------------------------------------------------------------ event tap (after the engine logged the event)
    def observe(self, row):
        try:
            if not isinstance(row, dict): return None
            ev = row.get('event'); now = row.get('time') or self.clock(); self._roll(now)
            if ev == 'buy': self._on_buy(row, now)
            elif ev == 'sell': self._on_sell(row, now)
        except Exception:
            self.errors += 1
        return None

    def _on_buy(self, row, now):
        cfg = config(); bid_id = row.get('buy_id')
        if not bid_id or any(g.buy_id == bid_id for g in self.ghosts): return
        mk = self.market or {}; mid = self._mid(now); side = row.get('side') or side_of(row.get('symbol'))
        base = {'time': now, 'time_et': et_text(now), 'buy_id': bid_id, 'side': side, 'contract': row.get('symbol'), 'entry': row.get('entry'),
                'spy': round(mid, 3) if _num(mid) else None, 'stop_spy': row.get('stop_spy')}
        if cfg['quiettape']:
            try:
                sr = session_range(mk.get('bars') or [], now, mid)
                wb = bool(sr and _num(sr[0]) and sr[0] < cfg['quiet_pct'])
                self.quiet[bid_id] = (wb, row.get('time') or now)
                self.log('quiettape', {'event': 'quiettape_entry', **base, 'would_block': wb, 'limit_pct': cfg['quiet_pct'],
                                       'range_pct': round(sr[0], 3) if sr and _num(sr[0]) else None, 'session_hi': sr and round(sr[1], 3),
                                       'session_lo': sr and round(sr[2], 3), 'bars': sr and sr[3]})
            except Exception:
                self.errors += 1
        if cfg['trendstop']:
            try:
                import v12_local_rules as lr
                ev = lr.chop_day_break_eval(side, mk.get('bars') or [], mk.get('spy'), now)
                want = 'up' if side == 'CALL' else 'down'
                gate = ev.get('day_type') == 'trend' and ev.get('trend_dir') == want
                self.ghosts.append(Ghost('trendstop', row, cfg, now, gate=gate))
                self.log('trendstop', {'event': 'trendstop_entry', **base, 'day_type': ev.get('day_type'), 'trend_dir': ev.get('trend_dir'),
                                       'upgraded': bool(ev.get('upgraded')), 'with_trend': gate, 'buffer_pts': cfg['trend_buffer']})
            except Exception:
                self.errors += 1
        for k in ('spytrail', 'closetrail'):
            if cfg[k]: self.ghosts.append(Ghost(k, row, cfg, now))

    def _compare(self, g, now, px, how, note, real=None):
        real = real or getattr(g, 'real', {}) or {}
        rpl = real.get('real_pl'); spl = pl(px, g.entry, g.qty) if px is not None else (rpl if note.startswith('same as live') else None)
        g.done = True
        self.log(g.kind, {'event': g.kind + '_compare', 'time': now, 'time_et': et_text(now), 'buy_id': g.buy_id, 'side': g.side, 'contract': g.sym,
                          'entry': g.entry, 'entry_et': et_text(g.t0), 'real_exit': real.get('real_exit'), 'real_exit_et': real.get('real_exit_et'),
                          'real_reason': real.get('real_reason'), 'real_pl': rpl, 'shadow_exit_bid': px, 'shadow_exit_et': et_text(now) if px is not None else None,
                          'shadow_how': how, 'shadow_pl': spl, 'delta_vs_live': round(spl - rpl, 2) if _num(spl) and _num(rpl) else None,
                          'with_trend': g.gate, 'peak_bid': g.peak, 'note': note})

    def _on_sell(self, row, now):
        bid_id = row.get('buy_id'); gross = row.get('gross'); qty = row.get('qty') or 1
        if not _num(gross) and _num(row.get('exit')) and _num(row.get('entry')):
            gross = pl(row['exit'], row['entry'], qty)
        reason = str(row.get('reason') or row.get('exit_reason') or '')
        real = {'real_pl': gross, 'real_exit': row.get('exit'), 'real_exit_et': et_text(now), 'real_reason': reason}
        if bid_id in self.quiet:
            wb, t0 = self.quiet.pop(bid_id)
            self.log('quiettape', {'event': 'quiettape_compare', 'time': now, 'time_et': et_text(now), 'buy_id': bid_id, 'contract': row.get('symbol'),
                                   'entry_et': et_text(t0),
                                   'would_block': wb, 'real_pl': gross, 'shadow_pl': 0.0 if wb else gross,
                                   'delta_vs_live': (round(-gross, 2) if wb else 0.0) if _num(gross) else None, 'real_reason': reason})
        for g in [g for g in self.ghosts if g.buy_id == bid_id and g.phase == 'live' and not g.done]:
            g.real = real
            if _num(row.get('peak_bid')): g.peak = max(g.peak or 0, row['peak_bid'])
            if _num(row.get('stop_spy')): g.stop = row['stop_spy']
            if g.fired:
                f = g.fired; self._compare(g, f['time'], f['bid'], f['how'], 'shadow sold first (while the real trade was open)')
                continue
            cont = (g.kind == 'trendstop' and g.gate and 'structure stop' in reason.lower()) or \
                   (g.kind in ('spytrail', 'closetrail') and reason.startswith('Trail'))
            if cont:
                g.phase = 'ghost'
                if g.kind == 'trendstop' and _num(g.stop): g.stop = round(g.stop - g.sg * g.cfg['trend_buffer'], 3)
                if not g.armed and _num(g.entry) and g.peak >= g._arm_level(): g.armed = True
                if g.kind == 'spytrail' and g.armed and g.best is None and _num(self._mid(now)): g.best = self._mid(now)
                self.log(g.kind, {'event': g.kind + '_continue', 'time': now, 'time_et': et_text(now), 'buy_id': bid_id, 'contract': g.sym,
                                  'real_reason': reason, 'real_pl': gross, 'shadow_stop_spy': g.stop, 'peak_bid': g.peak,
                                  'note': 'real trade closed; shadow keeps holding (log only)'})
            else:
                why = ('not a with-trend trade on a trend day' if g.kind == 'trendstop' and not g.gate else 'real exit was not the %s' %
                       ('structure stop' if g.kind == 'trendstop' else 'live trail'))
                self._compare(g, now, None, None, 'same as live (%s)' % why)
        self.ghosts = [g for g in self.ghosts if not g.done]

    # ------------------------------------------------------------ clock tick (under the trader LOCK)
    def step(self, now=None):
        try:
            now = now or self.clock(); self._roll(now)
            mk = self.market or {}; mid = self._mid(now)
            if self.ghosts:
                opts = mk.get('options') or {}
                for g in list(self.ghosts):
                    if g.done: continue
                    f = g.feed(now, mid, opts.get(g.sym))
                    if not f: continue
                    if g.phase == 'live':
                        g.fired = f
                        self.log(g.kind, {'event': g.kind + '_would_exit', 'time': now, 'time_et': et_text(now), 'buy_id': g.buy_id, 'contract': g.sym,
                                          'entry': g.entry, 'bid': f['bid'], 'how': f['how'], 'spy': f['spy'], 'peak_bid': f['peak'],
                                          'hypo_pl_1_contract': pl(f['bid'], g.entry, g.qty), 'note': 'LOG ONLY - the real trade is still open'})
                    else:
                        self._compare(g, now, f['bid'], f['how'], 'shadow held past the real exit')
                self.ghosts = [g for g in self.ghosts if not g.done]
            if config()['quiettape']: self._quiet_state(now, mk, mid)
        except Exception:
            self.errors += 1
        return None

    def _quiet_state(self, now, mk, mid):
        m = et_minute(now)
        if m == self.qmin or not 570 <= m < 960: return
        self.qmin = m
        sr = session_range(mk.get('bars') or [], now, mid)
        if not sr or not _num(sr[0]): return
        st = sr[0] < config()['quiet_pct']
        if st != self.qstate:
            self.qstate = st
            self.log('quiettape', {'event': 'quiettape_state', 'time': now, 'time_et': et_text(now), 'quiet': st, 'range_pct': round(sr[0], 3),
                                   'session_hi': round(sr[1], 3), 'session_lo': round(sr[2], 3), 'note': 'LOG ONLY - new entries would be %s' % ('blocked' if st else 'allowed')})


def identity():
    c = config()
    return {'trendstop': c['trendstop'], 'trend_buffer_pts': c['trend_buffer'], 'quiettape': c['quiettape'], 'quiet_pct': c['quiet_pct'],
            'spytrail': c['spytrail'], 'spy_trail_pts': c['spy_pts'], 'spy_trail_backstop': c['spy_backstop'],
            'closetrail': c['closetrail'], 'close_trail_floor': c['close_floor'], 'live_reachable': LIVE_REACHABLE,
            'mode': 'shadow (log only; no AI call, no order, no quote request)'}

import sys
from v12_fixed_flags import lock
lock(sys.modules[__name__], {
    'LIVE_REACHABLE': False,
})
