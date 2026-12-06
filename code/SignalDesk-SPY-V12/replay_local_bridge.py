"""Replay the local decision bridge over a logged day with REAL local Ollama (read-only, no orders).
Usage: python replay_local_bridge.py 2026-11-19"""
import datetime as dt, json, os, sys, time, socket
import v12_local_ai as LA
from v11_ai_policy import validate
sockets = []
_real = socket.create_connection
def _spy(addr, *a, **k): sockets.append(addr); return _real(addr, *a, **k)
socket.create_connection = _spy

def load(path):
    bars = {}
    if os.path.exists(path):
        for line in open(path, encoding='utf-8', errors='replace'):
            if '"SPY_bars"' not in line: continue
            try: e = json.loads(line)
            except Exception: continue
            for b in e.get('bars', []): bars[b['ts']] = b
    return [bars[k] for k in sorted(bars)]

def main(day):
    D = dt.date.fromisoformat(day); data = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'webull_v12_data')
    allb = [b for b in load(os.path.join(data, 'events-%s.jsonl' % day)) if dt.datetime.fromtimestamp(b['ts']).date() == D]
    warm = []
    for i in range(1, 6):
        warm = load(os.path.join(data, 'events-%s.jsonl' % (D - dt.timedelta(days=i))))
        if warm: warm = warm[-120:]; break
    rth = [b for b in allb if 570 <= dt.datetime.fromtimestamp(b['ts']).hour * 60 + dt.datetime.fromtimestamp(b['ts']).minute < 960]
    out = open(os.path.join(data, 'replay-local-bridge-%s.jsonl' % day), 'w', encoding='utf-8')
    stats = {'minutes': 0, 'gate_pass': 0, 'model_calls': 0, 'enter': 0, 'invalid': 0, 'errors': 0, 'lat': []}
    for i in range(15, len(rth) - 1):
        hist = rth[:i]; price = rth[i]['open']; t = rth[i]['ts'] + 10
        frame = [dict(b) for b in (warm + hist)][-90:]
        levels = {}
        for b in hist[-20:]:
            for k in ('low', 'high'): levels['M1:%d:%s' % (b['ts'], k)] = {'price': b[k], 'kind': k, 'known_at': t, 'bar_start': b['ts']}
        levels['session:low'] = {'price': min(b['low'] for b in hist), 'kind': 'low', 'known_at': t, 'bar_start': hist[-1]['ts']}
        levels['session:high'] = {'price': max(b['high'] for b in hist), 'kind': 'high', 'known_at': t, 'bar_start': hist[-1]['ts']}
        k = round(price)
        cands = {}
        for side in ('CALL', 'PUT'):
            for s in (k - 1, k, k + 1):
                sym = 'SPY%s%s%08d' % (D.strftime('%y%m%d'), side[0], s * 1000)
                cands[sym] = {'lane': '0DTE', 'contract': {'symbol': sym, 'option_type': side, 'strike_price': str(s)}, 'quote': {'bid': 1.0, 'ask': 1.02}}
        pk = {'snapshot_id': 'replay:%d' % i, 'spy': {'bid': price - .01, 'ask': price + .01}, 'session': {'day': day},
              'vwap': {'value': hist[-1].get('vwap')}, 'context': {'frames': {'M1': {'bars': frame}}, 'levels': levels},
              'candidates': cands, 'lanes': {n: {'position': None, 'pending': False} for n in ('0DTE', 'NEXT')}}
        t0 = time.time()
        now_fn = lambda: t
        try:
            dec, meta = LA.decide(pk, now=now_fn); validate(dec, pk); err = None
        except Exception as ex:
            dec, meta, err = None, {}, type(ex).__name__ + ': ' + str(ex)[:80]
        stats['minutes'] += 1
        if meta.get('gate_side') or (meta.get('gate') or {}).get('ac') and 'gate-v1' not in meta.get('why', ''): stats['gate_pass'] += 1
        if 'latency' in meta: stats['model_calls'] += 1; stats['lat'].append(meta['latency'])
        if err: stats['errors' if 'Valid' not in err else 'invalid'] += 1
        a = dec['decisions'][0]['action'] if dec else 'ERR'
        fwd = [b['close'] for b in rth[i:i + 15]]
        rec = {'time': dt.datetime.fromtimestamp(t).strftime('%H:%M:%S'), 'spy': price, 'action': a, 'why': meta.get('why'), 'err': err,
               'model': (meta.get('model_out') or {}).get('action'), 'conf': (meta.get('model_out') or {}).get('confidence'),
               'lat': meta.get('latency'), 'fwd15_max': round(max(fwd) - price, 2), 'fwd15_min': round(min(fwd) - price, 2)}
        if a == 'ENTER':
            stats['enter'] += 1; r = dec['decisions'][0]; rec.update(symbol=r['symbol'], stop=r['stop_spy'], zone=[r['entry_low'], r['entry_high']])
        out.write(json.dumps(rec) + '\n'); out.flush()
    lat = stats.pop('lat'); stats['lat_avg'] = round(sum(lat) / len(lat), 2) if lat else None; stats['lat_max'] = max(lat) if lat else None
    stats['sockets'] = sorted(set(map(str, sockets)))
    print(json.dumps(stats)); out.write(json.dumps({'summary': stats}) + '\n'); out.close()

if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else (dt.date.today() - dt.timedelta(days=1)).isoformat())
