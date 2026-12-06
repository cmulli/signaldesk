"""Synthetic repair tests plus actual SDK 3.0.3 request construction; no network."""
import copy,json,tempfile,threading,unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from v113_quote_feed import decode_depth,newer_quote,DepthReader,notice_summary,subscribe_spy,REST_SOURCE,depth_summary
from v113_storage_health import startup_check,entry_problem,MIN_FREE,StorageError
from test_v11_ai import fixture,submit,filled,transmit
T=1794321000.
def book(ts=T):
 return dict(symbol='SPY',quote_time=str(int(ts*1000)),bids=[dict(price='700',size='100')],asks=[dict(price='700.01',size='100')])
class Books(unittest.TestCase):
 def test_envelopes(self):
  for p in (book(),[book()],{'data':book()},{'data':[book()]}):
   q,r=decode_depth(p,T);self.assertFalse(r);self.assertEqual(q['source'],REST_SOURCE);self.assertEqual(q['ts'],T)
 def test_no_last_trade_or_missing_timestamp(self):
  for p in ({'symbol':'SPY','price':700},{k:v for k,v in book().items() if k!='quote_time'}):self.assertIsNone(decode_depth(p,T)[0])
 def test_bad_books(self):
  for k,v in [('quote_time','nan'),('symbol','QQQ'),('asks',[]),('bids',[dict(price=701,size=100)]),('asks',[dict(price='inf',size=100)]),('bids',[dict(price=700,size=0)]),('delay_minutes',15)]:
   p=book();p[k]=v
   with self.subTest(k=k):self.assertIsNone(decode_depth(p,T)[0])
 def test_time_validation(self):
  for ts in (T-3.001,T+1.001,T/1000,T-900):self.assertIsNone(decode_depth(book(ts),T)[0])
 def test_switch_never_renews_duplicate(self):
  q,_=decode_depth(book(),T);s={**q,'source':'stream'}
  self.assertFalse(newer_quote(s,{**q,'received':T+1},T+1));self.assertFalse(newer_quote(q,s,T))
  self.assertFalse(newer_quote(q,{**s,'ts':T-1},T));self.assertTrue(newer_quote(q,{**s,'ts':T+.1,'received':T+.1},T+.1))
 def test_unknown_source(self):
  q,_=decode_depth(book(),T)
  for changes in ({'source':'snapshot'},{'symbol':'QQQ'}):self.assertFalse(newer_quote(None,{**q,**changes},T))
 def test_notice_sanitization(self):
  self.assertEqual(notice_summary('notice',{'type':'1002','content':'secret'}),{'type':'1002','meaning':'permission_preemption'})
  self.assertEqual(notice_summary('notice',{'type':'1001','rtt':3,'drop':'nan','sent':9}),{'type':'1001','rtt':3.,'sent':9.})
 def test_delayed_depth_diagnostics_are_safe(self):
  p=book(T-900);p['token']='secret'
  d=depth_summary(p,T);self.assertEqual(d['source_age_seconds'],900);self.assertNotIn('secret',json.dumps(d))
  self.assertEqual(notice_summary('notice',{'type':'status','rtt':2}),{'type':'status','rtt':2.})
class Polling(unittest.TestCase):
 def setUp(self):
  self.t=0.;self.stop=threading.Event();self.quotes=[];self.events=[];self.calls=[];self.code=200
  def get(*a,**kw):self.calls.append(self.t);return NS(status_code=self.code,json=lambda:book(T+self.t))
  self.api=NS(get_quotes=get)
  self.r=DepthReader(self.api,self.stop,self.quotes.append,lambda s:None,self.events.append,clock=lambda:T+self.t,mono=lambda:self.t)
 def test_rolling_limit(self):
  for i in range(12001):self.t=i/100.;self.r.poll()
  self.assertGreater(len(self.calls),50);self.assertTrue(all(sum(t-60.1<x<=t for x in self.calls)<=30 for t in self.calls))
 def test_429(self):
  self.code=429;self.r.poll();self.t=60;self.r.poll();self.assertEqual(len(self.calls),1)
  self.t=60.11;self.code=200;self.r.poll();self.assertEqual(len(self.calls),2)
 def test_sdk_exception(self):
  class SDKError(Exception):http_status=429
  def get(*a,**kw):raise SDKError('secret')
  self.api.get_quotes=get;self.r.poll();self.assertGreaterEqual(self.r.next_start,60.1);self.assertNotIn('secret',json.dumps(self.events))
 def test_duplicate(self):
  self.api.get_quotes=lambda *a,**kw:NS(status_code=200,json=lambda:book())
  self.r.poll();self.t=2.02;self.r.poll();self.assertEqual(len(self.quotes),1);self.assertEqual(self.quotes[0]['received'],T)
 def test_latency_rejects_old_response(self):
  def get(*a,**kw):self.t+=4;return NS(status_code=200,json=lambda:book())
  self.api.get_quotes=get;self.r.poll();self.assertFalse(self.quotes)
 def test_stop(self):
  self.stop.set();self.r.poll();self.assertFalse(self.calls)
 def test_malformed_recovery(self):
  self.api.get_quotes=lambda *a,**kw:NS(status_code=200,json=lambda:{'symbol':'SPY'})
  self.r.poll();self.assertFalse(self.quotes);self.t=2.02
  self.api.get_quotes=lambda *a,**kw:NS(status_code=200,json=lambda:book(T+self.t))
  self.r.poll();self.assertEqual(len(self.quotes),1)
class Storage(unittest.TestCase):
 def test_desktop_reports_disk_failure_before_credentials_or_spawn(self):
  import ast
  from unittest.mock import Mock
  source=Path(__file__).with_name('SignalDesk-V11.pyw').read_text()
  fn=next(x for x in ast.parse(source).body if isinstance(x,ast.FunctionDef) and x.name=='check_prerequisites')
  check=Mock(side_effect=StorageError('Low disk space'))
  namespace={'startup_check':check,'DATA':'synthetic-folder'}
  exec(compile(ast.Module(body=[fn],type_ignores=[]),'desktop-check','exec'),namespace)
  with self.assertRaisesRegex(StorageError,'disk'):namespace['check_prerequisites']()
  check.assert_called_once_with('synthetic-folder')
 def test_low_space_preserves_files(self):
  with tempfile.TemporaryDirectory() as d,patch('v113_storage_health.shutil.disk_usage',return_value=NS(free=MIN_FREE-1)):
   p=Path(d)/'state.json';p.write_text('original')
   with self.assertRaisesRegex(StorageError,'512'):startup_check(d)
   self.assertEqual(p.read_text(),'original')
 def test_permission_error(self):
  with tempfile.TemporaryDirectory() as d,patch('v113_storage_health.shutil.disk_usage',return_value=NS(free=MIN_FREE)),patch('v113_storage_health.atomic_json',side_effect=PermissionError()):
   with self.assertRaisesRegex(StorageError,'durably write'):startup_check(d)
 def test_probe_removed(self):
  with tempfile.TemporaryDirectory() as d,patch('v113_storage_health.shutil.disk_usage',return_value=NS(free=MIN_FREE)):
   self.assertTrue(startup_check(d)['entry_allowed']);self.assertEqual(list(Path(d).iterdir()),[])
 def test_expired(self):
  self.assertTrue(entry_problem({'storage_health':dict(entry_allowed=True,checked_at=T)},T+5.01))
 def test_low_disk_blocks_queued_buy(self):
  e,w,t,s,q,c,_=fixture();s.update(symbol='SPY',source=REST_SOURCE);submit(e,t,s,q,c)
  e.s['storage_health']=dict(entry_allowed=False,checked_at=t,reason='Low disk space')
  with self.assertRaisesRegex(ValueError,'disk'):transmit(e,copy.deepcopy(w.sent[-1]),t+.2,s,q)
 def test_low_disk_keeps_exit(self):
  e,w,t,s,q,c,ev=filled();s.update(symbol='SPY',source=REST_SOURCE);e.s['storage_health']=dict(entry_allowed=False,checked_at=t,reason='Low disk space')
  p=e.s['lanes']['0DTE']['position'];q[p['symbol']]['bid']=p['entry']*.79
  e.manage_positions(t+.4,s,q,c,True,(s['bid']+s['ask'])/2,True,e.s['day'],600)
  self.assertEqual(p['exit_reason'],'20% initial premium protection');self.assertTrue(any(x.get('kind')=='sell' for x in w.sent))
class TradingGuards(unittest.TestCase):
 def test_rest_final_validator(self):
  e,w,t,s,q,c,_=fixture();s.update(symbol='SPY',source=REST_SOURCE);submit(e,t,s,q,c)
  transmit(e,copy.deepcopy(w.sent[-1]),t+.2,s,q);self.assertEqual(e.s['strategy_owner'],'V11-AI-PAPER-4')
 def test_unhealthy_final_rejected(self):
  for mode in ('stale','spread','source'):
   e,w,t,s,q,c,_=fixture();s.update(symbol='SPY',source=REST_SOURCE);submit(e,t,s,q,c)
   if mode=='stale':s['ts']=t-4
   elif mode=='spread':s['ask']=s['bid']+.11
   else:s['source']='snapshot'
   with self.assertRaisesRegex(ValueError,'unhealthy'):transmit(e,copy.deepcopy(w.sent[-1]),t+.2,s,q)
 def test_cash_not_bypassed(self):
  e,w,t,s,q,c,_=fixture();s.update(symbol='SPY',source=REST_SOURCE);submit(e,t,s,q,c);e.s['broker']['balance']['settled_cash']=0
  with self.assertRaisesRegex(ValueError,'funds'):transmit(e,copy.deepcopy(w.sent[-1]),t+.2,s,q)
 def test_health_warmup(self):
  e,w,t,s,q,c,_=fixture();s.update(symbol='SPY',source=REST_SOURCE);e.record_health(t,s);self.assertEqual(e.s['feed_health']['reason'],'Healthy')
  e.s['healthy_since']=t;self.assertIn('warmup',e.eligible_gate(t,s))
class ActualSDK(unittest.TestCase):
 def setUp(self):
  try:from webull.data.request.subscribe_request import SubscribeRequest
  except ImportError:self.skipTest('SDK environment required')
 def test_subscribe(self):
  req=[];subscribe_spy(NS(get_response=lambda r:req.append(r)),'synthetic-session');r=req[0]
  self.assertEqual(r.get_action_name(),'/market-data/streaming/subscribe');self.assertEqual(r.get_method(),'POST')
  self.assertEqual(r._body_params,dict(session_id='synthetic-session',symbols=['SPY'],category='US_ETF',sub_types=['QUOTE'],depth='1',grab='true'))
 def test_depth(self):
  from webull.data.quotes.market_data import MarketData
  req=[];md=MarketData(NS(get_response=lambda r:req.append(r) or NS(status_code=200,json=lambda:book())))
  res=md.get_quotes('SPY','US_ETF',depth='1');r=req[0]
  self.assertEqual(r.get_action_name(),'/market-data/stocks/depths/list');self.assertEqual(r.get_query_params(),dict(symbol='SPY',category='US_ETF',depth='1'))
  self.assertIsNotNone(decode_depth(res.json(),T)[0])
 def test_notice_decoder(self):
  from webull.data.quotes.subscribe.notice_decoder import NoticeDecoder
  self.assertEqual(notice_summary('notice',NoticeDecoder().parse(b'{"type":"1002","content":"secret"}'))['meaning'],'permission_preemption')
if __name__=='__main__':unittest.main()
