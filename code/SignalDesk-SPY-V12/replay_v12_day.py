"""V12 replay harness (added 2026-11-16). Read-only: never talks to Webull or the AI.

Replays one recorded day from an events log and answers:
  1. What trades happened and what did they make?
  2. What would the current profit-lock settings have done to those trades
     (using the real option quotes that were logged)?
  3. How choppy was the M1 chart at each entry (the chop-guard measure)?
  4. How many AI calls would the current live watcher (v12_triggers) make,
     and roughly what would they cost?
  5. Would the daily profit lock (DAY_LOCK_PERCENT of start-of-day equity, realized)
     have hit, when, and what did the trades after it make ("would-have" numbers)?
     Start equity comes from --equity N, else the logged account start_equity, else
     DAY_LOCK_FALLBACK_EQUITY.

Usage (from the V12 folder, with the venv python):
  python replay_v12_day.py webull_v12_data\\events-2026-11-16.jsonl
  python replay_v12_day.py webull_v12_data\\events-2026-11-16.jsonl -v   (list every flat trigger)
  python replay_v12_day.py webull_v12_data\\events-2026-11-16.jsonl --equity 3522.83 --lock 7

Limits (be honest about these):
  * The AI itself is not replayed (that would cost money and is not repeatable).
    Watcher counts are "how often the AI would be asked", not what it would decide.
  * SPY ticks are rebuilt from 1-minute bars (open/high/low/close inside each
    minute), so momentum-burst timing is approximate to within a minute.
  * Profit-lock what-ifs only see option quotes that were logged (about every
    2 s for the held contract), so an intraminute dip can be missed.
"""
import bisect
import collections
import json
import sys
from datetime import datetime

import v12_local_rules as LR
import v12_triggers
from v11_rules import ET

COST_PER_CALL = 0.030    # measured 2026-11-16: $11.27 over 377 AI calls


def T(t):
    return datetime.fromtimestamp(t, ET).strftime('%H:%M:%S')


def load(path):
    D = collections.defaultdict(list); bars = {}; oq = collections.defaultdict(list)
    with open(path, encoding='utf-8') as fh:
        for line in fh:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            e = r.get('event')
            if e == 'SPY_bars':
                for b in r.get('bars') or []:
                    bars[b['ts']] = b
            elif e == 'option_quotes':
                for q in r.get('quotes') or []:
                    if q.get('received') and q.get('bid') is not None:
                        oq[q['symbol']].append((q['received'], q['bid']))
            elif e in ('buy', 'sell'):
                D[e].append(r)
            if isinstance(r.get('start_equity'), (int, float)) and r['start_equity'] > 0:
                D['start_equity'] = [r['start_equity']]
            elif isinstance((r.get('account_summary') or {}).get('start_equity'), (int, float)):
                D['start_equity'] = [r['account_summary']['start_equity']]
    D['bars'] = [bars[k] for k in sorted(bars)]
    for k in oq:
        oq[k].sort()
    D['oq'] = oq
    trades = []; op = None
    for r in sorted(D['buy'] + D['sell'], key=lambda r: r['time']):
        if r['event'] == 'buy':
            op = r
        elif op:
            trades.append({'sym': r.get('symbol'), 'side': r.get('side'), 'entry': r.get('entry'), 'exit': r.get('exit'),
                           't0': op['time'], 't1': r['time'], 'reason': r.get('reason', ''),
                           'net': r.get('net'), 'gross': r.get('gross')})
            op = None
    if op:
        trades.append({'sym': op.get('symbol'), 'side': op.get('side'), 'entry': op.get('entry'), 'exit': None,
                       't0': op['time'], 't1': None, 'reason': 'OPEN'})
    D['trades'] = trades
    return D


def lock_whatif(tr, quotes):
    """Exit price/time if the current profit lock had been running, else None."""
    pos = {'entry': tr['entry'], 'peak_bid': 0}
    end = tr['t1'] or float('inf')
    for t, bid in quotes:
        if t < tr['t0'] or t > end:
            continue
        if LR.profit_lock_reason(pos, bid):
            return bid, t
        pos['peak_bid'] = max(pos['peak_bid'], bid)
    return None


def m5_from(done, t):
    m5 = []
    for b in done:
        k = int(b['ts'] // 300) * 300
        if m5 and m5[-1]['ts'] == k:
            x = m5[-1]; x['high'] = max(x['high'], b['high']); x['low'] = min(x['low'], b['low']); x['close'] = b['close']
        else:
            m5.append({'ts': k, 'open': b['open'], 'high': b['high'], 'low': b['low'], 'close': b['close']})
    return [x for x in m5 if x['ts'] + 300 <= t]


def ticks_from_bars(bars):
    out = []
    for b in bars:
        up = b['close'] >= b['open']
        pts = [b['open'], b['low'], b['high'], b['close']] if up else [b['open'], b['high'], b['low'], b['close']]
        for k, p in enumerate(pts):
            out.append((b['ts'] + (1, 20, 40, 59)[k], p))
    return out


def replay_watcher(bars, holds, chop_skip=False):
    s = v12_triggers.Scheduler(); s.chop_skip_enabled = chop_skip
    calls = []; bi = 0; done = []; n = -1; ctx = vwap = rng = None
    for t, mid in ticks_from_bars(bars):
        m = datetime.fromtimestamp(t, ET); mm = m.hour * 60 + m.minute
        if not 570 <= mm < 945:
            continue
        while bi < len(bars) and bars[bi]['ts'] + 60 <= t:
            done.append(bars[bi]); bi += 1
        today = [b for b in done if datetime.fromtimestamp(b['ts'], ET).date() == m.date()]
        if not today:
            continue
        if len(today) != n:
            n = len(today)
            rng = ({'high': max(b['high'] for b in today[:15]), 'low': min(b['low'] for b in today[:15])}
                   if len(today) >= 15 else None)
            ctx = {'frames': {'M5': {'bars': m5_from(today, t)}, 'M1': {'bars': today[-200:]}},
                   'levels': {'session:high': {'price': max(b['high'] for b in today)},
                              'session:low': {'price': min(b['low'] for b in today)}}}
            vwap = today[-1].get('vwap')
        q = {'bid': mid - .01, 'ask': mid + .01}
        held = [h for h in holds if h[0] <= t < h[1]]
        if held:
            pos = [{'symbol': 'X', 'stop_spy': 0}]
            r = s.held_reason(t, q, pos, {}, ctx)
        else:
            if mm >= 900:
                continue
            pos = []
            r = s.flat_reason(t, q, ctx, vwap, rng)
        if r:
            s.mark_call(t, q, pos, {}, r); calls.append((t, r, bool(held)))
    return calls


def day_lock_whatif(rows, start, percent):
    """rows: [(entry_time, exit_time, pnl)] closed trades. Returns the would-have picture of
    the daily lock: hit time, realized at hit, trades after the hit and what they made."""
    threshold = start * percent / 100.0
    cum = 0.0; hit = None; hit_pl = None; peak = 0.0
    for t0, t1, pnl in sorted(rows, key=lambda r: r[1]):
        cum += pnl; peak = max(peak, cum)
        if hit is None and cum >= threshold - 1e-9:
            hit, hit_pl = t1, cum
    after = [r for r in rows if hit is not None and r[0] >= hit]
    after_pl = sum(r[2] for r in after)
    return {'threshold': threshold, 'total': cum, 'peak': peak, 'peak_percent': 100 * peak / start,
            'hit_at': hit, 'hit_pl': hit_pl, 'after': len(after), 'after_pl': after_pl,
            'locked_total': cum - after_pl}


def _arg(argv, flag):
    if flag in argv and argv.index(flag) + 1 < len(argv):
        return float(argv[argv.index(flag) + 1])
    return None


def print_day_lock(D, rows_actual, rows_lock, argv):
    start = _arg(argv, '--equity'); pct = _arg(argv, '--lock') or LR.DAY_LOCK_PERCENT
    src = '--equity'
    if not start and D.get('start_equity'):
        start, src = D['start_equity'][-1], 'logged start_equity'
    if not start and D.get('path'):
        import os, re
        m = re.search(r'events-(\d{4}-\d{2}-\d{2})', os.path.basename(D['path']))
        for name in ('state.json', 'desk.json'):
            try:
                with open(os.path.join(os.path.dirname(os.path.abspath(D['path'])), name), encoding='utf-8') as fh:
                    g = json.load(fh).get('account_guard') or {}
            except (OSError, ValueError):
                continue
            if m and g.get('day') == m.group(1) and isinstance(g.get('start_equity'), (int, float)) and g['start_equity'] > 0:
                start, src = g['start_equity'], name + ' account_guard start_equity'
                break
    if not start:
        start, src = LR.DAY_LOCK_FALLBACK_EQUITY, 'FALLBACK DAY_LOCK_FALLBACK_EQUITY'
    print('\nDaily lock what-if: +%g%% of start equity $%.2f (%s) = +$%.2f realized | live mode: %s'
          % (pct, start, src, start * pct / 100, 'ENFORCED' if LR.DAY_LOCK_ENFORCE else 'shadow (log-only, paper)'))
    for label, rows in (('actual exits', rows_actual), ('with profit lock', rows_lock)):
        w = day_lock_whatif(rows, start, pct)
        if w['hit_at'] is None:
            print('   %-16s would NOT have hit: day realized %+.0f, best point %+.0f (%.2f%% of start)'
                  % (label, w['total'], w['peak'], w['peak_percent']))
        else:
            print('   %-16s WOULD HAVE HIT at %s (realized %+.0f); %d trade(s) after it made %+.0f -> day %+.0f instead of %+.0f'
                  % (label, T(w['hit_at']), w['hit_pl'], w['after'], w['after_pl'], w['locked_total'], w['total']))


def main(argv):
    if len(argv) < 2:
        print(__doc__); return 2
    D = load(argv[1]); verbose = '-v' in argv
    D['path'] = argv[1]
    bars = D['bars']; trades = D['trades']
    print('Replay of', argv[1], '|', len(bars), 'M1 bars |', len(trades), 'trades')
    print('Settings: profit lock %s (arm +%d%%, give back %d%%) | chop guard %s (>= %d failed breaks) | AI-exit min hold %ss'
          % ('ON' if LR.PROFIT_LOCK_ENABLED else 'OFF', LR.PROFIT_LOCK_ACTIVATE * 100, LR.PROFIT_LOCK_GIVEBACK * 100,
             'ON' if LR.CHOP_GUARD_ENABLED else 'OFF', LR.CHOP_FAILED_BREAKS, LR.AI_EXIT_MIN_HOLD_SECONDS))
    print()
    act = alt = 0; rows_actual = []; rows_lock = []
    for tr in trades:
        prior = [b for b in bars if b['ts'] + 60 <= tr['t0']]
        chop = LR.m1_failed_breaks({'frames': {'M1': {'bars': prior}}}) if prior else 0
        pnl = round((tr['exit'] - tr['entry']) * 100) if tr['exit'] is not None else None
        w = lock_whatif(tr, D['oq'].get(tr['sym'], [])) if LR.PROFIT_LOCK_ENABLED else None
        lp = round((w[0] - tr['entry']) * 100) if w else pnl
        if pnl is not None:
            act += pnl; alt += lp
            fee = (tr['gross'] - tr['net']) if isinstance(tr.get('net'), (int, float)) and isinstance(tr.get('gross'), (int, float)) else 0
            rows_actual.append((tr['t0'], tr['t1'], pnl - fee))
            rows_lock.append((tr['t0'], w[1] if w else tr['t1'], lp - fee))
        print('%s %-4s entry %.2f exit %s  P&L %s  | chop %d%s | with profit lock: %s'
              % (T(tr['t0']), tr['side'] or '', tr['entry'], '%.2f' % tr['exit'] if tr['exit'] is not None else 'OPEN',
                 '%+d' % pnl if pnl is not None else '-', chop, ' (guard would block)' if chop >= LR.CHOP_FAILED_BREAKS else '',
                 ('exit %.2f at %s -> %+d' % (w[0], T(w[1]), lp)) if w else 'no change'))
    print('\nClosed-trade total: actual %+d, with current profit lock %+d (per 1 contract, before fees)' % (act, alt))
    print_day_lock(D, rows_actual, rows_lock, argv)
    holds = [(tr['t0'], tr['t1'] or tr['t0'] + 600) for tr in trades]
    calls = replay_watcher(bars, holds)
    flat = [c for c in calls if not c[2]]
    kinds = collections.Counter(('held ' if h else 'flat ') + r.split(':')[0].split('(')[0].split(' $')[0].strip()
                                + ((' ' + r.split(':')[1].split()[0]) if r.startswith('Setup') else '') for _, r, h in calls)
    print('\nWatcher replay (logged part of 9:30-15:45): %d AI calls (%d flat, %d held) -> about $%.2f'
          % (len(calls), len(flat), len(calls) - len(flat), len(calls) * COST_PER_CALL))
    for k, v in kinds.most_common():
        print('   %4d  %s' % (v, k))
    if verbose:
        for t, r, h in calls:
            if not h:
                print('    ', T(t), r)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
