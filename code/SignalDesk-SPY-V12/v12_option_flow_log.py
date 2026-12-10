"""OPTION FLOW LOG (2026-12-08; log only).
LOG ONLY: no API call of its own, no order, AI, engine-state or quote-feed change. option_poll() in SPY_V12_TRADER.py hands over
the raw Webull get_option_snapshot rows it already fetched (volume, imp_vol, delta, gamma, open_interest, deal_amount, ...; the
desk's quote() drops these) right after a poll cycle completes, inside try/except. At most every 30 s this appends one line to
webull_v12_data/option-flow-YYYY-MM-DD.jsonl:
  {"event": "option_flow", "time", "time_et", "spy", "rows": [{symbol, strike_price, volume, imp_vol, delta, gamma,
   open_interest, deal_amount, bid, ask, bid_size, ask_size, quote_time}], "call_volume", "put_volume",
   "put_call_volume_ratio" (None when call volume is 0), "call_premium", "put_premium" (sums of deal_amount), "n"}
Numbers parsed safely (strings -> float, bad -> None). Switch: v12_local_rules.OPTION_FLOW_LOG_ENABLED (missing = on).
"""
import datetime as dt, json, math, os, re, threading

LIVE_REACHABLE = False
INTERVAL_SECONDS = 30
ROW_FIELDS = ('volume', 'imp_vol', 'delta', 'gamma', 'open_interest', 'deal_amount', 'bid', 'ask', 'bid_size', 'ask_size', 'quote_time')
_SYM = re.compile(r'^SPY(\d{6})([CP])(\d{8})$')
_LOCK = threading.Lock()


def num(x):
    """float or None; accepts numeric strings; rejects bools, NaN/inf and junk."""
    if isinstance(x, bool) or x is None: return None
    if isinstance(x, (int, float)): return float(x) if math.isfinite(x) else None
    if isinstance(x, str):
        try:
            v = float(x.strip().replace(',', ''))
            return v if math.isfinite(v) else None
        except ValueError:
            return None
    return None


def side_strike(symbol):
    m = _SYM.match(str(symbol or ''))
    if not m: return None, None
    return ('CALL' if m.group(2) == 'C' else 'PUT'), int(m.group(3)) / 1000.0


def enabled():
    try:
        import v12_local_rules as lr
        return bool(getattr(lr, 'OPTION_FLOW_LOG_ENABLED', True))
    except Exception:
        return True


def build_record(raw_rows, spy, now):
    """Pure. Returns the jsonl record dict. Never raises for bad rows."""
    rows, seen = [], set()
    sums = {'CALL': {'vol': 0.0, 'prem': 0.0}, 'PUT': {'vol': 0.0, 'prem': 0.0}}
    for r in raw_rows or []:
        if not isinstance(r, dict): continue
        sym = r.get('symbol')
        if not isinstance(sym, str) or not sym or sym in seen: continue
        seen.add(sym)
        side, k = side_strike(sym)
        strike = num(r.get('strike_price'))
        out = {'symbol': sym, 'side': side, 'strike_price': strike if strike is not None else k}
        for f in ROW_FIELDS: out[f] = num(r.get(f))
        rows.append(out)
        if side in sums:
            if out['volume'] is not None: sums[side]['vol'] += out['volume']
            if out['deal_amount'] is not None: sums[side]['prem'] += out['deal_amount']
    cv, pv = sums['CALL']['vol'], sums['PUT']['vol']
    try: t_et = dt.datetime.fromtimestamp(now, _et()).strftime('%H:%M:%S')
    except Exception: t_et = None
    return {'event': 'option_flow', 'time': now, 'time_et': t_et, 'spy': round(spy, 3) if num(spy) is not None else None, 'rows': rows, 'n': len(rows),
            'call_volume': cv, 'put_volume': pv, 'put_call_volume_ratio': round(pv / cv, 4) if cv > 0 else None,
            'call_premium': round(sums['CALL']['prem'], 2), 'put_premium': round(sums['PUT']['prem'], 2)}


def _et():
    from v11_rules import ET
    return ET


class OptionFlowLog:
    def __init__(self, root, data_dir=None, interval=INTERVAL_SECONDS):
        self.data_dir = data_dir or os.path.join(root, 'webull_v12_data')
        self.interval = interval; self.last = None; self.written = 0; self.errors = 0
        self.prev_vol = {}; self.incs = []   # 2026-12-08 evening: trailing 5-min volume increments (real-time P/C), log only

    def _pc5(self, rec, now, window=300.0):
        """Volume traded since the previous logged line per side, summed over the last 5 minutes. First line of a day = 0."""
        inc = {'CALL': 0.0, 'PUT': 0.0}
        for x in rec['rows']:
            v, s = x.get('volume'), x.get('symbol')
            if v is None or x.get('side') not in inc: continue
            p = self.prev_vol.get(s)
            if p is not None and v >= p: inc[x['side']] += v - p
            self.prev_vol[s] = v
        self.incs = [i for i in self.incs if now - i[0] < window] + [(now, inc['CALL'], inc['PUT'])]
        c = sum(i[1] for i in self.incs); p = sum(i[2] for i in self.incs)
        return {'call_volume_5m': c, 'put_volume_5m': p, 'pc_5m': round(p / c, 4) if c > 0 else None}

    def record(self, raw_rows, spy, now):
        """Append at most one line per interval. Returns True if written. Never raises."""
        try:
            if not enabled() or not raw_rows: return False
            if self.last is not None and 0 <= now - self.last < self.interval: return False
            rec = build_record(raw_rows, spy, now)
            if not rec['rows']: return False
            try: rec.update(self._pc5(rec, now))
            except Exception: pass
            day = dt.datetime.fromtimestamp(now, _et()).date().isoformat()
            with _LOCK, open(os.path.join(self.data_dir, 'option-flow-%s.jsonl' % day), 'a', encoding='utf-8') as f:
                f.write(json.dumps(rec, default=str) + '\n')
            self.last = now; self.written += 1
            return True
        except Exception:
            self.errors += 1
            return False

import sys
from v12_fixed_flags import lock
lock(sys.modules[__name__], {
    'LIVE_REACHABLE': False,
})
