"""READ-ONLY replay of a candidate VWAP-chop rule (2026-11-25). No live strategy change.

Candidate: once SPY has crossed VWAP >= N times today (N = 2, 3) and price is inside the 1x bands
(variant _poke: or poking through a band intrabar by <= f x width without a 1-minute close outside),
block an entry toward a 1x band that price is within f x band-width of (f = 0.15-0.30)
unless the last completed 1-minute bar CLOSED outside that band.
Applied to every real trade in events-*.jsonl at its decision time. Also lists band-bounce-toward-
VWAP opportunities with an estimated P/L from recorded option quotes (no AI check; estimate only).
"""
import json, os, sys
import replay_common_20261125 as R

NS = (2, 3)
FS = (0.15, 0.20, 0.25, 0.30)


def crosses(done):
    n = 0; prev = None
    for b in done:
        if 'vwap' not in b: continue
        s = b['close'] > b['vwap']
        if prev is not None and s != prev: n += 1
        prev = s
    return n


def context(D, t):
    done = R.completed(D, t)
    if len(done) < 2 or 'u1' not in done[-1]: return None
    last = done[-1]; price = R.spy_at(D, t)
    return {'price': price, 'crosses': crosses(done), 'u1': last['u1'], 'l1': last['l1'], 'vwap': last['vwap'],
            'width': last['u1'] - last['l1'], 'last_close': last['close']}


def blocked(side, c, n, f, poke=False):
    """poke=False: price strictly inside the 1x bands. poke=True: also block an intrabar poke up to
    f x width THROUGH the band while the last 1-minute bar has not closed outside it."""
    if not c or c['crosses'] < n: return False
    p = c['price']; d = f * c['width']
    lo, hi = (c['l1'] - d, c['u1'] + d) if poke else (c['l1'], c['u1'])
    if not (lo <= p <= hi): return False
    if side == 'PUT':
        return p - c['l1'] <= d and not c['last_close'] < c['l1']
    return c['u1'] - p <= d and not c['last_close'] > c['u1']


def pick(D, side, mid, t):
    best = None
    for sym in D['quotes']:
        if sym[-9] != side[0]: continue
        q = R.quote_at(D, sym, t)
        if not q or q[2] <= 0: continue
        k = int(sym[-8:]) / 1000
        key = (abs(k - mid), q[2])
        if best is None or key < best[0]: best = (key, sym, q)
    return best


def bounce_opps(D):
    out = []; last_t = {}
    bars = D['bars']
    for i, b in enumerate(bars[:-1]):
        if 'u1' not in b: continue
        t_end = b['ts'] + 60
        hm = R.et(b['ts'])
        if not ('09:35' <= hm < '15:00'): continue
        if crosses(bars[:i + 1]) < 2: continue
        side = None
        if b['low'] <= b['l1'] and b['close'] > b['l1']: side = 'CALL'
        elif b['high'] >= b['u1'] and b['close'] < b['u1']: side = 'PUT'
        if not side or t_end - last_t.get(side, 0) < 600: continue
        last_t[side] = t_end
        t0 = t_end + 5; mid = R.spy_at(D, t0)
        pk = pick(D, side, mid, t0) if mid else None
        rec = {'time': R.et(b['ts'] + 60), 'side': side, 'spy': round(mid, 2) if mid else None,
               'band': round(b['l1'] if side == 'CALL' else b['u1'], 2), 'vwap': round(b['vwap'], 2)}
        if not pk:
            rec['note'] = 'no recorded option quote'; out.append(rec); continue
        sym, q = pk[1], pk[2]; entry = q[2]; peak = q[1]; exit_px = None; why = ''
        stop_level = b['low'] if side == 'CALL' else b['high']
        for x in bars[i + 1:]:
            te = x['ts'] + 60
            if te - t_end > 20 * 60: why = 'time 20m'; 
            qq = R.quote_at(D, sym, te, 60)
            bid = qq[1] if qq else None
            if bid is not None: peak = max(peak, bid)
            hit_vwap = (x['high'] >= x['vwap']) if side == 'CALL' else (x['low'] <= x['vwap'])
            stop = (x['close'] < stop_level) if side == 'CALL' else (x['close'] > stop_level)
            trail = bid is not None and peak >= entry * 1.2 and bid <= peak * 0.85
            if hit_vwap: why = why or 'reached VWAP'
            elif stop: why = why or 'M1 close beyond touch bar'
            elif trail: why = why or 'trail 20/15'
            if why:
                exit_px = bid; rec['exit_time'] = R.et(te); break
        rec.update(symbol=sym, entry_ask=entry, exit_bid=exit_px, exit=why or 'eod',
                   est_pl=round((exit_px - entry) * 100) if exit_px is not None else None)
        overlap = [tr for tr in D['trades'] if tr['in'] <= t0 <= (tr['out'] or tr['in'])]
        rec['actual_trade_open'] = bool(overlap)
        out.append(rec)
    return out


def main(out_path):
    res = {'rule': __doc__.strip().splitlines()[2:5], 'days': {}, 'variants': {}}
    for day in R.days():
        D = R.load_day(day)
        if not D['trades'] and not D['bars']: continue
        rows = []
        for tr in D['trades']:
            c = context(D, tr['decided'])
            row = {'time': R.et(tr['in'], '%H:%M:%S'), 'symbol': tr['symbol'], 'side': tr['side'], 'pl': tr['gross'],
                   'spy': round(c['price'], 2) if c else None, 'vwap_crosses': c['crosses'] if c else None,
                   'l1': round(c['l1'], 2) if c else None, 'u1': round(c['u1'], 2) if c else None,
                   'dist_to_band_frac': (round(((c['price'] - c['l1']) if tr['side'] == 'PUT' else (c['u1'] - c['price'])) / c['width'], 3) if c and c['width'] else None)}
            row['blocked'] = {'N%d_f%.2f%s' % (n, f, m): blocked(tr['side'], c, n, f, m == '_poke') for n in NS for f in FS for m in ('', '_poke')}
            rows.append(row)
        res['days'][day] = {'trades': rows, 'bounce_opportunities': bounce_opps(D) if D['bars'] else []}
    for k in sorted(next(iter(res['days'].values()))['trades'][0]['blocked']):
        if True:
            per = {}; tot_b = tot_pl = 0; wins = losses = 0
            for day, d in res['days'].items():
                bl = [r for r in d['trades'] if r['blocked'][k]]
                s = sum(r['pl'] or 0 for r in bl)
                per[day] = {'blocked': len(bl), 'blocked_pl': s, 'net_effect': -s,
                            'blocked_trades': ['%s %s %s %+d' % (r['time'][:5], r['side'], r['symbol'][-9:], r['pl'] or 0) for r in bl]}
                tot_b += len(bl); tot_pl += s
                wins += sum(1 for r in bl if (r['pl'] or 0) > 0); losses += sum(1 for r in bl if (r['pl'] or 0) < 0)
            res['variants'][k] = {'total_blocked': tot_b, 'blocked_winners': wins, 'blocked_losers': losses,
                                  'blocked_pl': tot_pl, 'net_effect': -tot_pl, 'per_day': per}
    best = max(res['variants'].items(), key=lambda kv: (kv[1]['net_effect'], -kv[1]['total_blocked']))
    res['best_variant'] = best[0]
    actual = {day: sum(r['pl'] or 0 for r in d['trades']) for day, d in res['days'].items()}
    res['actual_pl_by_day'] = actual; res['actual_total'] = sum(actual.values())
    with open(out_path, 'w') as fh: json.dump(res, fh, indent=1)
    # concise text summary
    lines = ['CHOP-RULE REPLAY (read-only) - actual total gross P/L %+d over %d days' % (res['actual_total'], len(actual))]
    for k, v in sorted(res['variants'].items(), key=lambda kv: -kv[1]['net_effect']):
        lines.append('%-10s blocked %2d (W%d/L%d) blocked P/L %+5d -> net effect %+5d' % (k, v['total_blocked'], v['blocked_winners'], v['blocked_losers'], v['blocked_pl'], v['net_effect']))
    lines.append('BEST: %s' % res['best_variant'])
    for day, v in res['variants'][res['best_variant']]['per_day'].items():
        lines.append('  %s actual %+5d | blocked %d %s | net %+d' % (day, actual[day], v['blocked'], '; '.join(v['blocked_trades']), v['net_effect']))
    lines.append('Band-bounce-toward-VWAP opportunities (after >=2 VWAP crosses, 1x band touch rejected; est. from recorded quotes, no AI):')
    tot = 0; n = 0
    for day, d in res['days'].items():
        for o in d['bounce_opportunities']:
            if o.get('est_pl') is not None: tot += o['est_pl']; n += 1
            lines.append('  %s %s %s SPY %s band %s vwap %s -> %s %s exit %s %s%s' % (day, o['time'], o['side'], o.get('spy'), o.get('band'), o.get('vwap'), o.get('symbol', '-'), o.get('entry_ask', ''), o.get('exit_time', ''), o.get('exit', o.get('note', '')), (' est %+d' % o['est_pl']) if o.get('est_pl') is not None else ''))
    lines.append('  bounce total est %+d over %d priced opportunities' % (tot, n))
    txt = '\n'.join(lines)
    with open(os.path.splitext(out_path)[0] + '.txt', 'w') as fh: fh.write(txt + '\n')
    print(txt)


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(R.HERE, 'replay-results', 'chop-rule-replay-20261125.json'))
