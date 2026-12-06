"""AFTER-CLOSE, LOG-ONLY score of the four review shadows (v12_review_shadows.py, added 2026-12-06). Never trades, never calls the AI.
Reads webull_v12_data/<kind>-shadow-DATE.jsonl (trendstop, quiettape, spytrail, closetrail) and prints, per day and in total,
the plain-dollar score of each shadow against the live desk on the same real trades (gross, 1 contract):
    live $X -> shadow $Y = +/-$Z  (n trades, m changed, u unresolved)
Usage (V12 folder, venv python):  python review_shadows_summary.py [YYYY-MM-DD ...] [--folder DIR] [--json] [--no-write]
No date = today (ET). Writes webull_v12_data/review-shadows-score-DATE.json (re-running overwrites) unless --no-write or --folder."""
import datetime as dt, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
DATA = os.path.join(HERE, 'webull_v12_data')
NAMES = {'trendstop': 'Trend-day wider stop (+0.5 pt)', 'quiettape': 'Quiet-tape check (<0.6% range)',
         'spytrail': 'SPY 1.0-pt trail (25% backstop)', 'closetrail': '1-min close trail (25% floor)'}


def today_et():
    try:
        from v11_rules import ET
        return dt.datetime.now(ET).date().isoformat()
    except Exception:
        return dt.date.today().isoformat()


def score_kind(path, kind):
    s = {'trades': 0, 'changed': 0, 'unresolved': 0, 'live': 0.0, 'shadow': 0.0, 'delta': 0.0, 'blocked': 0, 'rows': []}
    if not os.path.exists(path): s['missing'] = True; return s
    seen = set()
    with open(path, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            try: e = json.loads(line)
            except ValueError: continue
            if e.get('event') != kind + '_compare' or e.get('buy_id') in seen: continue
            seen.add(e.get('buy_id')); s['trades'] += 1
            rpl, spl, d = e.get('real_pl'), e.get('shadow_pl'), e.get('delta_vs_live')
            if not isinstance(d, (int, float)) or not isinstance(rpl, (int, float)):
                s['unresolved'] += 1; continue
            s['live'] += rpl; s['shadow'] += spl; s['delta'] += d
            if kind == 'quiettape' and e.get('would_block'): s['blocked'] += 1
            if abs(d) > 0.005:
                s['changed'] += 1
                s['rows'].append({'entry_et': e.get('entry_et'), 'contract': e.get('contract'), 'real_pl': rpl, 'shadow_pl': spl, 'delta': d,
                                  'how': e.get('shadow_how') or ('blocked' if e.get('would_block') else None), 'shadow_exit_et': e.get('shadow_exit_et')})
    for k in ('live', 'shadow', 'delta'): s[k] = round(s[k], 2)
    return s


def money(x): return ('+$%.2f' % x) if x >= 0 else ('-$%.2f' % -x)


def score_day(day, folder=DATA):
    return {k: score_kind(os.path.join(folder, '%s-shadow-%s.jsonl' % (k, day)), k) for k in NAMES}


def main(argv):
    days = [a for a in argv if len(a) == 10 and a[4] == '-' and a[:4].isdigit()] or [today_et()]
    folder = DATA; as_json = '--json' in argv; write = '--no-write' not in argv
    for i, a in enumerate(argv):
        if a == '--folder': folder = argv[i + 1]; write = False
    tot = {k: {'live': 0.0, 'shadow': 0.0, 'delta': 0.0, 'trades': 0, 'changed': 0, 'unresolved': 0} for k in NAMES}
    out = {}
    for day in days:
        sc = score_day(day, folder); out[day] = sc
        if write:
            try:
                with open(os.path.join(folder, 'review-shadows-score-%s.json' % day), 'w', encoding='utf-8') as fh: json.dump(sc, fh, indent=1)
            except Exception:
                pass
        if not as_json:
            print('Review shadows %s (LOG ONLY; gross $, 1 contract; delta = shadow minus live on the same real trades)' % day)
        for k, s in sc.items():
            for f in tot[k]: tot[k][f] += s.get(f, 0) if not s.get('missing') else 0
            if as_json: continue
            if s.get('missing'):
                print('  %-34s no log for this day' % NAMES[k]); continue
            extra = (', %d would be blocked' % s['blocked']) if k == 'quiettape' else ''
            print('  %-34s live %s -> shadow %s = %s  (%d trades, %d changed%s%s)' % (NAMES[k], money(s['live']), money(s['shadow']), money(s['delta']),
                  s['trades'], s['changed'], extra, (', %d unresolved' % s['unresolved']) if s['unresolved'] else ''))
            for r in s['rows']:
                print('      %s %s live %s shadow %s (%s) %s' % (r['entry_et'] or '', r['contract'], money(r['real_pl']), money(r['shadow_pl']), money(r['delta']), r['how'] or ''))
    if as_json:
        print(json.dumps(out, default=str)); return 0
    if len(days) > 1:
        print('TOTAL %s..%s' % (days[0], days[-1]))
        for k, t in tot.items():
            print('  %-34s live %s -> shadow %s = %s  (%d trades, %d changed%s)' % (NAMES[k], money(t['live']), money(t['shadow']), money(t['delta']),
                  t['trades'], t['changed'], (', %d unresolved' % t['unresolved']) if t['unresolved'] else ''))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
