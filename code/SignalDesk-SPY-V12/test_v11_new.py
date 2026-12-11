import tempfile,unittest
from datetime import datetime
from test_v11 import ready,at,open_position,option,spy,detail
from v11_transmission import validate
from v11_history import Recorder,load,reduce_points,start_date
from v11_monitor import health
from v11_stream_watch import StreamWatch
from v11_rules import ET
class TransmissionChecks(unittest.TestCase):
 def pending(self):
  e,w,b=ready();t=at(10,0);pos=open_position(e,t);pos['exit_reason']='SPY setup invalidated'
  p={'id':'sd113'+'f'*27,'kind':'sell','contract':pos['contract'],'reason':pos['exit_reason'],'sent_at':t,'time':t,'leg_id':'leg'}
  e.s['lanes']['0DTE']['pending']=p
  return e,w,p,t
 def test_sell_place_refreshes_bid_without_raising_limit(self):
  e,w,p,t=self.pending();cmd={'op':'place','lane':'0DTE','kind':'sell','id':p['id'],'price':1.20,'queued_at':t}
  validate(e,cmd,t+2,spy(t+2),{p['contract']['symbol']:option(t+2,1.04,1.05)})
  self.assertEqual(cmd['price'],1.03);self.assertEqual(p['desired_limit'],1.03);self.assertNotIn('confirmed_limit',p)
  cmd['price']=.99;validate(e,cmd,t+3,spy(t+3),{p['contract']['symbol']:option(t+3,1.04,1.05)});self.assertEqual(cmd['price'],.99)
 def test_stale_sell_quote_never_transmits(self):
  e,w,p,t=self.pending();cmd={'op':'place','lane':'0DTE','kind':'sell','id':p['id'],'price':1.2}
  with self.assertRaises(ValueError):validate(e,cmd,t+10,spy(t+10),{p['contract']['symbol']:option(t)})
 def test_fill_waiting_in_results_retires_queued_commands(self):
  for op in ('replace','cancel','detail'):
   e,w,p,t=self.pending();d=detail(p['id'],1.1,side='SELL');d['filled_time']=t+1;d['leg_id']='leg'
   w.result({'op':'detail','id':p['id'],'lane':'0DTE','kind':'sell'},t+1,d)
   with self.assertRaises(ValueError):validate(e,{'op':op,'id':p['id'],'lane':'0DTE','kind':'sell','price':1,'leg_id':'leg'},t+2,spy(t+2),{})
   self.assertIsNone(e.s['lanes']['0DTE']['position']);self.assertEqual(len(e.s['trades']),1)
 def test_abandoned_placement_has_no_followup_detail(self):
  e,w,p,t=self.pending();e.s['lanes']['0DTE']['pending']=None
  with self.assertRaises(ValueError):validate(e,{'op':'detail','id':p['id'],'lane':'0DTE','kind':'sell'},t,spy(t),{})
 def test_profit_lock_does_not_force_exit(self):
  e,w,b=ready();t=at(10,0);pos=open_position(e,t);e.s['account_guard']['locked']=True
  e.manage_positions(t,spy(t),{pos['symbol']:option(t,1.05,1.06)},[],True,100.5,True,'2026-10-12',600)
  self.assertIsNone(e.s['lanes']['0DTE']['pending'])
 def test_first_sell_amend_eligible_after_three_seconds(self):
  from test_v11_execution import RecoveryTests
  from test_v11 import manage
  e,w,p,t,events=RecoveryTests().setup_exit()
  before=len(w.sent);manage(e,t+3.2,bid=1.90)
  self.assertTrue(any(c['op']=='replace' for c in w.sent[before:]))
class HistoryAndHealth(unittest.TestCase):
 def test_range_identity_and_exact_records(self):
  e,w,b=ready();t=at(10,0)
  with tempfile.TemporaryDirectory() as folder:
   rec=Recorder(folder)
   for i,value in enumerate((1000000,1000030,999980,1000010)):
    e.s['broker']['balance']['equity']=value;e.s['broker']['balance_at']=t+i*10;rec.record(e.s,t+i*10,'fixture')
   d=load(folder,'1D',t+40,'fixture');self.assertEqual(len(d['points']),4);self.assertEqual(d['change'],10)
   self.assertEqual(load(folder,'1D',t+40,'another')['points'],[])
   rec.record(e.s,t+40,'fixture');self.assertEqual(len(load(folder,'1D',t+40,'fixture')['points']),4)
 def test_dense_history_preserves_actual_extremes(self):
  points=[{'equity':i%117,'time':i} for i in range(5000)];points[1234]['equity']=-999;points[4321]['equity']=999
  out=reduce_points(points);self.assertIn(points[1234],out);self.assertIn(points[4321],out);self.assertTrue(all(p in points for p in out));self.assertLessEqual(len(out),1800)
 def test_independent_heartbeat_and_quote_health(self):
  e,w,b=ready();t=at(10,0);s={**e.s,'now':t,'spy':spy(t)}
  self.assertIn('Trader heartbeat missing or stale',health(s,t+60)['alerts']);s['now']=t+60
  self.assertIn('Webull SPY bid/ask quote unavailable or stale',health(s,t+60)['alerts'])
 def test_calendar_ranges(self):
  t=datetime(2026,3,31,12,tzinfo=ET).timestamp();self.assertEqual(str(start_date('1M',t)),'2026-02-28')
  for r in ('1D','1W','1M','6M','1Y','YTD'):self.assertLessEqual(start_date(r,t),datetime.fromtimestamp(t,ET).date())
 def test_stream_reconnect_bound_and_recovery(self):
  w=StreamWatch();t=at(8,0);self.assertFalse(w.should_reconnect(t,0));self.assertTrue(w.should_reconnect(t+46,0));self.assertFalse(w.should_reconnect(t+50,0))
  self.assertTrue(w.should_reconnect(t+107,0));self.assertTrue(w.should_reconnect(t+168,0));self.assertFalse(w.should_reconnect(t+230,0))
  self.assertFalse(w.should_reconnect(t+231,t+230));self.assertTrue(w.should_reconnect(t+280,t+230))
  self.assertFalse(w.should_reconnect(datetime(2026,10,24,10,tzinfo=ET).timestamp(),0))
 def test_daily_closes_and_multiday_load(self):
  from v11_history import daily_closes,chart_points,last_value_reduce,trim_intraday
  e,w,b=ready()
  with tempfile.TemporaryDirectory() as folder:
   rec=Recorder(folder)
   t1=datetime(2026,11,16,10,0,tzinfo=ET).timestamp()
   t2=datetime(2026,11,17,10,0,tzinfo=ET).timestamp()
   t3=datetime(2026,11,17,15,30,tzinfo=ET).timestamp()
   for t,value in ((t1,100), (t1+10,110), (t2,110), (t3,125)):
    e.s['broker']['balance']['equity']=value;e.s['broker']['balance_at']=t;rec.record(e.s,t,'fixture')
   d=load(folder,'1W',t3+60,'fixture')
   self.assertEqual([p['equity'] for p in d['points']],[110,125])
   self.assertEqual(d['grain'],'day')
   self.assertEqual(d['end_equity'],125)
   self.assertNotIn('V11',d.get('source',''))
   self.assertNotIn('installation',d.get('source','').lower())
  pts=[{'day':'2026-11-15','equity':10,'time':1},{'day':'2026-11-15','equity':12,'time':2},{'day':'2026-11-16','equity':15,'time':3}]
  self.assertEqual([p['equity'] for p in daily_closes(pts)],[12,15])
 def test_intraday_trims_flat_tails_and_keeps_last_value(self):
  from v11_history import last_value_reduce,trim_intraday,chart_points
  day='2026-11-23'
  def pt(h,m,eq):
   t=datetime(2026,11,23,h,m,tzinfo=ET).timestamp()
   return {'day':day,'time':t,'equity':eq}
  # Premarket flat, move during RTH, long flat after 16:00.
  points=[pt(7,39,100)]+[pt(8,m,100) for m in (0,15,30,45)]+[pt(9,30,100),pt(10,0,110),pt(12,0,120),pt(15,0,130),pt(16,0,130)]+[pt(17,m,130) for m in (0,15,30,45)]+[pt(18,48,130)]
  trimmed=trim_intraday(points)
  self.assertGreaterEqual(trimmed[0]['time'],pt(9,30,100)['time'])
  self.assertLessEqual(trimmed[-1]['time'],pt(16,0,130)['time'])
  self.assertEqual(trimmed[-1]['equity'],130)
  needle=[{'time':i,'day':day,'equity':0 if i==3 else (100 if i==4 else 10)} for i in range(20)]
  out=last_value_reduce(needle,4)
  self.assertFalse(any(p['equity']==0 for p in out))
  self.assertTrue(any(p['equity']==100 for p in out))
  plotted,grain=chart_points(points,'1D')
  self.assertEqual(grain,'intraday')
  self.assertLessEqual(plotted[-1]['time'],pt(16,0,130)['time'])
  # A multi-day range with only one recorded day falls back to intraday.
  single,grain=chart_points(points,'1M')
  self.assertEqual(grain,'intraday')
 def test_month_calendar_places_weekdays_and_uses_recorded_pl(self):
  from v11_history import month_calendar
  e,w,b=ready()
  with tempfile.TemporaryDirectory() as folder:
   rec=Recorder(folder)
   e.s['account_guard']['start_equity']=1000
   e.s['account_guard']['adjustments']=0
   e.s['account_guard']['cash_adjustments']=[]
   t16=datetime(2026,11,16,16,0,tzinfo=ET).timestamp()
   t17=datetime(2026,11,17,16,0,tzinfo=ET).timestamp()
   now=datetime(2026,11,24,16,30,tzinfo=ET).timestamp()
   e.s['broker']['balance']['equity']=1010;e.s['broker']['balance_at']=t16;rec.record(e.s,t16,'fixture')
   e.s['account_guard']['start_equity']=1010
   e.s['broker']['balance']['equity']=1006;e.s['broker']['balance_at']=t17;rec.record(e.s,t17,'fixture')
   cal=month_calendar(folder,2026,11,now,'fixture')
   self.assertEqual(cal['label'],'2026-11')
   self.assertEqual(len(cal['weeks']),5)
   self.assertEqual(cal['weeks'][0][0]['day'],1)
   self.assertEqual(cal['weeks'][0][0]['weekday'],0)
   self.assertEqual(cal['weeks'][0][0]['kind'],'weekend')
   self.assertIsNone(cal['weeks'][0][0]['pl'])
   mon=cal['weeks'][2][1]
   self.assertEqual(mon['day'],16);self.assertEqual(mon['weekday'],1);self.assertEqual(mon['pl'],10);self.assertEqual(mon['kind'],'up')
   tue=cal['weeks'][2][2]
   self.assertEqual(tue['day'],17);self.assertEqual(tue['pl'],-4);self.assertEqual(tue['kind'],'down')
   fri=cal['weeks'][1][5]
   self.assertEqual(fri['day'],13);self.assertEqual(fri['pl'],0);self.assertEqual(fri['kind'],'flat')
   today=cal['weeks'][3][2]
   self.assertEqual(today['day'],24);self.assertEqual(today['weekday'],2);self.assertTrue(today['is_today']);self.assertEqual(today['kind'],'today')
   fut=cal['weeks'][3][3]
   self.assertEqual(fut['day'],25);self.assertEqual(fut['kind'],'future');self.assertIsNone(fut['pl'])
   empty=month_calendar(folder,2026,11,now,'other')
   self.assertEqual(empty['weeks'][2][1]['pl'],0)
   dec=month_calendar(folder,2026,12,now,'fixture')
   self.assertIsNone(dec['weeks'][0][0]['day'])
   self.assertIsNone(dec['weeks'][0][1]['day'])
   self.assertEqual(dec['weeks'][0][2]['day'],1)
   self.assertEqual(dec['weeks'][0][2]['weekday'],2)
   self.assertEqual(dec['weeks'][0][2]['kind'],'future')
   d31=next(c for w in dec['weeks'] for c in w if c['day']==31)
   self.assertEqual(d31['weekday'],4)
   self.assertEqual(len(dec['weeks']),5)
   with self.assertRaises(ValueError):month_calendar(folder,2026,13,now,'fixture')
