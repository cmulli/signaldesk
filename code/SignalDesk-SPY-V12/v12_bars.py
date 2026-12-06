"""Local 1-minute RTH bar builder fed by stream ticks/quotes, merged with REST bars.

REST history (fetched at start, on stream reconnect and as a slow reconcile) is
authoritative for minutes it covers (true volume). The local builder supplies
minutes REST has not delivered yet, so a bar is complete the moment its minute
ends instead of waiting for the next 2-second poll. Output matches
v11_indicators.parse_bars: completed RTH bars of the current ET day with
cumulative session 'vwap'.
"""
from datetime import datetime
from v11_rules import ET


def minute_start(ts):
    return float(int(ts // 60) * 60)


def rth_today(ts, now):
    a, b = datetime.fromtimestamp(ts, ET), datetime.fromtimestamp(now, ET)
    return a.date() == b.date() and 570 <= a.hour * 60 + a.minute < 960


class LocalBars:
    def __init__(self):
        self.local = {}          # ts -> bar built from stream
        self.rest = {}           # ts -> bar from REST (authoritative)
        self.last_trade_ts = 0
        self.ticks = 0

    def add_price(self, price, volume, ts, now, from_trade=True):
        if not price or price <= 0 or not rth_today(ts, now):
            return False
        if ts > now + 2:
            return False
        start = minute_start(ts)
        b = self.local.get(start)
        if b is None:
            b = self.local[start] = {'ts': start, 'open': price, 'high': price, 'low': price, 'close': price,
                                     'volume': 0.0, 'source': 'stream'}
        b['high'] = max(b['high'], price)
        b['low'] = min(b['low'], price)
        if from_trade or b.get('volume', 0) == 0:
            b['close'] = price
        if from_trade and volume:
            b['volume'] += float(volume)
        self.ticks += 1
        if from_trade:
            self.last_trade_ts = max(self.last_trade_ts, ts)
        # bounded memory: keep today only
        if len(self.local) > 500:
            for k in sorted(self.local)[:-450]:
                self.local.pop(k, None)
        return True

    def add_tick(self, tick, now):
        return self.add_price(tick['price'], tick.get('volume', 0), tick['ts'], now, from_trade=not tick.get('snapshot'))

    def add_quote(self, q, now):
        # Quotes only shape bars when no trades arrive (mid as price, no volume).
        mid = (q['bid'] + q['ask']) / 2
        start = minute_start(q['ts'])
        b = self.local.get(start)
        if b is not None and b.get('volume', 0) > 0:
            return False
        return self.add_price(mid, 0, q['ts'], now, from_trade=False)

    def set_rest(self, bars):
        self.rest = {b['ts']: {k: b[k] for k in ('ts', 'open', 'high', 'low', 'close', 'volume')} for b in bars}

    def bars(self, now):
        merged = {}
        for ts, b in self.local.items():
            if ts + 60 <= now and rth_today(ts, now):
                merged[ts] = dict(b)
        for ts, b in self.rest.items():
            if ts + 60 <= now and rth_today(ts, now):
                merged[ts] = {**b, 'source': 'rest'}
        out = sorted(merged.values(), key=lambda b: b['ts'])
        # fill one-minute gaps (no trades in a minute) with flat bars so the
        # session series stays contiguous; marked so they are identifiable
        filled = []
        for b in out:
            while filled and b['ts'] - filled[-1]['ts'] > 60 and b['ts'] - filled[-1]['ts'] <= 600:
                p = filled[-1]['close']
                filled.append({'ts': filled[-1]['ts'] + 60, 'open': p, 'high': p, 'low': p, 'close': p,
                               'volume': 0.0, 'source': 'gap_fill'})
            filled.append(b)
        tv = tvv = 0.0
        for b in filled:
            tv += b['volume']
            tvv += (b['high'] + b['low'] + b['close']) / 3 * b['volume']
            b['vwap'] = tvv / tv if tv else None
        return filled

    def latest_complete_ts(self, now):
        b = self.bars(now)
        return b[-1]['ts'] if b else None
