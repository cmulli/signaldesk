"""Independent Webull REST depth reader; never substitutes trade/snapshot prices.

The worker has no engine, orders or AI authority. Both source time and receipt
time remain mandatory. Duplicate data cannot refresh the selected quote.
"""
import math
import time
from datetime import datetime
from v11_rules import ET, fresh, trusted_spy

REST_SOURCE = 'webull_rest_depth'
POLL_SECONDS = 2.01  # <=30 request starts in any rolling 60.1 seconds

def decode_depth(payload, now):
    if isinstance(payload, dict) and 'data' in payload:
        payload = payload['data']
    if isinstance(payload, list):
        if len(payload) != 1:return None, 'unexpected_row_count'
        payload = payload[0]
    if not isinstance(payload, dict):return None, 'invalid_schema'
    if payload.get('symbol') != 'SPY':return None, 'wrong_symbol'
    if 'delay_minutes' in payload and str(payload['delay_minutes']) not in ('0','0.0'):
        return None, 'delayed_data'
    try:
        bid, ask = payload['bids'][0], payload['asks'][0]
        values = [float(x) for x in (bid['price'],ask['price'],bid['size'],ask['size'],payload['quote_time'])]
        b,a,bs,az,ts = values
        if not all(math.isfinite(x) for x in values) or not 0 < b <= a or min(bs,az) < 1:
            return None, 'invalid_book'
        q = dict(symbol='SPY',bid=b,ask=a,bid_size=bs,ask_size=az,
                 ts=ts/1000,received=now,source=REST_SOURCE)
        if not fresh(q,now,3):return None, 'stale_or_future_source'
        return q, ''
    except (KeyError,IndexError,TypeError,ValueError,OverflowError):
        return None, 'invalid_schema'

def newer_quote(current, incoming, now):
    if not trusted_spy(incoming) or not fresh(incoming,now,3):return False
    # Equal source times never renew receipt age, including across transports.
    return not current or incoming['ts'] > current['ts']

def depth_summary(payload, now):
    """Fixed fields only: enough to diagnose delay/schema without raw payloads."""
    if isinstance(payload,dict) and 'data' in payload:payload=payload['data']
    if isinstance(payload,list):payload=payload[0] if len(payload)==1 else None
    if not isinstance(payload,dict):return {'recognized_object':False}
    result={'recognized_object':True,'symbol_is_spy':payload.get('symbol')=='SPY',
            'has_quote_time':'quote_time' in payload,
            'has_bid_book':isinstance(payload.get('bids'),list),
            'has_ask_book':isinstance(payload.get('asks'),list)}
    try:
        age=now-float(payload['quote_time'])/1000
        if math.isfinite(age):result['source_age_seconds']=age
    except (KeyError,TypeError,ValueError,OverflowError):pass
    return result

def safe_response_code(response):
    try:
        body=response.json()
        code=body.get('error_code') if isinstance(body,dict) else None
        # Known service codes only; never export arbitrary response text.
        return code if code in ('UNAUTHORIZED','INVALID_PARAMETER','SYSTEM_ERROR','PERMISSION_DENIED',
                                'TOO_MANY_REQUESTS','RATE_LIMIT_EXCEEDED') else ('OTHER' if code else None)
    except Exception:return None

def http_status(exc):
    for value in (getattr(exc,'status_code',None),getattr(exc,'http_status',None),
                  getattr(getattr(exc,'response',None),'status_code',None)):
        try:
            if 100<=int(value)<=599:return int(value)
        except (ValueError,TypeError):pass
    # SDK ServerException exposes status through get_http_status().
    try:return int(exc.get_http_status())
    except (AttributeError,TypeError,ValueError):return None

class DepthReader:
    def __init__(self,market_data,stop,on_quote,on_status,emit,clock=time.time,mono=time.monotonic):
        self.api,self.stop=market_data,stop
        self.on_quote,self.on_status,self.emit=on_quote,on_status,emit
        self.clock,self.mono=clock,mono
        self.next_start=0;self.last_source=0;self.last_emit=-1e9
        self.state={'requests':0,'accepted':0,'rejected':{},'status':'starting'}
        self.last_status=None
    def poll(self):
        if self.stop.is_set() or self.mono()<self.next_start:return
        started=self.mono();self.next_start=started+POLL_SECONDS
        self.state['requests']+=1;self.state['started_at']=self.clock()
        self.state.pop('error_type',None);self.state.pop('service_code',None)
        try:
            response=self.api.get_quotes('SPY','US_ETF',depth='1')
            code=int(response.status_code);self.state['http']=code
            self.state['service_code']=safe_response_code(response)
            if code==429:self.next_start=max(self.next_start,self.mono()+60.1)
            if code!=200:
                self.state['status']='http_error'
            else:
                payload=response.json();received=self.clock()
                self.state['response_shape']=depth_summary(payload,received)
                q,reason=decode_depth(payload,received)
                if q and q['ts']>self.last_source:
                    self.last_source=q['ts'];self.state['accepted']+=1
                    self.state['last_source_at']=q['ts'];self.state['status']='fresh_quote_received'
                    self.on_quote(q)
                    self.emit({'event':'SPY_rest_quote','time':q['received'],'quote':q})
                else:
                    reason=reason or 'duplicate_or_older'
                    self.state['rejected'][reason]=self.state['rejected'].get(reason,0)+1
                    self.state['status']=reason
        except Exception as exc:
            code=http_status(exc);self.state.update(http=code,status='request_exception',error_type=type(exc).__name__)
            self.next_start=max(self.next_start,self.mono()+(60.1 if code==429 else 5))
        self.state['updated_at']=self.clock()
        self.state['next_request_seconds']=max(0,self.next_start-self.mono())
        self.on_status(dict(self.state))
        signature=(self.state['status'],self.state.get('http'),self.state.get('error_type'))
        if signature!=self.last_status or self.mono()-self.last_emit>=30:
            self.emit({'event':'rest_depth_diagnostics','time':self.clock(),**self.state})
            self.last_status=signature;self.last_emit=self.mono()
    def run(self):
        while not self.stop.is_set():
            dt=datetime.fromtimestamp(self.clock(),ET)
            if dt.weekday()<5 and 420<=dt.hour*60+dt.minute<960:self.poll()
            self.stop.wait(max(.2,min(2,self.next_start-self.mono())))

def subscribe_spy(api,session):
    # SDK 3.0.3's convenience method omits the documented required grab field.
    from webull.data.request.subscribe_request import SubscribeRequest
    request=SubscribeRequest()
    request.set_session_id(session);request.set_symbols(['SPY'])
    request.set_category('US_ETF');request.set_sub_types(['QUOTE'])
    request.set_depth('1');request.add_body_params('grab','true')
    return api.get_response(request)

def notice_summary(topic,payload):
    if topic!='notice' or not isinstance(payload,dict):return None
    kind=str(payload.get('type',''))
    result={'type':kind if kind in ('1001','1002','status') else 'unknown'}
    if kind=='1002':result['meaning']='permission_preemption'
    if kind in ('1001','status'):
        for key in ('rtt','drop','sent'):
            try:
                value=float(payload[key])
                if math.isfinite(value) and 0<=value<1e15:result[key]=value
            except (KeyError,TypeError,ValueError,OverflowError):pass
    return result
