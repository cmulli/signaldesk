"""OFFLINE replay of the earlier-entry-trigger shadow on a logged day (2026-12-06). No network, no AI, no orders, touches no desk file.
Feeds the logged SPY quotes (telemetry + SPY_rest_quote, about one every 10-23 s: far coarser than the live stream's ~5/s, so a
burst is seen up to one grid step late) through the SAME BurstCore the live shadow uses, with the live burst threshold
max(0.40, 0.8 x M1 ATR14) and cooldown simulated on the same grid, while the desk was flat inside the entry window.
The live burst state used to decide 'live has not fired yet' is the REAL momentum wake times from the log (default; --sim-live uses the grid simulation).
Writes shadow rows in the live format to --out (default: replay-results\\earlytrigger-replay-DATE\\earlytrigger-shadow-DATE.jsonl, NOT the live data folder),
so earlytrigger_shadow_summary.py can price them with --shadow-file.
Usage: python replay_early_trigger.py YYYY-MM-DD [--out DIR] [--mins 0.25,0.30]"""
import bisect, csv, datetime as dt, json, os, sys, collections

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import v12_triggers as T
import v12_early_trigger_shadow as E
from v11_rules import ET

DATA = os.path.join(HERE, 'webull_v12_data')


def mins_of(t):
    d = dt.datetime.fromtimestamp(t, ET); return d.hour * 60 + d.minute


def load(day, folder=DATA):
    ticks, bars, asks, buys, sells, daytags, oq = {}, {}, [], [], [], [], collections.defaultdict(list)
    with open(os.path.join(folder, 'events-%s.jsonl' % day), encoding='utf-8', errors='replace') as fh:
        for line in fh:
            try: e = json.loads(line)
            except ValueError: continue
            k = e.get('event')
            if k in ('telemetry', 'SPY_rest_quote'):
                s = e.get('spy') if k == 'telemetry' else e.get('quote')
                if isinstance(s, dict) and s.get('bid') and s.get('ask'): ticks[round(e['time'], 2)] = (s['bid'] + s['ask']) / 2.0
            elif k == 'SPY_bars':
                for b in e.get('bars') or []: bars[b['ts']] = b
            elif k == 'ai_request_summary' and str(e.get('trigger') or '').startswith('Setup forming'):
                asks.append((e['time'], e['trigger']))
            elif k == 'buy': buys.append(e['time'])
            elif k in ('sell',): sells.append(e['time'])
            elif k == 'day_type_transition': daytags.append(e)
            elif k == 'option_quotes':
                for q in e.get('quotes') or []:
                    if q.get('symbol') and q.get('received'): oq[q['symbol']].append(q)
    vw = []
    p = os.path.join(folder, 'vwap-bands-%s.csv' % day)
    if os.path.exists(p):
        with open(p, encoding='utf-8') as fh:
            for r in csv.DictReader(fh):
                try:
                    t = dt.datetime.strptime(r['timestamp'], '%Y-%m-%d %H:%M:%S').replace(tzinfo=ET).timestamp()
                    if r.get('desk_vwap'): vw.append((t, float(r['desk_vwap'])))
                except ValueError: pass
    for s in oq: oq[s].sort(key=lambda q: q['received'])
    return sorted(ticks.items()), [bars[k] for k in sorted(bars)], sorted(asks), sorted(buys), sorted(sells), daytags, vw, oq


def held_windows(buys, sells):
    out, si = [], 0
    for b in buys:
        s = next((x for x in sells if x > b), None)
        out.append((b, s if s is not None else b + 1800))
    return out


def tag_at(daytags, t):
    cur = 'Pending'
    for e in sorted(daytags, key=lambda e: e['time']):
        if e['time'] > t: break
        dtp = e.get('day_type')
        cur = 'Pending' if dtp not in ('chop', 'trend') else ('Chop' if dtp == 'chop' else ('Trend' if e.get('upgraded') else 'Normal'))
    return cur


def day_tag(done, t, daytags):
    """The desk's own dashboard tag (v12_local_rules.chop_day_display) computed on the completed bars; falls back to the logged transitions."""
    try:
        import v12_local_rules as LR
        lab = LR.chop_day_display(done, t).get('label') or ''
        if lab.startswith('Day: '): return lab[5:]
    except Exception:
        pass
    return tag_at(daytags, t)


def nearest_opt(oq, day, side, mid, t):
    ymd = day[2:].replace('-', ''); best = None
    for s in oq:
        try:
            if s[3:9] != ymd or s[-9] != side[0]: continue
            k = int(s[-8:]) / 1000.0
        except (ValueError, IndexError): continue
        key = (abs(k - mid), k)
        if best is None or key < best[0]: best = (key, s)
    if not best: return {'option_symbol': None}
    qs = oq[best[1]]; ts = [q['received'] for q in qs]; i = bisect.bisect_right(ts, t) - 1
    q = qs[i] if i >= 0 else {}
    return {'option_symbol': best[1], 'option_bid': q.get('bid'), 'option_ask': q.get('ask'), 'option_quote_age_s': round(t - q['received'], 1) if q else None}


def replay(day, mins=(0.25, 0.30), cooldown=180.0, folder=DATA, use_real=True):
    ticks, bars, asks, buys, sells, daytags, vw, oq = load(day, folder)
    held = held_windows(buys, sells)
    core, live_last, real_last = E.BurstCore(), {1: 0.0, -1: 0.0}, {1: 0.0, -1: 0.0}
    out, live_fires = [], []
    bi = 0; done = []
    bmin, batr, bwin, bcool = E.live_burst_params()
    vts = [x[0] for x in vw]
    real = [(a[0], 1 if 'momentum_up' in a[1] else -1) for a in asks if 'momentum_' in a[1]]   # the live burst latches the desk really logged
    ri = 0
    for t, mid in ticks:
        while ri < len(real) and real[ri][0] <= t:
            real_last[real[ri][1]] = real[ri][0]; ri += 1
        while bi < len(bars) and bars[bi]['ts'] + 60 <= t:
            done.append(bars[bi]); bi += 1
        m = mins_of(t)
        core.add(t, mid)
        if not 570 <= m < 900 or any(a <= t < b for a, b in held):
            continue
        atr = T.m1_atr(done[-15:]) if len(done) >= 2 else None
        need = E.live_need(atr)
        mv = core.moves(mid)
        for side in (1, -1):    # live burst on the same grid (last_burst only moves when flat, like the real scheduler)
            if mv[side] >= need and t - live_last[side] >= bcool:
                live_last[side] = t; live_fires.append((t, side, round(mv[side], 2)))
        fires = core.check(t, mid, mins, cooldown, need, real_last if use_real else live_last)
        for f in fires:
            side = 'CALL' if f['side'] == 1 else 'PUT'
            i = bisect.bisect_right(vts, t) - 1
            vwv = vw[i][1] if i >= 0 and t - vw[i][0] <= 120 else None
            row = {'event': 'early_trigger_shadow', 'time': t, 'time_et': E.et_text(t), 'episode': f['episode'], 'side': side, 'threshold': f['thr'],
                   'burst_pts': round(f['move'], 3), 'window_s': 60, 'spy': round(mid, 3), 'vwap': vwv, 'vwap_dist': round(mid - vwv, 3) if vwv else None,
                   'day_tag': day_tag(done, t, daytags), 'm1_atr14': round(atr, 3) if atr else None, 'live_need_pts': round(need, 3),
                   'live_burst_cooldown_s': f['live_cooldown_s'], 'note': 'REPLAY on the logged SPY grid'}
            row.update(nearest_opt(oq, day, side, mid, t))
            out.append(row)
    return out, live_fires, asks


def main(argv):
    day = argv[0]; outdir = None; use_real = True; mins = (0.25, 0.30)
    for i, a in enumerate(argv):
        if a == '--out': outdir = argv[i + 1]
        if a == '--sim-live': use_real = False
        if a == '--mins': mins = tuple(float(x) for x in argv[i + 1].split(','))
    outdir = outdir or os.path.join(HERE, 'replay-results', 'earlytrigger-replay-%s' % day)
    os.makedirs(outdir, exist_ok=True)
    rows, live_fires, asks = replay(day, mins, use_real=use_real)
    with open(os.path.join(outdir, 'earlytrigger-shadow-%s.jsonl' % day), 'w', encoding='utf-8') as fh:
        fh.write(''.join(json.dumps(r) + '\n' for r in rows))
    by = collections.Counter((r['threshold'], r['side']) for r in rows)
    print(json.dumps({'day': day, 'shadow_rows': len(rows), 'by_threshold_side': {'%s %s' % k: v for k, v in sorted(by.items())},
                      'live_burst_fires_on_grid': len(live_fires), 'live_momentum_asks_logged': sum('momentum' in a[1] for a in asks), 'out': outdir}))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
