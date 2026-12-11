"""2026-12-06 offline replay of the bar-settle early wake on logged days (read-only; no orders, no network).

For every regular-hours minute close in events-YYYY-MM-DD.jsonl it rebuilds the chart context the way the trader does
(v12 LocalBars versions -> v11_ai_features.context) from the logged SPY_bars versions, ticks a flat Scheduler every
0.1 s from :00, and records when it first wakes with the early-wake flag OFF (today's :05 rule) and ON.
Checks: wake == REST arrival (first tick at/after), cap at 5.0 s when REST is late, and the last completed M1 bar the
AI would get is identical in both runs.
Usage: python replay_bar_early_wake.py DATA_DIR OUT_JSON DAY [DAY ...]
"""
import json, sys, math
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import v12_local_rules as LR
from v11_ai_features import context as chart_context
from v11_rules import ET
from v12_triggers import Scheduler

TICK = 0.1
KEYS = ('ts', 'open', 'high', 'low', 'close', 'volume', 'source')
# 48 bar-close ENTER attempts of Dec 1-4 (capture HH:MM:SS ET, filled?) from entry_latency_dec1-4.md
ATTEMPTS = '''
12-01 09:49:05 F|12-01 10:14:05 -|12-01 10:15:05 -|12-01 10:39:05 -|12-01 10:45:05 -|12-01 11:37:05 F|12-01 12:20:05 F|12-01 12:26:05 F|12-01 13:39:05 F
12-02 09:35:05 -|12-02 09:36:05 -|12-02 09:40:05 -|12-02 10:19:05 -|12-02 10:49:05 -|12-02 10:59:05 -|12-02 11:03:05 -|12-02 11:11:05 -|12-02 11:23:05 -|12-02 11:24:05 -|12-02 11:51:05 -|12-02 11:52:05 -|12-02 12:03:05 -|12-02 12:26:05 -|12-02 12:27:05 F|12-02 13:33:05 F
12-03 09:56:05 -|12-03 10:15:05 -|12-03 10:32:05 F|12-03 10:39:05 -|12-03 10:54:05 -|12-03 13:20:05 F|12-03 13:42:05 F|12-03 14:28:05 -|12-03 14:29:05 -|12-03 14:30:05 -|12-03 14:48:05 F
12-04 09:50:05 -|12-04 10:44:05 -|12-04 10:47:05 F|12-04 11:00:05 F|12-04 11:34:05 F|12-04 11:55:05 F|12-04 12:08:05 F|12-04 12:31:05 F|12-04 13:07:05 -|12-04 13:54:05 F|12-04 14:50:05 F|12-04 14:57:05 F
'''


def pct(xs, p):
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * p / 100.0
    i = int(math.floor(k)); j = min(i + 1, len(xs) - 1)
    return xs[i] + (xs[j] - xs[i]) * (k - i)


def load(day, data):
    rows = []
    with open(Path(data) / ('events-%s.jsonl' % day), encoding='utf-8') as f:
        for line in f:
            ev = json.loads(line)
            if ev.get('event') == 'SPY_bars':
                rows.append((ev['time'], ev['bars']))
    rows.sort(key=lambda r: r[0])
    return rows


def spy(mid):
    return {'bid': mid - 0.01, 'ask': mid + 0.01}


def minute_run(start, versions_at, early):
    """versions_at(t) -> list of bars (as logged versions) visible at time t. Returns (wake_offset, bar_at_wake, events)."""
    LR.AI_BAR_SETTLE_DELAY_ENABLED = True
    LR.AI_BAR_SETTLE_SECONDS = 5.0
    LR.AI_BAR_SETTLE_EARLY_WAKE_ENABLED = early
    LR.AI_FLAT_MONITOR_ENABLED = LR.AI_REASK_AFTER_MISS_ENABLED = False
    s = Scheduler(); s.last_call = start - 1000
    s.flat_reason(start - 5, spy(700.0), {'frames': {'M1': {'bars': []}}}, None, None)
    s.pending_m5 = (('M5_breakout_up', 1.0), start + 0.05)
    cache = {}
    for k in range(int(round(8.0 / TICK))):
        off = k * TICK
        now = start + off
        bars, token = versions_at(now)
        if token not in cache:
            cache[token] = chart_context({}, bars, now, now) if bars else {'frames': {'M1': {'bars': []}}, 'asof': now}
        c = dict(cache[token]); c['asof'] = now
        r = s.flat_reason(now, spy(700.0), c, None, None)
        if r is not None:
            m1 = (c.get('frames') or {}).get('M1', {}).get('bars') or [{}]
            return round(off, 1), {kk: m1[-1].get(kk) for kk in KEYS}, s.drain_settle_events()
    return None, None, s.drain_settle_events()


def replay_day(day, data):
    rows = load(day, data)
    d = datetime.strptime(day, '%Y-%m-%d').replace(tzinfo=ET)
    open_ts = d.replace(hour=9, minute=30).timestamp(); close_ts = d.replace(hour=16, minute=0).timestamp()
    times = [r[0] for r in rows]
    out = []
    idx_by_ts = defaultdict(list)       # ts -> [(event_time, idx, bar)]
    for i, (t, bars) in enumerate(rows):
        for b in bars:
            idx_by_ts[b['ts']].append((t, i, b))
    for ts in sorted(idx_by_ts):
        if not (open_ts <= ts < close_ts - 60):    # flat entries only matter before ~15:00; keep all RTH minutes
            continue
    for closed in sorted(t for t in idx_by_ts if open_ts <= t < close_ts):
        start = closed + 60.0
        if not idx_by_ts[closed]:
            continue

        def versions_at(now, start=start):
            vis = []
            tok = []
            for ts in sorted(idx_by_ts):
                if ts < open_ts or ts + 60 > now or ts > start:
                    continue
                last = None
                for (t, i, b) in idx_by_ts[ts]:
                    if t <= now:
                        last = (i, b)
                if last:
                    vis.append({**last[1], 'ts': ts}); tok.append((ts, last[0]))
            return vis, tuple(tok)

        # REST arrival of this minute's bar (first logged version with source rest after the close)
        rest = [t for (t, i, b) in idx_by_ts[closed] if b.get('source') == 'rest' and t >= start - 0.05]
        rest_arr = (rest[0] - start) if rest else None
        w_old, bar_old, ev_old = minute_run(start, versions_at, False)
        w_new, bar_new, ev_new = minute_run(start, versions_at, True)
        out.append({'day': day, 'start': start, 'rest_arrival_s': rest_arr, 'wake_old_s': w_old, 'wake_new_s': w_new,
                    'bar_old': bar_old, 'bar_new': bar_new, 'ev_new': ev_new[0] if ev_new else None,
                    'ev_old': ev_old[0] if ev_old else None})
    return out


def main(data, out_json, days):
    allr = []
    for day in days:
        allr += replay_day(day, data)
    et = lambda ts: datetime.fromtimestamp(ts, ET).strftime('%m-%d %H:%M:%S')
    n = len(allr)
    res = {'minutes': n}
    old_ok = [r for r in allr if r['wake_old_s'] is not None]
    res['old_wake_always_5.0'] = all(r['wake_old_s'] == 5.0 for r in old_ok)
    res['old_wake_values'] = sorted(set(r['wake_old_s'] for r in old_ok))
    fast = [r for r in allr if r['rest_arrival_s'] is not None and r['rest_arrival_s'] < 5.0]
    late = [r for r in allr if r['rest_arrival_s'] is None or r['rest_arrival_s'] >= 5.0]
    res['rest_before_cap'] = len(fast); res['rest_late_or_missing'] = len(late)
    # wake at REST arrival: first 0.1 s tick at/after arrival (ceil); allow 1 float-tick of slack
    bad_fast = [r for r in fast if r['wake_new_s'] is None or abs(r['wake_new_s'] - math.ceil(r['rest_arrival_s'] / TICK - 1e-6) * TICK) > TICK + 1e-6]
    res['wake_not_at_rest_arrival'] = len(bad_fast)
    res['late_not_5s'] = [(et(r['start']), r['wake_new_s']) for r in late if r['wake_new_s'] != 5.0]
    res['bar_differs_old_vs_new'] = [(et(r['start']), r['bar_old'], r['bar_new']) for r in allr if r['bar_old'] != r['bar_new']]
    res['new_wake_after_cap'] = [(et(r['start']), r['wake_new_s']) for r in allr if r['wake_new_s'] is None or r['wake_new_s'] > 5.0 + 1e-9]
    saved = [5.0 - r['wake_new_s'] for r in fast if r['wake_new_s'] is not None]
    res['saved_all_minutes_s'] = {'n': len(saved), 'median': pct(saved, 50), 'p90': pct(saved, 90), 'mean': sum(saved) / len(saved), 'max': max(saved), 'min': min(saved)}
    res['rest_arrival_s'] = {'median': pct([r['rest_arrival_s'] for r in fast], 50), 'p90': pct([r['rest_arrival_s'] for r in fast], 90)}
    # event rows sanity
    evs = [r['ev_new'] for r in allr if r['ev_new']]
    res['events_new'] = len(evs)
    res['events_mode'] = {m: sum(1 for e in evs if e['mode'] == m) for m in set(e['mode'] for e in evs)}
    # the 48 attempts / 20 fills
    att = {}
    for tok in ATTEMPTS.replace('\n', '|').split('|'):
        tok = tok.strip()
        if tok:
            md, hms, f = tok.split(' ')
            att[(md, hms)] = (f == 'F')
    sel = []
    for r in allr:
        cap_min = datetime.fromtimestamp(r['start'], ET).strftime('%m-%d %H:%M:05')
        key = (cap_min[:5], cap_min[6:])
        if key in att:
            sel.append((att[key], r))
    sv = [5.0 - r['wake_new_s'] for f, r in sel]
    sf = [5.0 - r['wake_new_s'] for f, r in sel if f]
    res['attempts'] = {'matched_of_48': len(sel), 'saved_median': pct(sv, 50), 'saved_p90': pct(sv, 90), 'saved_mean': sum(sv) / len(sv), 'saved_total': sum(sv),
                       'rest_late_among': sum(1 for f, r in sel if r['wake_new_s'] == 5.0)}
    res['fills'] = {'n': len(sf), 'saved_median': pct(sf, 50), 'saved_p90': pct(sf, 90), 'saved_mean': sum(sf) / len(sf), 'saved_total': sum(sf)}
    Path(out_json).write_text(json.dumps({'summary': res, 'minutes': allr[:0]}, indent=1, default=str), encoding='utf-8')
    print(json.dumps(res, indent=1, default=str))
    return res


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2], sys.argv[3:])
