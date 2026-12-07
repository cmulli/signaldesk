"""Offline replay: how many AI calls V12's trigger scheduler would make on a saved
V11.3 day (SPY telemetry quotes + SPY_bars + actual held periods). No network."""
import json, sys, statistics
from datetime import datetime
from v11_rules import ET
from v12_triggers import Scheduler


def load(path):
    quotes, bars, holds = [], {}, []
    open_pos = {}
    with open(path, 'rb') as f:
        for line in f:
            if b'"event": "telemetry"' in line:
                r = json.loads(line)
                if r.get('event') == 'telemetry' and r.get('spy'):
                    quotes.append((r['time'], r['spy']))
            elif b'"event": "SPY_bars"' in line:
                r = json.loads(line)
                for b in r['bars']:
                    bars[b['ts']] = (b['ts'] + 61, b)  # V12 builds bars locally: available at minute end
            elif b'"event": "buy"' in line or b'"event": "sell"' in line:
                r = json.loads(line)
                if r['event'] == 'buy':
                    open_pos[r['lane']] = {'symbol': r['symbol'], 'stop_spy': r.get('stop_spy'), 'start': r['time']}
                elif r['lane'] in open_pos:
                    p = open_pos.pop(r['lane']); holds.append((p['start'], r['time'], p))
    return quotes, bars, holds


def replay(path):
    quotes, bars, holds = load(path)
    s = Scheduler(); calls = []; seen = []
    bar_list = sorted(bars.items())
    bi = 0
    for t, q in quotes:
        dt = datetime.fromtimestamp(t, ET); m = dt.hour * 60 + dt.minute
        if not 570 <= m < 945:
            continue
        while bi < len(bar_list) and bar_list[bi][1][0] <= t:
            seen.append(bar_list[bi][1][1]); bi += 1
        done = [b for b in seen if b['ts'] + 60 <= t]
        if not done:
            continue
        vwap = done[-1].get('vwap')
        m5 = []
        for b in done:
            k = int(b['ts'] // 300) * 300
            if m5 and m5[-1]['ts'] == k:
                x = m5[-1]; x['high'] = max(x['high'], b['high']); x['low'] = min(x['low'], b['low']); x['close'] = b['close']
            else:
                m5.append({'ts': k, 'high': b['high'], 'low': b['low'], 'close': b['close']})
        m5 = [x for x in m5 if x['ts'] + 300 <= t]
        ctx = {'frames': {'M5': {'bars': m5}},
               'levels': {'session:high': {'price': max(b['high'] for b in done)}, 'session:low': {'price': min(b['low'] for b in done)}}}
        first = [b for b in done if b['ts'] < done[0]['ts'] + 900]
        rng = {'high': max(b['high'] for b in first), 'low': min(b['low'] for b in first)} if len(done) >= 15 else None
        held = [h[2] for h in holds if h[0] <= t < h[1]]
        if held:
            r = s.held_reason(t, q, held, {}, ctx)
        else:
            if m >= 900:   # no entries after 15:00
                continue
            r = s.flat_reason(t, q, ctx, vwap, rng)
        if r:
            s.mark_call(t, q, held, {}, r); calls.append((t, r, bool(held)))
    return calls


if __name__ == '__main__':
    cost = float(sys.argv[2]) if len(sys.argv) > 2 else 0.02
    calls = replay(sys.argv[1])
    kinds = {}
    for _, r, h in calls:
        k = ('HELD ' if h else 'FLAT ') + r.split(':')[0].split('(')[0].split(' $')[0].strip()
        kinds[k] = kinds.get(k, 0) + 1
    print(json.dumps({'calls': len(calls), 'held_calls': sum(h for *_, h in calls),
                      'estimated_cost_dollars': round(len(calls) * cost, 2), 'by_reason': kinds}, indent=1))
