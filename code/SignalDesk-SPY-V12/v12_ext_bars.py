"""Display-only extended-hours SPY 1-minute bars (2026-11-25, HNI-15).

Premarket 07:30-09:30 ET and after-hours 16:00-18:00 ET for the dashboard charts only.
These bars are NEVER merged into the RTH bar series, VWAP, bands, signals, gate-v1, the AI
packet or any strategy code: the trader publishes them only as view['ext_bars'].
"""
from datetime import datetime
from v11_rules import ET
from v11_indicators import finite, timestamp

WINDOWS = {'pre': (450, 570), 'post': (960, 1080)}      # ET minutes [start, end)
EXT_SESSIONS = {'pre': 'PRE', 'post': 'ATH'}            # Webull trading_sessions values
MAX_CATCHUP_TRIES = 3


def _minute(now):
    d = datetime.fromtimestamp(now, ET)
    return d, d.hour * 60 + d.minute


def ext_need(now, loaded, tries=None):
    """Which window to (re)fetch now, or None. Live windows refresh every minute (plus one
    minute after the window to pick up its last bar); after a window, load it once (restart)."""
    d, m = _minute(now)
    if d.weekday() >= 5:
        return None
    tries = tries if tries is not None else {}
    # a finished window not loaded yet (desk restarted later in the day) first: one request
    for name, (a, b) in WINDOWS.items():
        if m > b and name not in loaded and tries.get(name, 0) < MAX_CATCHUP_TRIES:
            tries[name] = tries.get(name, 0) + 1
            return name
    for name, (a, b) in WINDOWS.items():
        if a <= m <= b:
            return name
    return None


def parse_ext(payload, received, window):
    """Completed bars of today's `window` from a Webull batch history response."""
    groups = payload.get('result') if isinstance(payload, dict) else None
    if not isinstance(groups, list):
        raise ValueError('History response unavailable')
    matches = [g for g in groups if isinstance(g, dict) and g.get('symbol') == 'SPY']
    if len(matches) != 1 or not isinstance(matches[0].get('result'), list):
        raise ValueError('SPY history missing')
    a, b = WINDOWS[window]
    day = datetime.fromtimestamp(received, ET).date()
    out = {}
    for r in matches[0]['result']:
        try:
            ts = timestamp(r['time'])
            dt = datetime.fromtimestamp(ts, ET)
            m = dt.hour * 60 + dt.minute
            if dt.date() != day or not a <= m < b or ts + 60 > received or ts % 60:
                continue
            bar = {'ts': ts, **{k: finite(r[k]) for k in ('open', 'high', 'low', 'close', 'volume')}}
        except (KeyError, TypeError, ValueError):
            continue
        if not 0 < bar['low'] <= min(bar['open'], bar['close']) <= max(bar['open'], bar['close']) <= bar['high']:
            continue
        bar['ext'] = window
        out[ts] = bar
    return sorted(out.values(), key=lambda x: x['ts'])


def ext_view(ext, now):
    """Today's display bars only; no vwap/band keys so the chart never draws them for ext bars."""
    ext = ext or {}
    day = datetime.fromtimestamp(now, ET).date()
    res = {}
    for name in WINDOWS:
        rows = []
        for bar in ext.get(name) or []:
            if datetime.fromtimestamp(bar['ts'], ET).date() == day:
                rows.append({k: bar[k] for k in ('ts', 'open', 'high', 'low', 'close', 'volume') if k in bar})
                rows[-1]['ext'] = name
        res[name] = rows
    return res
