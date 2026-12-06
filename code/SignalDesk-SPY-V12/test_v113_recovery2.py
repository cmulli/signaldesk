"""Nov5 failure chains and protected degradation. Offline, no broker/API calls."""
import copy, queue, unittest
from unittest.mock import patch
from test_v11_ai import filled, fixture, wait, decision
from v11_ai_engine import Engine
from v11_ai_features import session
from v11_ai_worker import Worker

class ProtectedRecovery(unittest.TestCase):
    def setUp(self):
        self.e,self.w,self.t,self.s,self.q,self.c,self.ev=filled()
        self.p=self.e.s['lanes']['0DTE']['position'];self.p['ai_review_at']=self.t
        self.e.pending_packet=None
    def fresh(self,n):
        self.s.update(ts=n,received=n)
        for q in self.q.values():q.update(ts=n,received=n)
        self.e.context['asof']=n
        b=self.e.s['broker'];b.update(positions={self.p['symbol']:1},open_orders=[])
        for key in ('positions_at','balance_at','open_orders_at'):b[key]=n
    def manage(self,age):
        n=self.t+age
        self.e.manage_positions(n,self.s,self.q,self.c,True,(self.s['bid']+self.s['ask'])/2,True,session(n)['day'],session(n)['minute'])
    def response(self,age,action='HOLD'):
        n=self.t+age;self.fresh(n);self.e.next_request=0
        packet=self.e.make_packet(n,self.s,self.q,self.c);self.assertIsNotNone(packet)
        d=wait('0DTE');d.update(action=action,symbol=self.p['symbol'],position_id=self.p['buy_id'])
        result={'ok':True,'snapshot_id':packet['snapshot_id'],'decision':{'snapshot_id':packet['snapshot_id'],'regime':'TRANSITION','decisions':[d,wait('NEXT')]}}
        self.fresh(n+4)
        self.assertTrue(self.e.apply_decision(result,n+4,self.s,self.q,self.c))
    def test_both_recorded_failure_chains_do_not_sell_healthy_position(self):
        for failures,exit_age in [((16.231,25.338),30.198),((16.386,25.048),30.156)]:
            self.setUp()
            for age in failures:self.e.model_failure(self.t+age,'await_response_headers timeout')
            self.fresh(self.t+exit_age);self.manage(exit_age)
            self.assertFalse(self.p.get('exit_reason'));self.assertTrue(self.p['ai_degraded'])
            self.assertEqual(self.p['ai_review_at'],self.t)
            self.assertTrue(self.e.s['ai_recovery']['required'])
            self.assertFalse(self.e.s['lanes']['0DTE']['pending'])
    def test_continued_healthy_protection_no_arbitrary_time_sale(self):
        for age in (30,60,120,600):
            self.fresh(self.t+age);self.manage(age)
            self.assertFalse(self.p.get('exit_reason'))
        self.assertEqual(len([e for e in self.ev if e['event']=='ai_protected_degraded']),1)
    def test_structure_stop_wins_during_outage(self):
        self.fresh(self.t+40);self.s.update(bid=self.p['stop_spy']-.02,ask=self.p['stop_spy']-.01);self.manage(40)
        self.assertEqual(self.p['exit_reason'],'AI structure stop invalidated')
    def test_premium_stop_wins_during_outage(self):
        self.fresh(self.t+40);self.q[self.p['symbol']]['bid']=self.p['entry']*.79;self.manage(40)
        self.assertEqual(self.p['exit_reason'],'20% initial premium protection')
    def test_missing_protection_latches_and_waits_for_fresh_execution(self):
        for field in ('quote','spy','broker','unknown_order','missing_position'):
            self.setUp();self.fresh(self.t+40)
            if field=='quote':self.q[self.p['symbol']]['ts']=self.t
            elif field=='spy':self.s['ts']=self.t
            elif field=='broker':self.e.s['broker']['positions_at']=self.t
            elif field=='unknown_order':self.e.s['broker']['open_orders']=['external']
            else:self.e.s['broker']['positions']={}
            self.manage(40);self.assertIn('Local protection unavailable',self.p['exit_reason'])
            if field=='quote':self.assertIsNone(self.e.s['lanes']['0DTE']['pending'])
            self.fresh(self.t+41);self.manage(41)
            self.assertIn('Local protection unavailable',self.p['exit_reason'])
    def test_two_fresh_applied_reviews_restore_recovery_not_one(self):
        self.e.model_failure(self.t+8,'timeout');self.response(10)
        self.assertTrue(self.e.s['ai_recovery']['required']);self.assertEqual(self.e.s['ai_recovery']['successes'],1)
        self.response(20);self.assertFalse(self.e.s['ai_recovery']['required'])
    def test_failure_between_successes_resets_recovery(self):
        self.e.model_failure(self.t+8,'timeout');self.response(10)
        self.e.model_failure(self.t+15,'second timeout');self.response(20)
        self.assertTrue(self.e.s['ai_recovery']['required']);self.assertEqual(self.e.s['ai_recovery']['successes'],1)
    def test_restart_preserves_recovery_and_exit_latch(self):
        self.e.model_failure(self.t+8,'timeout');self.p['exit_reason']='Session exit'
        e=Engine(copy.deepcopy(self.e.s));self.assertTrue(e.s['ai_recovery']['required'])
        self.assertEqual(e.s['lanes']['0DTE']['position']['exit_reason'],'Session exit')
    def test_late_hold_cannot_clear_local_exit(self):
        self.p['exit_reason']='Session exit';before=self.p['ai_review_at'];self.response(10)
        self.assertEqual(self.p['exit_reason'],'Session exit');self.assertEqual(self.p['ai_review_at'],before)
    def test_budget_exhaustion_does_not_disable_local_protection(self):
        self.e.api_budget={'entry_allowed':False,'available':False};self.e.model_failure(self.t+8,'dollar_limit')
        self.fresh(self.t+40);self.manage(40);self.assertFalse(self.p.get('exit_reason'))
        self.q[self.p['symbol']]['bid']=self.p['entry']*.75;self.manage(41)
        self.assertEqual(self.p['exit_reason'],'20% initial premium protection')
    def test_session_exit_still_bounds_degraded_holding(self):
        from datetime import datetime
        from v11_rules import ET
        dt=datetime.fromtimestamp(self.t,ET).replace(hour=15,minute=45,second=0)
        age=dt.timestamp()-self.t;self.fresh(self.t+age);self.manage(age)
        self.assertEqual(self.p['exit_reason'],'Session exit')
    def test_pending_other_lane_does_not_block_local_protection(self):
        self.e.s['lanes']['NEXT']['pending']={'id':'pending','kind':'buy','contract':self.c[0]}
        self.e.manage_pending=lambda *a:None
        self.fresh(self.t+40);self.q[self.p['symbol']]['bid']=1;self.manage(40)
        self.assertEqual(self.p['exit_reason'],'20% initial premium protection')
    def test_management_snapshot_allowed_with_other_lane_pending(self):
        self.e.s['lanes']['NEXT']['pending']={'id':'pending','kind':'buy','contract':self.c[0]}
        self.response(2)
        self.assertEqual(self.p['ai_review_at'],self.t+2)
    def test_two_lane_exact_reviews_required_for_recovery(self):
        other=copy.deepcopy(self.p);other.update(buy_id='other-position')
        self.e.s['lanes']['NEXT']['position']=other
        self.e.model_failure(self.t+1,'timeout')
        packet={'captured_at':self.t+2,'snapshot_id':'fresh'}
        self.p['ai_review_at']=self.t+2
        self.e.recovery_success(packet,self.t+6)
        self.assertEqual(self.e.s['ai_recovery']['successes'],0)
        other['ai_review_at']=self.t+2
        self.e.recovery_success(packet,self.t+6)
        self.assertEqual(self.e.s['ai_recovery']['successes'],1)
    def test_recovery_gate_persists_flat_restart_and_resets_partial_success(self):
        e,w,t,s,q,c,ev=fixture();e.model_failure(t,'timeout')
        e.s['ai_recovery'].update(successes=1,last_capture=t)
        restarted=Engine(copy.deepcopy(e.s))
        self.assertTrue(restarted.s['ai_recovery']['required'])
        self.assertEqual(restarted.s['ai_recovery']['successes'],0)
    def test_queued_buy_is_blocked_after_failure(self):
        from test_v11_ai import submit
        from v11_transmission import validate
        e,w,t,s,q,c,ev=fixture();submit(e,t,s,q,c)
        command=copy.deepcopy(w.sent[-1]);e.model_failure(t+.2,'timeout')
        with self.assertRaisesRegex(ValueError,'recovery'):
            validate(e,command,t+.3,s,q)
    def test_latency_and_backoff_logged_without_secrets(self):
        self.e.accept_result({'ok':False,'snapshot_id':'retired','error':'timeout','stage':'await_response_headers','timings_seconds':{'send':.2},'scheduled_backoff':.25,'transport_failure_streak':2},self.t,self.s,self.q,self.c)
        e=[e for e in self.ev if e['event']=='ai_api_result'][-1]
        self.assertEqual(e['scheduled_backoff'],.25);self.assertEqual(e['stage'],'await_response_headers')

class FlatRecovery(unittest.TestCase):
    def test_probe_can_run_but_enter_cannot_reuse_recovery_decision(self):
        e,w,t,s,q,c,ev=fixture();e.model_failure(t,'timeout')
        for age in (1,30,60):
            n=t+age;s.update(ts=n,received=n);e.context['asof']=n
            for quote in q.values():quote.update(ts=n,received=n)
            for k in ('balance_at','positions_at','open_orders_at'):e.s['broker'][k]=n
            p=e.make_packet(n,s,q,c);self.assertIsNotNone(p)
            e.apply_decision({'snapshot_id':p['snapshot_id'],'decision':decision(p)},n+.1,s,q,c)
            if age<60:self.assertFalse(e.s['lanes']['0DTE']['pending'])
        self.assertTrue(e.s['lanes']['0DTE']['pending'])

class WorkerRecovery(unittest.TestCase):
    def test_consecutive_failures_bounded_backoff_and_rate_limit(self):
        w=Worker.__new__(Worker);w.held=True;w.transport_failures=0;w.outbox=queue.Queue()
        for expected in (.25,.25,2,2,10,10):
            w.active='s';w.outbox.put({'ok':False,'retryable_transport':True,'backoff':10})
            with patch('v11_ai_worker.time.monotonic',return_value=100):r=w.poll()
            self.assertEqual(r['scheduled_backoff'],expected)
        w.active='s';w.outbox.put({'ok':False,'retryable_transport':True,'http_status':429,'backoff':0})
        with patch('v11_ai_worker.time.monotonic',return_value=100):r=w.poll()
        self.assertEqual(r['scheduled_backoff'],60.1)
        w.active='s';w.outbox.put({'ok':True});w.poll();self.assertEqual(w.transport_failures,0)

if __name__=='__main__':unittest.main()
