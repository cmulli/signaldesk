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
         'spytrail': 'SPY 1.0-pt trail (25% backstop)', 'closetrail': '1-min close trail (25% floor)',
         'tightrange': 'Afternoon tight-range entry (<0.40% after 12:00)',
         'gex': 'GEX wall entry (put/call wall within 0.15%)',
         'daytag': 'EM day tag shadow (check vs live EM tag)',
         'oldtag': 'Old 0.6% day-tag rule (vs live EM tag)',
         'trail30': 'Trail arms at +30% (giveback 15%)',
         'cheaptrail': 'Cheap contracts (< $1.50): trail 30/25',
         'wallbounce': 'Wall-bounce pretend entries (0DTE GEX walls)',
         'fasttag': 'Fast day tag (5-min EM pace, vs live EM tag)',
         'chopreversal': 'Chop reversal exemption (leg >= 1.5 + close through VWAP)',
         'qualitybar': 'Quality bar after 2 losses (close >= VWAP+0.20)',
         'reentry': 'Re-entry check (clear prior entry SPY, 30 min)'}
BLOCK_KINDS = ('quiettape', 'tightrange', 'gex', 'daytag', 'oldtag', 'fasttag', 'qualitybar', 'reentry')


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
            if kind in BLOCK_KINDS and e.get('would_block'): s['blocked'] += 1
            if abs(d) > 0.005:
                s['changed'] += 1
                s['rows'].append({'entry_et': e.get('entry_et'), 'contract': e.get('contract'), 'real_pl': rpl, 'shadow_pl': spl, 'delta': d,
                                  'how': e.get('shadow_how') or ('blocked' if e.get('would_block') else None), 'shadow_exit_et': e.get('shadow_exit_et')})
    for k in ('live', 'shadow', 'delta'): s[k] = round(s[k], 2)
    return s


def add_daytag_allowed(s, folder, day, kind='daytag'):
    """Expected-move day tag: add the chop-filter setups the shadow tag would have ALLOWED (live blocked them), priced by
    chop_block_pricing.py (chop-block-pricing-DATE.jsonl, pretend 1-contract P/L). Missing pricing file = unresolved."""
    allow = set()
    try:
        with open(os.path.join(folder, '%s-shadow-%s.jsonl' % (kind, day)), encoding='utf-8', errors='replace') as fh:
            for line in fh:
                try: e = json.loads(line)
                except ValueError: continue
                if e.get('event') == kind + '_eval' and e.get('changed') == 'allow' and isinstance(e.get('time'), (int, float)): allow.add(round(e['time'], 1))
    except OSError:
        return s
    if not allow: return s
    s['allowed'] = 0
    try:
        with open(os.path.join(folder, 'chop-block-pricing-%s.jsonl' % day), encoding='utf-8', errors='replace') as fh:
            for line in fh:
                try: r = json.loads(line)
                except ValueError: continue
                if r.get('type') != 'setup' or r.get('status') != 'priced' or not isinstance(r.get('block_ts'), (int, float)): continue
                if round(r['block_ts'], 1) not in allow: continue
                p = r.get('pretend_pnl')
                if not isinstance(p, (int, float)): continue
                s['allowed'] += 1; s['changed'] += 1; s['shadow'] = round(s['shadow'] + p, 2); s['delta'] = round(s['delta'] + p, 2)
                s['rows'].append({'entry_et': r.get('block_time'), 'contract': r.get('symbol'), 'real_pl': 0.0, 'shadow_pl': p, 'delta': p,
                                  'how': 'allowed (chop filter blocked live)', 'shadow_exit_et': r.get('exit_time')})
    except OSError:
        s['unresolved'] += 1
    return s


def fasttag_timing(folder, day):
    """Fast day tag vs the live tag, from the 5-minute fasttag_check rows: first Trend call, and the time each stopped calling
    the day Chop for good ('unblocked'). minutes_earlier > 0 = the fast tag got there first. None = no checks logged."""
    rows = []
    try:
        with open(os.path.join(folder, 'fasttag-shadow-%s.jsonl' % day), encoding='utf-8', errors='replace') as fh:
            for line in fh:
                try: e = json.loads(line)
                except ValueError: continue
                if e.get('event') == 'fasttag_check' and e.get('mark'): rows.append(e)
    except OSError:
        return None
    if not rows: return None
    def live_lab(e):
        t = e.get('live_day_type')
        return 'chop' if t == 'chop' else ('trend' if e.get('live_upgraded') else 'normal') if t == 'trend' else 'pending'
    def summ(labs):
        first_trend = next((m for m, l in labs if l == 'trend'), None)
        chops = [i for i, (m, l) in enumerate(labs) if l == 'chop']
        unblocked = (labs[chops[-1] + 1][0] if chops[-1] + 1 < len(labs) else None) if chops else 'never chop'
        return first_trend, unblocked
    fast = [(e['mark'], e.get('tag')) for e in rows]; live = [(e['mark'], live_lab(e)) for e in rows]
    ft, fu = summ(fast); lt, lu = summ(live)
    def mins(a, b):
        if not (isinstance(a, str) and isinstance(b, str) and ':' in a and ':' in b): return None
        return (int(b[:2]) * 60 + int(b[3:5])) - (int(a[:2]) * 60 + int(a[3:5]))
    return {'fast_first_trend': ft, 'live_first_trend': lt, 'trend_minutes_earlier': mins(ft, lt),
            'fast_unblocked': fu, 'live_unblocked': lu, 'unblock_minutes_earlier': mins(fu, lu), 'checks': len(rows),
            'fast_chop_checks': sum(1 for m, l in fast if l == 'chop'), 'live_chop_checks': sum(1 for m, l in live if l == 'chop')}


def quoteage_summary(folder, day):
    """Quote age at the actual transmit of each buy (quoteage-shadow-DATE.jsonl): counts by age bucket and every skipped buy, so a
    4 s / 5 s limit can be priced. None = no log."""
    probes, results = {}, {}
    try:
        with open(os.path.join(folder, 'quoteage-shadow-%s.jsonl' % day), encoding='utf-8', errors='replace') as fh:
            for line in fh:
                try: e = json.loads(line)
                except ValueError: continue
                if e.get('event') == 'quoteage_probe': probes[(e.get('id'), e.get('op'))] = e
                elif e.get('event') == 'quoteage_result': results[(e.get('id'), e.get('op'))] = e
    except OSError:
        return None
    buckets = {}
    for e in probes.values(): buckets[e.get('age_bucket') or 'n/a'] = buckets.get(e.get('age_bucket') or 'n/a', 0) + 1
    skips = [{'time_et': r.get('time_et'), 'symbol': r.get('symbol'), 'limit': r.get('limit'), 'error': r.get('error'),
              'option_ts_age': (probes.get(k) or {}).get('option_ts_age')} for k, r in results.items() if r.get('skipped')]
    return {'transmits': len(probes), 'by_age_bucket': buckets, 'skipped': skips,
            'skipped_for_age': sum(1 for x in skips if 'older than' in str(x.get('error')))}


def money(x): return ('+$%.2f' % x) if x >= 0 else ('-$%.2f' % -x)


def score_day(day, folder=DATA):
    out = {k: score_kind(os.path.join(folder, '%s-shadow-%s.jsonl' % (k, day)), k) for k in NAMES}
    for k in ('daytag', 'oldtag', 'fasttag', 'chopreversal'):
        if not out[k].get('missing'): out[k] = add_daytag_allowed(out[k], folder, day, k)
    if not out['fasttag'].get('missing'): out['fasttag']['timing'] = fasttag_timing(folder, day)
    return out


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
        qa = quoteage_summary(folder, day)
        if qa is not None and write:
            try:
                with open(os.path.join(folder, 'quoteage-score-%s.json' % day), 'w', encoding='utf-8') as fh: json.dump(qa, fh, indent=1)
            except Exception:
                pass
        if qa is not None and not as_json:
            print('  Buy quote age at transmit: %d transmits, by age %s, %d skipped (%d for quote age)' % (qa['transmits'], qa['by_age_bucket'], len(qa['skipped']), qa['skipped_for_age']))
            for x in qa['skipped']: print('      skipped %s %s limit %s: %s (quote age %s s)' % (x['time_et'], x['symbol'], x['limit'], x['error'], x['option_ts_age']))
        for k, s in sc.items():
            for f in tot[k]: tot[k][f] += s.get(f, 0) if not s.get('missing') else 0
            if as_json: continue
            if s.get('missing'):
                print('  %-34s no log for this day' % NAMES[k]); continue
            extra = (', %d would be blocked' % s['blocked']) if k in BLOCK_KINDS else ''
            if k in ('daytag', 'oldtag', 'fasttag') and 'allowed' in s: extra += ', %d blocked setups allowed' % s['allowed']
            print('  %-34s live %s -> shadow %s = %s  (%d trades, %d changed%s%s)' % (NAMES[k], money(s['live']), money(s['shadow']), money(s['delta']),
                  s['trades'], s['changed'], extra, (', %d unresolved' % s['unresolved']) if s['unresolved'] else ''))
            for r in s['rows']:
                print('      %s %s live %s shadow %s (%s) %s' % (r['entry_et'] or '', r['contract'], money(r['real_pl']), money(r['shadow_pl']), money(r['delta']), r['how'] or ''))
            tm = s.get('timing') if k == 'fasttag' else None
            if tm:
                fmt = lambda x: x if x else 'not called'
                print('      timing: Trend called fast %s vs live %s%s; stopped calling Chop fast %s vs live %s%s' % (
                      fmt(tm['fast_first_trend']), fmt(tm['live_first_trend']),
                      (' (%+d min)' % tm['trend_minutes_earlier']) if tm['trend_minutes_earlier'] is not None else '',
                      fmt(tm['fast_unblocked']), fmt(tm['live_unblocked']),
                      (' (%+d min)' % tm['unblock_minutes_earlier']) if tm['unblock_minutes_earlier'] is not None else ''))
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
