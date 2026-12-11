"""Reversal-exit replay (added 2026-11-18). Read-only: never talks to Webull or the AI.

Replays every recorded trade with the CURRENT v12_local_rules code (profit lock +
reversal exit) and compares it to the profit lock alone.

Usage (from the V12 folder):
  python replay_reversal_exit.py webull_v12_data\\events-2026-11-1*.jsonl
  python replay_reversal_exit.py FILES... --arm 0.10 --atr 1.25      (try other settings)
  python replay_reversal_exit.py FILES... -v                          (every trade)

Limits (be honest about these):
  * Only exits are replayed. Entries are the real ones; the AI is not re-run.
  * V12 logs SPY only every ~30 s, so between samples SPY is implied from the held
    option's bid (2 s quotes) with delta 0.5 and clamped to that minute's real M1
    high/low. Older SignalDesk logs have real SPY every ~2.5 s and are used directly.
  * A simulated exit fills at the first option bid >= 2 s after the trigger.
  * The sell would also need the usual guards (fresh quote, broker snapshots); not modelled.
"""
import json, glob, os, bisect, collections, sys
import v12_local_rules as LR
from datetime import datetime, timezone, timedelta
ET = timezone(timedelta(hours=-5))
def T(t): return datetime.fromtimestamp(t, ET).strftime('%H:%M:%S')

def load(path, v12):
    bars = {}; spy = []; oq = collections.defaultdict(list); bs = []
    for line in open(path, encoding='utf-8'):
        try: r = json.loads(line)
        except ValueError: continue
        e = r.get('event')
        if e == 'SPY_bars':
            for b in r.get('bars') or []: bars[b['ts']] = b
        elif e == 'option_quotes':
            for q in r.get('quotes') or []:
                if q.get('bid') is not None:
                    oq[q['symbol']].append((q.get('received') or r['time'], q['bid']))
        elif e in ('buy', 'sell'):
            bs.append(r)
        elif e == 'spy' or (v12 and e == 'telemetry'):
            s = r if e == 'spy' else (r.get('spy') or {})
            if s.get('bid') and s.get('ask') and s['ask'] - s['bid'] < .2:
                spy.append(((s.get('received') or r['time']), (s['bid'] + s['ask']) / 2))
        elif v12 and e == 'SPY_rest_quote':
            s = r['quote']
            if s.get('bid') and s.get('ask') and s['ask'] - s['bid'] < .2:
                spy.append((s.get('received') or r['time'], (s['bid'] + s['ask']) / 2))
    for k in oq: oq[k] = sorted(set(oq[k]))
    spy.sort()
    open_ = {}; trades = []
    for r in sorted(bs, key=lambda r: r['time']):
        key = (r.get('lane'), r.get('symbol'))
        if r['event'] == 'buy': open_[key] = r
        elif key in open_:
            b = open_.pop(key)
            if r.get('exit') is None or b.get('entry') is None: continue
            qty = r.get('qty') or 1
            trades.append(dict(sym=r['symbol'], side=r.get('side') or ('PUT' if 'P0' in r['symbol'] else 'CALL'),
                               entry=float(r.get('entry') or b['entry']), exit=float(r['exit']), t0=b['time'], t1=r['time'],
                               reason=r.get('reason', ''), qty=qty))
    return dict(bars=[bars[k] for k in sorted(bars)], spy=spy, oq=oq, trades=trades)

def path_for(D, tr, v12=None):
    """[(t, bid, spy_mid)] for the hold, from option quotes (2 s) and SPY (real or implied)."""
    q = [x for x in D['oq'].get(tr['sym'], []) if tr['t0'] <= x[0] <= tr['t1'] + 1]
    qt = [x[0] for x in q]
    if not q: return [], None
    spy = D['spy']; st = [x[0] for x in spy]
    sign = 1 if tr['side'] == 'CALL' else -1
    if v12 is None:  # auto: dense real SPY samples during the hold -> use them
        inside = [t for t, _ in spy if tr['t0'] <= t <= tr['t1']]
        gaps = sorted(b - a for a, b in zip(inside, inside[1:]))
        v12 = not gaps or gaps[len(gaps) // 2] > 6
    def spy_at(t):
        i = bisect.bisect_right(st, t) - 1
        return spy[i] if i >= 0 else None
    def bid_at(t):
        i = bisect.bisect_right(qt, t) - 1
        return q[i][1] if i >= 0 else None
    if not v12:
        out = []
        for t, b in q:
            s = spy_at(t)
            if s and t - s[0] < 6: out.append((t, b, s[1]))
        # also add spy ticks between quotes (rule is checked every tick live)
        for t, m in spy:
            if tr['t0'] <= t <= tr['t1']:
                b = bid_at(t)
                if b is not None: out.append((t, b, m))
        out.sort()
        return out, None
    # V12: implied SPY = last real sample + (bid change)/delta
    pairs = [(m, bid_at(t)) for t, m in spy if tr['t0'] - 120 <= t <= tr['t1'] + 120 and bid_at(t) is not None]
    delta = None
    if len(pairs) >= 3:
        mx = sum(p[0] for p in pairs) / len(pairs); my = sum(p[1] for p in pairs) / len(pairs)
        vx = sum((p[0] - mx) ** 2 for p in pairs)
        if vx > 1e-6: delta = sum((p[0] - mx) * (p[1] - my) for p in pairs) / vx
    fit = delta
    delta = .5 * sign  # fitted slopes are lag-biased; ATM 0DTE delta ~0.5, then clamp to the real M1 bar range
    bymin = {int(b['ts']): b for b in D['bars']}
    out = []
    for t, b in q:
        s = spy_at(t)
        if not s: continue
        b0 = bid_at(s[0])
        if b0 is None: b0 = q[0][1]
        m = s[1] + (b - b0) / delta
        bar = bymin.get(int(t // 60 * 60))
        if bar: m = min(max(m, bar['low']), bar['high'])
        out.append((t, b, m))
    return out, fit

def fill_after(q, t, lag=2.0):
    for tt, b in q:
        if tt >= t + lag: return tt, b
    return None

def m1_atr(bars, t, n=14):
    done = [b for b in bars if b['ts'] + 60 <= t][-n - 1:]
    if len(done) < 3: return None
    trs = [max(b['high'], a['close']) - min(b['low'], a['close']) for a, b in zip(done, done[1:])]
    return sum(trs) / len(trs)


def simulate(D, tr, reversal):
    """Exit of one trade under the profit lock (+ reversal exit if enabled)."""
    path, _ = path_for(D, tr)
    q = [x for x in D['oq'].get(tr['sym'], []) if tr['t0'] <= x[0]]
    saved = LR.REVERSAL_EXIT_ENABLED
    LR.REVERSAL_EXIT_ENABLED = reversal
    try:
        p = {'entry': tr['entry'], 'side': tr['side'], 'peak_bid': 0, 'time': tr['t0']}
        trig = None
        for t, bid, mid in path:
            if t > tr['t1']:
                break
            p['peak_bid'] = max(p['peak_bid'], bid)   # engine order: peak, track, lock, reversal
            LR.reversal_track(p, mid, D['bars'], t)
            why = LR.profit_lock_reason(p, bid) or LR.reversal_exit_reason(p, mid, bid)
            if why:
                trig = (t, why); break
    finally:
        LR.REVERSAL_EXIT_ENABLED = saved
    out = dict(tr, how='actual', sim_exit=tr['exit'], sim_t=tr['t1'], peak=p['peak_bid'])
    if trig and trig[0] < tr['t1']:
        f = fill_after(q, trig[0])
        if f:
            out.update(sim_exit=f[1], sim_t=f[0], how='lock' if trig[1].startswith('Profit') else 'reversal', why=trig[1])
    out['pl'] = round((out['sim_exit'] - tr['entry']) * 100 * tr['qty'], 2)
    return out


def _arg(argv, flag, default):
    return float(argv[argv.index(flag) + 1]) if flag in argv else default


def main(argv):
    files = [a for a in argv if a.endswith('.jsonl')]
    if '--arm' in argv: LR.REVERSAL_EXIT_ARM = _arg(argv, '--arm', LR.REVERSAL_EXIT_ARM)
    if '--atr' in argv: LR.REVERSAL_EXIT_ATR = _arg(argv, '--atr', LR.REVERSAL_EXIT_ATR)
    print('Reversal exit: arm +%d%%, %.2fx M1 ATR, hands off at profit-lock arm +%d%% (lock %s, %d%% giveback)'
          % (100 * LR.REVERSAL_EXIT_ARM, LR.REVERSAL_EXIT_ATR, 100 * LR.PROFIT_LOCK_ACTIVATE,
             'ON' if LR.PROFIT_LOCK_ENABLED else 'OFF', 100 * LR.PROFIT_LOCK_GIVEBACK))
    tot = {'base': 0.0, 'rev': 0.0}; rows = []
    for f in files:
        D = load(f, 'SPY-V12' in os.path.abspath(f).replace('\\', '/') or os.path.basename(f).startswith('events-'))
        day_b = day_r = 0.0
        for tr in D['trades']:
            b = simulate(D, tr, False); r = simulate(D, tr, True)
            day_b += b['pl']; day_r += r['pl']; rows.append((os.path.basename(f), b, r))
            if '-v' in argv or r['pl'] != b['pl']:
                print('  %s %s %-4s entry %.2f peak %.2f | lock only %+7.0f (%s %s) | with reversal %+7.0f (%s %s)'
                      % (os.path.basename(f)[-16:-6], T(tr['t0']), tr['side'], tr['entry'], r['peak'], b['pl'], b['how'],
                         T(b['sim_t']), r['pl'], r['how'], T(r['sim_t'])))
        if D['trades']:
            print('%s: %d trades  lock only %+.0f  with reversal %+.0f  (%+.0f)' % (os.path.basename(f), len(D['trades']), day_b, day_r, day_r - day_b))
        tot['base'] += day_b; tot['rev'] += day_r
    big = [(b['pl'], r['pl']) for _, b, r in rows if b['pl'] >= 50]
    print('TOTAL: lock only %+.0f  with reversal %+.0f  (%+.0f); fired on %d of %d trades; big winners (>= $50): %d, change %+.0f'
          % (tot['base'], tot['rev'], tot['rev'] - tot['base'], sum(1 for _, _, r in rows if r['how'] == 'reversal'), len(rows),
             len(big), sum(r - b for b, r in big)))


if __name__ == '__main__':
    main(sys.argv[1:])
