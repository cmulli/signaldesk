"""Real order lifecycle invariants using an isolated fake broker. No network."""
import copy
import threading
import unittest
from test_v11 import ready, pending_buy, at, option, spy, detail, FakeWorker
from v11_engine import Engine
from v11_entries import price_ceiling
from v11_account import summary, validate_guard
from v11_broker import Worker, replacement_payload


def prepared(name='0DTE'):
    t=at(10,0);events=[];e,w,_=ready(t=t,emit=events.append)
    e.s['vwap']={'ready':True,'value':100};e.s['healthy_since']=t-90
    p=pending_buy(e,t);p['entry_type']='CONTINUATION';p['level']=100.4
    if name!='0DTE':e.s['lanes']['0DTE']['pending']=None;e.s['lanes'][name]['pending']=p
    e.initialize_entry(p,t);e.send_order(name,p,1.01,t)
    w.result(w.sent[-1],t+.2,{},started_at=t+.1);e.consume(t+.2)
    d=detail(p['id'],qty=0,status='SUBMITTED');d.update(limit_price=1.01,filled_time=0)
    w.result({'op':'detail','id':p['id'],'lane':name},t+1,d,started_at=t+.5);e.consume(t+1)
    return e,w,p,t,events


def terminal(e,w,p,t,name='0DTE',status='CANCELLED'):
    d=detail(p['id'],qty=0,status=status);d.update(limit_price=1.01,filled_time=0)
    w.result({'op':'detail','id':p['id'],'lane':name},t,d,started_at=t-.1);e.consume(t)


def reconcile(e,p,t):
    for op,data in [('positions',{}),('open_orders',[])]:
        e.s['broker'].update({op:data,op+'_started_at':t,op+'_at':t+.1})
    p['detail_started_at']=t+.2;p['detail_at']=t+.3


class EntryCorrections(unittest.TestCase):
    def test_caps_at_five_percent_ten_cents_and_premium_limit(self):
        self.assertEqual(price_ceiling(1.01),1.06)
        self.assertEqual(price_ceiling(2.81),2.91)
        self.assertEqual(price_ceiling(3.01),3.01)

    def test_buy_amendment_reaches_valid_option_payload(self):
        e,w,p,t,_=prepared()
        result=replacement_payload({'id':p['id'],'kind':'buy','price':1.05,'leg_id':p['leg_id']})
        self.assertEqual(result['legs'],[{'id':'broker-leg-test','quantity':'1'}])
        self.assertEqual(result['limit_price'],'1.05')

    def test_every_fill_event_checkpoint_has_a_consistent_ledger(self):
        e,w,p,t,_=prepared();snapshots=[]
        e.emit=lambda row:snapshots.append(copy.deepcopy(e.s))
        d=detail(p['id'],price=1.02);d['filled_time']=t+1
        e.apply_fill('0DTE',p,d,t+2)
        self.assertTrue(snapshots)
        for s in snapshots:validate_guard(s)

    def test_put_band_and_original_setup_expiry(self):
        e,w,p,t,_=prepared();p['contract']['option_type']='PUT';p['level']=99.6;p['stop_spy']=100
        self.assertEqual(e.working_entry_reason(p,t+2,True,99.4,True,600),'')
        self.assertIn('chase',e.working_entry_reason(p,t+2,True,99.399,True,600))
        p['setup_expires_at']=t+1
        self.assertIn('setup expired',e.working_entry_reason(p,t+2,True,99.4,True,600))

    def test_cancellation_does_not_invalidate_other_working_buy(self):
        e,w,p,t,_=prepared();other=copy.deepcopy(p);other['id']='second'
        e.s['lanes']['NEXT']['pending']=other
        self.assertEqual(e.working_entry_reason(other,t+2,True,100.5,True,600),'')
        e.request_cancel('0DTE',p,t+2,'Entry unfilled for 8 seconds after acknowledgement')
        self.assertFalse(e.entry_gate('CALL',100.5,t+2))
        self.assertEqual(e.working_entry_reason(other,t+2,True,100.5,True,600),'')
        e.manage_pending('NEXT',e.s['lanes']['NEXT'],t+2,option(t+2,1,1.02),True,100.5,True,600)
        self.assertFalse(any(c['op']=='cancel' and c['id']=='second' for c in w.sent))

    def test_actual_broker_error_still_invalidates_other_working_buy(self):
        e,w,p,t,_=prepared();other=copy.deepcopy(p);other['id']='second';e.s['lanes']['NEXT']['pending']=other
        p.update(cancel_reason='timeout',execution_error='Broker unavailable',broker_error=True)
        self.assertIn('Broker unavailable',e.working_entry_reason(other,t+2,True,100.5,True,600))

    def test_bidask_caps_stop_and_tolerant_twenty_cent_boundary(self):
        e,w,p,t,_=prepared()
        self.assertEqual(e.working_entry_reason(p,t+2,True,100.6,True,600),'')
        self.assertIn('chase',e.working_entry_reason(p,t+2,True,100.601,True,600))
        self.assertIn('cap',e.buy_quote_reason(p,option(t+2,1.06,1.07),t+2))
        self.assertIn('VWAP',e.working_entry_reason(p,t+2,True,99.9,True,600))

    def test_reprice_reserves_ceiling_without_optimistic_confirmation(self):
        e,w,p,t,_=prepared();e.manage_pending('0DTE',e.s['lanes']['0DTE'],t+3,option(t+3,1.03,1.04),True,100.5,True,600)
        cmd=next(c for c in w.sent if c['op']=='replace')
        self.assertEqual(cmd['price'],1.05);self.assertEqual(p['confirmed_limit'],1.01)
        self.assertEqual(summary(e.s,t+3)['reserved'],107)
        w.result(cmd,t+3.1,{});e.consume(t+3.1)
        self.assertEqual(p['confirmed_limit'],1.01)
        d=detail(p['id'],qty=0,status='SUBMITTED');d.update(limit_price=1.05,filled_time=0)
        w.result({'op':'detail','id':p['id'],'lane':'0DTE'},t+4,d,started_at=t+2);e.consume(t+4)
        self.assertNotIn('replace_verified_at',p)
        w.result({'op':'detail','id':p['id'],'lane':'0DTE'},t+4.5,d,started_at=t+4);e.consume(t+4.5)
        self.assertEqual(p['replace_verified_at'],t+4.5)

    def test_no_blind_buy_amend_without_leg(self):
        e,w,p,t,_=prepared();p.pop('leg_id')
        e.manage_pending('0DTE',e.s['lanes']['0DTE'],t+3,option(t+3,1.03,1.04),True,100.5,True,600)
        self.assertFalse(any(c['op']=='replace' for c in w.sent))

    def test_transmission_refreshes_inside_reserved_cap(self):
        e,w,p,t,ev=prepared();cmd=copy.deepcopy(w.sent[0])
        e.validate_buy_command(cmd,t+2,spy(t+2,100.5),{p['contract']['symbol']:option(t+2,1.03,1.04)})
        self.assertEqual(cmd['price'],1.05)
        self.assertEqual(p['confirmed_limit'],1.01)
        self.assertEqual(ev[-1]['event'],'buy_transmission_checked')

    def test_transmission_cannot_cross_cap_or_use_stale_quote(self):
        e,w,p,t,_=prepared();cmd=copy.deepcopy(w.sent[0])
        for q in (option(t+2,1.07,1.08),option(t-5,1,1.01)):
            with self.assertRaises(ValueError):e.validate_buy_command(cmd,t+2,spy(t+2,100.5),{p['contract']['symbol']:q})

    def test_transmission_rechecks_stop_request_health_and_cash(self):
        for change in ('stop','health','cash'):
            e,w,p,t,_=prepared();cmd=copy.deepcopy(w.sent[0])
            if change=='stop':e.s['stop_when_flat']=True
            elif change=='health':e.s['healthy_since']=t+1
            else:e.s['broker']['balance']['settled_cash']=20
            with self.assertRaises(ValueError):e.validate_buy_command(cmd,t+2,spy(t+2,100.5),{p['contract']['symbol']:option(t+2,1,1.01)})

    def test_cash_reservation_covers_both_lanes_and_pending_amendment(self):
        e,w,p,t,_=prepared();e.s['broker']['balance']['settled_cash']=200
        second=copy.deepcopy(p);second.pop('id');second['contract']=dict(second['contract'])
        e.s['lanes']['NEXT']['pending']=second
        self.assertFalse(e.send_order('NEXT',second,1.01,t+1))
        self.assertEqual(summary(e.s,t+1)['reserved'],107)

    def test_terminal_cancel_keeps_reservation_until_post_terminal_reads(self):
        e,w,p,t,_=prepared();p['cancel_reason']='Entry unfilled for 8 seconds after acknowledgement'
        terminal(e,w,p,t+9)
        self.assertEqual(summary(e.s,t+9)['reserved'],107)
        e.manage_pending('0DTE',e.s['lanes']['0DTE'],t+10,option(t+10,1,1.01),True,100.5,True,600)
        self.assertIs(e.s['lanes']['0DTE']['pending'],p)
        self.assertEqual(len([c for c in w.sent if c['op']=='place']),1)

    def test_verified_retry_has_one_new_id_same_deadline_and_stop(self):
        e,w,p,t,_=prepared();p['cancel_reason']='Entry unfilled for 8 seconds after acknowledgement'
        terminal(e,w,p,t+9);reconcile(e,p,t+10);e.last_spy_ts=t+11
        e.recover_terminal_buy('0DTE',e.s['lanes']['0DTE'],t+11,option(t+11,1,1.01),True,100.5,True,600)
        e.last_spy_ts=t+14.1
        e.recover_terminal_buy('0DTE',e.s['lanes']['0DTE'],t+14.1,option(t+14.1,1,1.01),True,100.5,True,600)
        new=e.s['lanes']['0DTE']['pending']
        self.assertNotEqual(new['id'],p['id']);self.assertEqual(new['attempt'],2)
        self.assertEqual(new['stop_spy'],p['stop_spy']);self.assertEqual(new['entry_deadline'],p['entry_deadline'])
        self.assertEqual(len([c for c in w.sent if c['op']=='place']),2)

    def test_no_retry_for_old_snapshots_late_position_or_working_order(self):
        for case in ('old','position','order'):
            e,w,p,t,_=prepared();p['cancel_reason']='Entry unfilled for 8 seconds after acknowledgement';terminal(e,w,p,t+9)
            if case!='old':reconcile(e,p,t+10)
            if case=='position':e.s['broker']['positions']={p['contract']['symbol']:1}
            if case=='order':e.s['broker']['open_orders']=[p['id']]
            e.recover_terminal_buy('0DTE',e.s['lanes']['0DTE'],t+11,option(t+11,1,1.01),True,100.5,True,600)
            self.assertEqual(len([c for c in w.sent if c['op']=='place']),1)
            self.assertIs(e.s['lanes']['0DTE']['pending'],p)

    def test_late_fill_wins_over_cancellation_exactly_once(self):
        e,w,p,t,_=prepared();p['cancel_reason']='Entry unfilled for 8 seconds after acknowledgement';terminal(e,w,p,t+9)
        d=detail(p['id'],price=1.03);d['filled_time']=t+8.9
        cmd={'op':'detail','id':p['id'],'lane':'0DTE'}
        e.consume_order(cmd,{'ok':True,'at':t+10,'data':d},t+10)
        e.consume_order(cmd,{'ok':True,'at':t+11,'data':d},t+11)
        self.assertIsNone(e.s['lanes']['0DTE']['pending'])
        self.assertEqual(e.s['lanes']['0DTE']['position']['entry'],1.03)
        self.assertEqual(len(e.s['cash_debits']),1)

    def test_second_attempt_deadline_and_invalidated_setups_abandon(self):
        for case in ('second','expired','invalidated'):
            e,w,p,t,_=prepared();p['cancel_reason']='Entry unfilled for 8 seconds after acknowledgement';terminal(e,w,p,t+9);reconcile(e,p,t+10)
            if case=='second':p['attempt']=2
            if case=='expired':p['entry_deadline']=t+10
            if case=='invalidated':p['cancel_reason']='SPY crossed the required VWAP side'
            e.recover_terminal_buy('0DTE',e.s['lanes']['0DTE'],t+11,option(t+11,1,1.01),True,100.5,True,600)
            self.assertIsNone(e.s['lanes']['0DTE']['pending']);self.assertEqual(summary(e.s,t+11)['reserved'],0)

    def test_restart_preserves_caps_and_account_guard_but_not_health(self):
        e,w,p,t,_=prepared();state=copy.deepcopy(e.s);state['version']='SPY V11.3'
        restored=Engine(state,worker=FakeWorker())
        self.assertEqual(restored.s['version'],'SPY V11.3')
        self.assertEqual(restored.s['lanes']['0DTE']['pending']['reserve_limit'],1.06)
        self.assertEqual(restored.s['healthy_since'],0)
        self.assertEqual(restored.s['account_guard'],e.s['account_guard'])

    def test_new_version_requires_broker_balance_and_rejects_previous_version_state(self):
        e=Engine(worker=FakeWorker())
        self.assertIsNone(summary(e.s,at(10,0))['settled_cash'])
        old=copy.deepcopy(e.s);old['version']='SPY V6.0'
        with self.assertRaises(ValueError):Engine(old,worker=FakeWorker())

    def test_worker_never_calls_gateway_when_transmission_guard_rejects(self):
        class Gateway:
            def execute(self,command):raise AssertionError('Gateway must not be called')
        def reject(command,now):raise ValueError('stale quote')
        stop=threading.Event();w=Worker(Gateway(),stop,before_send=reject)
        try:
            w.send({'op':'place','kind':'buy','id':'test'})
            result=w.results.get(timeout=3)
            self.assertTrue(result['skipped']);self.assertFalse(result['ok'])
            self.assertIn('stale quote',result['error'])
        finally:stop.set();w.thread.join(timeout=3)


if __name__=='__main__':unittest.main()
