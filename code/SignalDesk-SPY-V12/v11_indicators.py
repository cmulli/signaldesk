"""Completed one-minute SPY bars, session VWAP, and price-structure signals."""
import math
from datetime import datetime
from v11_rules import ET


def finite(value):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError('Nonfinite market data')
    return value


def timestamp(value):
    try:
        number = finite(value)
        return number / 1000 if number > 100000000000 else number
    except (TypeError, ValueError):
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise ValueError('Bar timestamp must identify its timezone')
        return parsed.timestamp()


def parse_bars(payload, now):
    """Accept the documented batch response; never combine symbols."""
    groups = payload.get('result') if isinstance(payload, dict) else None
    if not isinstance(groups, list):
        raise ValueError('Unrecognized historical bars response')
    matches = [g for g in groups if isinstance(g, dict) and g.get('symbol') == 'SPY']
    if len(matches) != 1 or not isinstance(matches[0].get('result'), list):
        raise ValueError('Missing SPY bar series')
    day = datetime.fromtimestamp(now, ET).date()
    found = {}
    for row in matches[0]['result']:
        ts = timestamp(row['time'])
        dt = datetime.fromtimestamp(ts, ET)
        if dt.date() != day or not 570 <= dt.hour * 60 + dt.minute < 960:
            continue
        if ts + 60 > now:
            continue  # A currently forming bar is never a signal.
        if abs(ts % 60) > .01:
            raise ValueError('Unaligned one-minute bar timestamp')
        b = {'ts': ts, **{k: finite(row[k]) for k in ('open', 'high', 'low', 'close', 'volume')}}
        if not (0 < b['low'] <= min(b['open'], b['close']) <=
                max(b['open'], b['close']) <= b['high'] and b['volume'] >= 0):
            raise ValueError('Invalid OHLCV bar')
        found[ts] = b
    bars = sorted(found.values(), key=lambda b: b['ts'])
    total_volume = total_value = 0.0
    for b in bars:
        total_volume += b['volume']
        total_value += (b['high'] + b['low'] + b['close']) / 3 * b['volume']
        b['vwap'] = total_value / total_volume if total_volume else None
    return bars


def session_metrics(bars, received, now):
    day = datetime.fromtimestamp(now, ET)
    opening = day.replace(hour=9, minute=30, second=0, microsecond=0).timestamp()
    valid = bool(bars and bars[0]['ts'] == opening and
                 all(bars[i]['ts'] - bars[i-1]['ts'] == 60 for i in range(1, len(bars))) and
                 bars[-1]['vwap'] is not None and bars[-1]['ts'] + 60 <= now and
                 0 <= now - received <= 30 and now - bars[-1]['ts'] <= 145)
    return {'ready': valid, 'value': bars[-1].get('vwap') if valid else None,
            'bars': len(bars), 'last_bar': bars[-1]['ts'] if bars else 0,
            'received': received, 'method': 'Session HLC3 x volume / volume; completed 1m bars',
            'status': 'Current' if valid else 'Waiting for complete, current session bars'}


def vwap_bands(bars, multipliers=(1, 2)):
    """TradingView volume-weighted standard-deviation bands around session VWAP.

    Source is hlc3, anchored at the start of the supplied session bars, with
    stdev = sqrt(sum(vol * typ^2)/sum(vol) - vwap^2). Display and logging only;
    this does not modify the input bars or any strategy field.
    """
    sum_v = sum_pv = sum_p2v = 0.0
    out = []
    for bar in bars:
        typ = (bar['high'] + bar['low'] + bar['close']) / 3.0
        vol = float(bar.get('volume') or 0.0)
        sum_v += vol
        sum_pv += typ * vol
        sum_p2v += typ * typ * vol
        row = {'ts': bar['ts'], 'vwap': None, 'stdev': None}
        for multiplier in multipliers:
            row['upper_%d' % multiplier] = None
            row['lower_%d' % multiplier] = None
        if sum_v > 0:
            vwap = sum_pv / sum_v
            variance = max(sum_p2v / sum_v - vwap * vwap, 0.0)
            stdev = math.sqrt(variance)
            row['vwap'] = vwap
            row['stdev'] = stdev
            for multiplier in multipliers:
                row['upper_%d' % multiplier] = vwap + multiplier * stdev
                row['lower_%d' % multiplier] = vwap - multiplier * stdev
        out.append(row)
    return out


def session_close_price(bars, now):
    """Regular-session close: the 15:59 ET bar, only after 16:00 ET."""
    day = datetime.fromtimestamp(now, ET)
    if day.hour * 60 + day.minute < 960:
        return None
    target = day.replace(hour=15, minute=59, second=0, microsecond=0).timestamp()
    for bar in bars:
        if abs(bar['ts'] - target) <= 0.5 and bar.get('close') is not None:
            return bar['close']
    return None


def current_structure_bars(bars, received, now):
    """Exit structure needs recent consecutive bars, not a complete VWAP session."""
    recent = bars[-3:]
    return bool(len(recent) == 3 and 0 <= now-received <= 30 and
                60 <= now-recent[-1]['ts'] <= 145 and
                all(recent[i]['ts']-recent[i-1]['ts'] == 60 for i in (1, 2)) and
                datetime.fromtimestamp(recent[-1]['ts'], ET).date() == datetime.fromtimestamp(now, ET).date())


def range_complete(opening):
    first, last = opening.get('first'), opening.get('last')
    if first is None or last is None:
        return False
    a, z = datetime.fromtimestamp(first, ET), datetime.fromtimestamp(last, ET)
    return (a.hour == 9 and a.minute == 30 and a.second <= 15 and
            z.hour == 9 and z.minute == 44 and z.second >= 45 and a.date() == z.date() and
            set(opening.get('minutes', [])) == set(range(570, 585)) and
            opening.get('max_gap', 999) <= 15 and opening.get('high') is not None and
            opening.get('low') is not None)


def opening_range_from_bars(bars, now):
    day = datetime.fromtimestamp(now, ET)
    start = day.replace(hour=9, minute=30, second=0, microsecond=0).timestamp()
    first = [b for b in bars if start <= b['ts'] < start + 900]
    if now < start + 900 or len(first) != 15 or [b['ts'] for b in first] != [start + 60*i for i in range(15)]:
        return None
    return {'high': max(b['high'] for b in first), 'low': min(b['low'] for b in first),
            'first': start, 'last': start + 899, 'max_gap': 0,
            'minutes': list(range(570, 585)), 'source': 'Completed Webull 1m bars'}


def continuation_pattern(bars, opening=None, high_allowance=.05):
    """VWAP-aligned pullback; resume beyond the preceding ten-bar extreme.

    The morning range is deliberately unused. Only completed, consecutive bars
    are accepted. A new pullback ID plus a fresh local extreme prevents entry
    merely because a weak bounce rolls over below an older low.
    """
    for count in (1, 2, 3, 4, 5):
        if len(bars) < count + 10:
            continue
        trend, pull = bars[-count-3:-count], bars[-count:]
        recent = bars[-count-10:]
        if any(b['ts']-a['ts'] != 60 for a,b in zip(recent,recent[1:])):
            continue
        if datetime.fromtimestamp(trend[0]['ts'], ET).hour * 60 + datetime.fromtimestamp(trend[0]['ts'], ET).minute < 585:
            continue
        if any(b.get('vwap') is None for b in trend + pull):
            continue
        up = (all(b['close'] > b['vwap'] for b in trend + pull)
              and trend[-1]['close'] > trend[0]['close']
              and trend[-1]['high'] >= max(b['high'] for b in trend)
              and pull[0]['close'] < trend[-1]['close']
              and pull[-1]['close'] < trend[-1]['close']
              and min(b['low'] for b in pull) > min(b['low'] for b in trend)
              and max(b['high'] for b in pull) <= trend[-1]['high'] + high_allowance)
        down = (all(b['close'] < b['vwap'] for b in trend + pull)
                and trend[-1]['close'] < trend[0]['close']
                and trend[-1]['low'] <= min(b['low'] for b in trend)
                and pull[0]['close'] > trend[-1]['close']
                and pull[-1]['close'] > trend[-1]['close']
                and max(b['high'] for b in pull) < max(b['high'] for b in trend)
                and min(b['low'] for b in pull) >= trend[-1]['low'] - high_allowance)
        if not (up or down):
            continue
        side = 'CALL' if up else 'PUT'
        return {'id': side + ':' + str(int(pull[0]['ts'])), 'side': side,
                'level': max(b['high'] for b in recent) if up else min(b['low'] for b in recent),
                'stop_spy': min(b['low'] for b in pull) - .05 if up else max(b['high'] for b in pull) + .05,
                'pullback_start': pull[0]['ts'], 'last_bar': pull[-1]['ts'], 'bars': count,
                'trend_boundary': min(b['low'] for b in trend) if up else max(b['high'] for b in trend)}
    return None


def chart_reversal(position, bars):
    """Trail confirmed higher lows/lower highs; VWAP is deliberately not used."""
    if not bars:
        return False
    side = position['side']
    level = position.get('reversal_level', position['stop_spy'])
    last_checked = position.get('reversal_checked', 0)
    for left, middle, right in zip(bars, bars[1:], bars[2:]):
        if (middle['ts'] < position['time'] or right['ts'] <= last_checked or
                middle['ts']-left['ts'] != 60 or right['ts']-middle['ts'] != 60):
            continue
        if side == 'CALL' and middle['low'] < left['low'] and middle['low'] <= right['low']:
            level = max(level, middle['low'])
        if side == 'PUT' and middle['high'] > left['high'] and middle['high'] >= right['high']:
            level = min(level, middle['high'])
    position['reversal_level'] = level
    last = bars[-1]
    position['reversal_checked'] = last['ts']
    if last['ts'] < position['time'] or last['ts'] <= last_checked:
        return False
    return last['close'] < level if side == 'CALL' else last['close'] > level


def early_reversal_candidate(bars):
    """Research-only higher-low/lower-high structure before a VWAP crossing.

    No caller may route this result to an order. Two confirmed three-bar pivots,
    improving structure, two directional closes and a prior-three-bar break.
    """
    recent = bars[-20:]
    if len(recent) < 8 or any(b.get('vwap') is None for b in recent) or any(
            b['ts']-a['ts'] != 60 for a,b in zip(recent,recent[1:])):
        return None
    last, previous = recent[-1], recent[-2]
    for side, sign in (('CALL',1),('PUT',-1)):
        if sign*(last['close']-last['vwap']) >= 0:
            continue
        before = recent[:-1]
        pivots = [m for l,m,r in zip(before,before[1:],before[2:])
                  if (m['low'] < l['low'] and m['low'] <= r['low'] if sign==1
                      else m['high'] > l['high'] and m['high'] >= r['high'])]
        if len(pivots) < 2:
            continue
        field = 'low' if sign==1 else 'high'
        if sign*(pivots[-1][field]-pivots[-2][field]) <= 0:
            continue
        level = max(b['high'] for b in recent[-4:-1]) if sign==1 else min(b['low'] for b in recent[-4:-1])
        if (sign*(last['close']-level) >= .05-1e-9 and
                sign*(last['close']-previous['close']) > 0 and
                sign*(previous['close']-recent[-3]['close']) > 0):
            return {'id':side+':'+str(int(last['ts'])), 'side':side, 'level':level,
                    'stop_spy':pivots[-1][field]-.05*sign, 'last_bar':last['ts'],
                    'vwap':last['vwap'], 'research_only':True}
    return None


def reversal_pattern(bars):
    """First confirmed structure break after a VWAP side change; no OR input.

    Two closes on the new VWAP side, a confirmed three-bar pivot in the
    preceding ten bars, then a close through the preceding three-bar extreme.
    One signal per VWAP side-change epoch, available for at most three bars.
    All input bars must already be completed; the engine validates freshness.
    """
    if len(bars) < 6:
        return None
    recent = bars[-25:]
    if any(b.get('vwap') is None for b in recent) or any(
            b['ts']-a['ts'] != 60 for a,b in zip(recent,recent[1:])):
        return None
    sign = 1 if recent[-1]['close'] > recent[-1]['vwap'] else -1
    aligned = lambda b: sign*(b['close']-b['vwap']) > 0
    if not all(aligned(b) for b in recent[-2:]):
        return None
    opposite = [i for i,b in enumerate(recent[:-2]) if not aligned(b)]
    if not opposite:
        return None
    cross = opposite[-1]+1
    if len(recent)-1-cross > 15:
        return None
    for j in range(max(3,cross+1),len(recent)):
        trigger = recent[j]
        if not all(aligned(b) for b in recent[j-1:j+1]):
            continue
        before = recent[max(0,j-10):j]
        pivots = [m for l,m,r in zip(before,before[1:],before[2:])
                  if (m['low'] < l['low'] and m['low'] <= r['low'] if sign==1
                      else m['high'] > l['high'] and m['high'] >= r['high'])]
        if not pivots:
            continue
        level = max(b['high'] for b in recent[j-3:j]) if sign==1 else min(b['low'] for b in recent[j-3:j])
        if sign*(trigger['close']-level) < .05-1e-9:
            continue
        # The first structure break owns this epoch; later bars cannot relabel it.
        if len(recent)-1-j > 2:
            return None
        pivot = pivots[-1]
        stop = pivot['low']-.05 if sign==1 else pivot['high']+.05
        if any(sign*(b['close']-stop) <= 0 for b in recent[j:]):
            return None
        side = 'CALL' if sign==1 else 'PUT'
        return dict(id=side+':'+str(int(recent[cross]['ts'])), side=side,
                    level=level, stop_spy=stop, last_bar=trigger['ts'],
                    cross_bar=recent[cross]['ts'], pivot_bar=pivot['ts'])
    return None
