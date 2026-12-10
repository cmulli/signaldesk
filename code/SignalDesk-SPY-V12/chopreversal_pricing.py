"""AFTER-CLOSE, LOG-ONLY pricing of the CHOP REVERSAL EXEMPTION shadow (added 2026-12-09 evening). Never trades.
The shadow (v12_entryq_shadow.py) logs chopreversal_eval rows with changed='allow' for every live chop-filter block that a
'leg >= 1.5 SPY pts + last M1 close back through VWAP' exemption would have let through. This prices ONLY those setups with the
desk's own chop_block_pricing.py machinery (same entry = next logged ask, same live exits, same dedupe, one pretend trade per side),
because chop-block-pricing-DATE.jsonl cannot be reused: it prices the FIRST block of a cluster and then ignores later blocks while its
pretend trade is open, so an exempted later setup is never priced there.
  delta_if_allowed = sum of pretend P/L of the allowed setups (positive = the exemption would have ADDED that much)
  net_of_real      = same, but where the desk later took a same-side trade inside the pretend trade's life, that real P/L is netted out
Usage (V12 folder, venv python):  python chopreversal_pricing.py [YYYY-MM-DD ...]   (default today ET)
Writes webull_v12_data/chopreversal-pricing-DATE.jsonl and .json (re-running overwrites)."""
import datetime as dt, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import chop_block_pricing as C

DATA = C.DATA


def run_day(day, folder=DATA, write=True):
    path = os.path.join(folder, 'events-%s.jsonl' % day)
    sp = os.path.join(folder, 'chopreversal-shadow-%s.jsonl' % day)
    if not os.path.exists(path) or not os.path.exists(sp):
        return None
    allow = set(); evals = 0
    with open(sp, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            try: e = json.loads(line)
            except ValueError: continue
            if e.get('event') != 'chopreversal_eval': continue
            evals += 1
            if e.get('changed') == 'allow' and isinstance(e.get('time'), (int, float)): allow.add(round(e['time'], 1))
    D = C.load(path)
    blocks = [b for b in D['blocks'] if round(b['time'], 1) in allow]
    rows, open_until = [], {}
    for c in C.cluster_blocks(blocks):
        side, first = c['side'], c['first']
        if first['time'] < open_until.get(side, 0): continue
        r = C.price_setup(D, first, day)
        r['blocks_merged'] = len(c['members'])
        if r['status'] == 'priced':
            open_until[side] = r['exit_ts']
            ov = [t for t in D['real'] if t['side'] == side and first['time'] <= t['t0'] <= r['exit_ts'] and t.get('gross') is not None]
            if ov:
                r['real_same_side_trade'] = {'symbol': ov[0]['symbol'], 'time': C.hhmmss(ov[0]['t0']), 'gross': ov[0]['gross']}
                r['net_of_real'] = round(r['pretend_pnl'] - ov[0]['gross'], 2)
            else:
                r['net_of_real'] = r['pretend_pnl']
        rows.append(r)
    pr = [r for r in rows if r['status'] == 'priced']
    summary = {'type': 'daily_total', 'day': day, 'chop_evals': evals, 'allowed_block_events': len(blocks), 'setups_priced': len(pr),
               'skipped_no_quotes': len(rows) - len(pr), 'delta_if_allowed': round(sum(r['pretend_pnl'] for r in pr), 2),
               'net_of_real': round(sum(r['net_of_real'] for r in pr), 2),
               'scorecard_line': 'Chop reversal exemption (log only) would have allowed %d blocked setups on %s: %+.0f$ vs live (%+.0f$ net of the desk\'s own same-side trades), %d skipped for missing quotes.' % (
                   len(pr), day, sum(r['pretend_pnl'] for r in pr), sum(r['net_of_real'] for r in pr), len(rows) - len(pr)),
               'generated_at_et': dt.datetime.now(C.ET).strftime('%Y-%m-%d %H:%M:%S')}
    if write:
        base = os.path.join(folder, 'chopreversal-pricing-%s' % day)
        for ext, payload in (('.jsonl', '\n'.join(json.dumps(r) for r in rows + [summary]) + '\n'), ('.json', json.dumps(summary, indent=1) + '\n')):
            with open(base + ext + '.tmp', 'w', encoding='utf-8') as fh: fh.write(payload)
            os.replace(base + ext + '.tmp', base + ext)
    return rows, summary


def main(argv):
    for day in (argv or [C.today_et()]):
        res = run_day(day)
        if res is None: print('%s: no events or chopreversal shadow log' % day); continue
        rows, s = res
        for r in rows:
            if r['status'] == 'priced':
                print('%s %-4s %s blk %s in %s @%.2f out %s @%.2f %+7.2f [%s]' % (day, r['side'], r['symbol'][-9:], r['block_time'], r['entry_time'], r['entry_ask'],
                      r['exit_time'], r['exit_bid'], r['pretend_pnl'], r['exit_reason'][:44]))
            else: print('%s %s blk %s SKIPPED: %s' % (day, r['symbol'][-9:], r['block_time'], r['note']))
        print(s['scorecard_line'])


if __name__ == '__main__':
    main(sys.argv[1:])
