"""Incident-derived regressions. No model, network provider or broker calls."""
import copy
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from test_v11_ai import filled, wait, fixture
from v11_ai_engine import Engine
from v11_ai_budget import Ledger, BudgetError
from v11_ai_benchmark import example
from v11_ai_client import body, infer
from v11_rules import fresh
from v11_indicators import parse_bars
from v11_ai_features import session
from v111_runtime import evaluate_market
from v112_upgrade import migrate

class Reviews(unittest.TestCase):
    def setUp(self):
        self.e,self.w,self.t,self.s,self.q,self.c,self.ev=filled()
        self.t+=1;self.update(self.t)
        self.p=self.e.s['lanes']['0DTE']['position']
        rows=[dict(time=b['ts'],**{k:b[k] for k in ('open','high','low','close','volume')}) for b in self.e.context['frames']['M1']['bars']]
        self.session_bars=parse_bars({'result':[{'symbol':'SPY','result':rows}]},self.t)
        self.packet=self.e.make_packet(self.t,self.s,self.q,self.c)
        d=wait('0DTE');d.update(action='HOLD',symbol=self.p['symbol'],position_id=self.p['buy_id'])
        self.result={'ok':True,'snapshot_id':self.packet['snapshot_id'],'decision':{'snapshot_id':self.packet['snapshot_id'],'regime':'UPTREND','decisions':[d,wait('NEXT')]}}
    def update(self,n):
        self.s.update(ts=n,received=n)
        for q in self.q.values():q.update(ts=n,received=n)
        self.e.context['asof']=n
        for key in ('positions_at','balance_at','open_orders_at'):self.e.s['broker'][key]=n
    def defer(self,age=4):
        n=self.t+age;self.update(n);self.q[self.p['symbol']]['ts']=n-3.2
        self.assertTrue(self.e.apply_decision(self.result,n,self.s,self.q,self.c))
        self.assertIn('0DTE',self.e.deferred_reviews)
    def test_nine_recorded_quote_age_cases_recover_before_original_deadline(self):
        cases=[(5.5650196,3.0871973,2.062),(3.945936,3.4577885,.089),(3.8733785,3.1049843,.631),
               (3.8538499,3.2503545,.272),(3.9214709,3.5322874,1.584),(4.1752994,4.2266726,.023),
               (3.4439147,3.271142,.041),(5.4351571,3.223733,.408),(5.006521,3.1728985,2.194)]
        for response,source_age,refresh in cases:
            self.setUp();before=self.p['ai_review_at'];n=self.t+response;self.update(n)
            self.q[self.p['symbol']]['ts']=n-source_age
            self.e.apply_decision(self.result,n,self.s,self.q,self.c)
            self.assertEqual(before,self.p['ai_review_at'])
            self.update(n+refresh);self.e.retry_management(n+refresh,self.s,self.q)
            self.assertEqual(self.p['ai_review_at'],self.t);self.assertFalse(self.e.deferred_reviews)
            self.assertFalse(self.p.get('exit_reason'))
    def test_expired_deferred_hold_never_refreshes_review(self):
        before=self.p['ai_review_at'];self.defer();self.update(self.t+10.001)
        self.e.retry_management(self.t+10.001,self.s,self.q)
        self.assertEqual(self.p['ai_review_at'],before);self.assertFalse(self.e.deferred_reviews)
    def test_held_quote_can_be_delayed_or_zero_size_without_false_heartbeat(self):
        for field,value in [('delay',15),('bid_size',0)]:
            self.setUp();before=self.p['ai_review_at'];self.update(self.t+4);self.q[self.p['symbol']][field]=value
            self.e.apply_decision(self.result,self.t+4,self.s,self.q,self.c)
            self.assertEqual(self.p['ai_review_at'],before);self.assertIn('0DTE',self.e.deferred_reviews)
    def test_pending_review_blocks_another_request_without_paying_for_retry(self):
        self.defer();self.e.next_request=0;self.update(self.t+5)
        self.assertIsNone(self.e.make_packet(self.t+5,self.s,self.q,self.c))
    def test_exit_latch_cannot_be_cleared(self):
        self.defer();self.p['exit_reason']='AI management unavailable for 30 seconds';self.update(self.t+5)
        self.e.retry_management(self.t+5,self.s,self.q)
        self.assertEqual(self.p['exit_reason'],'AI management unavailable for 30 seconds')
        self.assertFalse(self.e.deferred_reviews)
    def test_wrong_position_is_retired(self):
        self.defer();self.p['buy_id']='replacement';self.update(self.t+5)
        self.e.retry_management(self.t+5,self.s,self.q)
        self.assertFalse(self.e.deferred_reviews);self.assertNotEqual(self.p['ai_review_at'],self.t)
    def test_new_order_identity_retires_review(self):
        self.defer();self.e.s['lanes']['NEXT']['pending']={'id':'new'};self.update(self.t+5)
        self.e.retry_management(self.t+5,self.s,self.q);self.assertFalse(self.e.deferred_reviews)
    def test_reconfigure_and_restart_retire_waiting_consent(self):
        self.defer();state=copy.deepcopy(self.e.s);self.e.configure(False,'disabled')
        self.assertFalse(self.e.deferred_reviews);self.assertFalse(Engine(state).deferred_reviews)
    def test_unhealthy_spy_does_not_apply_waiting_hold(self):
        self.defer();self.update(self.t+5);self.s['ts']=self.t
        self.e.retry_management(self.t+5,self.s,self.q)
        self.assertFalse(self.e.deferred_reviews);self.assertNotEqual(self.p['ai_review_at'],self.t)
    def test_stop_breach_wins_over_deferred_hold(self):
        self.defer();self.update(self.t+5);self.s.update(bid=self.p['stop_spy']-.02,ask=self.p['stop_spy']-.01)
        self.e.retry_management(self.t+5,self.s,self.q)
        self.assertEqual(self.p['exit_reason'],'AI structure stop invalidated')
    def test_premium_protection_wins_over_hold(self):
        self.defer();self.update(self.t+5);self.q[self.p['symbol']]['bid']=self.p['entry']*.79
        self.e.retry_management(self.t+5,self.s,self.q)
        self.assertEqual(self.p['exit_reason'],'20% initial premium protection')
    def test_exit_response_waits_for_quote_and_latches_exact_position(self):
        self.result['decision']['decisions'][0]['action']='EXIT';self.defer();self.update(self.t+5)
        self.e.retry_management(self.t+5,self.s,self.q)
        self.assertTrue(self.p['exit_reason'].startswith('AI exit:'))
    def test_deferred_tighten_cannot_widen_a_newer_stop(self):
        self.defer();review=self.e.deferred_reviews['0DTE']
        review['decision'].update(action='TIGHTEN',stop_spy=self.p['stop_spy']+.01)
        self.p['stop_spy']+=.02;stop=self.p['stop_spy'];before=self.p['ai_review_at']
        self.update(self.t+5);self.e.retry_management(self.t+5,self.s,self.q)
        self.assertEqual(stop,self.p['stop_spy']);self.assertEqual(before,self.p['ai_review_at'])
        self.assertFalse(self.e.deferred_reviews)
    def test_session_exit_wins_over_deferred_hold(self):
        self.defer();self.update(self.t+5)
        cal=session(self.t+5);cal['exit_due']=True
        with patch('v11_ai_engine.session',return_value=cal):self.e.retry_management(self.t+5,self.s,self.q)
        self.assertEqual(self.p['exit_reason'],'Session exit')
    def test_fill_consumed_before_response_retires_old_position(self):
        self.update(self.t+5)
        def consume(now):
            self.e.s['lanes']['0DTE']['position']=None
            self.e.pending_packet=None
        with patch.object(self.e,'consume',side_effect=consume):
            self.e.step(self.t+5,self.s,self.q,self.c,self.session_bars,self.t+5,ai_result=self.result)
        self.assertTrue(any(e['event']=='ai_response_retired' for e in self.ev))
        self.assertFalse(any(e['event']=='ai_action' for e in self.ev))
    def test_duplicate_response_never_applies_twice(self):
        self.defer();self.update(self.t+5);self.e.retry_management(self.t+5,self.s,self.q)
        count=sum(e['event']=='ai_action' for e in self.ev)
        self.assertFalse(self.e.apply_decision(self.result,self.t+5,self.s,self.q,self.c))
        self.assertEqual(count,sum(e['event']=='ai_action' for e in self.ev))
    def test_received_valid_review_precedes_outage_evaluation(self):
        self.p['ai_review_at']=self.t-24;self.update(self.t+6.1)
        bars=self.session_bars
        self.e.step(self.t+6.1,self.s,self.q,self.c,bars,self.t+6.1,ai_result=self.result)
        self.assertEqual(self.p['ai_review_at'],self.t);self.assertFalse(self.p.get('exit_reason'))
    def test_timeout_does_not_fake_review_or_remove_outage_close(self):
        self.p['ai_review_at']=self.t-24;self.update(self.t+6.1)
        result={'ok':False,'snapshot_id':self.packet['snapshot_id'],'error':'Synthetic timeout'}
        self.e.step(self.t+6.1,self.s,self.q,self.c,self.session_bars,self.t+6.1,ai_result=result)
        self.assertFalse(self.p.get('exit_reason'))
        self.assertTrue(self.p['ai_degraded']);self.assertEqual(self.p['ai_review_at'],self.t-24)
    def test_status_distinguishes_quote_wait_and_exit(self):
        self.defer();self.e.step(self.t+4.1,self.s,self.q,self.c,self.session_bars,self.t+4.1)
        self.assertEqual(self.e.s['ai']['position_reviews']['0DTE']['state'],'waiting_for_quote')
        self.p['exit_reason']='Synthetic latched exit';self.update(self.t+5)
        self.e.step(self.t+5,self.s,self.q,self.c,self.session_bars,self.t+5)
        self.assertEqual(self.e.s['ai']['position_reviews']['0DTE']['state'],'exit_latched')

class ClockAndBudget(unittest.TestCase):
    def test_quote_publication_between_old_clock_and_lock_uses_new_clock(self):
        lock=threading.Lock();market={'spy':{'bid':760,'ask':760.02,'ts':1000.,'received':1000.001},'options':{},'contracts':[],'bars':[],'bars_received':0}
        class Probe:
            def step(self,now,spy,*args,**kw):self.valid=fresh(spy,now,3)
        probe=Probe()
        def publish():
            with lock:market['spy']['received']=1000.001
        callback=threading.Thread(target=publish);callback.start();callback.join(1)
        self.assertFalse(callback.is_alive())
        self.assertFalse(fresh(market['spy'],1000,3))
        with lock: now=evaluate_market(probe,market,clock=lambda:1000.002)
        self.assertTrue(probe.valid);self.assertEqual(now,1000.002)
    def test_health_updates_numeric_age_without_false_transitions(self):
        e,w,t,spy,q,c,events=fixture();spy.update(ts=t+3,received=t)
        e.record_health(t,spy);since=e.s['feed_health']['since']
        e.record_health(t+.2,spy)
        self.assertEqual(len([x for x in events if x['event']=='feed_health_transition']),1)
        self.assertEqual(e.s['feed_health']['since'],since)
        self.assertIn('2.80s',e.s['feed_health']['reason'])
        spy.update(ts=t+.3,received=t+.3);e.record_health(t+.3,spy)
        self.assertEqual(len([x for x in events if x['event']=='feed_health_transition']),2)
        self.assertEqual(e.s['feed_health']['reason'],'Healthy')
    def test_actual_future_source_and_stale_quotes_still_fail(self):
        for ts,received in [(1002,1000),(996,996)]:self.assertFalse(fresh({'bid':760,'ask':760.02,'ts':ts,'received':received},1000,3))
    def test_atomic_snapshot_does_not_contend_with_reservation_lock(self):
        with tempfile.TemporaryDirectory() as d:
            ledger=Ledger(d)
            with ledger.locked():self.assertTrue(Ledger(d).snapshot()['available'])
    def test_lock_busy_is_identified_and_no_request_sent(self):
        with tempfile.TemporaryDirectory() as d:
            with Ledger(d).locked():
                result=infer(example(),'FAKE','gpt-6.1-sol',budget_root=d,opener=lambda *a,**kw:self.fail('POST made'))
            self.assertEqual(result['budget_error_code'],'lock_busy')
            self.assertEqual(Ledger(d).snapshot()['requests'],0)
    def test_corrupt_budget_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d)/'ai-api-budget.json').write_text('{bad')
            self.assertFalse(Ledger(d).snapshot()['available'])
    def test_dollar_and_request_caps_have_distinct_codes(self):
        with tempfile.TemporaryDirectory() as d:
            l=Ledger(d);payload=body(example(),'gpt-6.1-sol');last=None
            for i in range(80):
                try:l.reserve(payload,'entry')
                except BudgetError as e:last=e;break
            self.assertEqual(last.code,'dollar_limit');self.assertLessEqual(l.snapshot()['budget_used_dollars'],18)
            self.assertIsNotNone(l.reserve(payload,'management'))
        with tempfile.TemporaryDirectory() as d:
            l=Ledger(d)
            for _ in range(100):
                ticket=l.reserve(payload,'entry',max_requests=100)
                l.settle(ticket,{'input_tokens':1,'output_tokens':1,'cached_tokens':0,'cache_write_tokens':0})
            with self.assertRaises(BudgetError) as caught:l.reserve(payload,'entry',max_requests=100)
            self.assertEqual(caught.exception.code,'request_ceiling')
    def test_shared_budget_cannot_reset_when_old_file_disappears(self):
        with tempfile.TemporaryDirectory() as d:
            old=Path(d)/'SignalDesk-SPY-V11';new=Path(d)/'SignalDesk-SPY-V11.3';old.mkdir();new.mkdir()
            (old/'ai-api-budget.json').write_text('{"version":1,"days":{}}')
            (new/'api-budget-location.json').write_text('{"sibling":"SignalDesk-SPY-V11"}')
            l=Ledger(new);self.assertEqual(l.path,old/'ai-api-budget.json')
            (old/'ai-api-budget.json').unlink();self.assertFalse(l.snapshot()['available'])

class Upgrade(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.old=Path(self.tmp.name)/'SignalDesk-SPY-V11.2';self.new=Path(self.tmp.name)/'SignalDesk-SPY-V11.3'
        self.old.mkdir();self.new.mkdir();(self.old/'webull_v112_data').mkdir()
        self.budget=Path(self.tmp.name)/'SignalDesk-SPY-V11';self.budget.mkdir()
        e,*_=fixture();self.state=e.s;self.state['version']='SPY V11.2';self.state['account_guard']['locked']=True
        self.write_state()
        (self.budget/'ai-api-budget.json').write_text('{"version":1,"days":{}}')
        (self.old/'ai-key.dpapi').write_bytes(b'FAKE-ENCRYPTED')
        (self.old/'AI-CONNECTION-TEST.json').write_text('{}')
    def write_state(self): (self.old/'webull_v112_data/state.json').write_text(json.dumps(self.state))
    def test_preserves_guard_budget_and_key_without_orders_or_activation(self):
        migrate(self.new);self.assertTrue(json.loads((self.new/'account-guard-seed.json').read_text())['locked'])
        self.assertFalse((self.new/'webull_v113_data/state.json').exists())
        self.assertFalse(json.loads((self.new/'ai-config.json').read_text())['enabled'])
        self.assertEqual(Ledger(self.new).path,self.budget/'ai-api-budget.json')
        self.assertEqual((self.new/'ai-key.dpapi').read_bytes(),b'FAKE-ENCRYPTED')
    def test_idempotent_does_not_overwrite_new_activation(self):
        migrate(self.new);(self.new/'ai-config.json').write_text('{"enabled":true}')
        migrate(self.new);self.assertTrue(json.loads((self.new/'ai-config.json').read_text())['enabled'])
    def test_broker_holding_or_pending_order_blocks_import(self):
        self.state['broker']['positions']={'SPY':1};self.write_state()
        with self.assertRaises(ValueError):migrate(self.new)
        self.assertFalse((self.new/'ai-key.dpapi').exists())
    def test_new_day_gets_fresh_baseline_but_same_day_lock_survives(self):
        from v11_account import refresh
        from datetime import datetime
        from v11_rules import ET
        migrate(self.new);e,w,t,spy,q,c,events=fixture()
        e.s['account_guard']=json.loads((self.new/'account-guard-seed.json').read_text())
        self.assertTrue(refresh(e.s,t)['locked'])
        n=datetime(2026,11,3,8,0,tzinfo=ET).timestamp()
        for op in ('balance','positions','open_orders'):e.s['broker'][op+'_at']=n
        e.s['broker']['balance']['equity']=3029.88
        out=refresh(e.s,n)
        self.assertFalse(out['locked']);self.assertEqual(out['start_equity'],3029.88)
        self.assertEqual(out['day_pl'],0)
    def test_missing_old_state_never_creates_a_fresh_budget(self):
        (self.old/'webull_v112_data/state.json').unlink()
        with self.assertRaises(ValueError):migrate(self.new)
        self.assertFalse((self.new/'ai-api-budget.json').exists())
    def test_missing_shared_ledger_blocks_before_copying_setup(self):
        (self.budget/'ai-api-budget.json').unlink()
        with self.assertRaises(ValueError):migrate(self.new)
        self.assertFalse((self.new/'ai-key.dpapi').exists())
    def test_old_local_pending_blocks_upgrade_even_if_broker_flat(self):
        self.state['lanes']['0DTE']['pending']={'id':'old-order'};self.write_state()
        with self.assertRaises(ValueError):migrate(self.new)
        self.assertFalse((self.new/'ai-config.json').exists())

if __name__=='__main__':unittest.main()
