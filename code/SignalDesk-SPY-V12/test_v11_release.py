"""V11 release acceptance with synthetic data; no SDK, credentials or orders."""
import copy
import threading
import time
import types
import unittest
from unittest.mock import patch
from test_v11 import ready, at, spy, option, contract, pending_buy, open_position, manage, FakeWorker
from v11_engine import Engine
from v11_rules import Engine as ORB
from v11_timing import RequestBudget, poll_delay, OPTION_POLL_SECONDS
from v11_broker import Worker, BrokerError
import test_v11_account as account


class TimingTests(unittest.TestCase):
    def test_quota_allows_burst_but_never_31_in_window(self):
        b=RequestBudget()
        for n in range(30):
            self.assertEqual(b.delay('place',n/100),0)
            b.record('place',n/100)
        self.assertGreater(b.delay('place',60),0)
        self.assertEqual(b.delay('place',60.1),0)
        b.record('place',60.1)
        self.assertGreater(b.delay('place',60.1),0)
        self.assertEqual(b.delay('replace',1),0)

    def test_backoff_is_endpoint_specific(self):
        b=RequestBudget();b.backoff('place',10)
        self.assertAlmostEqual(b.delay('place',20),50.1)
        self.assertEqual(b.delay('cancel',20),0)

    def test_snapshot_pacing_includes_response_time(self):
        self.assertAlmostEqual(poll_delay(10,10.4,OPTION_POLL_SECONDS),1.61)
        self.assertEqual(poll_delay(10,13,OPTION_POLL_SECONDS),0)
        starts=[n*OPTION_POLL_SECONDS for n in range(100)]
        for start in starts:
            self.assertLessEqual(sum(start<=t<start+60 for t in starts),30)

    def test_worker_no_artificial_gap_and_skips_cost_no_quota(self):
        stop=threading.Event();wake=threading.Event();seen=[]
        def before(c,now):
            if c.get('bad'):raise ValueError('retired')
        w=Worker(types.SimpleNamespace(execute=lambda c:seen.append(c) or {}),stop,before,wake)
        try:
            w.send({'op':'place','bad':True})
            self.assertTrue(w.results.get(timeout=1)['skipped'])
            self.assertEqual(len(w.budget.sent['place']),0)
            w.send({'op':'place'});first=w.results.get(timeout=1)
            w.send({'op':'place'});second=w.results.get(timeout=1)
            self.assertLess(second['transmitted_at']-first['transmitted_at'],1)
            self.assertEqual(len(seen),2);self.assertTrue(wake.is_set())
        finally:stop.set();w.thread.join(1)

    def test_quote_or_intent_expiring_during_validation_never_transmits(self):
        for field in ('valid_until','expires'):
            with self.subTest(field=field):
                stop=threading.Event();seen=[]
                def before(command,now):command[field]=time.time()-.01
                w=Worker(types.SimpleNamespace(execute=lambda c:seen.append(c)),stop,before)
                try:
                    w.send({'op':'place','expires':time.time()+1})
                    result=w.results.get(timeout=1)
                    self.assertTrue(result['skipped']);self.assertFalse(seen)
                    self.assertEqual(len(w.budget.sent['place']),0)
                finally:stop.set();w.thread.join(1)

    def test_sdk_429_diagnostics_apply_backoff(self):
        stop=threading.Event()
        def execute(c):raise BrokerError('SDK request failed',diagnostics={'http_status':'429'})
        w=Worker(types.SimpleNamespace(execute=execute),stop)
        try:
            w.send({'op':'place'})
            self.assertFalse(w.results.get(timeout=1)['ok'])
            self.assertGreater(w.budget.delay('place',time.monotonic()),59)
            self.assertEqual(w.budget.delay('cancel',time.monotonic()),0)
        finally:stop.set();w.thread.join(1)


class EntryReleaseTests(unittest.TestCase):
    def setup_entry(self, age=2.5):
        t=at(9,50);e,w,b=ready(t=t);p=pending_buy(e,t)
        p.update(source_ts=t-age,entry_type='CONTINUATION',level=100.4);e.initialize_entry(p,t)
        q=option(t-age);q['received']=t-.1
        return e,w,p,q,t

    def test_existing_eligible_quote_sends_without_new_tick(self):
        e,w,p,q,t=self.setup_entry()
        e.manage_positions(t,spy(t),{contract()['symbol']:q},[contract()],True,100.58,True,'2026-10-12',590)
        self.assertTrue(p.get('id'));self.assertTrue(any(c['op']=='place' for c in w.sent))

    def test_stale_quote_waits_then_fresh_quote_sends(self):
        e,w,p,q,t=self.setup_entry(3.1)
        e.manage_positions(t,spy(t),{contract()['symbol']:q},[contract()],True,100.58,True,'2026-10-12',590)
        self.assertFalse(p.get('id'));self.assertIs(e.s['lanes']['0DTE']['pending'],p)
        q.update(ts=t+.1,received=t+.1)
        e.manage_positions(t+.1,spy(t+.1),{contract()['symbol']:q},[contract()],True,100.58,True,'2026-10-12',590)
        self.assertTrue(p.get('id'))

    def test_stale_quote_at_send_is_rejected(self):
        e,w,p,q,t=self.setup_entry();e.send_order('0DTE',p,1.03,t)
        cmd=w.sent[-1]
        with self.assertRaisesRegex(ValueError,'3 seconds'):
            e.validate_buy_command(cmd,t+.6,spy(t+.6),{contract()['symbol']:q})

    def test_exact_cash_reservation_failure_visible(self):
        e,w,p,q,t=self.setup_entry();b=e.s['broker']['balance']
        b.update(cash=100,settled_cash=100,option_buying_power=100)
        e.manage_positions(t,spy(t),{contract()['symbol']:q},[contract()],True,100.58,True,'2026-10-12',590)
        self.assertIsNone(e.s['lanes']['0DTE']['pending'])
        self.assertIn('$100.00',e.s['entry_diagnostics']['0DTE']['reason'])
        self.assertIn('$109.00',e.s['entry_diagnostics']['0DTE']['reason'])

    def test_shadow_selection_does_not_overwrite_live_diagnostics(self):
        e,w,p,q,t=self.setup_entry()
        e.s['entry_diagnostics']={'0DTE':{'reason':'keep'}}
        ORB.candidate(e,'CALL','0DTE',[contract()],{contract()['symbol']:q},100.58,t)
        self.assertEqual(e.s['entry_diagnostics']['0DTE']['reason'],'keep')

    def test_same_engine_turn_dispatches_new_signal(self):
        e,w,p,q,t=self.setup_entry();e.s['lanes']['0DTE']['pending']=None
        def create(*args):
            e.s['lanes']['0DTE']['pending']=p
        with patch.object(e,'continuation_step',side_effect=create),patch.object(e,'reversal_step'),patch.object(e,'research_step'),patch.object(e,'trend_research_step'):
            e.step(t,spy(t),{contract()['symbol']:q},[contract()],e.bars,t)
        self.assertTrue(p.get('id'))


class ORBExpiryTests(unittest.TestCase):
    def fixture(self,age=300):
        t=at(9,55);e,w,b=ready(t=t)
        e.s['vwap']={'ready':True,'value':100}
        e.s.update(armed=True,setup={'side':'CALL','level':100.1,'time':t-age,'stage':'reclaim','confirm':t-4})
        return e,t

    def test_expiry_requires_fresh_inside_reset_not_reseed(self):
        e,t=self.fixture()
        ORB.step(e,t,spy(t,100.3),{},[])
        self.assertIsNone(e.s['setup']);self.assertFalse(e.s['armed'])
        ORB.step(e,t+1,spy(t+1,100.4),{},[])
        self.assertIsNone(e.s['setup'])
        ORB.step(e,t+2,spy(t+2,100),{},[])
        ORB.step(e,t+6,spy(t+6,100),{},[]);self.assertFalse(e.s['armed'])
        ORB.step(e,t+7,spy(t+7,100),{},[]);self.assertTrue(e.s['armed'])
        ORB.step(e,t+8,spy(t+8,100.3),{},[])
        self.assertEqual(e.s['setup']['time'],t+8)

    def test_restart_and_health_loss_cannot_refresh_setup_age(self):
        e,t=self.fixture(250)
        restored=Engine(copy.deepcopy(e.s),worker=FakeWorker())
        self.assertFalse(restored.s['armed']);self.assertIsNone(restored.s['setup'])
        ORB.step(e,t,None,{},[])
        self.assertFalse(e.s['armed']);self.assertEqual(e.s['reset_since'],0)

    def test_original_expiry_follows_pending_buy(self):
        e,t=self.fixture(299)
        q=option(t);ORB.step(e,t,spy(t,100.3),{contract()['symbol']:q},[contract()])
        p=e.s['lanes']['0DTE']['pending'];self.assertIsNotNone(p)
        self.assertEqual(p['setup_expires_at'],t+1)
        self.assertEqual(e.working_entry_reason(p,t+1,True,100.3,True,595),'Original setup expired')


class ExitReleaseTests(unittest.TestCase):
    def test_both_targets_ten(self):
        for lane,bid,targeted in [('NEXT',1.10,True),('NEXT',1.09,False),('0DTE',1.09,False),('0DTE',1.10,True)]:
            with self.subTest(lane=lane,bid=bid):
                t=at(9,50);e,w,b=ready(t=t);p=open_position(e,t,entry=1)
                if lane=='NEXT':
                    e.s['lanes']['NEXT']['position']=p;e.s['lanes']['0DTE']['position']=None
                manage(e,t,bid=bid)
                self.assertEqual(bool(p.get('exit_reason')),targeted)
                if targeted:self.assertEqual(p['exit_reason'],'10% premium target')

    def test_setup_stop_still_preempts_next_target(self):
        t=at(9,50);e,w,b=ready(t=t);p=open_position(e,t,entry=1)
        e.s['lanes']['NEXT']['position']=p;e.s['lanes']['0DTE']['position']=None
        manage(e,t,bid=1.25,mid=99.7)
        self.assertEqual(p['exit_reason'],'SPY setup invalidated')

    def test_reconciled_paper_loss_does_not_lock(self):
        e,t=account.ready();e.s['trades']=[{'gross':-300,'net':-300}];e.s['applied_ids']=['b','s']
        account.snapshot(e,t+10,2700)
        self.assertFalse(e.s['account_guard']['locked'])
        self.assertFalse(e.s['config']['daily_loss_lock_enabled'])
        self.assertFalse(account.problem(e.s,t+10))
