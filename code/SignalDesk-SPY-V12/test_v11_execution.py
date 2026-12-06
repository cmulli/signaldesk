"""Offline broker-failure, cancellation-race and new entry regressions."""
import copy
import types
import unittest
from unittest.mock import patch
from test_v11 import ready, at, spy, option, contract, open_position, manage, detail, FakeWorker
from v11_engine import Engine
from v11_broker import Gateway, BrokerError, parse_detail, order_payload
from v11_indicators import continuation_pattern, early_reversal_candidate
from v11_protection import proposed_stop, protective_stop_payload, BROKER_STOPS_ENABLED


class RecoveryTests(unittest.TestCase):
    def setup_exit(self):
        t=at(10,0); events=[]; e,w,_=ready(t=t,emit=events.append)
        open_position(e,t,entry=2.08)
        manage(e,t,bid=2.03,mid=99.5)
        p=e.s['lanes']['0DTE']['pending']
        w.result(w.sent[-1],t+.2,{'acknowledged':True},started_at=t+.1);e.consume(t+.2)
        self.order_detail(e,w,p,t+1,limit=2.02)
        return e,w,p,t,events

    def order_detail(self,e,w,p,t,limit=2.02,status='SUBMITTED',qty=0,price=0,started=None):
        d=detail(p['id'],price=price,qty=qty,status=status,side='SELL',fees=None)
        d.update(limit_price=limit,filled_time=t if qty else 0)
        w.result(dict(op='detail',id=p['id'],lane='0DTE',kind='sell'),t,d,started_at=t-.1 if started is None else started)
        e.consume(t)

    def fail_replace(self,e,w,p,t,bid=1.9):
        before=len(w.sent);manage(e,t,bid=bid)
        commands=[c for c in w.sent[before:] if c['op']=='replace']
        self.assertEqual(len(commands),1)
        cmd=commands[0]
        w.results.put(dict(command=cmd,at=t+.2,started_at=t+.1,ok=False,
                           error='ServerException',diagnostics={'error_code':'TEST'}))
        e.consume(t+.2)
        self.order_detail(e,w,p,t+.5)
        return cmd

    def post_terminal_account(self,e,w,p,t,quantity=1,orders=None,started=None):
        for op,data in [('positions',{contract()['symbol']:quantity} if quantity else {}),
                        ('open_orders',[] if orders is None else orders)]:
            w.result({'op':op},t,data,started_at=t-.1 if started is None else started)
        e.consume(t)

    def test_today_failure_does_not_falsely_lower_working_limit_and_retries_same_bid(self):
        e,w,p,t,events=self.setup_exit()
        self.fail_replace(e,w,p,t+7)
        self.assertEqual(p['confirmed_limit'],2.02)
        self.assertEqual(p['limit'],2.02)
        self.assertEqual(p['desired_limit'],1.89)
        self.assertEqual(p['replace_failures'],1)
        self.assertTrue(p['execution_error'])
        self.assertFalse(e.entry_gate('CALL',100.6,t+8))
        self.fail_replace(e,w,p,t+14,bid=1.93)
        self.assertEqual(p['last_replace_price'],1.92) # no new price low required
        manage(e,t+15,bid=1.93)
        self.assertEqual(len([x for x in w.sent if x['op']=='cancel']),1)

    def test_ack_is_separate_from_broker_confirmed_price(self):
        e,w,p,t,_=self.setup_exit();manage(e,t+7,bid=1.9)
        cmd=next(c for c in w.sent if c['op']=='replace')
        w.result(cmd,t+7.2,{'acknowledged':True});e.consume(t+7.2)
        self.assertEqual(p['acknowledged_limit'],1.89)
        self.assertEqual(p['confirmed_limit'],2.02)
        self.order_detail(e,w,p,t+7.5,limit=1.89,started=t+7.3)
        self.assertEqual(p['confirmed_limit'],1.89)
        self.assertGreater(p['replace_verified_at'],p['replace_ack_at'])

    def test_old_inflight_detail_cannot_confirm_new_replace(self):
        e,w,p,t,_=self.setup_exit();manage(e,t+7,bid=1.9)
        cmd=next(c for c in w.sent if c['op']=='replace')
        w.result(cmd,t+7.2,{});e.consume(t+7.2)
        self.order_detail(e,w,p,t+7.5,limit=1.89,started=t+6)
        self.assertNotIn('replace_verified_at',p)

    def test_uncertain_replace_that_actually_succeeded_reconciles(self):
        e,w,p,t,_=self.setup_exit();self.fail_replace(e,w,p,t+7)
        self.order_detail(e,w,p,t+9,limit=1.89)
        self.assertEqual(p['replace_failures'],0)
        self.assertFalse(p['execution_error'])

    def test_cancel_ack_never_reissues_until_terminal_and_post_terminal_snapshots(self):
        e,w,p,t,_=self.setup_exit();manage(e,t+21,bid=1.9)
        cmd=next(c for c in w.sent if c['op']=='cancel')
        w.result(cmd,t+21.3,{});e.consume(t+21.3)
        manage(e,t+22,bid=1.9)
        self.assertEqual(len([c for c in w.sent if c['op']=='place']),1)
        self.order_detail(e,w,p,t+23,status='CANCELLED')
        self.post_terminal_account(e,w,p,t+23.5,started=t+22) # snapshot began before terminal
        manage(e,t+24,bid=1.9)
        self.assertEqual(len([c for c in w.sent if c['op']=='place']),1)
        self.post_terminal_account(e,w,p,t+25)
        manage(e,t+26,bid=1.9)
        new=e.s['lanes']['0DTE']['pending']
        self.assertNotEqual(new['id'],p['id']);self.assertEqual(new['replaces_id'],p['id'])
        self.assertEqual(new['desired_limit'],1.89)
        self.assertEqual(len([c for c in w.sent if c['op']=='place']),2)
        # Complete the replacement's full round trip and repeat its fill report.
        cmd=[c for c in w.sent if c['op']=='place'][-1]
        w.result(cmd,t+26.2,{});e.consume(t+26.2)
        self.order_detail(e,w,new,t+27,limit=1.89,qty=1,status='FILLED',price=1.90)
        self.order_detail(e,w,new,t+28,limit=1.89,qty=1,status='FILLED',price=1.90)
        self.assertIsNone(e.s['lanes']['0DTE']['position'])
        self.assertIsNone(e.s['lanes']['0DTE']['pending'])
        self.assertEqual(len(e.s['trades']),1)
        self.assertEqual(e.s['trades'][0]['gross'],-18)

    def test_cancel_failure_then_fill_is_booked_once_without_second_sell(self):
        e,w,p,t,_=self.setup_exit();manage(e,t+21,bid=1.9)
        cmd=next(c for c in w.sent if c['op']=='cancel')
        w.results.put(dict(command=cmd,at=t+21.2,ok=False,error='ServerException'));e.consume(t+21.2)
        self.order_detail(e,w,p,t+22,qty=1,status='FILLED',price=1.9)
        self.order_detail(e,w,p,t+23,qty=1,status='FILLED',price=1.9)
        self.assertEqual(len(e.s['trades']),1)
        self.assertEqual(e.s['trades'][0]['gross'],-18)
        self.assertIsNone(e.s['lanes']['0DTE']['position'])
        self.assertEqual(len([c for c in w.sent if c['op']=='place']),1)

    def test_zero_quantity_after_cancel_never_sends_duplicate_manual_close(self):
        e,w,p,t,_=self.setup_exit();self.order_detail(e,w,p,t+5,status='CANCELLED')
        self.post_terminal_account(e,w,p,t+6,quantity=0);manage(e,t+7,bid=1.9)
        self.assertIn('not one contract',e.s['review'])
        self.assertEqual(len([c for c in w.sent if c['op']=='place']),1)

    def test_conflicting_open_order_or_old_id_prevents_reissue(self):
        for which in ('same','foreign'):
            e,w,p,t,_=self.setup_exit();self.order_detail(e,w,p,t+5,status='CANCELLED')
            self.post_terminal_account(e,w,p,t+6,orders=[p['id'] if which=='same' else 'other'])
            manage(e,t+7,bid=1.9)
            self.assertEqual(len([c for c in w.sent if c['op']=='place']),1)

    def test_stale_quote_prevents_repricing_or_reissue_but_keeps_polling(self):
        e,w,p,t,_=self.setup_exit();before=len(w.sent);manage(e,t+10,bid=1.9,quote_time=t)
        self.assertEqual([c['op'] for c in w.sent[before:]],['detail'])
        self.order_detail(e,w,p,t+11,status='CANCELLED');self.post_terminal_account(e,w,p,t+12)
        manage(e,t+13,bid=1.9,quote_time=t)
        self.assertEqual(len([c for c in w.sent if c['op']=='place']),1)

    def test_missing_broker_limit_still_retries_then_recovers(self):
        e,w,p,t,_=self.setup_exit();p['confirmed_limit']=None
        self.order_detail(e,w,p,t+5,limit=None)
        manage(e,t+7,bid=1.9)
        self.assertTrue(any(c['op']=='replace' for c in w.sent))

    def test_resting_market_limit_after_twenty_seconds_is_recovered(self):
        e,w,p,t,_=self.setup_exit();manage(e,t+21,bid=2.03)
        self.assertTrue(any(c['op']=='cancel' for c in w.sent))

    def test_session_exit_pending_order_uses_same_recovery(self):
        e,w,p,t,_=self.setup_exit();p['reason']='Session exit'
        manage(e,t+21,bid=1.5)
        self.assertTrue(any(c['op']=='cancel' for c in w.sent))

    def test_restart_queries_original_id_and_requires_fresh_account_after_cancel(self):
        e,w,p,t,_=self.setup_exit();self.order_detail(e,w,p,t+5,status='CANCELLED')
        self.post_terminal_account(e,w,p,t+6)
        w2=FakeWorker();re=Engine(copy.deepcopy(e.s),worker=w2)
        manage(re,t+7,bid=1.9)
        self.assertFalse(any(c['op']=='place' for c in w2.sent))
        self.assertTrue(any(c['op']=='positions' for c in w2.sent))

    def test_no_parallel_replace_and_cancel(self):
        e,w,p,t,_=self.setup_exit();manage(e,t+7,bid=1.9)
        manage(e,t+30,bid=1.5)
        self.assertFalse(any(c['op']=='cancel' for c in w.sent))

    def test_recovery_cap_is_visible(self):
        e,w,p,t,_=self.setup_exit();self.order_detail(e,w,p,t+5,status='CANCELLED')
        self.post_terminal_account(e,w,p,t+6);e.s['lanes']['0DTE']['position']['exit_attempts']=6
        manage(e,t+7,bid=1.9)
        self.assertIn('recovery limit',e.s['review'])


class NewStrategyAndDiagnosticsTests(unittest.TestCase):
    def test_adapter_uses_official_sdk_order_v3_namespace_for_every_order_action(self):
        # SignalDesk's V11 release must not rename Webull's order_v3 SDK API.
        from unittest.mock import Mock
        api=types.SimpleNamespace(**{n:Mock(return_value={}) for n in
            ('place_order','replace_order','cancel_order','get_order_detail','list_order_open')})
        g=Gateway.__new__(Gateway);g.account_id='paper-fixture'
        g.trade=types.SimpleNamespace(order_v3=api)
        g.call=lambda action:action()
        identifier='sd113'+'a'*27
        command=dict(id=identifier,contract=contract(),kind='sell',price=1.90,leg_id='broker-leg-test')
        for op in ('place','replace','cancel'):
            self.assertEqual(g.execute(dict(command,op=op)),{'acknowledged':True})
        api.place_order.assert_called_once()
        api.replace_order.assert_called_once_with('paper-fixture',[
            {'client_order_id':identifier,'quantity':'1','limit_price':'1.90',
             'order_type':'LIMIT','time_in_force':'DAY','legs':[{'id':'broker-leg-test','quantity':'1'}]}])
        api.cancel_order.assert_called_once_with('paper-fixture',identifier)
        row=order_payload(contract(),'sell',1.90,identifier)
        row.update(total_quantity='1',filled_quantity='0',status='SUBMITTED')
        api.get_order_detail.return_value={'orders':[row]}
        self.assertEqual(g.execute(dict(command,op='detail'))['limit_price'],1.90)
        api.list_order_open.return_value={'data':[]}
        self.assertEqual(g.execute({'op':'open_orders'}),[])

    def test_continuation_is_independent_of_morning_range(self):
        for side in ('CALL','PUT'):
            e,w,b=ready(side)
            p=continuation_pattern(b,{'high':1000,'low':1})
            self.assertEqual(p['side'],side)
            self.assertEqual(p,continuation_pattern(b,{}))
            self.assertAlmostEqual(p['level'],max(x['high'] for x in b[-12:]) if side=='CALL' else min(x['low'] for x in b[-12:]))

    def test_older_extreme_prevents_rebuying_weak_resumption(self):
        e,w,b=ready();b[-8]['high']=101
        p=continuation_pattern(b,{})
        self.assertEqual(p['level'],101)
        e.s['range']={'high':110,'low':90}
        t=at(9,50);c=contract()
        for n in (0,3):e.continuation_step(t+n,spy(t+n,100.7),{c['symbol']:option(t+n)},[c])
        self.assertIsNone(e.s['lanes']['0DTE']['pending'])

    def test_continuation_rejects_bar_gap(self):
        e,w,b=ready();b[-5]['ts']+=1
        self.assertIsNone(continuation_pattern(b,{}))

    @patch.dict('v11_engine.TARGETS',{'0DTE':1.30})
    def test_ten_percent_trail_activates_at_twenty_and_ratchets(self):
        e,w,b=ready();t=at(9,50);p=open_position(e,t)
        manage(e,t,bid=1.19);self.assertFalse(p['trail_active'])
        manage(e,t+1,bid=1.2);self.assertTrue(p['trail_active'])
        manage(e,t+2,bid=1.28);manage(e,t+3,bid=1.16)
        self.assertIsNone(e.s['lanes']['0DTE']['pending'])
        manage(e,t+4,bid=1.15)
        self.assertEqual(e.s['lanes']['0DTE']['pending']['reason'],'10% trailing stop after +20%')

    def test_research_candidate_can_never_send_order(self):
        e,w,b=ready();t=at(9,50);c=contract()
        pattern=dict(id='research:1',side='CALL',level=100,stop_spy=99,last_bar=b[-1]['ts'],research_only=True)
        with patch('v11_engine.early_reversal_candidate',return_value=pattern):
            e.research_step(t,spy(t),{c['symbol']:option(t)},[c])
            e.research_step(t+1,spy(t+1),{c['symbol']:option(t+1)},[c])
        self.assertFalse(w.sent);self.assertEqual(len(e.s['research']),1)
        self.assertTrue(all(l['pending'] is None for l in e.s['lanes'].values()))

    def test_sdk_exception_diagnostics_keep_code_and_redact_secrets(self):
        class ServerException(Exception):
            error_code='INVALID_PARAM';http_status=417;request_id='request-test'
            error_msg='bad limit; app_key=private-key account_id=account-123 secret-value'
        def action():raise ServerException()
        with self.assertRaises(BrokerError) as caught:Gateway.call(action,('private-key','secret-value','account-123'))
        text=str(caught.exception)+str(caught.exception.diagnostics)
        self.assertIn('INVALID_PARAM',text)
        for secret in ('private-key','secret-value','account-123'):self.assertNotIn(secret,text)

    def test_detail_retains_actual_working_price(self):
        i='sd113'+'a'*27;row=order_payload(contract(),'sell',2.02,i)
        row.update(total_quantity='1',filled_quantity='0',filled_price='0',status='SUBMITTED')
        self.assertEqual(parse_detail({'orders':[row]},i)['limit_price'],2.02)

    def test_protection_preparation_is_disabled_and_stop_never_lowers(self):
        self.assertFalse(BROKER_STOPS_ENABLED)
        self.assertEqual(proposed_stop(1,1.19,False),.8)
        self.assertEqual(proposed_stop(1,1.2,True),1.08)
        self.assertEqual(proposed_stop(1,1.3,True,1.20),1.20)
        p=protective_stop_payload(contract(),.8,'sd113'+'a'*27)
        self.assertEqual(p['order_type'],'STOP_LOSS');self.assertEqual(p['position_intent'],'SELL_TO_CLOSE')
        self.assertNotIn('limit_price',p)

if __name__=='__main__':unittest.main(verbosity=2)
