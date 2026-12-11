"""OFFLINE replay of the four review shadows (v12_review_shadows.py) on a logged day (2026-12-06). No network, no AI, no orders,
touches no desk file and never writes into webull_v12_data. Drives the SAME ReviewShadows class the trader uses with the day's
logged SPY quotes (telemetry + SPY_rest_quote + stream bar closes, about one every 10-20 s), every logged option quote
(held contract about every 2 s, others every ~15-55 s), the logged M1 bars and the real buy / sell events.
Coarser than live (the live desk sees a sub-second stream), so a live SPY trail / stop reacts a little sooner than here.
Writes <kind>-shadow-DATE.jsonl to --out (default replay-results\\review-shadows-DATE\\), then score it with
    python review_shadows_summary.py DATE --folder <out>
Usage: python replay_review_shadows.py YYYY-MM-DD [YYYY-MM-DD ...] [--out DIR] [--folder LOGDIR]"""
import json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import v12_review_shadows as R

DATA = os.path.join(HERE, 'webull_v12_data')


def _walk(o, out):
    if isinstance(o, dict):
        s = o.get('symbol')
        if isinstance(s, str) and s.startswith('SPY2') and R._num(o.get('bid')):
            t = o.get('received') or o.get('ts')
            if R._num(t): out.append((float(t), s, {'symbol': s, 'bid': o['bid'], 'ask': o.get('ask'), 'received': float(t),
                                                   'delay': o.get('delay', 0), 'bid_size': o.get('bid_size')}))
        for v in o.values(): _walk(v, out)
    elif isinstance(o, list):
        for v in o: _walk(v, out)


def load(day, folder=DATA):
    spy, opts, bars, trades = {}, {}, {}, []
    with open(os.path.join(folder, 'events-%s.jsonl' % day), encoding='utf-8', errors='replace') as fh:
        for line in fh:
            try: e = json.loads(line)
            except ValueError: continue
            k = e.get('event')
            if k == 'SPY_bars':
                bl = e.get('bars') or []
                for b in bl:
                    if R._num(b.get('ts')): bars[b['ts']] = b
                if bl and bl[-1].get('source') == 'stream' and R._num(bl[-1].get('close')): spy[round(e['time'], 3)] = float(bl[-1]['close'])
                continue
            if k in ('telemetry', 'SPY_rest_quote'):
                s = e.get('spy') if k == 'telemetry' else e.get('quote')
                if isinstance(s, dict) and R._num(s.get('bid')) and R._num(s.get('ask')) and s['bid'] > 0:
                    spy[round(s.get('ts') or e['time'], 3)] = (s['bid'] + s['ask']) / 2.0
            if k in ('buy', 'sell'):
                trades.append(e)
            out = []; _walk(e, out)
            for t, s, q in out: opts[(t, s)] = q
    return sorted(spy.items()), sorted(opts.items()), [bars[k] for k in sorted(bars)], sorted(trades, key=lambda e: e['time'])


def replay(day, outdir, folder=DATA):
    spy, opts, bars, trades = load(day, folder)
    for k in R.KINDS:
        p = os.path.join(outdir, '%s-shadow-%s.jsonl' % (k, day))
        if os.path.exists(p): os.remove(p)       # replay output folder only (never the live data folder)
    tl = [(t, 0, ('spy', m)) for t, m in spy] + [(t, 1, ('opt', q)) for (t, s), q in opts] + [(e['time'], 2, ('ev', e)) for e in trades]
    tl.sort(key=lambda x: (x[0], x[1]))
    clock = {'now': tl[0][0] if tl else 0}
    market = {'spy': {}, 'options': {}, 'bars': []}
    sh = R.ReviewShadows(HERE, market=market, engine=None, clock=lambda: clock['now'], data_dir=outdir)
    bi = 0
    for t, _, (k, v) in tl:
        clock['now'] = t
        while bi < len(bars) and bars[bi]['ts'] + 60 <= t:
            market['bars'].append(bars[bi]); bi += 1
        if k == 'spy': market['spy'] = {'bid': v - 0.005, 'ask': v + 0.005, 'ts': t}
        elif k == 'opt': market['options'][v['symbol']] = v
        else:
            sh.observe(v); continue
        sh.step(t)
    return sh.errors, len(trades)


def main(argv):
    days = [a for a in argv if len(a) == 10 and a[4] == '-']
    outdir = None; folder = DATA
    for i, a in enumerate(argv):
        if a == '--out': outdir = argv[i + 1]
        if a == '--folder': folder = argv[i + 1]
    for day in days:
        od = outdir or os.path.join(HERE, 'replay-results', 'review-shadows-%s' % day)
        os.makedirs(od, exist_ok=True)
        errs, n = replay(day, od, folder)
        print(json.dumps({'day': day, 'buy_sell_events': n, 'shadow_errors': errs, 'out': od}))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
