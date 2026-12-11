"""Shared READ-ONLY loaders for the 2026-11-25 chop / trend-day replays (HNI-15/17 follow-up).
Reads webull_v12_data/events-YYYY-MM-DD.jsonl only. Never trades, never edits live code."""
import bisect, glob, json, math, os, datetime as dt
HERE = os.path.dirname(os.path.abspath(__file__))
try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo('America/New_York')
except Exception:   # Windows without tzdata: use the desk's bundled zone
    import sys; sys.path.insert(0, HERE)
    from v11_rules import ET
DATA = os.environ.get('SD_DATA') or os.path.join(HERE, 'webull_v12_data')


def et(ts, fmt='%H:%M'):
    return dt.datetime.fromtimestamp(ts, ET).strftime(fmt)


def days():
    out = []
    for f in sorted(glob.glob(os.path.join(DATA, 'events-*.jsonl'))):
        out.append(os.path.basename(f)[7:17])
    return out


def _events(day):
    with open(os.path.join(DATA, 'events-%s.jsonl' % day), encoding='utf-8', errors='replace') as fh:
        for line in fh:
            try:
                yield json.loads(line)
            except ValueError:
                continue


def load_day(day):
    bars, spy, quotes, trades = {}, [], {}, []
    for e in _events(day):
        ev = e.get('event')
        if ev == 'SPY_bars':
            for b in e.get('bars') or []:
                d = dt.datetime.fromtimestamp(b['ts'], ET)
                if d.date().isoformat() == day and 570 <= d.hour * 60 + d.minute < 960:
                    bars[b['ts']] = {k: float(b[k]) for k in ('ts', 'open', 'high', 'low', 'close')} | {'volume': float(b.get('volume') or 0)}
        elif ev == 'telemetry':
            q = e.get('spy') or {}
            if q.get('bid') and q.get('ask'):
                spy.append((e['time'], (q['bid'] + q['ask']) / 2))
        elif ev == 'SPY_rest_quote':
            q = e.get('quote') or e
            if q.get('bid') and q.get('ask'):
                spy.append((e['time'], (q['bid'] + q['ask']) / 2))
        elif ev == 'option_quotes':
            for q in e.get('quotes') or []:
                if q.get('bid') is not None and q.get('ask') is not None:
                    quotes.setdefault(q['symbol'], []).append((q.get('received') or e['time'], float(q['bid']), float(q['ask'])))
        elif ev == 'sell':
            trades.append({'symbol': e['symbol'], 'side': e['side'], 'entry': e['entry'], 'exit': e.get('exit'),
                           'gross': e.get('gross'), 'in': e.get('entry_time') or e.get('observed_at'),
                           'decided': e.get('confirmation_time') or e.get('ai_decision_received_at') or e.get('observed_at'),
                           'out': e.get('exit_time'), 'reason': e.get('exit_reason') or e.get('reason'),
                           'stop_spy': e.get('stop_spy'), 'lane': e.get('lane')})
    b = [bars[k] for k in sorted(bars)]
    # cumulative session VWAP + 1x/2x bands (same math as v11_indicators.vwap_bands)
    sv = spv = sp2 = 0.0
    for x in b:
        typ = (x['high'] + x['low'] + x['close']) / 3; sv += x['volume']; spv += typ * x['volume']; sp2 += typ * typ * x['volume']
        if sv > 0:
            vw = spv / sv; sd = math.sqrt(max(sp2 / sv - vw * vw, 0))
            x.update(vwap=vw, sd=sd, u1=vw + sd, l1=vw - sd, u2=vw + 2 * sd, l2=vw - 2 * sd)
    spy.sort(); 
    for k in quotes: quotes[k].sort()
    trades.sort(key=lambda t: t['in'])
    return {'day': day, 'bars': b, 'spy': spy, 'quotes': quotes, 'trades': trades}


def spy_at(D, t):
    s = D['spy']; i = bisect.bisect_right(s, (t, float('inf'))) - 1
    if i >= 0 and t - s[i][0] <= 90:
        return s[i][1]
    done = [x for x in D['bars'] if x['ts'] + 60 <= t]
    return done[-1]['close'] if done else None


def completed(D, t):
    return [x for x in D['bars'] if x['ts'] + 60 <= t]


def quote_at(D, sym, t, max_age=30):
    q = D['quotes'].get(sym) or []
    i = bisect.bisect_right(q, (t, float('inf'), float('inf'))) - 1
    if i >= 0 and t - q[i][0] <= max_age:
        return q[i]
    return None
