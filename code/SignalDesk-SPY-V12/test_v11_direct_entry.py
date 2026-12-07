"""Direct AI authority and execution guards. Synthetic evidence; no API/broker calls."""
import copy
import unittest
from pathlib import Path
from test_v11_ai import fixture, decision, wait, submit, filled
from test_v11 import FakeWorker
from v11_ai_engine import Engine
from v11_ai_policy import validate, POLICY
from v11_ai_plans import chart_key
from v11_ai_features import session
from v11_transmission import validate as transmit

def tick(e,t,s,q,mid):
    s.update(bid=mid-.01,ask=mid+.01,ts=t,received=t)
    for quote in q.values():quote.update(ts=t,received=t)
    if e.pending_packet and e.observation:e.observation.update(t,s,True)

def thinking(side='CALL',age=5.71):
    e,w,t,s,q,c,ev=fixture(index=0 if side=='CALL' else 1)
    p=e.make_packet(t,s,q,c);d=decision(p,side=side);mid=(s['bid']+s['ask'])/2
    for sec in range(1,int(age)+1):tick(e,t+sec,s,q,mid)
    tick(e,t+age,s,q,mid)
    return e,w,t,s,q,c,ev,p,d,mid

def accept(e,p,d,now,s,q,c):
    return e.apply_decision({'snapshot_id':p['snapshot_id'],'decision':d},now,s,q,c)

class DirectEntryTests(unittest.TestCase):
    def test_call_and_put_enter_on_receipt_without_cross_or_hold(self):
        for side in ('CALL','PUT'):
            with self.subTest(side=side):
                e,w,t,s,q,c,ev,p,d,mid=thinking(side)
                self.assertFalse(w.sent)
                self.assertTrue(accept(e,p,d,t+5.71,s,q,c))
                buys=[x for x in w.sent if x['op']=='place']
                self.assertEqual(len(buys),1)
                pending=e.s['lanes']['0DTE']['pending']
                self.assertEqual(pending['time'],t+5.71)
                self.assertEqual(pending['entry_deadline'],t+8.71)
                self.assertNotIn('ai_trigger_spy',pending)
                transmit(e,copy.deepcopy(buys[0]),t+5.72,s,q)

    def test_current_price_can_move_either_way_inside_ai_zone(self):
        for side in ('CALL','PUT'):
            for delta in (-.02,.02):
                e,w,t,s,q,c,ev,p,d,mid=thinking(side)
                tick(e,t+5.72,s,q,mid+delta)
                accept(e,p,d,t+5.72,s,q,c)
                self.assertEqual(len([x for x in w.sent if x['op']=='place']),1)

    def test_wait_never_arms_a_later_price_trigger(self):
        e,w,t,s,q,c,ev,p,d,mid=thinking()
        d['decisions']=[wait('0DTE'),wait('NEXT')]
        accept(e,p,d,t+5.71,s,q,c)
        for sec in range(6,12):
            tick(e,t+sec,s,q,mid+.02)
            e.manage_positions(t+sec,s,q,c,True,mid+.02,True,session(t)['day'],630)
        self.assertFalse(w.sent)
        self.assertTrue(all(not l['pending'] for l in e.s['lanes'].values()))

    def test_old_trigger_schema_is_rejected(self):
        e,w,t,s,q,c,ev,p,d,mid=thinking()
        d['decisions'][0]['trigger_spy']=mid
        with self.assertRaisesRegex(ValueError,'fields'):validate(d,p)
        self.assertFalse(accept(e,p,d,t+5.71,s,q,c));self.assertFalse(w.sent)

    def test_changed_completed_bar_or_revision_rejects_entry(self):
        for mode in ('new','revision'):
            e,w,t,s,q,c,ev,p,d,mid=thinking()
            if mode=='new':e.context['last_completed']+=60
            else:e.context['frames']['M1']['bars'][-1]['high']+=.01
            accept(e,p,d,t+5.71,s,q,c)
            self.assertFalse(w.sent)
            self.assertTrue(any('chart changed' in x.get('reason','').lower() for x in ev))

    def test_receipt_refresh_alone_does_not_change_chart(self):
        e,w,t,s,q,c,ev,p,d,mid=thinking();before=chart_key(e.context)
        e.context['asof']+=2
        for level in e.context['levels'].values():level['known_at']+=2
        for frame in e.context['frames'].values():
            for b in frame['bars']:b['received']+=2
        self.assertEqual(before,chart_key(e.context))

    def test_stop_breach_during_thinking_rejects_recovered_price(self):
        e,w,t,s,q,c,ev=fixture();p=e.make_packet(t,s,q,c);d=decision(p);mid=(s['bid']+s['ask'])/2
        tick(e,t+1,s,q,d['decisions'][0]['stop_spy']-.01)
        for sec in range(2,7):tick(e,t+sec,s,q,mid)
        accept(e,p,d,t+6,s,q,c)
        self.assertFalse(w.sent);self.assertTrue(any('breached' in x.get('reason','') for x in ev))

    def test_missing_backward_or_unhealthy_feed_path_rejected(self):
        for mode in ('gap','backward','health'):
            e,w,t,s,q,c,ev=fixture();p=e.make_packet(t,s,q,c);d=decision(p);mid=(s['bid']+s['ask'])/2
            if mode=='gap':tick(e,t+6,s,q,mid)
            elif mode=='backward':
                tick(e,t+1,s,q,mid);s['ts']=t;e.observation.update(t+2,s,True)
                tick(e,t+2.1,s,q,mid)
            else:
                e.observation.update(t+1,s,False);tick(e,t+2,s,q,mid)
            accept(e,p,d,t+(6 if mode=='gap' else 2.1),s,q,c)
            self.assertFalse(w.sent)

    def test_outside_zone_rejects_and_return_cannot_reuse_response(self):
        e,w,t,s,q,c,ev,p,d,mid=thinking();tick(e,t+5.72,s,q,mid+.3)
        accept(e,p,d,t+5.72,s,q,c)
        tick(e,t+6,s,q,mid)
        self.assertFalse(accept(e,p,d,t+6,s,q,c));self.assertFalse(w.sent)

    def test_final_transmission_rechecks_zone_chart_budget_and_stop(self):
        for mode in ('chart','zone','budget','stop'):
            e,w,t,s,q,c,ev=fixture();submit(e,t,s,q,c)
            cmd=copy.deepcopy([x for x in w.sent if x['op']=='place'][-1])
            if mode=='chart':e.context['frames']['M1']['bars'][-1]['close']+=.01
            elif mode=='zone':s['bid']+=.3;s['ask']+=.3
            elif mode=='budget':e.api_budget={'entry_allowed':False};e.api_budget_at=t+.2
            else:e.s['lanes']['0DTE']['pending']['stop_spy']=s['ask']+1
            with self.assertRaises(ValueError):transmit(e,cmd,t+.2,s,q)

    def test_final_send_has_no_directional_trigger_gate(self):
        e,w,t,s,q,c,ev=fixture();submit(e,t,s,q,c)
        cmd=copy.deepcopy([x for x in w.sent if x['op']=='place'][-1])
        s['bid']-=.02;s['ask']-=.02
        transmit(e,cmd,t+.2,s,q)

    def test_reconfiguration_retires_queued_buy(self):
        e,w,t,s,q,c,ev=fixture();submit(e,t,s,q,c)
        cmd=copy.deepcopy([x for x in w.sent if x['op']=='place'][-1])
        e.configure(True,'replacement activation')
        with self.assertRaisesRegex(ValueError,'configuration changed'):transmit(e,cmd,t+.2,s,q)

    def test_restart_retires_queued_buy_and_pending_inference(self):
        e,w,t,s,q,c,ev,p,d,mid=thinking()
        restarted=Engine(copy.deepcopy(e.s),worker=FakeWorker())
        self.assertFalse(accept(restarted,p,d,t+5.71,s,q,c))
        accept(e,p,d,t+5.71,s,q,c)
        restarted=Engine(copy.deepcopy(e.s),worker=FakeWorker())
        self.assertIn('Restart',restarted.s['lanes']['0DTE']['pending']['cancel_reason'])

    def test_budget_blocks_response_and_new_packet(self):
        e,w,t,s,q,c,ev,p,d,mid=thinking()
        e.api_budget={'entry_allowed':False};e.api_budget_at=t+5.71
        accept(e,p,d,t+5.71,s,q,c);self.assertFalse(w.sent)
        e.next_request=0;self.assertIsNone(e.make_packet(t+5.71,s,q,c))

    def test_management_and_local_protection_unchanged(self):
        e,w,t,s,q,c,ev=filled();pos=e.s['lanes']['0DTE']['position'];p=e.make_packet(t+.5,s,q,c)
        d={'snapshot_id':p['snapshot_id'],'regime':'TRANSITION','decisions':[wait('0DTE'),wait('NEXT')]}
        d['decisions'][0].update(action='EXIT',symbol=pos['symbol'],position_id=pos['buy_id'])
        tick(e,t+6.5,s,q,(s['bid']+s['ask'])/2)
        self.assertTrue(accept(e,p,d,t+6.5,s,q,c));self.assertTrue(pos['exit_reason'].startswith('AI exit'))
        self.assertEqual(pos['ai_review_at'],p['captured_at'])

    def test_local_stop_runs_while_model_pending(self):
        e,w,t,s,q,c,ev=filled();pos=e.s['lanes']['0DTE']['position'];e.make_packet(t+.5,s,q,c)
        q[pos['symbol']].update(bid=1,ask=1.02,ts=t+1,received=t+1)
        e.manage_positions(t+1,s,q,c,True,(s['bid']+s['ask'])/2,True,session(t)['day'],630)
        self.assertIn('20%',pos['exit_reason']);self.assertIsNotNone(e.pending_packet)

    def test_budget_failure_does_not_disable_outage_exit(self):
        e,w,t,s,q,c,ev=filled();pos=e.s['lanes']['0DTE']['position']
        e.api_budget={'available':False,'entry_allowed':False};e.configure(False,'budget unavailable')
        e.manage_positions(t+31,s,q,c,False,None,True,session(t)['day'],630)
        self.assertIn('Local protection unavailable',pos['exit_reason'])

    def test_new_policy_requires_new_activation_fingerprint(self):
        from v11_ai_config import fingerprint
        self.assertEqual(POLICY,'V11-AI-PAPER-4')
        self.assertNotEqual(fingerprint('gpt-6.1-sol'),'')
        # Original configured consent cannot silently authorize a changed policy.
        import tempfile,json,time
        from unittest.mock import patch
        from v11_ai_config import load
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp,'ai-config.json').write_text(json.dumps({'enabled':True,'model':'gpt-6.1-sol',
                'fingerprint':'old-policy','tested_at':time.time(),'daily_budget_dollars':20,'max_daily_requests':5000}))
            with patch('v11_ai_config.protect',side_effect=AssertionError('Must not decrypt')):
                config,note=load(tmp)
            self.assertIsNone(config);self.assertIn('benchmark',note)

    def test_sell_fill_has_no_ai_cooldown_and_reentry_needs_reconciliation(self):
        e,w,t,s,q,c,ev=filled();pos=e.s['lanes']['0DTE']['position']
        pending={'kind':'sell','id':'synthetic-close','contract':pos['contract'],'reason':'AI exit'}
        e.apply_fill('0DTE',pending,{'price':2.1,'fees':0,'filled_time':t+.5},t+.6)
        self.assertEqual(e.s['lanes']['0DTE']['cooldown'],0)
        e.refresh_account(t+.7)
        self.assertTrue(e.make_packet(t+.7,s,q,c) is None)  # Account reconciliation remains mandatory.
        self.assertEqual(e.s['ai_last_exit']['0DTE'],t+.6)
        b=e.s['broker'];b['balance'].update(cash=3009,equity=3009,settled_cash=2799,option_buying_power=3009)
        for op in ('balance','positions','open_orders'):
            b[op+'_started_at']=t+.8;b[op+'_at']=t+.9
        e.refresh_account(t+1)
        self.assertEqual(e.reentry_problem('0DTE',t+1),'')
        p=e.make_packet(t+1,s,q,c);self.assertTrue(p is not None)
        self.assertEqual(p['lanes']['0DTE']['recent_trades'][-1]['reason'],'AI exit')
        # New decision may reuse the SAME bar, within 60 seconds of closing.
        accept(e,p,decision(p),t+1.1,s,q,c)
        self.assertEqual(len([x for x in w.sent if x['op']=='place']),2)

    def test_fresh_but_lagging_position_snapshot_cannot_reenter(self):
        e,w,t,s,q,c,ev=fixture();e.s['ai_last_exit']['0DTE']=t-1
        e.s['trades'].append({'lane':'0DTE','symbol':c[0]['symbol'],'sell_id':'closed'})
        b=e.s['broker'];b['positions']={c[0]['symbol']:1};b['last_fill_at']=t-1
        self.assertIn('closure',e.reentry_problem('0DTE',t))
        b['positions']={};b['open_orders']=['closed']
        self.assertIn('closing order',e.reentry_problem('0DTE',t))

if __name__=='__main__':unittest.main()
