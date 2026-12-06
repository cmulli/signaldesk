"""Isolated SPY stream reader. No broker/order/AI calls; sanitized file IPC."""
import json
import logging
import math
import multiprocessing
import time
import uuid
import threading
import shutil
from v113_quote_feed import subscribe_spy, notice_summary, safe_response_code
from functools import wraps
from datetime import datetime
from pathlib import Path

from v11_rules import ET, fresh
from v11_storage import atomic_json, read_bytes_shared

def synchronized(method):
    @wraps(method)
    def call(self,*args,**kwargs):
        with self.lifecycle_lock:
            return method(self,*args,**kwargs)
    return call

def decode_quote(topic, payload, now):
    if topic != 'quote':
        return None, 'other_topic'
    basic = payload.get_basic()
    if basic.symbol != 'SPY':
        return None, 'other_symbol'
    bids, asks = payload.get_bids(), payload.get_asks()
    if not bids or not asks:
        return None, 'missing_book'
    try:
        bid, ask, ts, bs, az = map(float, (bids[0].price, asks[0].price,
                                         basic.timestamp, bids[0].size, asks[0].size))
    except (ValueError, TypeError, OverflowError):
        return None, 'invalid_numeric'
    if not all(math.isfinite(n) for n in (bid,ask,ts,bs,az)) or not 0 < bid <= ask or bs < 0 or az < 0:
        return None, 'invalid_book'
    quote = {'symbol':'SPY','bid':bid,'ask':ask,'bid_size':bs,'ask_size':az,
             'ts':ts/1000,'received':now,'source':'stream'}
    if not fresh(quote,now,3):
        return None, 'stale_source'
    return quote, None

def child_main(key, secret, directory, generation):
    """Credentials travel only in spawn memory, never files, logs or CLI args."""
    logging.disable(logging.CRITICAL)
    directory = Path(directory)
    path = directory/'stream.json'
    state = {'generation':generation,'revision':'feed-repair-2', 'sequence':0,
             'callbacks':0,'quote_callbacks':0,'accepted':0,'rejected':{},'topics':{},
             'connected_at':None,'subscription_http':None,'subscription_callback_at':None,
             'last_callback_at':None,'quote':None,'status':'starting'}
    callback_lock=threading.RLock()
    def serialized(fn):
        @wraps(fn)
        def call(*args,**kwargs):
            with callback_lock:return fn(*args,**kwargs)
        return call
    @serialized
    def publish():
        state['sequence'] += 1
        state['updated_at'] = time.time()
        atomic_json(path,state,attempts=2)
    def reject(reason):
        state['rejected'][reason] = state['rejected'].get(reason,0)+1
    try:
        publish()
        from importlib.metadata import version, PackageNotFoundError
        state['packages'] = {}
        for package in ('webull-openapi-python-sdk','webull-openapi-python-sdk-core','paho-mqtt'):
            try:state['packages'][package] = version(package)
            except PackageNotFoundError:pass
        from webull.data.data_streaming_client import DataStreamingClient
        client = DataStreamingClient(key,secret,'us','spyv113-'+uuid.uuid4().hex[:16],
                   http_host='api.sandbox.webull.com', mqtt_host='data-api.sandbox.webull.com',
                   mqtt_port=1883,tls_enable=True)
        client.set_token_dir(str(directory))
        client.api_client.set_stream_logger(log_level=logging.CRITICAL)
        # Explicit sandbox routing as for the already-working REST clients.
        client.api_client.add_endpoint('us','api.sandbox.webull.com')
        @serialized
        def connected(c,api,session):
            state['connected_at'] = time.time()
            state['status'] = 'connected_subscribing'
            publish()
            try:
                result = subscribe_spy(api,session)
                state['subscription_http'] = int(result.status_code)
                state['subscription_service_code'] = safe_response_code(result)
                state['subscription_returned_at'] = time.time()
                state['status'] = 'subscription_returned_waiting_for_quote' if result.status_code==200 else 'subscription_http_error'
            except Exception as exc:
                state['status'] = 'subscription_exception'
                state['error_type'] = type(exc).__name__
            publish()
        @serialized
        def subscribed(*args):
            state['subscription_callback_at'] = time.time()
            publish()
        @serialized
        def message(c,topic,payload):
            now = time.time()
            state['callbacks'] += 1
            state['last_callback_at'] = now
            if topic == 'quote':state['quote_callbacks'] += 1
            safe_topic=topic if topic in ('quote','snapshot','tick','notice') else 'other'
            state['topics'][safe_topic]=state['topics'].get(safe_topic,0)+1
            notice=notice_summary(topic,payload)
            if notice is not None:state['last_notice']={**notice,'received_at':now}
            try:
                q,reason = decode_quote(topic,payload,now)
                if q and (not state['quote'] or q['ts'] > state['quote']['ts']):
                    state['quote'] = q
                    state['accepted'] += 1
                    state['status'] = 'fresh_quote_received'
                else:reject(reason or 'duplicate_or_older')
            except Exception as exc:
                reject('parse_exception')
                state['error_type'] = type(exc).__name__
            publish()
        client.on_connect_success = connected
        client.on_quotes_message = message
        client.on_subscribe_success = subscribed
        publish()
        client.connect_and_loop_forever(logger_enable=False)
        state['status'] = 'stream_loop_returned'
        publish()
    except BaseException as exc:
        # Do not export SDK exception text, headers, tokens, keys or payload bodies.
        state['status'] = 'child_exception'
        state['error_type'] = type(exc).__name__
        try:publish()
        except Exception:pass

class RetryPolicy:
    """No terminal attempt cap. Fresh quotes, not HTTP success, reset failure backoff."""
    def __init__(self):
        self.started = None
        self.last_attempt = None
        self.attempts = 0
        self.last_good = None
        self.stable_since = None
    @staticmethod
    def active(wall):
        dt=datetime.fromtimestamp(wall,ET)
        return dt.weekday()<5 and 420<=dt.hour*60+dt.minute<960
    def observe(self, mono):
        if self.last_good is None or mono-self.last_good>3:
            self.stable_since=mono
        self.last_good=mono
        if mono-self.stable_since>=60:self.attempts=0
    def due(self, mono, wall):
        if self.started is None:self.started=mono
        if not self.active(wall):return False
        reference=max(x for x in (self.started,self.last_good,self.last_attempt) if x is not None)
        if mono-reference<45:return False
        spacing=60.1 if self.attempts<3 else 120.1
        if self.last_attempt is not None and mono-self.last_attempt<spacing:return False
        self.last_attempt=mono
        self.attempts+=1
        return True
    def remaining(self,mono):
        reference=max(x for x in (self.started,self.last_good,self.last_attempt) if x is not None)
        due=reference+45
        if self.last_attempt is not None:
            due=max(due,self.last_attempt+(60.1 if self.attempts<3 else 120.1))
        return max(0,due-mono)

class StreamSupervisor:
    """Owns one replaceable process; it cannot place orders or restart the trader."""
    def __init__(self,key,secret,directory,stop,on_quote,on_status,emit,context=None,child=child_main):
        self.key,self.secret=key,secret
        self.root=Path(directory)
        self.stop=stop
        self.on_quote,self.on_status,self.emit=on_quote,on_status,emit
        self.context=context or multiprocessing.get_context('spawn')
        self.child=child
        self.process=None
        self.policy=RetryPolicy()
        self.generation=0
        self.path=None
        self.sequence=-1
        self.last_source=0
        self.detail={}
        self.last_diagnostic=0
        self.last_detail_key=None
        self.lifecycle_lock=threading.RLock()
    @synchronized
    def close(self):
        p=self.process
        if p is None:return
        if p.is_alive():
            p.terminate();p.join(2)
        if p.is_alive():
            p.kill();p.join(2)
        if p.is_alive():
            # Never create a second reader if the prior process could not be retired.
            raise RuntimeError('Owned stream process did not stop')
        p.join(0)
        p.close()
        self.process=None
        if self.path and self.path.parent.parent==self.root and self.path.parent.name.startswith('generation-'):
            shutil.rmtree(self.path.parent,ignore_errors=True)
    @synchronized
    def start(self,wall):
        self.close()
        if self.stop.is_set():return
        self.generation+=1
        folder=self.root/('generation-'+str(self.generation))
        folder.mkdir(parents=True,exist_ok=False)
        self.path=folder/'stream.json'
        self.sequence=-1
        self.detail={}
        self.process=self.context.Process(target=self.child,
            args=(self.key,self.secret,str(folder),self.generation),name='SignalDesk-SPY-stream',daemon=True)
        try:self.process.start()
        except Exception:
            self.process.close()
            self.process=None
            raise
        self.emit({'event':'stream_worker_start','time':wall,'generation':self.generation,
                   'process_id':self.process.pid})
    def consume(self,wall,mono):
        if not self.path or not self.path.exists():return
        try:
            raw=read_bytes_shared(self.path)
            if len(raw)>65536:raise ValueError('Oversize stream diagnostic')
            state=json.loads(raw)
            if state.get('generation')!=self.generation:return
            seq=state.get('sequence')
            if type(seq) is not int or seq<=self.sequence:return
            self.sequence=seq
            self.detail=state
            q=state.get('quote')
            if q and q.get('symbol')=='SPY' and q.get('source')=='stream' and fresh(q,wall,3) and q['ts']>self.last_source:
                self.last_source=q['ts']
                self.policy.observe(mono)
                self.on_quote(q)
        except (OSError,ValueError,TypeError,KeyError):
            self.detail={'status':'ipc_read_unavailable','generation':self.generation}
    @synchronized
    def status(self,wall,mono):
        last=self.policy.last_good
        return {**self.detail,'generation':self.generation,
                'worker_alive':bool(self.process and self.process.is_alive()),
                'last_accepted_age':None if last is None else max(0,mono-last),
                'recovery_attempts':self.policy.attempts,'retry_limit':None,
                'recovery_active_hours':self.policy.active(wall),
                'next_recovery_seconds':self.policy.remaining(mono) if self.policy.active(wall) else None}
    def run(self):
        mono=time.monotonic();wall=time.time();self.policy.started=mono
        try:
            self.start(wall)
            while not self.stop.wait(.2):
                wall=time.time();mono=time.monotonic()
                self.consume(wall,mono)
                if self.policy.due(mono,wall):
                    self.emit({'event':'stream_worker_recovery','time':wall,'generation':self.generation,
                               'attempt':self.policy.attempts,'reason':'fresh_quote_unavailable',
                               'last_good_age':None if self.policy.last_good is None else mono-self.policy.last_good})
                    self.start(wall)
                status=self.status(wall,mono)
                self.on_status(status)
                # Emit transitions immediately, and a small heartbeat every 30 seconds.
                detail_key=(self.generation,status.get('status'),status.get('subscription_http'),status.get('error_type'))
                if detail_key!=self.last_detail_key or mono-self.last_diagnostic>=30:
                    self.emit({'event':'stream_diagnostics','time':wall,**status})
                    self.last_diagnostic=mono;self.last_detail_key=detail_key
        finally:
            self.close()
