"""Event-driven AI scheduling with a free local live-chart watcher (V12.1, 2026-11-16 PM).

The trader loop calls flat_reason()/held_reason() on every SPY stream tick (about 5x
a second), so plain code watches the live chart all day for free and the paid AI is
asked only when something is actually setting up.

Flat (no position) triggers, any direction:
  - momentum burst: SPY mid moved >= burst threshold within BURST_WINDOW seconds
    (threshold = max(BURST_MIN, BURST_ATR x M1 ATR14)), per-direction cooldown;
  - M1 break: a completed M1 bar closed beyond the prior 5 bars' high/low;
  - VWAP cross, M5 breakout (latched between calls, PENDING_TTL);
  - SPY within LEVEL_BAND of a major level (VWAP, opening range, session high/low,
    prior-day high/low/close), SAME_KEY_COOLDOWN per level;
  - a slow safety heartbeat every FLAT_MIN_GAP seconds through the entry window
    (was 60 s; the watcher replaces it), and a 20-min quiet check outside it.
  When CHOP_SKIP is on and the engine chop guard is on (v12_local_rules), and the last
  16 completed M1 bars show >= CHOP_FAILED_BREAKS failed breaks, setup triggers are
  skipped because the engine would refuse an entry anyway (saves AI cost). The
  slow safety check still runs.
Held (any position): heartbeat every HELD_HEARTBEAT seconds plus triggers on a
meaningful SPY move, SPY approaching the AI stop, a large option premium move,
or a new completed M5 bar; never faster than HELD_MIN_GAP.
V12.2 (v12_local_rules.AI_FAST_REVIEWS_ENABLED, OFF by default): while the held option's
bid is above entry, the heartbeat is AI_FAST_HEARTBEAT_SECONDS, triggers may fire
AI_FAST_MIN_GAP_SECONDS after the last review, and momentum turns against the trade
(v12_exit_evidence.momentum_turn) wake the AI. Still one request in flight at a time.
V12.3 (both OFF by default):
  AI_FLAT_MONITOR_ENABLED - while flat in the entry window the AI is asked on a fixed clock
  every AI_FLAT_MONITOR_SECONDS, slots aligned AI_FLAT_MONITOR_OFFSET s after the minute so a
  request rarely straddles an M1 bar close; watcher triggers still add wakes.
  AI_REASK_AFTER_MISS_ENABLED - after an AI entry dies because price left the zone, the chart
  changed during inference, or the decision expired, ask again AI_REASK_FIRST_SECONDS later,
  then every AI_REASK_EVERY_SECONDS for AI_REASK_WINDOW_SECONDS while still flat.
"""
REASK_REASONS = ('SPY left AI approved entry zone', 'Current price outside AI approved zone',
                 'Completed chart changed during inference', 'Completed chart changed after AI decision',
                 'AI entry decision expired')
LEVEL_BAND = 0.12
FLAT_MIN_GAP = 600.0            # flat safety heartbeat (was 60 s before the watcher)
FLAT_SETUP_MIN_GAP = 15.0       # setup triggers when flat (matches EVENT_REQUEST_SECONDS)
PENDING_TTL = 30.0              # latched VWAP cross / M5 breakout stays relevant this long
SAME_KEY_COOLDOWN = 300.0
FLAT_FALLBACK = 1200.0          # one look every 20 min outside the entry window even if quiet
HELD_HEARTBEAT = 15.0           # review an open trade every 15 s
HELD_MIN_GAP = 15.0
HELD_MOVE = 0.20
STOP_BAND = 0.10
PREMIUM_MOVE = 0.12
BURST_WINDOW = 60.0
BURST_MIN = 0.40
BURST_ATR = 0.8
BURST_COOLDOWN = 180.0
M1_BREAK_LOOKBACK = 5
CHOP_SKIP = True                # skip flat setup triggers while the engine chop guard would refuse entries
MAJOR_LEVELS = ('VWAP', 'OR_high', 'OR_low', 'session:high', 'session:low', 'prior_high', 'prior_low', 'prior_close')


def rest_bar_landed(context, now):
    """2026-12-06: True once the M1 bar of the minute that just closed is Webull's official REST bar.
    The desk builds that bar from the stream at :00 (source 'stream') and replaces it with the REST bar
    (source 'rest') about 3-4 s later; after that the bar does not change again until the next minute."""
    bars = m1_bars(context)
    if not bars:
        return False
    last = bars[-1]
    closed_ts = (now - (now % 60.0)) - 60.0
    ts = last.get('ts')
    return isinstance(ts, (int, float)) and abs(ts - closed_ts) < 0.5 and last.get('source') == 'rest'


def bar_settling(now, context=None):
    """2026-11-19: True in the first AI_BAR_SETTLE_SECONDS of each minute (flat wakes only).
    Webull's corrected M1 bar lands 3-4 s after :00; a flat snapshot taken earlier gets its ENTER
    rejected as 'Completed chart changed during inference'.
    2026-12-06 (AI_BAR_SETTLE_EARLY_WAKE_ENABLED): the wait also ends the moment that corrected (REST) bar is in
    `context`; the AI_BAR_SETTLE_SECONDS cap is unchanged, so a late REST bar behaves exactly as before."""
    import v12_local_rules as local_rules
    if not local_rules.AI_BAR_SETTLE_DELAY_ENABLED:
        return False
    if (now % 60.0) >= float(local_rules.AI_BAR_SETTLE_SECONDS):
        return False
    if context is not None and getattr(local_rules, 'AI_BAR_SETTLE_EARLY_WAKE_ENABLED', False) and rest_bar_landed(context, now):
        return False
    return True


def in_entry_window(now):
    from v11_ai_features import session
    return session(now)['entry']


def _mid(spy):
    return (spy['bid'] + spy['ask']) / 2 if spy else None


def key_levels(context, vwap, opening_range):
    levels = {}
    if vwap:
        levels['VWAP'] = vwap
    r = opening_range or {}
    if r.get('high'):
        levels['OR_high'] = r['high']
    if r.get('low'):
        levels['OR_low'] = r['low']
    lv = (context or {}).get('levels') or {}
    for name in ('session:high', 'session:low'):
        if lv.get(name, {}).get('price'):
            levels[name] = lv[name]['price']
    prior = (context or {}).get('prior_session') or {}
    for k in ('high', 'low', 'close'):
        if isinstance(prior.get(k), (int, float)):
            levels['prior_' + k] = prior[k]
    m5 = ((context or {}).get('frames') or {}).get('M5', {}).get('bars') or []
    if m5:
        levels['M5_last_high'] = m5[-1].get('high')
        levels['M5_last_low'] = m5[-1].get('low')
    return {k: v for k, v in levels.items() if isinstance(v, (int, float)) and v > 0}


def m5_breakout(context):
    m5 = ((context or {}).get('frames') or {}).get('M5', {}).get('bars') or []
    if len(m5) < 7:
        return None
    last, prior = m5[-1], m5[-7:-1]
    hi, lo = max(b['high'] for b in prior), min(b['low'] for b in prior)
    if last['close'] > hi:
        return ('M5_breakout_up', last.get('ts'))
    if last['close'] < lo:
        return ('M5_breakout_down', last.get('ts'))
    return None


def m1_bars(context):
    return ((context or {}).get('frames') or {}).get('M1', {}).get('bars') or []


def failed_breaks(bars):
    """Same count as v113_evidence.describe(): last 16 completed M1 bars, each bar
    vs the prior 5 bars, a poke beyond the high/low that closed back inside."""
    bars = bars[-16:]
    n = 0
    for i in range(5, len(bars)):
        b = bars[i]; prior = bars[i - 5:i]
        hi = max(x['high'] for x in prior); lo = min(x['low'] for x in prior)
        n += int(b['high'] > hi and b['close'] <= hi) + int(b['low'] < lo and b['close'] >= lo)
    return n


def m1_atr(bars, n=14):
    bars = bars[-(n + 1):]
    if len(bars) < 2:
        return None
    trs = [max(b['high'], a['close']) - min(b['low'], a['close']) for a, b in zip(bars, bars[1:])]
    return sum(trs) / len(trs)


def m1_break(bars, lookback=M1_BREAK_LOOKBACK):
    if len(bars) < lookback + 1:
        return None
    last, prior = bars[-1], bars[-(lookback + 1):-1]
    hi, lo = max(b['high'] for b in prior), min(b['low'] for b in prior)
    if last['close'] > hi:
        return ('M1_break_up', round(hi, 2), last.get('ts'))
    if last['close'] < lo:
        return ('M1_break_down', round(lo, 2), last.get('ts'))
    return None


class Scheduler:
    def __init__(self):
        self.last_call = 0.0
        self.last_held_call = 0.0
        self.key_seen = {}
        self.last_vwap_side = None
        self.last_mid = None
        self.last_m5_ts = None
        self.last_review_mid = None
        self.last_review_bid = {}
        self.calls = 0
        self.reasons = {}
        self.pending_cross = None       # (reason, latched_at, side)
        self.pending_m5 = None          # (reason, latched_at)
        self.pending_m1 = None          # (reason, latched_at)
        self.pending_burst = None       # (reason, latched_at)
        self.ticks = []                 # (t, mid) over the last BURST_WINDOW seconds
        self.last_burst = {1: 0.0, -1: 0.0}
        self.last_early = {1: 0.0, -1: 0.0}   # 2026-12-13 early trigger (v12_local_rules.EARLY_TRIGGER_LIVE), own cooldown
        self.early_fires = 0
        self.m1_ts = None
        self.m1_stats = (None, 0)       # (atr, failed_breaks) for the current completed M1 history
        self.chop = False
        self.chop_skip_enabled = False  # set True by the trader together with the engine chop guard
        self.turn_seen = {}             # V12.2 momentum-turn wake-ups already sent, per position
        self.monitor_slot = None        # V12.3 last fixed-clock slot asked
        self.reask = None               # V12.3 (next_at, until, reason) after a missed AI entry
        self.settle = None              # 2026-12-06 open bar-settle wait: {'start','first_seen','rest_seen','rest_asof'}
        self.settle_events = []         # bar_settle_wake rows waiting to be logged by the trader (drain_settle_events)

    def entry_missed(self, now, reason):
        """V12.3: an AI entry died for a price/timing reason -> schedule prompt re-asks."""
        import v12_local_rules as local_rules
        if not local_rules.AI_REASK_AFTER_MISS_ENABLED or not any(str(reason or '').startswith(r) for r in REASK_REASONS):
            return False
        self.reask = (now + local_rules.AI_REASK_FIRST_SECONDS, now + local_rules.AI_REASK_WINDOW_SECONDS, reason)
        return True

    def _settle_wait(self, now, context):
        """True while a flat wake must still wait for the just-closed M1 bar (see bar_settling).
        Also records one bar_settle_wake row per wait: bar minute, when the REST bar was first seen, the actual
        wake time, the old fixed :05 time and the seconds saved. Never raises into the trading loop."""
        import v12_local_rules as local_rules
        if not local_rules.AI_BAR_SETTLE_DELAY_ENABLED:
            return False
        try:
            return self._settle_wait_inner(now, context, local_rules)
        except Exception:
            return bar_settling(now, context)

    def _settle_wait_inner(self, now, context, local_rules):
        start = now - (now % 60.0)
        cap = float(local_rules.AI_BAR_SETTLE_SECONDS)
        st = self.settle
        if st is not None and st['start'] != start:
            self._settle_done(st, None, context, local_rules, 'abandoned')   # no flat tick reached the cap/REST before the minute ended
            st = self.settle = None
        in_window = (now - start) < cap
        if in_window and st is None:
            st = self.settle = {'start': start, 'first_seen': now, 'rest_seen': None, 'rest_asof': None}
        landed = rest_bar_landed(context, now)
        if st is not None and landed and st['rest_seen'] is None:
            st['rest_seen'] = now
            st['rest_asof'] = (context or {}).get('asof')
        waiting = bar_settling(now, context)
        if st is not None and not waiting:
            self._settle_done(st, now, context, local_rules, 'rest' if (in_window and landed and getattr(
                local_rules, 'AI_BAR_SETTLE_EARLY_WAKE_ENABLED', False)) else 'cap')
            self.settle = None
        return waiting

    def _settle_done(self, st, wake, context, local_rules, mode):
        start = st['start']
        if not in_entry_window(start):
            return
        old_wake = start + float(local_rules.AI_BAR_SETTLE_SECONDS)
        rest_seen = st['rest_seen']
        last = (m1_bars(context) or [{}])[-1]
        row = {'event': 'bar_settle_wake', 'time': wake if wake is not None else old_wake, 'mode': mode,
               'early_wake_enabled': bool(getattr(local_rules, 'AI_BAR_SETTLE_EARLY_WAKE_ENABLED', False)),
               'bar_ts': start - 60.0, 'minute_close_at': start,
               'first_flat_tick_at': st['first_seen'],
               'rest_seen_at': rest_seen, 'rest_seen_after_close_s': round(rest_seen - start, 3) if rest_seen is not None else None,
               'rest_context_asof': st['rest_asof'],
               'wake_at': wake, 'wake_after_close_s': round(wake - start, 3) if wake is not None else None,
               'old_wake_at': old_wake, 'old_wake_after_close_s': float(local_rules.AI_BAR_SETTLE_SECONDS),
               'saved_seconds': round(max(0.0, old_wake - wake), 3) if wake is not None else 0.0,
               'would_save_seconds': round(max(0.0, old_wake - rest_seen), 3) if rest_seen is not None else 0.0,
               'pending': [a[8:] for a in ('pending_cross', 'pending_m5', 'pending_m1', 'pending_burst') if getattr(self, a)],
               'bar': {k: last.get(k) for k in ('ts', 'open', 'high', 'low', 'close', 'volume', 'source')}}
        self.settle_events.append(row)
        if len(self.settle_events) > 200:
            del self.settle_events[:-100]

    def drain_settle_events(self):
        rows, self.settle_events = self.settle_events, []
        return rows

    def _clock_reason(self, now, gap):
        import v12_local_rules as local_rules
        if self.reask:
            nxt, until, why = self.reask
            if now > until or not local_rules.AI_REASK_AFTER_MISS_ENABLED:
                self.reask = None
            elif now >= nxt and gap >= local_rules.AI_REASK_FIRST_SECONDS:
                self.reask = (now + local_rules.AI_REASK_EVERY_SECONDS, until, why)
                return 'Re-ask after missed AI entry (%s)' % why
        if local_rules.AI_FLAT_MONITOR_ENABLED and in_entry_window(now):
            n = max(5.0, float(local_rules.AI_FLAT_MONITOR_SECONDS))
            off = now - local_rules.AI_FLAT_MONITOR_OFFSET
            slot = int(off // n)
            # Ask only near the start of a slot (busy past it -> wait for the next aligned slot).
            if slot != self.monitor_slot and off - slot * n <= min(4.0, n / 3) and gap >= n / 2:
                self.monitor_slot = slot
                return 'Constant monitor (every %ds)' % n
        return None

    def _m1_update(self, context, now):
        bars = m1_bars(context)
        ts = bars[-1].get('ts') if bars else None
        if ts == self.m1_ts:
            return
        self.m1_ts = ts
        import v12_local_rules as local_rules
        self.m1_stats = (m1_atr(bars), local_rules.m1_failed_breaks(context))
        self.chop = local_rules.CHOP_GUARD_ENABLED and self.m1_stats[1] >= local_rules.CHOP_FAILED_BREAKS
        br = m1_break(bars)
        if br and now is not None:
            self.pending_m1 = (('%s' % br[0], br[1]), now)

    def _burst(self, mid, now, flat=False):
        self.ticks.append((now, mid))
        cut = now - BURST_WINDOW
        while self.ticks and self.ticks[0][0] < cut:
            self.ticks.pop(0)
        if len(self.ticks) > 2000:
            self.ticks = self.ticks[-1000:]
        lo = min(m for _, m in self.ticks); hi = max(m for _, m in self.ticks)
        atr = self.m1_stats[0]
        need = max(BURST_MIN, BURST_ATR * atr) if atr else BURST_MIN
        for side, move in ((1, mid - lo), (-1, hi - mid)):
            if move >= need and now - self.last_burst[side] >= BURST_COOLDOWN:
                self.last_burst[side] = now
                self.pending_burst = ((('momentum_up' if side == 1 else 'momentum_down'), round(move, 2)), now)
        if flat:
            self._early(mid, now, lo, hi)

    def _early(self, mid, now, lo, hi):
        """2026-12-13 EARLIER ENTRY TRIGGER, LIVE (v12_local_rules.EARLY_TRIGGER_LIVE; False = this returns at once = old behaviour).
        Same rule as the scored shadow (v12_early_trigger_shadow.BurstCore.check, 0.25 pt): flat, inside the entry window, the old burst
        has NOT fired for this side within BURST_WINDOW, the 60 s move reached EARLY_TRIGGER_BURST_MIN, own per-side cooldown. Latches the
        same pending_burst slot the old burst uses (so chop skip, bar settle, FLAT_SETUP_MIN_GAP and every engine/AI gate apply unchanged),
        but never overwrites a fresh old burst and never touches last_burst, so every old burst wake still happens."""
        try:
            import v12_local_rules as local_rules
            if not getattr(local_rules, 'EARLY_TRIGGER_LIVE', False):
                return
            thr = float(getattr(local_rules, 'EARLY_TRIGGER_BURST_MIN', 0.25))
            cool = float(getattr(local_rules, 'EARLY_TRIGGER_COOLDOWN_SECONDS', 180.0))
            if thr <= 0 or not in_entry_window(now):
                return
        except Exception:
            return
        for side, move in ((1, mid - lo), (-1, hi - mid)):
            if now - self.last_burst[side] <= BURST_WINDOW:
                continue            # the old burst fired on/inside this move: it already woke (or is waking) the AI
            p = self.pending_burst
            if p and not str(p[0][0]).startswith('early_') and now - p[1] <= PENDING_TTL:
                continue            # never replace a fresh old burst wake
            if move >= thr - 1e-9 and now - self.last_early[side] >= cool:
                self.last_early[side] = now
                self.early_fires += 1
                self.pending_burst = ((('early_momentum_up' if side == 1 else 'early_momentum_down'), round(move, 2)), now)

    def flat_reason(self, now, spy, context, vwap, opening_range):
        mid = _mid(spy)
        if mid is None:
            return None
        # Latch crosses/breakouts/bursts on every tick so a gap cannot erase them.
        self._observe(mid, vwap, context, now)
        self._m1_update(context, now)
        self._burst(mid, now, flat=True)
        if self._settle_wait(now, context):
            return None   # 2026-11-19: latched events wait (PENDING_TTL) until the corrected M1 bar has landed (2026-12-06: or :05)
        gap = now - self.last_call
        clock = self._clock_reason(now, gap)
        if clock:
            return clock
        if gap < FLAT_SETUP_MIN_GAP:
            return None
        candidates = []
        for attr, check_side in (('pending_burst', False), ('pending_cross', True), ('pending_m1', False), ('pending_m5', False)):
            p = getattr(self, attr)
            if not p:
                continue
            if now - p[1] > PENDING_TTL or (check_side and not (vwap and (1 if mid > vwap else -1) == p[2])):
                setattr(self, attr, None)
                continue
            candidates.append(p[0])
        for name, price in key_levels(context, vwap, opening_range).items():
            if name in MAJOR_LEVELS and abs(mid - price) <= LEVEL_BAND:
                candidates.append(('near_' + name, round(price, 2)))
                break
        chop_skip = CHOP_SKIP and self.chop_skip_enabled and self.chop and in_entry_window(now)
        for reason in candidates:
            if chop_skip:
                break
            if now - self.key_seen.get(reason, 0) >= SAME_KEY_COOLDOWN:
                self.key_seen[reason] = now
                if len(self.key_seen) > 300:
                    self.key_seen = dict(sorted(self.key_seen.items(), key=lambda kv: kv[1])[-150:])
                return 'Setup forming: %s %s' % reason
            # Cooled-down latched events are consumed, not retried.
            for attr in ('pending_cross', 'pending_m5', 'pending_m1', 'pending_burst'):
                p = getattr(self, attr)
                if p and reason == p[0]:
                    setattr(self, attr, None)
        if gap < FLAT_MIN_GAP:
            return None
        if in_entry_window(now):
            return 'Flat safety check (every %ds; live watcher covers moves)' % FLAT_MIN_GAP
        if gap >= FLAT_FALLBACK:
            return 'Quiet-market check (20 min)'
        return None

    def _observe(self, mid, vwap, context, now=None):
        if vwap and mid is not None:
            side = 1 if mid > vwap else -1
            if now is not None and self.last_vwap_side is not None and side != self.last_vwap_side:
                self.pending_cross = (('VWAP_cross', round(vwap, 2)), now, side)
            self.last_vwap_side = side
        br = m5_breakout(context)
        if br:
            if now is not None and br[1] != self.last_m5_ts:
                self.pending_m5 = (br, now)
            self.last_m5_ts = br[1]
        self.last_mid = mid

    def held_reason(self, now, spy, positions, quotes, context):
        mid = _mid(spy)
        if mid is not None:
            self._burst(mid, now)
            self._m1_update(context, now)
            self.pending_burst = None; self.pending_m1 = None
        import v12_local_rules as local_rules
        fast = bool(local_rules.AI_FAST_REVIEWS_ENABLED and mid is not None and any(
            ((quotes or {}).get(p.get('symbol')) or {}).get('bid', 0) > (p.get('entry') or 1e9) for p in positions))
        min_gap = local_rules.AI_FAST_MIN_GAP_SECONDS if fast else HELD_MIN_GAP
        heartbeat = local_rules.AI_FAST_HEARTBEAT_SECONDS if fast else HELD_HEARTBEAT
        if mid is None or now - self.last_call < min_gap:
            return None
        if fast:   # V12.2: momentum turned against a winner -> wake the AI now (it decides)
            import v12_exit_evidence
            for p in positions:
                seen = self.turn_seen.setdefault(p.get('buy_id'), {})
                why = v12_exit_evidence.momentum_turn(p, context, mid, now, seen)
                if why:
                    return why
        m5 = ((context or {}).get('frames') or {}).get('M5', {}).get('bars') or []
        m5_ts = m5[-1].get('ts') if m5 else None
        for p in positions:
            stop = p.get('stop_spy')
            if isinstance(stop, (int, float)) and stop > 0 and abs(mid - stop) <= STOP_BAND:
                return 'SPY within $%.2f of AI stop' % STOP_BAND
        if self.last_review_mid is not None and abs(mid - self.last_review_mid) >= HELD_MOVE:
            return 'SPY moved $%.2f since last review' % abs(mid - self.last_review_mid)
        for p in positions:
            q = quotes.get(p['symbol']) or {}
            last = self.last_review_bid.get(p['symbol'])
            if q.get('bid') and last and abs(q['bid'] - last) / last >= PREMIUM_MOVE:
                return 'Option premium moved %d%% since last review' % round(abs(q['bid'] - last) / last * 100)
        if m5_ts and self.last_m5_ts is not None and m5_ts != self.last_m5_ts:
            self.last_m5_ts = m5_ts
            return 'New completed M5 bar'
        if m5_ts:
            self.last_m5_ts = m5_ts
        if now - self.last_call >= heartbeat:
            return 'Position heartbeat (%ds)' % heartbeat
        return None

    def mark_call(self, now, spy, positions, quotes, reason):
        self.last_call = now
        self.calls += 1
        self.reasons[reason.split(':')[0]] = self.reasons.get(reason.split(':')[0], 0) + 1
        self.last_review_mid = _mid(spy)
        self.last_review_bid = {p['symbol']: (quotes.get(p['symbol']) or {}).get('bid') for p in positions}
        # The model just saw the current chart; latched events are now stale.
        self.pending_cross = None
        self.pending_m5 = None
        self.pending_m1 = None
        self.pending_burst = None

    def reset_after_fill(self):
        # A fill wants a prompt first management review.
        self.last_call = 0.0
