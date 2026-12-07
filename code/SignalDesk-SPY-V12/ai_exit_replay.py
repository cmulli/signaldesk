"""AI exit replay (added 2026-11-18). Re-asks the AI to manage recorded V12 trades.

Rebuilds each recorded held-position review snapshot (real capture time, real SPY bid/ask,
real held-option quote, real position) and sends it to the same model with the same
fingerprinted prompt/wire, either as V12 saw it ('base') or with the new exit_evidence
('evidence'). Walks each trade review by review and stops at the first AI EXIT.

Never talks to Webull. Never writes the live AI budget ledger (cost is tallied here).
Chart history: full packets are not logged, so M1/M5/M15 bars come from a public SPY
1m/5m/15m download (replay-data/yahoo-*.json, matches Webull bars to the cent; volumes differ a little).

Usage (V12 folder, venv python):
  python ai_exit_replay.py --dry                      build packets only, no AI, no cost
  python ai_exit_replay.py --variant evidence --trades 2026-11-18T09:47 --max-dollars 1
  python ai_exit_replay.py --variant base --at 2026-11-18T09:50:33 --repeat 3
  python ai_exit_replay.py --variant objective --fast --trades 2026-11-18T09:47   (V12.2 fast schedule; SPY implied between real captures)
"""
import bisect, copy, json, sys, time, os
from datetime import datetime
from pathlib import Path
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from v11_rules import ET
import v11_ai_features as F
from v11_indicators import session_metrics
from v113_evidence import describe, lane_evidence
import v12_exit_evidence as X

DATA = ROOT / 'webull_v12_data'


def T(t, fmt='%H:%M:%S'):
    return datetime.fromtimestamp(t, ET).strftime(fmt)


def yahoo(path, seconds):
    r = json.load(open(path))['chart']['result'][0]; q = r['indicators']['quote'][0]; out = []
    for i, ts in enumerate(r['timestamp']):
        vals = [q[k][i] for k in ('open', 'high', 'low', 'close', 'volume')]
        if None in vals:
            continue
        d = datetime.fromtimestamp(ts, ET); m = d.hour * 60 + d.minute
        if not 570 <= m < F.session(ts)['close_minute'] or (m - 570) * 60 % seconds:
            continue
        o, h, l, c, v = (round(x, 4) for x in vals)
        h = max(h, o, c); l = min(l, o, c)
        out.append({'ts': float(ts), 'open': o, 'high': h, 'low': l, 'close': c, 'volume': float(v)})
    return out


class Day:
    def __init__(self, day, yh):
        self.day = day
        self.events = [json.loads(l) for l in open(DATA / ('events-%s.jsonl' % day), encoding='utf-8')]
        self.oq = {}
        for r in self.events:
            if r.get('event') == 'option_quotes':
                for q in r.get('quotes') or []:
                    if q.get('bid') is not None:
                        self.oq.setdefault(q['symbol'], []).append(q)
        for k in self.oq:
            self.oq[k].sort(key=lambda q: q.get('received') or 0)
        d0 = datetime.fromisoformat(day + 'T00:00:00').replace(tzinfo=ET).timestamp()
        self.hist = {}
        for label, sec in (('M1', 60), ('M5', 300), ('M15', 900)):
            self.hist[label] = [{**b, 'end': b['ts'] + sec, 'received': b['ts'] + sec, 'complete': True, 'period': 'RTH'}
                                for b in yh[label] if b['ts'] < d0]
        self.today = [b for b in yh['M1'] if d0 <= b['ts'] < d0 + 86400]
        tv = tvv = 0.0
        for b in self.today:
            tv += b['volume']; tvv += (b['high'] + b['low'] + b['close']) / 3 * b['volume']; b['vwap'] = tvv / tv if tv else None
        self.trades = []; buys = {}
        for r in self.events:
            if r.get('event') == 'buy':
                buys[r['buy_id']] = r
            elif r.get('event') == 'sell' and r.get('buy_id') in buys:
                self.trades.append((buys.pop(r['buy_id']), r))
        self.reviews = [r for r in self.events if r.get('event') == 'ai_request_summary']
        self.decisions = {r.get('snapshot_id'): r for r in self.events if r.get('event') == 'ai_decision'}
        self.results = {r.get('snapshot_id'): r for r in self.events if r.get('event') == 'ai_api_result'}

    def quote(self, sym, t):
        qs = self.oq.get(sym, []); keys = [q.get('received') or 0 for q in qs]
        i = bisect.bisect_right(keys, t) - 1
        return dict(qs[i]) if i >= 0 else None

    def bid_after(self, sym, t):
        for q in self.oq.get(sym, []):
            if (q.get('received') or 0) >= t:
                return q['bid'], q['received']
        return None

    def context(self, t):
        current = [dict(b) for b in self.today if b['ts'] + 64 <= t]   # Webull's final bar lands ~3-4 s after :00
        ctx = F.context(self.hist, current, t, t)
        return ctx, current


def build_packet(day, buy, review, pos_state, variant, seq):
    t = review['captured_at']
    ctx, current = day.context(t)
    spy = {'symbol': 'SPY', 'bid': review['spy_bid'], 'ask': review['spy_ask'], 'ts': t - .2, 'received': t - .1, 'source': 'replay'}
    q = day.quote(buy['symbol'], t)
    if q:
        q.update(ts=t - .5, received=t - .4, delay=0)
    p = {k: v for k, v in buy.items() if k not in ('event', 'recorded_at', 'time', 'lane')}
    p.update(time=buy['observed_at'], **pos_state)
    lane = {'position': p, 'quote': q}
    lanes = {'0DTE': {'position': copy.deepcopy(p), 'pending': False, 'last_exit': None,
                      'recent_trades': [], 'quote': copy.deepcopy(q)},
             'NEXT': {'position': None, 'pending': False, 'last_exit': None, 'recent_trades': [], 'quote': None}}
    packet = {'policy': 'V11-AI-PAPER-4', 'snapshot_id': 'replay:%d' % seq, 'seq': seq, 'captured_at': t, 'epoch': 'replay',
              'signature': {}, 'spy': spy, 'candidates': {}, 'context': ctx, 'session': F.session(t),
              'vwap': session_metrics(current, t, t), 'account': {}, 'lanes': lanes}
    packet['market_evidence'] = describe(ctx)
    packet['review_trigger'] = review.get('trigger') or 'Position heartbeat (15s)'
    ev = lane_evidence({'position': p}, q, spy, t)
    if variant in ('evidence', 'objective'):
        ev['exit_evidence'] = X.exit_evidence(p, ctx, spy, q, t, objective=(variant == 'objective'))
    lanes['0DTE']['management_evidence'] = ev
    lanes['NEXT']['management_evidence'] = lane_evidence({}, None, spy, t)
    packet['evidence_hash'] = F.digest(packet)
    return packet


def held_reviews(day, buy, sell):
    out = []
    for r in day.reviews:
        if buy['observed_at'] < r['captured_at'] < sell['time'] and (r['lanes'].get('0DTE') or {}).get('symbol') == buy['symbol']:
            out.append(r)
    return out


def ask_ai(packet, cfg, dry):
    if dry:
        return {'ok': True, 'decision': {'decisions': [{'lane': '0DTE', 'action': 'HOLD', 'reason': 'dry', 'stop_spy': 0}]},
                'latency_seconds': 0, 'usage': None}
    from v11_ai_client import infer
    return infer(packet, cfg['key'], cfg['model'], budget_root=None)


def cost(usage):
    from v11_ai_budget import estimate, PRICING
    e = estimate(usage, PRICING) if usage else None
    return (e or {}).get('charged_micro', 0) / 1e6 if e else 0.0


def replay_trade(day, buy, sell, variant, cfg, dry, budget, log, stride=1, from_gain=None):
    sym, entry = buy['symbol'], buy['entry']
    sign = 1 if buy['side'] == 'CALL' else -1
    state = {'stop_spy': buy['stop_spy'], 'ai_reason': buy.get('ai_reason', ''), 'ai_review_at': buy.get('ai_review_at'),
             'peak_bid': 0.0, 'mx_best_spy': None, 'mx_best_at': None}
    revs = held_reviews(day, buy, sell)
    peak = 0.0; i = 0; asked = 0
    for k, r in enumerate(revs):
        t = r['captured_at']
        for q in day.oq.get(sym, []):
            if buy['observed_at'] <= (q.get('received') or 0) <= t:
                peak = max(peak, q['bid'])
        state['peak_bid'] = peak
        X.track(state | {'side': buy['side']}, 0, t)
        mid = (r['spy_bid'] + r['spy_ask']) / 2
        # best SPY since entry from completed bars + this capture (live code tracks every tick)
        best = state.get('mx_best_spy')
        for b in day.today:
            if b['ts'] + 60 > buy['observed_at'] and b['ts'] + 64 <= t:
                x = b['high'] if sign > 0 else b['low']
                if best is None or sign * (x - best) > 0: best, state['mx_best_at'] = x, b['ts'] + 30
        if best is None or sign * (mid - best) > 0: best, state['mx_best_at'] = mid, t
        state['mx_best_spy'] = best
        # structure stop breach between reviews (variant's own stop)
        if sign * (mid - state['stop_spy']) <= 0:
            f = day.bid_after(sym, t + 2)
            return {'how': 'structure stop', 't': t, 'exit': f[0] if f else sell['exit'], 'asked': asked}
        if from_gain is not None and peak < entry * (1 + from_gain):
            continue
        if stride > 1 and (k % stride):
            continue
        if budget['spent'] >= budget['max']:
            log('  budget cap reached; stopping'); break
        i += 1
        packet = build_packet(day, buy, r, dict(state), variant, i)
        res = ask_ai(packet, cfg, dry); asked += 1
        c = cost(res.get('usage')); budget['spent'] += c; budget['calls'] += 1
        if not res.get('ok'):
            log('  %s %-9s FAILED %s' % (T(t), variant, res.get('error'))); continue
        d = res['decision']['decisions'][0]
        actual = (day.decisions.get(r['snapshot_id'], {}).get('decision') or {}).get('decisions', [{}])[0]
        q = day.quote(sym, t)
        log('  %s SPY %.2f bid %.2f peak %.2f | actual %-7s | %-8s %-7s %s  ($%.3f, %.1fs)' % (
            T(t), mid, q['bid'] if q else 0, peak, actual.get('action', '?'), variant, d['action'], d['reason'][:90], c, res.get('latency_seconds') or 0))
        if d['action'] == 'TIGHTEN' and sign * (d['stop_spy'] - state['stop_spy']) > 0:
            state['stop_spy'] = d['stop_spy']
        state['ai_reason'] = d['reason']; state['ai_review_at'] = t
        if d['action'] == 'EXIT':
            lat = res.get('latency_seconds') or 5.0
            f = day.bid_after(sym, t + lat + 2)
            return {'how': 'AI EXIT', 't': t, 'exit': f[0] if f else sell['exit'], 'asked': asked}
    return {'how': 'actual (%s)' % sell.get('reason', '')[:40], 't': sell['time'], 'exit': sell['exit'], 'asked': asked}


def implied_reviews(day, buy, sell):
    """Every held-option quote (~2 s) as a possible review moment, with SPY implied between the
    real review captures (delta 0.5) and clamped to that minute's real M1 high/low."""
    sym = buy['symbol']; sign = 1 if buy['side'] == 'CALL' else -1
    anchors = sorted((r['captured_at'], (r['spy_bid'] + r['spy_ask']) / 2) for r in day.reviews
                     if buy['observed_at'] - 30 < r['captured_at'] < sell['time'] + 30)
    bymin = {int(b['ts']): b for b in day.today}
    out = []
    for q in day.oq.get(sym, []):
        t = q.get('received') or 0
        if not buy['observed_at'] < t < sell['time'] or not anchors:
            continue
        i = max(0, bisect.bisect_right([a[0] for a in anchors], t) - 1)
        ta, ma = anchors[i]
        qa = day.quote(sym, ta) or q
        m = ma + (q['bid'] - qa['bid']) / (0.5 * sign)
        bar = bymin.get(int(t // 60 * 60))
        if bar:
            m = min(max(m, bar['low']), bar['high'])
        out.append({'captured_at': t, 'spy_bid': round(m - .01, 2), 'spy_ask': round(m + .01, 2), 'snapshot_id': None, 'bid': q['bid']})
    return out


def replay_trade_fast(day, buy, sell, variant, cfg, dry, budget, log, heartbeat=10.0, min_gap=5.0):
    """Like replay_trade, but reviews follow the V12.2 fast schedule: while the option is in profit,
    a 10 s heartbeat and momentum-turn wake-ups (>= 5 s apart, one request in flight); otherwise 15 s."""
    sym, entry = buy['symbol'], buy['entry']; sign = 1 if buy['side'] == 'CALL' else -1
    state = {'stop_spy': buy['stop_spy'], 'ai_reason': buy.get('ai_reason', ''), 'ai_review_at': buy.get('ai_review_at'),
             'peak_bid': 0.0, 'mx_best_spy': None, 'mx_best_at': None}
    pos = {'side': buy['side'], 'entry': entry, 'time': buy['observed_at']}
    seen = {}; last_call = buy['observed_at'] - 100; busy_until = 0; peak = 0.0; asked = 0; n = 0
    for r in implied_reviews(day, buy, sell):
        t = r['captured_at']; mid = (r['spy_bid'] + r['spy_ask']) / 2
        peak = max(peak, r['bid']); state['peak_bid'] = peak
        X.track(pos, mid, t)
        for b in day.today:          # completed bar extremes also count toward the best
            if b['ts'] + 60 > buy['observed_at'] and b['ts'] + 64 <= t:
                x = b['high'] if sign > 0 else b['low']
                if sign * (x - pos['mx_best_spy']) > 0: pos['mx_best_spy'], pos['mx_best_at'] = x, b['ts'] + 30
        state['mx_best_spy'], state['mx_best_at'] = pos['mx_best_spy'], pos['mx_best_at']
        if sign * (mid - state['stop_spy']) <= 0:
            f = day.bid_after(sym, t + 2)
            return {'how': 'structure stop', 't': t, 'exit': f[0] if f else sell['exit'], 'asked': asked}
        if t < busy_until:
            continue
        fast = r['bid'] > entry
        gap = min_gap if fast else 15.0
        if t - last_call < gap:
            continue
        ctx, _ = day.context(t)
        why = X.momentum_turn(dict(pos), ctx, mid, t, seen) if fast else None
        if not why and t - last_call < (heartbeat if fast else 15.0):
            continue
        if budget['spent'] >= budget['max']:
            log('  budget cap reached; stopping'); break
        n += 1
        rv = dict(r, trigger=why or 'Position heartbeat (%ds)' % (heartbeat if fast else 15))
        packet = build_packet(day, buy, rv, dict(state), variant, n)
        res = ask_ai(packet, cfg, dry); asked += 1
        c = cost(res.get('usage')); budget['spent'] += c; budget['calls'] += 1
        lat = res.get('latency_seconds') or 5.0
        last_call = t; busy_until = t + lat
        if not res.get('ok'):
            log('  %s FAILED %s' % (T(t), res.get('error'))); continue
        d = res['decision']['decisions'][0]
        log('  %s SPY~%.2f bid %.2f peak %.2f | %-46s | %-7s %s ($%.3f, %.1fs)' % (
            T(t), mid, r['bid'], peak, rv['trigger'][:46], d['action'], d['reason'][:80], c, lat))
        if d['action'] == 'TIGHTEN' and sign * (d['stop_spy'] - state['stop_spy']) > 0:
            state['stop_spy'] = d['stop_spy']
        state['ai_reason'] = d['reason']; state['ai_review_at'] = t
        if d['action'] == 'EXIT':
            f = day.bid_after(sym, t + lat + 2)
            return {'how': 'AI EXIT', 't': t, 'exit': f[0] if f else sell['exit'], 'asked': asked}
    return {'how': 'actual (%s)' % sell.get('reason', '')[:40], 't': sell['time'], 'exit': sell['exit'], 'asked': asked}


def main(argv):
    def arg(name, default=None):
        return argv[argv.index(name) + 1] if name in argv else default
    dry = '--dry' in argv; variant = arg('--variant', 'evidence')
    budget = {'max': float(arg('--max-dollars', '1.0')), 'spent': 0.0, 'calls': 0}
    cfg = None
    if not dry:
        from v11_ai_config import load
        cfg, status = load(ROOT)
        if not cfg:
            print('AI not available:', status); return 2
    yh = {k: yahoo(ROOT / 'replay-data' / ('yahoo-%s.json' % s), sec) for k, s, sec in (('M1', '1m', 60), ('M5', '5m', 300), ('M15', '15m', 900))}
    want = (arg('--trades') or '').split(',') if arg('--trades') else None
    days = sorted({w[:10] for w in want}) if want else ['2026-11-16', '2026-11-17', '2026-11-18']
    out = []
    for dname in days:
        day = Day(dname, yh)
        for buy, sell in day.trades:
            tag = dname + 'T' + T(buy['observed_at'], '%H:%M')
            if want and tag not in want:
                continue
            if '--at' in argv:
                continue
            print('%s %s %s entry %.2f actual exit %.2f (%+.0f) %s' % (tag, buy['symbol'], buy['side'], buy['entry'], sell['exit'],
                  (sell['exit'] - buy['entry']) * 100, sell.get('reason', '')[:50]))
            if '--fast' in argv:
                res = replay_trade_fast(day, buy, sell, variant, cfg, dry, budget, print)
            else:
                res = replay_trade(day, buy, sell, variant, cfg, dry, budget, print, int(arg('--stride', '1')),
                                   float(arg('--from-gain')) if arg('--from-gain') else None)
            pl = (res['exit'] - buy['entry']) * 100
            print('  => %s at %s exit %.2f P/L %+.0f (actual %+.0f); %d AI calls' % (res['how'], T(res['t']), res['exit'], pl,
                  (sell['exit'] - buy['entry']) * 100, res['asked']))
            out.append((tag, pl, (sell['exit'] - buy['entry']) * 100))
        if '--at' in argv:
            at = arg('--at'); n = int(arg('--repeat', '1'))
            for buy, sell in day.trades:
                for r in held_reviews(day, buy, sell):
                    if dname + 'T' + T(r['captured_at']) == at:
                        st = {'stop_spy': buy['stop_spy'], 'ai_reason': buy.get('ai_reason', ''), 'ai_review_at': buy.get('ai_review_at')}
                        # actual state at that review: last applied stop/reason before it
                        for e in day.events:
                            if e.get('event') == 'ai_decision' and buy['observed_at'] < e['time'] < r['captured_at']:
                                d0 = ((e.get('decision') or {}).get('decisions') or [{}])[0]
                                if d0.get('symbol') == buy['symbol']:
                                    st['ai_reason'] = d0.get('reason', st['ai_reason'])
                                    if d0.get('action') == 'TIGHTEN': st['stop_spy'] = d0['stop_spy']
                        peak = max([q['bid'] for q in day.oq.get(buy['symbol'], []) if buy['observed_at'] <= (q.get('received') or 0) <= r['captured_at']] or [0])
                        sign = 1 if buy['side'] == 'CALL' else -1
                        best = None
                        for b in day.today:
                            if b['ts'] + 60 > buy['observed_at'] and b['ts'] + 64 <= r['captured_at']:
                                x = b['high'] if sign > 0 else b['low']
                                if best is None or sign * (x - best) > 0: best = x
                        st.update(peak_bid=peak, mx_best_spy=best, mx_best_at=None)
                        actual = (day.decisions.get(r['snapshot_id'], {}).get('decision') or {}).get('decisions', [{}])[0]
                        for j in range(n):
                            for v in (variant.split('+')):
                                pk = build_packet(day, buy, r, dict(st), v, 900 + j)
                                if dry and j == 0:
                                    print(json.dumps(pk['lanes']['0DTE']['management_evidence'], indent=1)[:3000])
                                res = ask_ai(pk, cfg, dry); c = cost(res.get('usage')); budget['spent'] += c; budget['calls'] += 1
                                d = res['decision']['decisions'][0] if res.get('ok') else {'action': 'FAILED', 'reason': str(res.get('error'))}
                                print('%s run %d actual %-6s | %-8s %-7s %s ($%.3f)' % (at, j + 1, actual.get('action'), v, d['action'], d['reason'][:100], c))
    if out:
        print('TOTAL replay %+.0f vs actual %+.0f' % (sum(x[1] for x in out), sum(x[2] for x in out)))
    print('AI calls %d, estimated cost $%.3f' % (budget['calls'], budget['spent']))


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]) or 0)
