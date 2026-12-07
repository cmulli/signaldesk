import json,tempfile,threading,time,unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS
from v11_rules import ET
from v11_storage import atomic_json
from v113_stream_process import decode_quote,RetryPolicy,StreamSupervisor
WALL=datetime(2026,11,9,9,30,tzinfo=ET).timestamp()
class Payload:
 def __init__(self,ts=WALL*1000,bid='700',ask='700.01',symbol='SPY'):
  self.basic=NS(timestamp=ts,symbol=symbol);self.bids=[NS(price=bid,size='100')];self.asks=[NS(price=ask,size='100')]
 def get_basic(self):return self.basic
 def get_bids(self):return self.bids
 def get_asks(self):return self.asks

def hanging_child(key,secret,directory,generation):
 atomic_json(Path(directory)/'stream.json',{'generation':generation,'sequence':1,'status':'test_hang'})
 threading.Event().wait(120)

class QuoteTests(unittest.TestCase):
 def test_valid(self):
  q,reason=decode_quote('quote',Payload(),WALL);self.assertIsNone(reason);self.assertEqual(q['ts'],WALL)
 def test_invalid(self):
  for p in (Payload(bid='nan'),Payload(ask='inf'),Payload(bid='-1'),Payload(bid='701'),Payload(bid='bad'),Payload(ts=(WALL-4)*1000),Payload(ts=(WALL+2)*1000)):
   with self.subTest(p=p):self.assertIsNone(decode_quote('quote',p,WALL)[0])
 def test_topic_symbol(self):
  self.assertEqual(decode_quote('trade',Payload(),WALL)[1],'other_topic');self.assertEqual(decode_quote('quote',Payload(symbol='QQQ'),WALL)[1],'other_symbol')
 def test_empty_book(self):
  p=Payload();p.asks=[];self.assertEqual(decode_quote('quote',p,WALL)[1],'missing_book')
class PolicyTests(unittest.TestCase):
 def test_all_day_retry(self):
  p=RetryPolicy();p.started=0;start=datetime(2026,11,9,7,26,2,tzinfo=ET).timestamp()
  a=[t for t in range(8*3600) if p.due(t,start+t)]
  self.assertGreater(len(a),200);self.assertEqual(a[:4],[45,106,167,288]);self.assertTrue(any(t>7400 for t in a));self.assertTrue(all(y-x>=60.1 for x,y in zip(a,a[1:])))
 def test_fresh_no_retry(self):
  p=RetryPolicy();p.started=0
  for t in range(300):p.observe(t);self.assertFalse(p.due(t,WALL+t))
 def test_one_quote_retains_backoff(self):
  p=RetryPolicy();p.attempts=8;p.observe(100);self.assertEqual(p.attempts,8)
 def test_stable_reset(self):
  p=RetryPolicy();p.attempts=8
  for t in range(61):p.observe(t)
  self.assertEqual(p.attempts,0)
 def test_gaps_retain_backoff(self):
  p=RetryPolicy();p.attempts=8
  for t in range(0,100,5):p.observe(t)
  self.assertEqual(p.attempts,8)
 def test_inactive(self):
  for date in ((2026,11,9,16),(2026,11,9,6),(2026,11,8,10)):
   p=RetryPolicy();p.started=0;self.assertFalse(p.due(1000,datetime(*date,tzinfo=ET).timestamp()))
class SupervisorTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.stop=threading.Event();self.quotes=[];self.events=[]
  self.s=StreamSupervisor('fake-key','fake-secret',self.temp.name,self.stop,self.quotes.append,lambda s:None,self.events.append,child=hanging_child);self.s.policy.started=0
 def tearDown(self):self.s.close();self.temp.cleanup()
 def packet(self,q=None,generation=1,seq=1):
  self.s.generation=1;self.s.path=Path(self.temp.name)/'ipc.json';atomic_json(self.s.path,{'generation':generation,'sequence':seq,'quote':q,'status':'test'})
 def test_stale_generation(self):
  q,_=decode_quote('quote',Payload(),WALL);self.packet(q,generation=0);self.s.consume(WALL,1);self.assertFalse(self.quotes)
  self.packet(q,seq=2);self.s.consume(WALL+4,2);self.assertFalse(self.quotes);self.assertIsNone(self.s.policy.last_good)
 def test_duplicate_not_refresh(self):
  q,_=decode_quote('quote',Payload(),WALL);self.packet(q);self.s.consume(WALL,1);self.packet(q,seq=2);self.s.consume(WALL+1,2)
  self.assertEqual(len(self.quotes),1);self.assertEqual(self.s.policy.last_good,1);self.assertEqual(self.quotes[0]['received'],WALL)
 def test_no_quote_no_reset(self):
  self.packet();self.s.consume(WALL,1);self.assertIsNone(self.s.policy.last_good)
 def test_malformed(self):
  self.packet();self.s.path.write_text('{');self.s.consume(WALL,1);self.assertEqual(self.s.detail['status'],'ipc_read_unavailable')
 def test_spawn_hang_replaced(self):
  self.s.start(WALL);old=self.s.process;pid=old.pid;deadline=time.monotonic()+5
  while not self.s.path.exists() and time.monotonic()<deadline:time.sleep(.02)
  self.assertTrue(self.s.path.exists());self.s.consume(time.time(),1);self.assertEqual(self.s.detail['status'],'test_hang')
  self.s.start(WALL+61);self.assertNotEqual(self.s.process.pid,pid);self.assertTrue(old._closed);self.assertEqual(self.s.generation,2)
 def test_stop_no_spawn(self):
  self.stop.set();self.s.start(WALL);self.assertIsNone(self.s.process);self.assertFalse(self.events)
 def test_failed_retire_no_second(self):
  class Stuck:
   def is_alive(self):return True
   def terminate(self):pass
   def kill(self):pass
   def join(self,n):pass
  self.s.process=Stuck()
  try:
   with self.assertRaises(RuntimeError):self.s.start(WALL)
   self.assertEqual(self.s.generation,0);self.assertFalse(self.events)
  finally:self.s.process=None
 def test_no_credentials_in_events(self):
  self.s.start(WALL);out=json.dumps(self.events)+json.dumps(self.s.status(WALL,1));self.assertNotIn('fake-secret',out);self.assertNotIn('fake-key',out)
if __name__=='__main__':unittest.main()

class ChildCallbackTests(unittest.TestCase):
 def test_connection_subscription_parse_and_sanitized_failure(self):
  import sys,types
  from unittest.mock import patch
  from v113_stream_process import child_main
  calls=[]
  class API:
   def set_stream_logger(self,**kw):pass
   def add_endpoint(self,*args):calls.append(('endpoint',args))
  class Client:
   def __init__(self,*args,**kw):self.api_client=API();calls.append(('construct',kw))
   def set_token_dir(self,d):pass
   def connect_and_loop_forever(self,**kw):
    self.on_connect_success(self,self.api_client,'test-session')
    self.on_subscribe_success(self)
    self.on_quotes_message(self,'quote',Payload(ts=time.time()*1000))
    self.on_quotes_message(self,'quote',None)
    raise ValueError('secret-that-must-not-be-exported')
  def subscribe(api,session):calls.append(('subscribe',session));return NS(status_code=200,json=lambda:{})
  a=types.ModuleType('webull.data.data_streaming_client');a.DataStreamingClient=Client
  with tempfile.TemporaryDirectory() as d,patch.dict(sys.modules,{'webull.data.data_streaming_client':a}),patch('v113_stream_process.subscribe_spy',subscribe):
   child_main('fake-key','fake-secret',d,7)
   raw=(Path(d)/'stream.json').read_text();state=json.loads(raw)
   self.assertEqual(state['generation'],7);self.assertEqual(state['subscription_http'],200);self.assertEqual(state['accepted'],1)
   self.assertEqual(state['rejected']['parse_exception'],1);self.assertEqual(state['error_type'],'ValueError')
   self.assertNotIn('secret-that',raw);self.assertNotIn('fake-key',raw)
   self.assertIn(('endpoint',('us','api.sandbox.webull.com')),calls)
   self.assertEqual([c for c in calls if c[0]=='subscribe'][0][1],'test-session')
