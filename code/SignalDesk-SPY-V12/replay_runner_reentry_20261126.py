"""READ-ONLY replay of runner re-entry triggers (2026-11-26). Nothing here trades or touches live code.

Question (Cole): if the chop filter (N=2 VWAP crosses, f=0.30 of 1x band width) blocks an entry that turns
into a runner, which recorded-data trigger would have gotten us in soonest with the fewest false re-entries?
Universe: the 13 trades blocked by N2_f0.30 over Nov 16-25 (4 winners, 9 losers). For each blocked entry we
watch from its decision time (until 20 min later, or 15:00 ET) and fire a trigger at most once:
  T1_close_beyond_band : an M1 bar CLOSES beyond the 1x band in the blocked direction
  T2_close_plus_follow : T1 and the NEXT M1 bar also closes beyond the band and further in the direction
  T3_vwap_expand       : 3 consecutive M1 closes further in the direction, VWAP drifting that way
                         (>=0.05 over 3 bars) and price >=0.5 band-widths from VWAP on the correct side
  T4_opt_up10/15/20    : blocked contract's bid reaches +10/15/20% over the original blocked entry price
  T5_T2_or_opt15       : first of T2 and T4_opt_up15
Late entry = buy at the recorded ask at fire time; exits = live host rules (broker -50%, original structure
stop on SPY, trail +20/15, lock +40/50, 15:45), run on recorded option quotes. Estimates only.
"""
import json, os, sys, datetime as dt
import replay_common_20261125 as R
import replay_chop_rule_20261125 as C

WATCH_S = 20 * 60
USE_STOP = os.environ.get('NOSTOP') != '1'   # NOSTOP=1: sensitivity run without the original SPY structure stop
TRIGGERS = ['T1_close_beyond_band', 'T2_close_plus_follow', 'T3_vwap_expand', 'T4_opt_up10', 'T4_opt_up15', 'T4_opt_up20', 'T5_T2_or_opt15']


def bar_triggers(D, tr, t0):
    """First fire time (bar close + 5 s) per bar-based trigger."""
    sign = 1 if tr['side'] == 'CALL' else -1
    bars = D['bars']; out = {}
    for i, b in enumerate(bars):
        te = b['ts'] + 60 + 5
        if te <= t0: continue
        if te > t0 + WATCH_S or R.et(b['ts']) >= '15:00': break
        if 'u1' not in b: continue
        beyond = (b['close'] > b['u1']) if sign > 0 else (b['close'] < b['l1'])
        if beyond and 'T1_close_beyond_band' not in out: out['T1_close_beyond_band'] = te
        if beyond and 'T2_close_plus_follow' not in out and i + 1 < len(bars):
            n = bars[i + 1]
            if 'u1' in n:
                nb = (n['close'] > n['u1']) if sign > 0 else (n['close'] < n['l1'])
                if nb and sign * (n['close'] - b['close']) > 0 and n['ts'] + 65 <= t0 + WATCH_S:
                    out['T2_close_plus_follow'] = n['ts'] + 60 + 5
        if i >= 3 and 'T3_vwap_expand' not in out:
            c = [bars[i - k]['close'] for k in (3, 2, 1, 0)]
            up = all(sign * (c[j + 1] - c[j]) > 0 for j in range(3))
            dv = sign * (b['vwap'] - bars[i - 3]['vwap'])
            far = sign * (b['close'] - b['vwap']) >= 0.5 * (b['u1'] - b['l1'])
            if up and dv >= 0.05 and far: out['T3_vwap_expand'] = te
    return out


def opt_triggers(D, tr, t0):
    out = {}; q = D['quotes'].get(tr['symbol']) or []
    for (ts, bid, ask) in q:
        if ts <= t0: continue
        if ts > t0 + WATCH_S: break
        for k, m in (('T4_opt_up10', 1.10), ('T4_opt_up15', 1.15), ('T4_opt_up20', 1.20)):
            if k not in out and bid >= tr['entry'] * m: out[k] = ts
    return out


def late_entry(D, tr, tfire):
    """Return dict with entry/exit/pl for a late buy of the same contract at tfire."""
    sym = tr['symbol']; sign = 1 if tr['side'] == 'CALL' else -1
    qn = R.quote_at(D, sym, tfire, 30)
    if not qn or qn[2] <= 0: return {'note': 'no recorded quote at fire time'}
    entry = qn[2]; peak = qn[1]; why = ''; xb = None; xt = None
    qs = D['quotes'][sym]
    for (ts, bid, ask) in qs:
        if ts <= tfire: continue
        spy = R.spy_at(D, ts)
        if R.et(ts) >= '15:45': why, xb, xt = 'Session exit 15:45', bid, ts; break
        if USE_STOP and tr.get('stop_spy') and spy is not None and sign * (spy - tr['stop_spy']) <= 0: why, xb, xt = 'Structure stop', bid, ts; break
        if bid <= entry * 0.5: why, xb, xt = 'Broker -50%', bid, ts; break
        peak = max(peak, bid)
        if peak >= entry * 1.2 and bid <= peak * 0.85: why, xb, xt = 'Trail +20/15', bid, ts; break
        if peak >= entry * 1.4 and bid <= peak - 0.5 * (peak - entry): why, xb, xt = 'Lock +40/50', bid, ts; break
        xb, xt = bid, ts
    if not why: why = 'data ended'
    return {'entry_ask': entry, 'exit_bid': xb, 'exit_time': R.et(xt, '%H:%M:%S') if xt else None, 'exit_reason': why,
            'pl': round((xb - entry) * 100, 2) if xb is not None else None}


def main(out_base):
    rows = []
    for day in R.days():
        D = R.load_day(day)
        if not D['trades'] or not D['bars']: continue
        for tr in D['trades']:
            c = C.context(D, tr['decided'])
            if not C.blocked(tr['side'], c, 2, 0.30): continue
            t0 = tr['decided']
            fires = {}; fires.update(bar_triggers(D, tr, t0)); fires.update(opt_triggers(D, tr, t0))
            cand = [fires[k] for k in ('T2_close_plus_follow', 'T4_opt_up15') if k in fires]
            if cand: fires['T5_T2_or_opt15'] = min(cand)
            rec = {'day': day, 'time': R.et(tr['in'], '%H:%M:%S'), 'side': tr['side'], 'symbol': tr['symbol'],
                   'orig_entry': tr['entry'], 'orig_pl': tr['gross'], 'orig_exit_reason': tr['reason'],
                   'orig_hold_s': round((tr['out'] or tr['in']) - tr['in']) if tr['out'] else None,
                   'spy_at_block': round(c['price'], 2), 'triggers': {}}
            for k in TRIGGERS:
                if k not in fires: rec['triggers'][k] = {'fired': False}; continue
                tf = fires[k]; le = late_entry(D, tr, tf)
                spy = R.spy_at(D, tf)
                rec['triggers'][k] = {'fired': True, 'fire_time': R.et(tf, '%H:%M:%S'), 'delay_s': round(tf - tr['in']),
                                      'spy': round(spy, 2) if spy else None, **le}
            rows.append(rec)
    res = {'universe': 'N2_f0.30 blocked trades (13) Nov 16-25', 'rows': rows, 'summary': {}}
    wins = [r for r in rows if (r['orig_pl'] or 0) > 0]; loss = [r for r in rows if (r['orig_pl'] or 0) <= 0]
    for k in TRIGGERS:
        s = {}
        for name, grp in (('winners', wins), ('losers', loss)):
            fired = [r for r in grp if r['triggers'][k]['fired']]
            priced = [r for r in fired if r['triggers'][k].get('pl') is not None]
            s[name] = {'n': len(grp), 'fired': len(fired), 'priced': len(priced),
                       'late_pl': round(sum(r['triggers'][k]['pl'] for r in priced), 2),
                       'positive': sum(1 for r in priced if r['triggers'][k]['pl'] > 0),
                       'negative': sum(1 for r in priced if r['triggers'][k]['pl'] < 0),
                       'median_delay_s': sorted(r['triggers'][k]['delay_s'] for r in fired)[len(fired) // 2] if fired else None,
                       'orig_pl_of_fired': sum(r['orig_pl'] or 0 for r in fired)}
        s['net_late_pl'] = round(s['winners']['late_pl'] + s['losers']['late_pl'], 2)
        res['summary'][k] = s
    best = max(res['summary'].items(), key=lambda kv: (kv[1]['net_late_pl'], -kv[1]['losers']['negative']))
    res['best_by_net_late_pl'] = best[0]
    with open(out_base + '.json', 'w') as fh: json.dump(res, fh, indent=1)
    L = ['RUNNER RE-ENTRY REPLAY (read-only, 2026-11-26) - universe: 13 trades blocked by N2_f0.30 (Nov 16-25): %d winners, %d losers' % (len(wins), len(loss)),
         'Late entry = recorded ask at fire time, host exits applied on recorded option quotes. Estimates, 1 contract.', '']
    L.append('%-22s | winners: fired/priced  late P/L  (+/-) | losers falsely re-entered: fired  late P/L (+/-) | net late P/L | median delay s (W/L)' % 'trigger')
    for k in TRIGGERS:
        s = res['summary'][k]; w, l = s['winners'], s['losers']
        L.append('%-22s | %d/%d of %d  %+8.0f  (%d/%d) | %d of %d  %+8.0f (%d/%d) | %+8.0f | %s / %s' % (k, w['fired'], w['priced'], w['n'], w['late_pl'], w['positive'], w['negative'], l['fired'], l['n'], l['late_pl'], l['positive'], l['negative'], s['net_late_pl'], w['median_delay_s'], l['median_delay_s']))
    L.append('BEST by net late P/L: %s' % res['best_by_net_late_pl']); L.append('')
    L.append('Per blocked trade (orig = what the real trade made):')
    for r in rows:
        L.append('%s %s %s %s orig entry %.2f P/L %+d (%s)' % (r['day'], r['time'], r['side'], r['symbol'][-9:], r['orig_entry'], r['orig_pl'] or 0, r['orig_exit_reason']))
        for k in TRIGGERS:
            t = r['triggers'][k]
            if not t['fired']: L.append('    %-22s no fire' % k); continue
            L.append('    %-22s fire %s (+%ss after orig entry) SPY %s -> %s' % (k, t['fire_time'], t['delay_s'], t['spy'], ('ask %.2f exit %.2f %s %s P/L %+.0f' % (t['entry_ask'], t['exit_bid'], t['exit_time'], t['exit_reason'], t['pl'])) if t.get('pl') is not None else t.get('note', 'n/a')))
    txt = '\n'.join(L)
    with open(out_base + '.txt', 'w') as fh: fh.write(txt + '\n')
    print(txt)


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(R.HERE, 'replay-results', 'runner-reentry-replay-20261126'))