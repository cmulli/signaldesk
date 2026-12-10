"""FAST DAY TAG SHADOW (2026-12-08 evening, the owner; LOG ONLY).
LOG ONLY: nothing here blocks, delays or changes a live entry, exit, filter, day tag or order, calls the AI, writes engine
state, touches v12_local_rules state or requests quotes. It reads the M1 bars already in memory (market['bars']), the display
premarket bars (market['ext_bars']['pre']), the prior close (market['m1_prior']), the option-flow log the desk already writes,
and the desk's own 'chop_day_break' / 'buy' / 'sell' events. It appends rows to webull_v12_data/fasttag-shadow-YYYY-MM-DD.jsonl.

Idea: instead of a fixed 10:00 / 10:30 step, re-check every 5 minutes from 09:45 how much of today's expected move (EM =
0DTE ATM straddle at 09:31-09:34, same as the live tag) SPY has already used, against how much a typical day has used by
that time of day:
  pace = session range so far / (EM x CURVE(minutes since 09:30))
CURVE is the median range-so-far / EM over 15 logged days (Nov 17 - Dec 8), smoothed and monotone (sqrt(time) badly
under-states the open: by 10:00 a median day has used 0.90 x EM, sqrt would say 0.42).
  pace >= TREND_PACE (1.3)                      -> trend   (ahead of pace)
  pace <  CHOP_PACE  (0.70)                     -> chop    (behind pace)
  otherwise                                     -> normal
  session range >= U x EM (1.6) or VWAP hold    -> trend, sticky for the day (same two upgrades as the live tag)
Upgrades take effect on the first completed minute that qualifies (checked every minute). Downgrades only on the 5-minute
checks and only after DOWN_CONFIRM (2) checks in a row below the line, one step at a time; a sticky trend never downgrades.
09:30-09:44 stays Pending (the replay found no reliable early chop sign: Nov 17's quiet premarket became a 2.1 x EM day),
except a premarket-decisive early call at 09:35 / 09:40: a gap of >= GAP_DAY_X (1.0) x EM -> 'normal' (gap days ran
bigger: 5 of 6 had a full-day range above the 15-day median). Gap days also never get a chop call before 10:30.
Premarket inputs (all logged on every check): gap vs prior close / EM, 07:30-09:30 range / EM, premarket direction / EM,
last premarket price vs premarket VWAP / EM, and whether the open holds or fades the gap (signed by gap direction) at
09:35 / 09:40 / 09:45. Only the gap size is used for decisions; the rest is logged so the next replays can test it.
Would-block = fast tag chop and the entry is not a break-and-hold (same 60-bar rule as the live chop filter).
Rows: fasttag_init, fasttag_premarket (once, at the first check; keeps today's premarket bars for later replays),
fasttag_check (each 5-minute mark 09:35-15:55: tag, pace, inputs, live tag), fasttag_transition, fasttag_eval (every live
chop-filter check; changed = 'allow' | 'block' | None vs live), fasttag_compare (real trades: shadow_pl $0 if blocked).
Allowed-setup dollars are priced after the close from chop-block-pricing-DATE.jsonl by review_shadows_summary.py.
Switch: v12_local_rules.SHADOW_FASTTAG_ENABLED (missing = on). Replay: python replay_fasttag.py
"""
import datetime as dt, json, os, re, threading, time

LIVE_REACHABLE = False
KIND = 'fasttag'
CHOP_PACE, TREND_PACE, U, DOWN_CONFIRM, GAP_DAY_X = 0.70, 1.3, 1.6, 2, 1.0
UP_MARGIN = 0.0        # chop -> normal needs pace >= CHOP_PACE + UP_MARGIN (hysteresis band; 0 = fastest upgrade)
TREND_NET = 0.0        # pace-based trend also needs |net move| >= TREND_NET x session range (0 = off)
START_MIN, EARLY_MINS, GAP_NO_CHOP_UNTIL = 585, (575, 580), 630      # 09:45 first check; 09:35 / 09:40 early calls; 10:30
CURVE = ((5, 0.40), (15, 0.65), (30, 0.90), (60, 1.08), (90, 1.25), (120, 1.35), (180, 1.45), (240, 1.50), (390, 1.53))
VWAP_HOLD_BARS, VWAP_MOVE_PCT = 60, 0.5      # same as the live DAY_TREND_VWAP_HOLD_BARS / DAY_TREND_VWAP_MOVE_PCT
RANK = {'pending': 0, 'chop': 1, 'normal': 2, 'trend': 3}
_LOCK = threading.Lock()


def _num(x): return isinstance(x, (int, float)) and not isinstance(x, bool)


def _et():
    from v11_rules import ET
    return ET


def et_day(ts): return dt.datetime.fromtimestamp(ts, _et()).date().isoformat()
def et_text(ts):
    try: return dt.datetime.fromtimestamp(ts, _et()).strftime('%H:%M:%S')
    except Exception: return str(ts)
def et_min(ts):
    d = dt.datetime.fromtimestamp(ts, _et()); return d.hour * 60 + d.minute
def hhmm(m): return '%02d:%02d' % (m // 60, m % 60)


def enabled():
    try:
        import v12_local_rules as lr
        return bool(getattr(lr, 'SHADOW_FASTTAG_ENABLED', True))
    except Exception:
        return True


def curve(elapsed):
    """Typical range-so-far as a multiple of EM after `elapsed` minutes since 09:30 (linear between knots)."""
    if elapsed <= CURVE[0][0]: return CURVE[0][1]
    for (a, x), (b, y) in zip(CURVE, CURVE[1:]):
        if elapsed <= b: return x + (y - x) * (elapsed - a) / float(b - a)
    return CURVE[-1][1]


def premarket(pre, prior_close, rows, em_dollars):
    """Pure. pre = 07:30-09:30 M1 bars (volume optional), rows = session M1 bars so far. All values in EM multiples."""
    out = {'pm_bars': len(pre or [])}
    try:
        if not _num(em_dollars) or em_dollars <= 0: return out
        pre = [b for b in (pre or []) if all(_num(b.get(k)) for k in ('high', 'low', 'close'))]
        o = rows[0].get('open', rows[0]['close']) if rows else None
        if pre:
            out['pm_range_x_em'] = round((max(b['high'] for b in pre) - min(b['low'] for b in pre)) / em_dollars, 3)
            out['pm_dir_x_em'] = round((pre[-1]['close'] - pre[0].get('open', pre[0]['close'])) / em_dollars, 3)
            w = [(b['high'] + b['low'] + b['close']) / 3.0 for b in pre]
            v = [b['volume'] if _num(b.get('volume')) and b['volume'] > 0 else 0.0 for b in pre]
            vw = sum(a * c for a, c in zip(w, v)) / sum(v) if sum(v) > 0 else sum(w) / len(w)
            out['pm_vs_vwap_x_em'] = round((pre[-1]['close'] - vw) / em_dollars, 3)
        if _num(prior_close) and prior_close > 0 and _num(o):
            g = (o - prior_close) / em_dollars; out['gap_x_em'] = round(g, 3); out['gap_day'] = bool(abs(g) >= GAP_DAY_X - 1e-9)
            sg = 1 if g > 0 else -1 if g < 0 else 0
            for n, lab in ((5, 'hold_0935'), (10, 'hold_0940'), (15, 'hold_0945')):
                if len(rows) >= n and sg: out[lab] = round(sg * (rows[n - 1]['close'] - o) / em_dollars, 3)   # + holds/extends the gap, - fades it
    except Exception as exc:
        out['error'] = type(exc).__name__
    return out


def series(rows, em_dollars, pm=None, upto=None):
    """Pure, deterministic, restart-safe: replays the fast tag minute by minute over the completed session bars `rows`
    (dicts with ts/open/high/low/close and optional 'vw') up to ET minute `upto` (default: the last completed bar's end).
    Returns (tag, detail, transitions, checks). transitions = [(minute, tag, why)], checks = 5-minute check dicts."""
    pm = pm or {}; tag = 'pending'; trans = []; checks = []; det = {}
    if not rows or not _num(em_dollars) or em_dollars <= 0: return tag, det, trans, checks
    gap_day = bool(pm.get('gap_day'))
    o = rows[0].get('open', rows[0]['close']); hi = lo = None; sticky = None; side = None; run = 0; below = 0
    last_m = et_min(rows[-1]['ts']) + 1
    upto = last_m if upto is None else min(upto, last_m)
    i = 0; n = len(rows)
    for m in range(571, upto + 1):          # m = minute mark; bars with start minute < m are complete
        while i < n and et_min(rows[i]['ts']) < m:
            r = rows[i]; i += 1
            hi = r['high'] if hi is None else max(hi, r['high']); lo = r['low'] if lo is None else min(lo, r['low'])
            c = r['close']; vw = r.get('vw')
            if sticky is None and hi - lo >= U * em_dollars - 1e-9: sticky = 'session range %.2f >= %.1f x EM' % (hi - lo, U)
            if _num(vw):
                sd = 1 if c > vw else -1 if c < vw else 0
                if sd == 0 or sd != side: side = sd; run = 1 if sd else 0
                else: run += 1
                if sticky is None and side and run >= VWAP_HOLD_BARS and side * 100.0 * (c - o) / c >= VWAP_MOVE_PCT - 1e-9: sticky = 'VWAP hold'
            else:
                side = None; run = 0
        if hi is None: continue
        el = m - 570; rng = hi - lo; exp = em_dollars * curve(el); pace = rng / exp if exp > 0 else 0.0
        net = rows[i - 1]['close'] - o
        if sticky: cand = 'trend'
        elif pace >= TREND_PACE and abs(net) >= TREND_NET * rng - 1e-12: cand = 'trend'
        elif pace < CHOP_PACE and not (gap_day and m < GAP_NO_CHOP_UNTIL): cand = 'chop'
        else: cand = 'normal'
        is_check = m % 5 == 0 and m >= 575
        det = {'pace': round(pace, 3), 'range_x_em': round(rng / em_dollars, 3), 'net_x_em': round(net / em_dollars, 3),
               'expected_x_em': round(curve(el), 3), 'sticky': sticky, 'candidate': cand}
        new = tag; why = None
        if m < START_MIN:
            if m in EARLY_MINS and tag == 'pending':
                if sticky: new, why = 'trend', 'early: ' + sticky
                elif gap_day: new, why = 'normal', 'early: gap %.2f x EM' % pm.get('gap_x_em', 0)
        elif tag == 'pending':
            new, why = cand, 'first check pace %.2f' % pace
        elif RANK[cand] > RANK[tag] and not (tag == 'chop' and cand == 'normal' and pace < CHOP_PACE + UP_MARGIN - 1e-12):
            new, why = cand, ('upgrade: ' + sticky) if sticky else 'upgrade: pace %.2f' % pace
            below = 0
        elif RANK[cand] < RANK[tag] and is_check and not (tag == 'trend' and sticky):
            below += 1
            if below >= DOWN_CONFIRM:
                new = 'normal' if tag == 'trend' else 'chop'; why = 'downgrade: pace %.2f (%d checks)' % (pace, below); below = 0
        elif RANK[cand] >= RANK[tag]:
            below = 0
        if new != tag:
            trans.append((m, new, why)); tag = new
        if is_check:
            checks.append(dict(det, minute=m, at=hhmm(m), tag=tag))
    det['tag'] = tag
    return tag, det, trans, checks


def break_hold(rows, side):
    try:
        if len(rows) < 2: return True
        prior = rows[-61:-1]; last = rows[-1]['close']
        return last > max(r['high'] for r in prior) if side == 'CALL' else last < min(r['low'] for r in prior)
    except Exception:
        return True


def identity():
    return {'fasttag': enabled(), 'chop_pace': CHOP_PACE, 'trend_pace': TREND_PACE, 'u_upgrade_x_em': U, 'down_confirm_checks': DOWN_CONFIRM,
            'gap_day_x_em': GAP_DAY_X, 'first_check': '09:45', 'early_calls': '09:35/09:40 (gap days only)', 'curve': CURVE,
            'live_reachable': LIVE_REACHABLE, 'file': 'webull_v12_data/fasttag-shadow-YYYY-MM-DD.jsonl',
            'mode': 'shadow (log only; this module never changes the live day tag or chop filter)'}


class FastTagShadow:
    def __init__(self, root, market=None, engine=None, clock=time.time, data_dir=None):
        self.root, self.market, self.clock = root, market, clock
        self.data_dir = data_dir or os.path.join(root, 'webull_v12_data')
        self.day = None; self.em = None; self.em_next = 0.0; self.pm = None; self.pm_logged = False
        self.last_check = None; self.logged = set(); self.evals = {}; self.open = {}; self.errors = 0; self._cache = (None, None)
        if enabled():
            now = clock(); self.log({'event': 'fasttag_init', 'time': now, 'time_et': et_text(now), 'identity': identity()})

    def log(self, rec):
        try:
            p = os.path.join(self.data_dir, '%s-shadow-%s.jsonl' % (KIND, et_day(rec.get('time') or self.clock())))
            with _LOCK, open(p, 'a', encoding='utf-8') as f: f.write(json.dumps(rec, default=str) + '\n')
        except Exception:
            pass

    def _reset(self, day):
        if self.day != day:
            self.day, self.em, self.em_next, self.pm, self.pm_logged = day, None, 0.0, None, False
            self.last_check = None; self.logged = set(); self._cache = (None, None)

    def _em(self, now):
        if self.em is not None or et_min(now) < 575 or now < self.em_next: return self.em
        self.em_next = now + 20.0      # cheap re-read (stops at the 09:36 lines) every 20 s until found
        try:
            import v12_daytag_shadow as dts
            lines = []
            with open(os.path.join(self.data_dir, 'option-flow-%s.jsonl' % self.day), encoding='utf-8') as f:
                for ln in f:
                    try: r = json.loads(ln)
                    except ValueError: continue
                    if _num(r.get('time')) and et_min(r['time']) >= 576: break
                    lines.append(r)
            self.em = dts.expected_move(lines, self.day)
        except Exception:
            pass
        return self.em

    def _rows(self, now):
        import v12_local_rules as lr
        return lr._chop_a_session(list((self.market or {}).get('bars') or []), now)

    def _pm(self, rows):
        if self.pm is not None and self.pm.get('hold_0945') is not None: return self.pm
        mk = self.market or {}
        pre = list(((mk.get('ext_bars') or {}).get('pre')) or [])
        pre = [b for b in pre if isinstance(b, dict) and _num(b.get('ts')) and et_day(b['ts']) == self.day]
        prior = [b for b in list(mk.get('m1_prior') or []) if isinstance(b, dict) and _num(b.get('ts')) and et_day(b['ts']) < self.day]
        pc = prior[-1].get('close') if prior else None
        self.pm = premarket(pre, pc, rows, self.em and self.em.get('em_dollars'))
        self.pm['prior_close'] = pc; self.pm['_pre'] = pre
        return self.pm

    def current(self, now):
        """(tag, detail, transitions, checks, rows, pm). Cached per last completed bar."""
        self._reset(et_day(now))
        rows = self._rows(now); em = self._em(now)
        key = (rows[-1]['ts'] if rows else None, bool(em), self.pm is not None and self.pm.get('hold_0945') is not None)
        if self._cache[0] == key and self._cache[1] is not None: return self._cache[1]
        pm = self._pm(rows) if em else {}
        res = series(rows, em['em_dollars'], pm) if em else ('pending', {'why': 'EM not available yet'}, [], [])
        out = res + (rows, pm); self._cache = (key, out)
        return out

    def _live_tag(self, now):
        try:
            import v12_local_rules as lr
            s = lr.day_state(now)       # read-only copy of the live tag cache
            return {'live_day_type': s.get('day_type'), 'live_upgraded': s.get('upgraded'), 'live_tag_rule': s.get('tag_rule')}
        except Exception:
            return {}

    def step(self, now=None):
        try:
            if not enabled(): return None
            now = now or self.clock(); m = et_min(now)
            if m < 575 or m >= 960: return None
            mark = m - m % 5
            if mark == self.last_check: return None
            tag, det, trans, checks, rows, pm = self.current(now)
            if self.em is None: return None
            self.last_check = mark
            if not self.pm_logged and pm:
                self.pm_logged = True
                self.log({'event': 'fasttag_premarket', 'time': now, 'time_et': et_text(now), 'em': self.em,
                          **{k: v for k, v in pm.items() if k != '_pre'},
                          'pre_bars': [[b.get('ts'), b.get('open'), b.get('high'), b.get('low'), b.get('close'), b.get('volume')] for b in pm.get('_pre') or []]})
            prev = None
            for tm, t, why in trans:
                if (tm, t) not in self.logged:
                    self.logged.add((tm, t))
                    self.log({'event': 'fasttag_transition', 'time': now, 'time_et': et_text(now), 'at': hhmm(tm), 'from': prev, 'to': t, 'why': why})
                prev = t
            self.log({'event': 'fasttag_check', 'time': now, 'time_et': et_text(now), 'mark': hhmm(mark), 'tag': tag, 'em_dollars': self.em.get('em_dollars'),
                      'em_pct': self.em.get('em_pct'), **det, **{k: v for k, v in pm.items() if k != '_pre'}, **self._live_tag(now)})
        except Exception:
            self.errors += 1
        return None

    def observe(self, row):
        try:
            if not isinstance(row, dict) or not enabled(): return None
            ev = row.get('event'); now = row.get('time') or self.clock()
            if ev == 'chop_day_break': self._on_check(row, now)
            elif ev == 'buy': self._on_buy(row)
            elif ev == 'sell': self._on_sell(row, now)
        except Exception:
            self.errors += 1
        return None

    def _on_check(self, row, now):
        side = row.get('side')
        tag, det, trans, checks, rows, pm = self.current(now)
        bh = row.get('break_hold') if isinstance(row.get('break_hold'), bool) else break_hold(rows, side)
        sb = bool(tag == 'chop' and not bh); lb = bool(row.get('block'))
        rec = {'event': 'fasttag_eval', 'time': now, 'time_et': et_text(now), 'side': side, 'symbol': row.get('symbol'),
               'snapshot_id': row.get('snapshot_id'), 'live_block': lb, 'live_day_type': row.get('day_type'), 'fast_tag': tag,
               'break_hold': bh, 'shadow_block': sb, 'changed': 'allow' if (lb and not sb) else 'block' if (sb and not lb) else None,
               'pace': det.get('pace'), 'range_x_em': det.get('range_x_em')}
        if row.get('snapshot_id'): self.evals[row['snapshot_id']] = rec
        self.log(rec)

    def _on_buy(self, row):
        bid_id = row.get('buy_id')
        if not bid_id or bid_id in self.open: return
        e = self.evals.get(row.get('ai_snapshot_id'))
        if e is not None: self.open[bid_id] = e

    def _on_sell(self, row, now):
        bid_id = row.get('buy_id')
        if bid_id not in self.open: return
        e = self.open.pop(bid_id); gross = row.get('gross')
        if not _num(gross) and _num(row.get('exit')) and _num(row.get('entry')):
            gross = round((row['exit'] - row['entry']) * 100 * (row.get('qty') or 1), 2)
        wb = bool(e.get('shadow_block')); spl = (0.0 if wb else gross) if _num(gross) else None
        self.log({'event': 'fasttag_compare', 'time': now, 'time_et': et_text(now), 'buy_id': bid_id, 'side': row.get('side'),
                  'contract': row.get('symbol'), 'would_block': wb, 'real_pl': gross, 'shadow_pl': spl,
                  'delta_vs_live': round(spl - gross, 2) if _num(spl) and _num(gross) else None, 'shadow_tag': e.get('fast_tag'),
                  'entry_et': e.get('time_et')})

import sys
from v12_fixed_flags import lock
lock(sys.modules[__name__], {
    'LIVE_REACHABLE': False,
})
