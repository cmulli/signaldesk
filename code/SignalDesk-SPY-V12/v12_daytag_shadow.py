"""EXPECTED-MOVE DAY TAG SHADOW (2026-12-08 evening; log only).
LOG ONLY: nothing here blocks, delays or changes a live entry, exit, filter, day tag or order, calls the AI, writes engine
state or requests quotes. It reads the desk's own 'chop_day_break' / 'buy' / 'sell' events, the M1 bars already in memory,
and the option-flow log the desk already writes, and appends rows to webull_v12_data/daytag-shadow-YYYY-MM-DD.jsonl.

Expected move (EM) = 0DTE ATM straddle mid (call + put at the strike nearest SPY), median over 09:31-09:34 ET,
as % of the 09:30 open. Read from webull_v12_data/option-flow-YYYY-MM-DD.jsonl (no extra API call).
Shadow tag (same windows as the live chop-day filter, thresholds scaled to today's EM instead of fixed 0.6% / 1.0%):
  10:00-10:29  chop if the 09:30-09:59 range < A x EM          (live: < 0.6%)
  from 10:30   chop if the 09:30-10:29 range < B x EM          (live: < 1.0%)
  upgrade to trend once the session range >= U x EM, or the live VWAP-hold rule (60 bars one side, move >= 0.5%)
  info only: 09:45-09:59 'early' tag = chop if the 09:30-09:44 range < C x EM (never used for would_block)
Shadow would_block = shadow tag chop and the entry is not a break-and-hold (same 60-bar rule as live).
Replay Dec 2-8 (A 1.0, B 0.8, U 1.6): +$113 vs live (Dec 2 +$64, Dec 3 $0, Dec 4 -$39, Dec 7 $0, Dec 8 +$88); B 0.75-0.95 all +$113.
Rows: daytag_em, daytag_transition, daytag_eval (every chop-filter check; changed = 'allow' | 'block' | None),
daytag_compare (real trades: shadow_pl $0 if the shadow tag would have blocked it).
Allowed-setup dollars are priced after the close from chop-block-pricing-DATE.jsonl by review_shadows_summary.py.
Switch: v12_local_rules.SHADOW_DAYTAG_ENABLED (missing = on).

2026-12-08 evening (the owner OK 6:33 PM ET): the EM tag is now LIVE (v12_local_rules.DAYTAG_EM_LIVE). The desk's chop_day_break events then
carry old_rule = what the OLD 0.6% / 1.0% rule would have tagged / blocked on the same bars. This module logs that as the log-only
side-by-side shadow, webull_v12_data/oldtag-shadow-YYYY-MM-DD.jsonl (oldtag_transition, oldtag_eval, oldtag_compare); score live-vs-old
in dollars with review_shadows_summary.py. oldtag_compare: shadow_pl $0 on real trades the old rule would have blocked.
The 'daytag' rows above keep running as a consistency check (EM shadow vs the now-EM live: normally all $0).
"""
import datetime as dt, json, os, re, threading, time

LIVE_REACHABLE = False
KIND = 'daytag'
A, B, U, C = 1.0, 0.8, 1.6, 0.6
_LOCK = threading.Lock()
_SYM = re.compile(r'^SPY(\d{6})([CP])(\d{8})$')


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


def enabled():
    try:
        import v12_local_rules as lr
        return bool(getattr(lr, 'SHADOW_DAYTAG_ENABLED', True))
    except Exception:
        return True


def expected_move(flow_lines, day):
    """Pure. flow_lines = parsed option-flow records. Returns {'em_dollars','em_pct','strike','spot','samples'} or None."""
    ymd = day[2:4] + day[5:7] + day[8:10]; pairs = []
    for r in flow_lines or []:
        try:
            t = r.get('time'); s = r.get('spy')
            if not _num(t) or not _num(s) or not 571 <= et_min(t) < 575: continue
            k = round(s); mids = {}
            for x in r.get('rows') or []:
                m = _SYM.match(str(x.get('symbol') or ''))
                if not m or m.group(1) != ymd or int(m.group(3)) != k * 1000: continue
                b, a = x.get('bid'), x.get('ask')
                if _num(b) and _num(a) and b > 0 and a > 0: mids[m.group(2)] = (b + a) / 2.0
            if 'C' in mids and 'P' in mids: pairs.append((mids['C'] + mids['P'], s, k))
        except Exception:
            continue
    if not pairs: return None
    pairs.sort(); st, s, k = pairs[len(pairs) // 2]
    return {'em_dollars': round(st, 3), 'em_pct': round(100.0 * st / s, 3), 'strike': k, 'spot': round(s, 3), 'samples': len(pairs)}


def tag(rows, now, em_pct, a=A, b=B, u=U, c=C):
    """Pure. rows = completed session M1 bars (v12_local_rules._chop_a_session). Returns (tag, early_tag, detail)."""
    det = {}
    try:
        m = et_min(now)
        if len(rows) < 3 or not _num(em_pct) or em_pct <= 0: return 'unknown', None, det
        px = rows[-1]['close']

        def rng(x, y):
            w = [r for r in rows if x <= et_min(r['ts']) < y]
            return (100.0 * (max(r['high'] for r in w) - min(r['low'] for r in w)) / px, len(w)) if w else (None, 0)
        early = None
        if 585 <= m < 600:
            r15, n = rng(570, 585)
            if r15 is not None and n >= 10: early = 'chop' if r15 < c * em_pct else 'trend'; det['range15_pct'] = round(r15, 3)
        if m >= 630: r, n = rng(570, 630); lim = b * em_pct; det['basis'] = '09:30-10:29'
        elif m >= 600: r, n = rng(570, 600); lim = a * em_pct; det['basis'] = '09:30-09:59'
        else: return 'unknown', early, det
        if r is None or n < 10: return 'unknown', early, det
        det.update(range_pct=round(r, 3), limit_pct=round(lim, 3))
        chop = r < lim
        if chop:
            hi = max(x['high'] for x in rows); lo = min(x['low'] for x in rows); srng = 100.0 * (hi - lo) / px
            if srng >= u * em_pct - 1e-9:
                chop = False; det['upgrade'] = 'session range %.2f%% >= %.1f x EM' % (srng, u)
            else:
                o = rows[0].get('open', rows[0]['close']); side = None; run = 0
                for x in rows:
                    vw = x.get('vw'); cl = x['close']
                    if not _num(vw): side = None; run = 0; continue
                    sd = 1 if cl > vw else -1 if cl < vw else 0
                    if sd == 0 or sd != side: side = sd; run = 1 if sd else 0
                    else: run += 1
                    if side and run >= 60 and side * 100.0 * (cl - o) / cl >= 0.5 - 1e-9:
                        chop = False; det['upgrade'] = 'VWAP hold'; break
        return ('chop' if chop else 'trend'), early, det
    except Exception as exc:
        det['error'] = type(exc).__name__
        return 'unknown', None, det


def break_hold(rows, side):
    try:
        if len(rows) < 2: return True
        prior = rows[-61:-1]; last = rows[-1]['close']
        return last > max(r['high'] for r in prior) if side == 'CALL' else last < min(r['low'] for r in prior)
    except Exception:
        return True


def identity():
    try:
        import v12_local_rules as _lr; live = bool(getattr(_lr, 'DAYTAG_EM_LIVE', False))
    except Exception:
        live = False
    return {'daytag': enabled(), 'em_tag_live': live, 'oldtag_shadow': bool(live and enabled()), 'a_or30_x_em': A, 'b_h60_x_em': B, 'u_upgrade_x_em': U, 'c_early_x_em': C,
            'live_reachable': LIVE_REACHABLE, 'file': 'webull_v12_data/daytag-shadow-YYYY-MM-DD.jsonl',
            'mode': 'shadow (log only; this module never changes the live day tag or chop filter)'}


class DayTagShadow:
    def __init__(self, root, market=None, engine=None, clock=time.time, data_dir=None):
        self.root, self.market, self.engine, self.clock = root, market, engine, clock
        self.data_dir = data_dir or os.path.join(root, 'webull_v12_data')
        self.em = None; self.em_day = None; self.em_tries = 0; self.last_tag = None; self.evals = {}; self.open = {}; self.errors = 0
        self.old_evals = {}; self.old_open = {}; self.old_last = None
        if enabled():
            now = clock(); self.log({'event': 'daytag_init', 'time': now, 'time_et': et_text(now), 'identity': identity()})

    def log(self, rec, kind=KIND):
        try:
            p = os.path.join(self.data_dir, '%s-shadow-%s.jsonl' % (kind, et_day(rec.get('time') or self.clock())))
            with _LOCK, open(p, 'a', encoding='utf-8') as f: f.write(json.dumps(rec, default=str) + '\n')
        except Exception:
            pass

    def _em(self, now):
        day = et_day(now)
        if self.em_day != day: self.em, self.em_day, self.em_tries, self.last_tag = None, day, 0, None
        if self.em is not None or et_min(now) < 575 or self.em_tries >= 20: return self.em
        self.em_tries += 1
        try:
            lines = []
            with open(os.path.join(self.data_dir, 'option-flow-%s.jsonl' % day), encoding='utf-8') as f:
                for ln in f:
                    try: r = json.loads(ln)
                    except ValueError: continue
                    if _num(r.get('time')) and et_min(r['time']) >= 576: break
                    lines.append(r)
            self.em = expected_move(lines, day)
            if self.em: self.log({'event': 'daytag_em', 'time': now, 'time_et': et_text(now), **self.em})
        except Exception:
            pass
        return self.em

    def _rows(self, now):
        import v12_local_rules as lr
        return lr._chop_a_session((self.market or {}).get('bars') or [], now)

    def observe(self, row):
        try:
            if not isinstance(row, dict) or not enabled(): return None
            ev = row.get('event'); now = row.get('time') or self.clock()
            if ev == 'chop_day_break': self._on_check(row, now)
            elif ev == 'day_type_transition': self._on_transition(row, now)
            elif ev == 'buy': self._on_buy(row, now)
            elif ev == 'sell': self._on_sell(row, now)
        except Exception:
            self.errors += 1
        return None

    def _on_transition(self, row, now):
        o = row.get('old_day_type')
        if o is None or o == self.old_last: return
        self.log({'event': 'oldtag_transition', 'time': now, 'time_et': et_text(now), 'from': self.old_last, 'to': o,
                  'live_day_type': row.get('day_type'), 'tag_rule': row.get('tag_rule'), 'em_pct': row.get('em_pct')}, 'oldtag')
        self.old_last = o

    def _old_check(self, row, now):
        orr = row.get('old_rule')
        if not isinstance(orr, dict): return
        ob = bool(orr.get('would_block')); lb = bool(row.get('block'))
        rec = {'event': 'oldtag_eval', 'time': now, 'time_et': et_text(now), 'side': row.get('side'), 'symbol': row.get('symbol'),
               'snapshot_id': row.get('snapshot_id'), 'live_block': lb, 'live_day_type': row.get('day_type'), 'tag_rule': row.get('tag_rule'),
               'em_pct': row.get('em_pct'), 'old_day_type': orr.get('day_type'), 'old_would_block': ob,
               'changed': 'allow' if (lb and not ob) else 'block' if (ob and not lb) else None}
        if row.get('snapshot_id'): self.old_evals[row['snapshot_id']] = rec
        self.log(rec, 'oldtag')

    def _on_check(self, row, now):
        self._old_check(row, now)
        em = self._em(now); side = row.get('side')
        rows = self._rows(now)
        t, early, det = tag(rows, now, em['em_pct'] if em else None)
        if t != self.last_tag:
            self.log({'event': 'daytag_transition', 'time': now, 'time_et': et_text(now), 'from': self.last_tag, 'to': t,
                      'live_day_type': row.get('day_type'), 'em_pct': em and em['em_pct'], **det})
            self.last_tag = t
        bh = row.get('break_hold') if isinstance(row.get('break_hold'), bool) else break_hold(rows, side)
        sb = bool(t == 'chop' and not bh); lb = bool(row.get('block'))
        changed = 'allow' if (lb and not sb) else 'block' if (sb and not lb) else None
        rec = {'event': 'daytag_eval', 'time': now, 'time_et': et_text(now), 'side': side, 'symbol': row.get('symbol'),
               'snapshot_id': row.get('snapshot_id'), 'live_block': lb, 'live_day_type': row.get('day_type'), 'em_pct': em and em['em_pct'],
               'shadow_tag': t, 'early_tag': early, 'break_hold': bh, 'shadow_block': sb, 'changed': changed, **det}
        if row.get('snapshot_id'): self.evals[row['snapshot_id']] = rec
        self.log(rec)

    def _on_buy(self, row, now):
        bid_id = row.get('buy_id')
        if not bid_id or bid_id in self.open: return
        e = self.evals.get(row.get('ai_snapshot_id')) or {}
        self.open[bid_id] = e
        o = self.old_evals.get(row.get('ai_snapshot_id'))
        if o: self.old_open[bid_id] = o

    def _on_sell(self, row, now):
        bid_id = row.get('buy_id')
        o = self.old_open.pop(bid_id, None); gross = row.get('gross')
        if not _num(gross) and _num(row.get('exit')) and _num(row.get('entry')):
            gross = round((row['exit'] - row['entry']) * 100 * (row.get('qty') or 1), 2)
        if o is not None:
            ob = bool(o.get('old_would_block')); ospl = (0.0 if ob else gross) if _num(gross) else None
            self.log({'event': 'oldtag_compare', 'time': now, 'time_et': et_text(now), 'buy_id': bid_id, 'side': row.get('side'),
                      'contract': row.get('symbol'), 'would_block': ob, 'real_pl': gross, 'shadow_pl': ospl,
                      'delta_vs_live': round(ospl - gross, 2) if _num(ospl) and _num(gross) else None, 'shadow_tag': o.get('old_day_type'),
                      'entry_et': o.get('time_et')}, 'oldtag')
        if bid_id not in self.open: return
        e = self.open.pop(bid_id)
        wb = bool(e.get('shadow_block'))
        spl = (0.0 if wb else gross) if _num(gross) else None
        self.log({'event': 'daytag_compare', 'time': now, 'time_et': et_text(now), 'buy_id': bid_id, 'side': row.get('side'),
                  'contract': row.get('symbol'), 'would_block': wb, 'real_pl': gross, 'shadow_pl': spl,
                  'delta_vs_live': round(spl - gross, 2) if _num(spl) and _num(gross) else None, 'shadow_tag': e.get('shadow_tag'),
                  'entry_et': e.get('time_et')})

import sys
from v12_fixed_flags import lock
lock(sys.modules[__name__], {
    'LIVE_REACHABLE': False,
})
