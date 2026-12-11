"""AFTER-CLOSE, LOG-ONLY replay of the FAST day tag (v12_fasttag_shadow.py) vs the live EM day tag and the old 0.6% / 1.0% rule.
Never trades, never calls the AI, writes nothing into webull_v12_data (the live-rule EM log is pointed at a temp folder).
For each day with an events log: EM = 0DTE ATM straddle 09:31-09:34 (option-flow log if present, else the option_quotes rows in
the events log), premarket = 07:30-09:30 SPY quotes from telemetry (1-minute bars, no volume), prior close = the previous
log's last RTH bar. Each rule is replayed on the same recorded M1 bars:
  old  = v12_local_rules.chop_day_break_eval(_rule='old')      em = the same function with the EM rule (live from Dec 9)
  fast = v12_fasttag_shadow.series()
Dollars (gross, 1 contract), same method as the day-tag shadows / chop-block pricing:
  real trades the rule would block (chop + not break-and-hold at the entry check) count $0 instead of their real P/L;
  live-blocked setups the rule would allow add their pretend P/L from chop-block-pricing-DATE.jsonl (only Dec 2+ have those;
  before Dec 2 nothing was blocked, so only the blocking side can be scored). One-position-at-a-time effects are ignored.
Usage (V12 folder):  python replay_fasttag.py [YYYY-MM-DD ...] [--json]
"""
import datetime as dt, glob, json, os, re, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
DATA = os.path.join(HERE, 'webull_v12_data')
import v12_local_rules as LR
import v12_fasttag_shadow as F
import v12_daytag_shadow as DTS
from v11_rules import ET
SYM = re.compile(r'^SPY(\d{6})([CP])(\d{8})$')


def mi(t): d = dt.datetime.fromtimestamp(t, ET); return d.hour * 60 + d.minute
def hm(t): return dt.datetime.fromtimestamp(t, ET).strftime('%H:%M')
def at(day, m): y, mo, d = (int(x) for x in day.split('-')); return dt.datetime(y, mo, d, m // 60, m % 60, tzinfo=ET).timestamp()


def load_day(day, folder=DATA):
    bars = {}; pre = {}; oq = []; spyq = []; cdb = []; buys = []; sells = {}
    ymd = day[2:4] + day[5:7] + day[8:10]
    for ln in open(os.path.join(folder, 'events-%s.jsonl' % day), encoding='utf-8', errors='replace'):
        try: e = json.loads(ln)
        except ValueError: continue
        k = e.get('event'); t = e.get('time')
        if not isinstance(t, (int, float)): continue
        if k == 'SPY_bars':
            for b in e.get('bars') or []:
                if 570 <= mi(b['ts']) < 960 and dt.datetime.fromtimestamp(b['ts'], ET).date().isoformat() == day:
                    bars[b['ts']] = {x: b.get(x) for x in ('ts', 'open', 'high', 'low', 'close', 'volume')}
        elif k in ('telemetry', 'SPY_rest_quote'):
            s = e.get('spy') if k == 'telemetry' else e.get('quote')
            if isinstance(s, dict) and s.get('bid') and s.get('ask'):
                m = mi(t); mid = (s['bid'] + s['ask']) / 2.0
                if 450 <= m < 570:
                    mt = int(t // 60) * 60; b = pre.get(mt)
                    if b is None: pre[mt] = {'ts': mt, 'open': mid, 'high': mid, 'low': mid, 'close': mid}
                    else: b['high'] = max(b['high'], mid); b['low'] = min(b['low'], mid); b['close'] = mid
                if 571 <= m < 575: spyq.append((t, mid))
        elif k == 'option_quotes' and 571 <= mi(t) < 575:
            for q in e.get('quotes') or []:
                mm = SYM.match(str(q.get('symbol') or ''))
                if mm and mm.group(1) == ymd and q.get('bid') and q.get('ask') and not (q.get('delay') or 0) > 0:
                    oq.append((t, mm.group(2), int(mm.group(3)) / 1000.0, (q['bid'] + q['ask']) / 2.0))
        elif k == 'chop_day_break':
            cdb.append({x: e.get(x) for x in ('time', 'side', 'symbol', 'snapshot_id', 'block', 'day_type')})
        elif k == 'buy':
            buys.append({'time': t, 'buy_id': e.get('buy_id'), 'snap': e.get('ai_snapshot_id'), 'side': e.get('side'), 'symbol': e.get('symbol'),
                         'check_t': e.get('ai_decision_received_at') or t})
        elif k == 'sell':
            g = e.get('gross')
            if not isinstance(g, (int, float)) and isinstance(e.get('exit'), (int, float)) and isinstance(e.get('entry'), (int, float)):
                g = round((e['exit'] - e['entry']) * 100 * (e.get('qty') or 1), 2)
            sells[e.get('buy_id')] = g
    em = None
    fp = os.path.join(folder, 'option-flow-%s.jsonl' % day)
    if os.path.exists(fp):
        lines = []
        for ln in open(fp, encoding='utf-8', errors='replace'):
            try: r = json.loads(ln)
            except ValueError: continue
            if isinstance(r.get('time'), (int, float)) and mi(r['time']) >= 576: break
            lines.append(r)
        em = DTS.expected_move(lines, day)
        if em: em['source'] = 'option-flow log'
    if em is None and spyq and oq:
        pairs = []
        for t, s in spyq:
            k = round(s)
            c = [x for x in oq if x[1] == 'C' and x[2] == k and abs(x[0] - t) <= 30]; p = [x for x in oq if x[1] == 'P' and x[2] == k and abs(x[0] - t) <= 30]
            if c and p: pairs.append((min(c, key=lambda x: abs(x[0] - t))[3] + min(p, key=lambda x: abs(x[0] - t))[3], s, k))
        if pairs:
            pairs.sort(); st, s, k = pairs[len(pairs) // 2]
            em = {'em_dollars': round(st, 3), 'em_pct': round(100 * st / s, 3), 'strike': k, 'spot': round(s, 3), 'samples': len(pairs), 'source': 'events option_quotes'}
    priced = []
    pp = os.path.join(folder, 'chop-block-pricing-%s.jsonl' % day)
    if os.path.exists(pp):
        for ln in open(pp, encoding='utf-8'):
            try: r = json.loads(ln)
            except ValueError: continue
            if r.get('type') == 'setup' and r.get('status') == 'priced': priced.append(r)
    trades = [dict(b, gross=sells.get(b['buy_id'])) for b in buys]
    return {'day': day, 'bars': [bars[k] for k in sorted(bars)], 'pre': [pre[k] for k in sorted(pre)], 'em': em, 'cdb': cdb,
            'trades': trades, 'priced': priced, 'has_pricing': os.path.exists(pp)}


def label(ev):
    t = ev.get('day_type')
    return 'chop' if t == 'chop' else ('trend' if ev.get('upgraded') else 'normal') if t == 'trend' else 'pending'


def rule_eval(rule, side, bars, t):
    ev = LR.chop_day_break_eval(side, bars, None, t, _rule=rule)
    return bool(ev.get('would_block')), label(ev)


def timeline(rule, bars, day):
    out = []; last = None
    for m in range(600, 960):
        lab = rule_eval(rule, 'CALL', bars, at(day, m) + 1)[1]
        if lab != last: out.append((m, lab)); last = lab
    return out


def fmt_tl(tl):
    return ' > '.join('%s %s' % (F.hhmm(m), lab.capitalize()) for m, lab in tl) or 'Pending all day'


def first(tl, labs):
    for m, lab in tl:
        if lab in labs: return m
    return None


def replay_day(D):
    day = D['day']; bars = D['bars']; em = D['em']
    if len(bars) < 200 or not em: return None
    LR.EM_PROVIDER = lambda d, em=em: em; LR._EM.update(day=None, em=None, next_try=0.0, fb_logged=False)
    rows_all = LR._chop_a_session(bars, at(day, 961))
    pm = F.premarket(D['pre'], D.get('prior_close'), rows_all, em['em_dollars'])
    tag, det, trans, checks = F.series(rows_all, em['em_dollars'], pm)
    fast_tl = [(m, t) for m, t, _ in trans]
    tl = {'old': timeline('old', bars, day), 'em': timeline('em', bars, day), 'fast': fast_tl}

    def fast_block(side, t):
        rows = LR._chop_a_session(bars, t)
        if not rows: return False
        tg = F.series(rows, em['em_dollars'], pm, upto=mi(t))[0]
        return tg == 'chop' and not F.break_hold(rows, side)

    def block(rule, side, t):
        return fast_block(side, t) if rule == 'fast' else rule_eval(rule, side, bars, t)[0]
    res = {r: {'book': 0.0, 'blocked_real': [], 'allowed': []} for r in ('old', 'em', 'fast')}
    real_total = 0.0; snap = {e['snapshot_id']: e for e in D['cdb'] if e.get('snapshot_id')}; mismatch = 0
    for e in D['cdb']:
        if e.get('block') is not None and bool(e['block']) != block('old', e['side'], e['time']) and mi(e['time']) >= 600: mismatch += 1
    for tr in D['trades']:
        g = tr['gross']
        if not isinstance(g, (int, float)): continue
        real_total += g; ev = snap.get(tr['snap']); t = ev['time'] if ev else tr['check_t']
        for r in res:
            if block(r, tr['side'], t): res[r]['blocked_real'].append((hm(t), tr['symbol'][-9:], g))
            else: res[r]['book'] += g
    for p in D['priced']:
        for r in res:
            if not block(r, p['side'], p['block_ts']):
                res[r]['book'] += p['pretend_pnl']; res[r]['allowed'].append((p['block_time'][:5], p['symbol'][-9:], p['pretend_pnl']))
    for r in res: res[r]['book'] = round(res[r]['book'], 2)
    return {'day': day, 'em': em, 'pm': pm, 'tl': tl, 'res': res, 'real_total': round(real_total, 2), 'old_mismatch': mismatch,
            'has_pricing': D['has_pricing'], 'checks': checks, 'full_range_x_em': round((max(b['high'] for b in bars) - min(b['low'] for b in bars)) / em['em_dollars'], 2)}


def main(argv):
    days = [a for a in argv if len(a) == 10 and a[4] == '-'] or sorted(os.path.basename(p)[7:17] for p in glob.glob(os.path.join(DATA, 'events-2026-*.jsonl')))
    tmp = tempfile.mkdtemp(prefix='fasttag_replay_'); LR.EM_DATA_DIR = tmp     # live-rule EM log goes to a temp folder, never webull_v12_data
    out = []; prior = None
    allp = sorted(os.path.basename(p)[7:17] for p in glob.glob(os.path.join(DATA, 'events-2026-*.jsonl')))
    for day in allp:
        D = load_day(day); D['prior_close'] = prior
        if len(D['bars']) > 200: prior = D['bars'][-1]['close']
        if day not in days: continue
        r = replay_day(D)
        if r: out.append(r)
    LR.EM_PROVIDER = None; LR.EM_DATA_DIR = None
    if '--json' in argv:
        print(json.dumps(out, default=str)); return out
    money = lambda x: ('+$%.0f' % x) if x >= 0 else ('-$%.0f' % -x)
    tot = {'old': 0.0, 'em': 0.0, 'fast': 0.0}
    for r in out:
        pm = r['pm']
        print('%s  EM $%.2f (%.2f%%)  day range %.2fx EM  gap %s  pm range %s  %s' % (r['day'], r['em']['em_dollars'], r['em']['em_pct'], r['full_range_x_em'],
              ('%+.2fx' % pm['gap_x_em']) if 'gap_x_em' in pm else 'n/a', ('%.2fx' % pm['pm_range_x_em']) if 'pm_range_x_em' in pm else 'n/a',
              '' if r['has_pricing'] else '(no chop-block pricing: blocking side only)'))
        for k in ('old', 'em', 'fast'):
            x = r['res'][k]; tot[k] += x['book']
            print('   %-4s %-60s book %s  blocked real %s  allowed %s' % (k, fmt_tl(r['tl'][k])[:60], money(x['book']),
                  ' '.join('%s %s %s' % (a, b, money(c)) for a, b, c in x['blocked_real']) or '-', ' '.join('%s %s' % (a, money(c)) for a, b, c in x['allowed']) or '-'))
        print('   fast vs em %s | em vs old %s | real %s%s' % (money(r['res']['fast']['book'] - r['res']['em']['book']), money(r['res']['em']['book'] - r['res']['old']['book']),
              money(r['real_total']), ('  [old-rule recompute mismatches: %d]' % r['old_mismatch']) if r['old_mismatch'] else ''))
    print('TOTAL book: old %s  em %s  fast %s  | fast vs em %s' % (money(tot['old']), money(tot['em']), money(tot['fast']), money(tot['fast'] - tot['em'])))
    return out


if __name__ == '__main__':
    main(sys.argv[1:])
