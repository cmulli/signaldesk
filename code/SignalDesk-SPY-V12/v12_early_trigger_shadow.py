"""V12.9 EARLY ENTRY TRIGGER SHADOW (2026-12-06, Cole OK 3:16 PM ET: "build the earlier trigger as a log-only test").
LOG ONLY: nothing here asks the AI, places, cancels or changes an order, or changes any live trigger/entry/exit.
It never calls an API: it reads the SPY quote, option quotes and contracts the desk already holds in memory, and the
live scheduler's burst state (read-only). No watch_quotes request is made either.

Question it answers: the live momentum trigger (v12_triggers.Scheduler._burst) wakes the AI only after SPY has moved
max(BURST_MIN 0.40, BURST_ATR 0.8 x M1 ATR14) points inside BURST_WINDOW (60 s). On fast Dec 1-4 fills about 0.61 point of
the move had already happened before the AI was asked. Would waking the AI on a smaller burst (SHADOW_EARLY_BURST_MIN 0.25,
and SHADOW_EARLY_BURST_EXTRA, default 0.30) have got the desk in earlier, and how many false starts would it cost?

While the desk is FLAT inside the entry window, every stream tick feeds the same 60 s high/low burst arithmetic the live
scheduler uses. The first time a shadow threshold is crossed in a direction, before the live burst has fired for that move,
one row is written:
    early_trigger_shadow           (time, side, threshold, burst size, SPY, VWAP, day tag, live threshold, nearest-strike
                                    option bid/ask taken from the desk's own quote cache)
and SHADOW_EARLY_FOLLOW_SECONDS (180) later one follow-up row:
    early_trigger_shadow_followup  (did the live burst latch, and how many seconds / points later; did the live AI get asked
                                    for any 'Setup forming' reason and when; SPY path at +30/+60/+120/+180 s; best/worst excursion)
-> webull_v12_data/earlytrigger-shadow-YYYY-MM-DD.jsonl
Score after the close with:  python earlytrigger_shadow_summary.py [YYYY-MM-DD ...]
Switch off: SHADOW_EARLY_TRIGGER_ENABLED = False in v12_local_rules.py (takes effect at the next start).
"""
import datetime as dt, json, os, threading, time

LIVE_REACHABLE = False            # never True: there is no order, AI or decision path in this module
_LOCK = threading.Lock()
DEFAULT_MINS = (0.25, 0.30)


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


def config():
    """(enabled, thresholds ascending, follow seconds, cooldown seconds) from v12_local_rules, with safe defaults."""
    try:
        import v12_local_rules as lr
        enabled = bool(getattr(lr, 'SHADOW_EARLY_TRIGGER_ENABLED', False))
        base = getattr(lr, 'SHADOW_EARLY_BURST_MIN', DEFAULT_MINS[0])
        extra = getattr(lr, 'SHADOW_EARLY_BURST_EXTRA', DEFAULT_MINS[1:])
        mins = sorted({round(float(x), 4) for x in ((base,) + tuple(extra or ())) if _num(x) and x > 0})
        follow = float(getattr(lr, 'SHADOW_EARLY_FOLLOW_SECONDS', 180.0))
        cool = float(getattr(lr, 'SHADOW_EARLY_COOLDOWN_SECONDS', 180.0))
        return enabled, tuple(mins) or DEFAULT_MINS, follow, cool
    except Exception:
        return False, DEFAULT_MINS, 180.0, 180.0


def live_burst_params():
    """(BURST_MIN, BURST_ATR, BURST_WINDOW, BURST_COOLDOWN) read from the live scheduler module."""
    import v12_triggers as T
    return T.BURST_MIN, T.BURST_ATR, T.BURST_WINDOW, T.BURST_COOLDOWN


def live_need(atr):
    bmin, batr, _, _ = live_burst_params()
    return max(bmin, batr * atr) if atr else bmin


class BurstCore:
    """Pure burst detector shared by the live shadow and the offline replay. feed() returns the fires for this tick.
    Same arithmetic as Scheduler._burst: window high/low of mids, up = mid - low, down = high - mid."""
    def __init__(self, window=60.0, episode_gap=120.0):
        self.window, self.episode_gap = window, episode_gap
        self.ticks = []                 # (t, mid)
        self.last_fire = {}             # (side, thr) -> t
        self.episode = {}               # side -> (start_t, id)
        self.n_episodes = 0

    def add(self, now, mid):
        self.ticks.append((now, mid))
        cut = now - self.window
        while self.ticks and self.ticks[0][0] < cut: self.ticks.pop(0)
        if len(self.ticks) > 4000: self.ticks = self.ticks[-2000:]

    def moves(self, mid):
        lo = min(m for _, m in self.ticks); hi = max(m for _, m in self.ticks)
        return {1: mid - lo, -1: hi - mid}

    def check(self, now, mid, thresholds, cooldown, need, live_last_burst):
        """Fires (list of dicts) for thresholds crossed now. Skipped when the live burst would fire on this very tick
        (move >= need and out of cooldown) or already latched inside the window (live was first)."""
        out = []
        mv = self.moves(mid)
        for side in (1, -1):
            move = mv[side]
            live_cd = max(0.0, live_burst_params()[3] - (now - live_last_burst.get(side, 0.0)))
            live_now = move >= need and live_cd <= 0
            live_first = now - live_last_burst.get(side, 0.0) <= self.window
            if live_now or live_first:
                continue
            for thr in thresholds:
                key = (side, thr)
                if move < thr - 1e-9 or now - self.last_fire.get(key, -1e18) < cooldown:
                    continue
                self.last_fire[key] = now
                ep = self.episode.get(side)
                if not ep or now - ep[0] > self.episode_gap:
                    self.n_episodes += 1; ep = self.episode[side] = (now, self.n_episodes)
                out.append({'side': side, 'thr': thr, 'move': move, 'episode': ep[1], 'episode_start': ep[0],
                            'live_cooldown_s': round(live_cd, 1)})
        return out


class EarlyTriggerShadow:
    def __init__(self, root, market=None, engine=None, clock=time.time):
        self.root, self.market, self.engine, self.clock = root, market, engine, clock
        self.day = None; self.errors = 0; self.core = BurstCore(); self.open = []; self.last_rx = None
        self.rows_logged = 0
        now = clock()
        self.log({'event': 'early_trigger_shadow_init', 'time': now, 'time_et': et_text(now), 'identity': identity()})

    def log(self, rec):
        try:
            p = os.path.join(self.root, 'webull_v12_data', 'earlytrigger-shadow-%s.jsonl' % et_day(rec.get('time') or self.clock()))
            with _LOCK, open(p, 'a', encoding='utf-8') as f: f.write(json.dumps(rec, default=str) + '\n')
            self.rows_logged += 1
        except Exception:
            pass

    def _roll(self, now):
        d = et_day(now)
        if d != self.day:
            self.day = d; self.core = BurstCore(); self.open = []; self.last_rx = None

    def _sched(self):
        try: return self.engine.scheduler
        except Exception: return None

    def _flat(self):
        try: return not any(l.get('position') or l.get('pending') for l in (self.engine.s.get('lanes') or {}).values())
        except Exception: return False

    def _day_tag(self, now):
        try:
            import v12_local_rules as lr
            s = lr.day_state(now)
            if not s or s.get('day_type') not in ('chop', 'trend'): return 'Pending'
            return 'Chop' if s['day_type'] == 'chop' else ('Trend' if s.get('upgraded') else 'Normal')
        except Exception:
            return None

    def _vwap(self):
        try:
            v = self.engine.s.get('vwap') or {}
            return v.get('value') if v.get('ready') else None
        except Exception:
            return None

    def _option(self, side, mid, now):
        """Nearest-strike 0DTE contract on this side and its quote from the desk's cache (no API call)."""
        mk = self.market or {}; best = None
        for c in mk.get('contracts') or []:
            if c.get('expiration_date') != et_day(now) or c.get('option_type') != side: continue
            try: k = float(c.get('strike_price'))
            except (TypeError, ValueError): continue
            key = (abs(k - mid), k)
            if best is None or key < best[0]: best = (key, c.get('symbol'), k)
        if not best: return {'option_symbol': None}
        q = (mk.get('options') or {}).get(best[1]) or {}
        rx = q.get('received') or q.get('ts')
        return {'option_symbol': best[1], 'option_strike': best[2], 'option_bid': q.get('bid'), 'option_ask': q.get('ask'),
                'option_bid_size': q.get('bid_size'), 'option_ask_size': q.get('ask_size'), 'option_delay': q.get('delay'),
                'option_quote_age_s': round(now - rx, 2) if _num(rx) else None}

    # ------------------------------------------------------------------ event tap: when the live AI was asked
    def observe(self, row):
        try:
            if not isinstance(row, dict) or row.get('event') != 'ai_request_summary': return None
            trig = str(row.get('trigger') or '')
            if not trig.startswith('Setup forming'): return None
            t = row.get('time') or self.clock()
            mid = mid_of({'bid': row.get('spy_bid'), 'ask': row.get('spy_ask')})
            for o in self.open:
                if o['live_ai'] is None and t >= o['t']:
                    o['live_ai'] = {'trigger': trig, 'time': t, 'mid': mid}
        except Exception:
            self.errors += 1
        return None

    # ------------------------------------------------------------------ clock tick (under the trader LOCK)
    def step(self, now=None):
        try:
            enabled, mins, follow, cool = config()
            if not enabled: return None
            now = now or self.clock(); self._roll(now)
            spy = (self.market or {}).get('spy'); mid = mid_of(spy)
            if mid is None: return None
            rx = spy.get('received') or spy.get('ts')
            if _num(rx) and (now - rx > 3 or rx == self.last_rx): return None      # stale or no new tick
            self.last_rx = rx
            self.core.add(now, mid)
            self._advance(now, mid, follow)
            from v12_triggers import in_entry_window
            if not in_entry_window(now) or not self._flat(): return None
            sch = self._sched()
            if sch is None: return None
            atr = (getattr(sch, 'm1_stats', (None, 0)) or (None, 0))[0]
            need = live_need(atr)
            last_burst = dict(getattr(sch, 'last_burst', {}) or {})
            for f in self.core.check(now, mid, mins, cool, need, last_burst):
                self._fire(now, mid, spy, f, atr, need)
        except Exception:
            self.errors += 1
        return None

    def _fire(self, now, mid, spy, f, atr, need):
        side = 'CALL' if f['side'] == 1 else 'PUT'; vw = self._vwap()
        row = {'event': 'early_trigger_shadow', 'time': now, 'time_et': et_text(now), 'episode': f['episode'], 'side': side,
               'threshold': f['thr'], 'burst_pts': round(f['move'], 3), 'window_s': 60, 'spy': round(mid, 3),
               'spy_bid': spy.get('bid'), 'spy_ask': spy.get('ask'), 'vwap': round(vw, 3) if _num(vw) else None,
               'vwap_dist': round(mid - vw, 3) if _num(vw) else None, 'day_tag': self._day_tag(now),
               'm1_atr14': round(atr, 3) if _num(atr) else None, 'live_need_pts': round(need, 3),
               'live_burst_cooldown_s': f['live_cooldown_s'], 'episode_start': f['episode_start'],
               'note': 'LOG ONLY - the live trigger did not fire for this move yet; no AI call, no order'}
        row.update(self._option(side, mid, now))
        self.log(row)
        self.open.append({'t': now, 'side': f['side'], 'sideName': side, 'mid0': mid, 'thr': f['thr'], 'episode': f['episode'],
                          'live_burst_at': None, 'live_burst_mid': None, 'live_ai': None, 'fav': 0.0, 'adv': 0.0, 'path': {}})

    def _advance(self, now, mid, follow):
        sch = self._sched(); done = []
        for o in self.open:
            d = o['side'] * (mid - o['mid0'])
            o['fav'] = max(o['fav'], d); o['adv'] = min(o['adv'], d)
            el = now - o['t']
            for mark in (30, 60, 120, 180):
                if el >= mark and mark not in o['path']: o['path'][mark] = round(d, 3)
            try:
                lb = (getattr(sch, 'last_burst', {}) or {}).get(o['side'], 0.0)
                if o['live_burst_at'] is None and lb > o['t'] and lb <= now:
                    o['live_burst_at'] = lb; o['live_burst_mid'] = mid
            except Exception:
                pass
            if el >= follow: done.append(o)
        for o in done:
            self.open.remove(o)
            lb, la = o['live_burst_at'], o['live_ai']
            sg = o['side']
            self.log({'event': 'early_trigger_shadow_followup', 'time': now, 'time_et': et_text(now), 'episode': o['episode'], 'side': o['sideName'],
                      'threshold': o['thr'], 'shadow_time': o['t'], 'shadow_time_et': et_text(o['t']), 'spy_at_shadow': round(o['mid0'], 3),
                      'live_burst_fired': lb is not None,
                      'live_burst_after_s': round(lb - o['t'], 1) if lb is not None else None,
                      'live_burst_pts_after': round(sg * (o['live_burst_mid'] - o['mid0']), 3) if lb is not None and _num(o['live_burst_mid']) else None,
                      'live_ai_asked': la is not None, 'live_ai_trigger': la and la['trigger'],
                      'live_ai_after_s': round(la['time'] - o['t'], 1) if la else None,
                      'live_ai_pts_after': round(sg * (la['mid'] - o['mid0']), 3) if la and _num(la.get('mid')) else None,
                      'spy_pts_after': {str(k): v for k, v in sorted(o['path'].items())},
                      'best_pts': round(o['fav'], 3), 'worst_pts': round(o['adv'], 3), 'follow_s': follow})


def identity():
    enabled, mins, follow, cool = config()
    try:
        import v12_local_rules as lr
        live = bool(getattr(lr, 'EARLY_TRIGGER_LIVE', False))
    except Exception:
        live = False
    return {'enabled': enabled, 'early_trigger_live': live, 'thresholds': list(mins), 'follow_s': follow, 'cooldown_s': cool, 'live_reachable': LIVE_REACHABLE,
            'mode': 'shadow (log only; no AI call, no order)'}
