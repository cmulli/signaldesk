"""SignalDesk V12 Webull push stream (MQTT) for SPY.

One spawn-isolated child owns the official SDK DataStreamingClient. It subscribes
SPY (US_ETF) to QUOTE + SNAPSHOT + TICK with grab='true' and forwards compact,
sanitized messages to the parent over a bounded multiprocessing queue (no disk
IPC). Webull's stream does not carry options; option quotes stay on REST.

V11.3 problems addressed here:
- Only QUOTE was subscribed and only topic 'quote' was decoded, so any data the
  server pushed as SNAPSHOT/TICK was discarded. V12 decodes all three.
- The supervisor killed and recreated the connection every 45-120 s whenever no
  'quote' arrived (148 restarts on Nov 10), each with a new session id. Webull
  keeps a dropped session ~60 s and allows 5 connections per key, so churn can
  itself starve the feed. V12 restarts only when the child dies or the
  connection is silent (no message of any kind, notices included) for 120 s.
- Realtime vs delayed is measured from source timestamps, not assumed.
"""
import logging
import math
import multiprocessing
import queue
import threading
import time
import uuid
from datetime import datetime
from v11_rules import ET

SANDBOX_HTTP = 'api.sandbox.webull.com'
SANDBOX_MQTT = 'data-api.sandbox.webull.com'
SILENCE_RESTART_SECONDS = 120.0
DATA_STALL_RESTART_SECONDS = 45.0    # HNI-45 (2026-12-03): RTH only. Quotes/ticks absent this long = stalled feed, even if
                                     # notices keep last_message fresh (12:43-12:53 Dec 3: subscribe ServerException, no restart)
DELAYED_THRESHOLD_SECONDS = 60.0     # a source timestamp this old during live trading = delayed feed
REALTIME_THRESHOLD_SECONDS = 5.0


def _num(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError, ArithmeticError):
        return None


def decode(topic, payload, now):
    """Return a compact dict or None. Never raises on odd payloads."""
    try:
        if topic == 'quote':
            basic = payload.get_basic()
            if basic.symbol != 'SPY':
                return None
            bids, asks = payload.get_bids(), payload.get_asks()
            if not bids or not asks:
                return {'kind': 'quote_empty', 'ts': basic.timestamp / 1000, 'received': now}
            bid, ask = _num(bids[0].price), _num(asks[0].price)
            bs, az = _num(bids[0].size), _num(asks[0].size)
            ts = _num(basic.timestamp)
            if None in (bid, ask, bs, az, ts) or not 0 < bid <= ask:
                return {'kind': 'quote_invalid', 'received': now}
            return {'kind': 'quote', 'symbol': 'SPY', 'bid': bid, 'ask': ask, 'bid_size': bs,
                    'ask_size': az, 'ts': ts / 1000, 'received': now, 'source': 'stream'}
        if topic == 'tick':
            basic = payload.get_basic()
            if basic.symbol != 'SPY':
                return None
            price, vol = _num(payload.get_price()), _num(payload.get_volume())
            ts = _num(payload.get_time()) or _num(basic.timestamp)
            if price is None or ts is None or price <= 0:
                return None
            return {'kind': 'tick', 'price': price, 'volume': vol or 0.0, 'ts': ts / 1000, 'received': now,
                    'side': str(payload.get_side() or '')[:8]}
        if topic == 'snapshot':
            basic = payload.get_basic()
            if basic.symbol != 'SPY':
                return None
            ts = _num(payload.get_last_trade_time()) or _num(basic.timestamp)
            price = _num(payload.get_price())
            ext = _num(payload.get_ext_price())
            return {'kind': 'snapshot', 'price': price, 'ext_price': ext, 'ts': (ts or 0) / 1000,
                    'volume': _num(payload.get_volume()), 'received': now}
        if topic == 'notice':
            kind = str(payload.get('type', '')) if isinstance(payload, dict) else ''
            return {'kind': 'notice', 'type': kind if kind in ('1001', '1002', 'status') else 'unknown', 'received': now}
    except Exception as exc:  # odd payload; report type only
        return {'kind': 'decode_error', 'error_type': type(exc).__name__, 'topic': str(topic)[:20], 'received': now}
    return {'kind': 'other', 'topic': str(topic)[:20], 'received': now}


def child_main(key, secret, outbox, generation, token_dir):
    """Credentials travel only in spawn memory, never files, logs or CLI args."""
    logging.disable(logging.CRITICAL)

    def put(row):
        try:
            outbox.put_nowait(row)
        except queue.Full:
            pass
    try:
        from webull.data.data_streaming_client import DataStreamingClient
        from webull.data.request.subscribe_request import SubscribeRequest
        session = 'spyv12-' + uuid.uuid4().hex[:16]
        client = DataStreamingClient(key, secret, 'us', session, http_host=SANDBOX_HTTP,
                                     mqtt_host=SANDBOX_MQTT, mqtt_port=1883, tls_enable=True)
        client.set_token_dir(token_dir)
        client.api_client.set_stream_logger(log_level=logging.CRITICAL)
        client.api_client.add_endpoint('us', SANDBOX_HTTP)

        def connected(c, api, sid):
            put({'kind': 'connected', 'received': time.time(), 'generation': generation})
            try:
                req = SubscribeRequest()
                req.set_session_id(sid)
                req.set_symbols(['SPY'])
                req.set_category('US_ETF')
                req.set_sub_types(['QUOTE', 'SNAPSHOT', 'TICK'])
                req.set_depth('1')
                req.add_body_params('grab', 'true')
                res = api.get_response(req)
                code = None
                try:
                    body = res.json()
                    code = body.get('error_code') if isinstance(body, dict) else None
                except Exception:
                    pass
                put({'kind': 'subscribed', 'http': int(res.status_code),
                     'service_code': code if isinstance(code, str) and len(code) < 60 else None,
                     'received': time.time()})
            except Exception as exc:
                put({'kind': 'subscribe_error', 'error_type': type(exc).__name__, 'received': time.time()})

        def message(c, topic, payload):
            row = decode(topic, payload, time.time())
            if row:
                put(row)
        client.on_connect_success = connected
        client.on_quotes_message = message
        client.connect_and_loop_forever(logger_enable=False)
        put({'kind': 'loop_returned', 'received': time.time()})
    except BaseException as exc:
        put({'kind': 'child_exception', 'error_type': type(exc).__name__, 'received': time.time()})


class FeedClock:
    """Classifies the feed from source timestamps (ET session aware)."""
    def __init__(self):
        self.samples = []

    def observe(self, source_ts, received):
        if source_ts and received:
            self.samples.append(received - source_ts)
            self.samples = self.samples[-50:]

    def verdict(self, now):
        if not self.samples:
            return 'unknown'
        recent = sorted(self.samples[-20:])
        lag = recent[len(recent) // 2]
        if lag <= REALTIME_THRESHOLD_SECONDS:
            return 'realtime'
        if 840 <= lag <= 960:
            return 'delayed_15min'
        if lag >= DELAYED_THRESHOLD_SECONDS:
            return 'stale_or_delayed'
        return 'lagging'

    def median_lag(self):
        if not self.samples:
            return None
        recent = sorted(self.samples[-20:])
        return recent[len(recent) // 2]


def rth_hours(wall):
    dt = datetime.fromtimestamp(wall, ET)
    return dt.weekday() < 5 and 570 <= dt.hour * 60 + dt.minute < 960


def feed_hours(wall):
    dt = datetime.fromtimestamp(wall, ET)
    return dt.weekday() < 5 and 240 <= dt.hour * 60 + dt.minute < 1200


class StreamSupervisor:
    """Owns one replaceable child process. Cannot place orders."""
    def __init__(self, key, secret, token_dir, stop, on_quote, on_tick, emit, child=child_main,
                 context=None, clock=time.time):
        self.key, self.secret, self.token_dir = key, secret, token_dir
        self.stop, self.on_quote, self.on_tick, self.emit = stop, on_quote, on_tick, emit
        self.child = child
        self.ctx = context or multiprocessing.get_context('spawn')
        self.clock = clock
        self.process = None
        self.outbox = None
        self.generation = 0
        self.restarts = 0
        self.last_start = 0
        self.last_message = 0
        self.lock = threading.RLock()
        self.feed = FeedClock()
        self.state = {'status': 'not_started', 'connected': False, 'subscription_http': None,
                      'counts': {}, 'last_quote_at': None, 'last_tick_at': None, 'last_error': None}

    def start(self):
        with self.lock:
            self.close()
            if self.stop.is_set():
                return
            self.generation += 1
            self.outbox = self.ctx.Queue(maxsize=5000)
            self.process = self.ctx.Process(target=self.child, name='SignalDesk-V12-stream', daemon=True,
                                            args=(self.key, self.secret, self.outbox, self.generation, self.token_dir))
            self.process.start()
            self.last_start = self.clock()
            self.last_message = self.last_start
            self.state.update(status='starting', connected=False, subscription_http=None)
            self.emit({'event': 'stream_start', 'time': self.last_start, 'generation': self.generation})

    def close(self):
        with self.lock:
            p = self.process
            self.process = None
            if p is not None:
                if p.is_alive():
                    p.terminate()
                    p.join(2)
                if p.is_alive():
                    p.kill()
                    p.join(2)
            if self.outbox is not None:
                try:
                    self.outbox.cancel_join_thread()
                    self.outbox.close()
                except Exception:
                    pass
                self.outbox = None

    def handle(self, row):
        kind = row.get('kind')
        counts = self.state['counts']
        counts[kind] = counts.get(kind, 0) + 1
        self.last_message = row.get('received', self.clock())
        if kind == 'connected':
            self.state.update(status='connected_subscribing', connected=True)
        elif kind == 'subscribed':
            self.state.update(subscription_http=row.get('http'), subscription_code=row.get('service_code'),
                              status='subscribed' if row.get('http') == 200 else 'subscription_http_error')
            self.emit({'event': 'stream_subscribed', 'time': row['received'], 'http': row.get('http'),
                       'service_code': row.get('service_code')})
        elif kind == 'quote':
            self.feed.observe(row['ts'], row['received'])
            self.state['last_quote_at'] = row['received']
            self.state['status'] = 'streaming'
            self.on_quote(row)
        elif kind == 'tick':
            self.feed.observe(row['ts'], row['received'])
            self.state['last_tick_at'] = row['received']
            self.state['status'] = 'streaming'
            self.on_tick(row)
        elif kind == 'snapshot':
            if row.get('ts'):
                self.feed.observe(row['ts'], row['received'])
            self.state['last_snapshot'] = {k: row.get(k) for k in ('price', 'ext_price', 'ts', 'received')}
            if row.get('price'):
                self.on_tick({'kind': 'tick', 'price': row['price'], 'volume': 0.0, 'ts': row['ts'] or row['received'],
                              'received': row['received'], 'snapshot': True})
        elif kind == 'notice':
            self.state['last_notice'] = row
        elif kind in ('child_exception', 'subscribe_error', 'decode_error', 'loop_returned'):
            self.state['last_error'] = {k: row.get(k) for k in ('kind', 'error_type', 'topic', 'received')}
            self.emit({'event': 'stream_error', 'time': row.get('received'), **self.state['last_error']})

    def drain(self, limit=2000):
        q = self.outbox
        if q is None:
            return 0
        n = 0
        while n < limit:
            try:
                row = q.get_nowait()
            except (queue.Empty, OSError, ValueError, EOFError):
                break
            n += 1
            try:
                self.handle(row)
            except Exception as exc:
                self.state['last_error'] = {'kind': 'handler', 'error_type': type(exc).__name__}
        return n

    def needs_restart(self, now):
        if self.process is None or not self.process.is_alive():
            return 'stream process stopped'
        if feed_hours(now) and now - self.last_message > SILENCE_RESTART_SECONDS:
            return 'connection silent for %ds' % SILENCE_RESTART_SECONDS
        if rth_hours(now):
            lq, lt = self.state.get('last_quote_at'), self.state.get('last_tick_at')
            last = max([x for x in (lq, lt, self.last_start) if x] or [0])
            if last and now - last > DATA_STALL_RESTART_SECONDS:
                return 'no SPY quote/tick for %ds (notices only)' % DATA_STALL_RESTART_SECONDS
        return None

    def status(self, now):
        lq, lt = self.state.get('last_quote_at'), self.state.get('last_tick_at')
        last = max([x for x in (lq, lt) if x] or [0])
        return {**{k: v for k, v in self.state.items() if k != 'counts'}, 'counts': dict(self.state['counts']),
                'generation': self.generation, 'restarts': self.restarts,
                'alive': bool(self.process and self.process.is_alive()),
                'last_data_age': (now - last) if last else None,
                'last_message_age': now - self.last_message if self.last_message else None,
                'feed': self.feed.verdict(now), 'median_source_lag_seconds': self.feed.median_lag()}

    def run(self, on_status=lambda s: None):
        self.start()
        backoff = 30.0
        while not self.stop.wait(.1):
            now = self.clock()
            self.drain()
            reason = self.needs_restart(now)
            if reason and now - self.last_start >= backoff:
                self.restarts += 1
                self.emit({'event': 'stream_restart', 'time': now, 'reason': reason, 'restarts': self.restarts})
                backoff = min(300.0, backoff * 2)
                self.start()
            elif not reason and self.state.get('status') == 'streaming':
                backoff = 30.0
            on_status(self.status(now))
        self.close()
