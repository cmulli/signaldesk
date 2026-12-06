"""AI integration invariants. Synthetic data/fake broker only; no paid API calls."""
import copy
import io
import json
import math
import time
import tempfile
import unittest
from pathlib import Path
from datetime import datetime,timezone
from unittest.mock import patch
from v11_rules import ET
from v11_ai_engine import Engine
from v11_ai_features import context,session,parse_history,aggregate,asof,indicators,ema,wilder
from v11_ai_policy import validate,POLICY
from v11_ai_benchmark import example,run
from v11_ai_client import parse_response,infer,body
from v11_ai_chart import render
from v11_transmission import validate as transmit
from test_v11 import FakeWorker

def stalled_model(inbox,outbox,key,model):
    inbox.get();time.sleep(60)

def fixture(cash=3000,index=0):
    packet=example(index);t=packet['captured_at']
    # Shipped bar-settle delay holds flat AI wakes for the first 5s of each minute.
    rem=t%60
    if rem<6:
        t=t-rem+10
        packet['captured_at']=t
        packet['spy']['ts']=t-0.1;packet['spy']['received']=t-0.05
        for item in packet.get('candidates',{}).values():
            q=item.get('quote') or {}
            if 'ts' in q:q['ts']=t-0.1
            if 'received' in q:q['received']=t-0.05
    w=FakeWorker();events=[];e=Engine(worker=w,emit=events.append)
    day=datetime.fromtimestamp(t,ET).date().isoformat()
    e.s.update(day=day,healthy_since=t-90,vwap=packet['vwap'])
    e.s['broker'].update(balance_at=t,positions_at=t,open_orders_at=t,
        balance=dict(cash=cash,equity=cash,option_buying_power=cash,settled_cash=cash),positions={},open_orders=[])
    e.s['account_guard'].update(day=day,start_equity=cash,reason='',baseline_source='Synthetic baseline',baseline_trade_count=0,baseline_fill_count=0)
    e.context=packet['context'];e.configure(True,'Synthetic connected');e.refresh_account(t)
    spy=packet['spy'];quotes={s:v['quote'] for s,v in packet['candidates'].items()};contracts=[v['contract'] for v in packet['candidates'].values()]
    return e,w,t,spy,quotes,contracts,events

def wait(lane):return dict(lane=lane,action='WAIT',symbol='',position_id='',structure_id='',stop_level_id='',stop_spy=0,entry_low=0,entry_high=0,reason='Wait for clearer structure')

def decision(packet,enters=('0DTE',),side='CALL'):
    rows=[];mid=(packet['spy']['bid']+packet['spy']['ask'])/2
    kind='low' if side=='CALL' else 'high'
    levels=[(k,v) for k,v in packet['context']['levels'].items() if v['kind']==kind and k.startswith('M1:')]
    key,level=levels[-1]
    for name in ('0DTE','NEXT'):
        d=wait(name)
        if name in enters:d.update(action='ENTER',symbol=next(s for s,c in packet['candidates'].items() if c['lane']==name and c['contract']['option_type']==side),
            structure_id=key,stop_level_id=key,stop_spy=level['price']+(-.05 if side=='CALL' else .05),entry_low=mid-.05,entry_high=mid+.05,reason='Synthetic fresh structure')
        rows.append(d)
    return {'snapshot_id':packet['snapshot_id'],'regime':'TRANSITION','decisions':rows}

def submit(e,t,spy,quotes,contracts,enters=('0DTE',)):
    p=e.make_packet(t,spy,quotes,contracts)
    assert p is not None,e.eligible_gate(t,spy)
    d=decision(p,enters)
    e.apply_decision({'snapshot_id':p['snapshot_id'],'decision':d},t+.1,spy,quotes,contracts)
    return p,d

def filled():
    e,w,t,spy,q,c,ev=fixture();submit(e,t,spy,q,c);t+=.1
    pending=copy.deepcopy(e.s['lanes']['0DTE']['pending']);assert pending
    e.apply_fill('0DTE',pending,{'price':2.01,'fees':0,'filled_time':t+.2},t+.3)
    return e,w,t,spy,q,c,ev

class FeatureTests(unittest.TestCase):
    def test_warmup_and_known_indicator_values(self):
        bars=[{'open':100,'close':100,'high':101,'low':99,'volume':100,'ts':i*60} for i in range(220)]
        v,_=indicators(bars)
        self.assertTrue(v['ready']);self.assertEqual(v['rsi14'],50);self.assertEqual(v['atr14'],2)
        self.assertEqual(v['adx14'],0);self.assertEqual(v['macd_histogram'],0);self.assertEqual(v['ema21'],100)
        self.assertFalse(indicators(bars[:199])[0]['ready'])
    def test_increasing_series_rsi_and_wilder_seed(self):
        bars=[{'open':i+1,'close':i+1,'high':i+2,'low':i+.5,'volume':100,'ts':i*60} for i in range(220)]
        v,_=indicators(bars);self.assertEqual(v['rsi14'],100);self.assertEqual(v['adx14'],100)
        self.assertEqual(ema([1,2,3,4],3),[None,None,2,3]);self.assertEqual(wilder([1,2,3,4],3)[-1],8/3)
    def test_partial_never_becomes_completed_with_time(self):
        b={'ts':10,'end':70,'received':60,'complete':False}
        self.assertEqual(asof([b],10000),[])
        b.update(complete=True);self.assertEqual(asof([b],10000),[])
        b.update(received=75);self.assertEqual(len(asof([b],100)),1);self.assertEqual(asof([b],74),[])
    def test_gap_cannot_form_higher_bar(self):
        p=example();bars=p['context']['frames']['M1']['bars'][-10:]
        self.assertEqual(len(aggregate(bars,5)),2)
        self.assertEqual(len(aggregate(bars[:2]+bars[3:],5)),1)
    def test_history_drops_forming_bar_and_other_session(self):
        now=datetime(2026,11,2,9,31,tzinfo=ET).timestamp()
        rows=[{'time':now-60,'open':1,'high':2,'low':.5,'close':1,'volume':100},
              {'time':now,'open':1,'high':2,'low':.5,'close':1,'volume':100}]
        b=parse_history({'result':[{'symbol':'SPY','result':rows}]},now)
        self.assertEqual(len(b),1)
    def test_nan_history_rejected(self):
        now=datetime(2026,11,2,10,tzinfo=ET).timestamp()
        with self.assertRaises(ValueError):parse_history({'result':[{'symbol':'SPY','result':[{'time':now-60,'open':1,'high':float('nan'),'low':.5,'close':1,'volume':1}]}]},now)
    def test_new_york_dst_and_early_close(self):
        for date,utc_hour in [(datetime(2026,10,30,9,50,tzinfo=ET),13),(datetime(2026,11,2,9,50,tzinfo=ET),14)]:
            self.assertTrue(session(date.timestamp())['entry']);self.assertEqual(datetime.fromtimestamp(date.timestamp(),timezone.utc).hour,utc_hour)
        self.assertFalse(session(datetime(2026,11,26,10,tzinfo=ET).timestamp())['open'])
        self.assertTrue(session(datetime(2026,11,27,12,45,tzinfo=ET).timestamp())['exit_due'])
        self.assertFalse(session(datetime(2026,11,27,12,tzinfo=ET).timestamp())['entry'])
        self.assertFalse(session(datetime(2028,1,3,10,tzinfo=ET).timestamp())['entry'])
    def test_chart_is_png_and_numeric_packet_unchanged(self):
        p=example();before=copy.deepcopy(p);data=render(p)
        self.assertTrue(data.startswith(b'\x89PNG'));self.assertEqual(p,before)

class AIExecutionTests(unittest.TestCase):
    def test_ai_sole_owner_no_legacy_signal_calls(self):
        e,w,t,s,q,c,_=fixture();e.bars=e.context['frames']['M1']['bars'][-60:]
        with patch.object(e,'continuation_step',side_effect=AssertionError()),patch.object(e,'reversal_step',side_effect=AssertionError()):
            e.step(t,s,q,c,e.bars,t)
        self.assertFalse(any(x['op']=='place' for x in w.sent))
    def test_pre_vwap_call_allowed(self):
        e,w,t,s,q,c,_=fixture();e.s['vwap']['value']=800
        submit(e,t,s,q,c);t+=.1;self.assertTrue(e.s['lanes']['0DTE']['pending'].get('id'))
    def test_paired_reservations_do_not_overspend(self):
        e,w,t,s,q,c,ev=fixture(cash=300);submit(e,t,s,q,c,('0DTE','NEXT'));t+=.1
        buys=[x for x in w.sent if x['op']=='place'];self.assertEqual(len(buys),1)
        self.assertIsNone(e.s['lanes']['NEXT']['pending'])
    def test_both_lanes_submit_with_separate_cash_reservations(self):
        e,w,t,s,q,c,ev=fixture(cash=3000);submit(e,t,s,q,c,('0DTE','NEXT'));t+=.1
        buys=[x for x in w.sent if x['op']=='place'];self.assertEqual(len(buys),2)
        self.assertNotEqual(buys[0]['id'],buys[1]['id'])
        self.assertGreater(e.entry_cash_details(e.s['lanes']['NEXT']['pending'],2.11,t)['other_reservations'],200)
    def test_cash_change_before_transmission_rejects_reserved_buy(self):
        e,w,t,s,q,c,ev=fixture();submit(e,t,s,q,c);t+=.1;cmd=copy.deepcopy(w.sent[-1])
        e.s['broker']['balance'].update(settled_cash=10)
        with self.assertRaisesRegex(ValueError,'funds'):transmit(e,cmd,t+.5,s,q)
    def test_expired_entry_not_sent_but_response_observable(self):
        e,w,t,s,q,c,ev=fixture();p=e.make_packet(t,s,q,c);d=decision(p)
        s.update(ts=t+12.1,received=t+12.1)
        self.assertFalse(e.apply_decision({'snapshot_id':p['snapshot_id'],'decision':d},t+12.1,s,q,c))
        self.assertFalse(any(x['op']=='place' for x in w.sent));self.assertTrue(any('expired' in x.get('reason','') for x in ev))
    def test_transmission_rechecks_decision_deadline(self):
        e,w,t,s,q,c,ev=fixture();submit(e,t,s,q,c);t+=.1;cmd=copy.deepcopy(w.sent[-1]);s.update(ts=t+3,received=t+3)
        with self.assertRaisesRegex(ValueError,'expired'):transmit(e,cmd,t+3,s,q)
    def test_transmission_rechecks_price_zone(self):
        e,w,t,s,q,c,ev=fixture();submit(e,t,s,q,c);t+=.1;cmd=copy.deepcopy(w.sent[-1]);s['bid']+=.3;s['ask']+=.3
        with self.assertRaisesRegex(ValueError,'zone'):transmit(e,cmd,t+.5,s,q)
    def test_unknown_or_changed_contract_never_submitted(self):
        e,w,t,s,q,c,ev=fixture();p=e.make_packet(t,s,q,c);d=decision(p);c[0]['strike_price']='999'
        e.apply_decision({'snapshot_id':p['snapshot_id'],'decision':d},t+.1,s,q,c)
        self.assertFalse(any(x['op']=='place' for x in w.sent))
    def test_duplicate_response_cannot_duplicate_order(self):
        e,w,t,s,q,c,_=fixture();p,d=submit(e,t,s,q,c);t+=.1
        self.assertFalse(e.apply_decision({'snapshot_id':p['snapshot_id'],'decision':d},t+.2,s,q,c))
        self.assertEqual(len([x for x in w.sent if x['op']=='place']),1)
    def test_restart_cancels_entry_consent_and_uses_own_state(self):
        e,w,t,s,q,c,_=fixture();submit(e,t,s,q,c);t+=.1
        restarted=Engine(copy.deepcopy(e.s),worker=FakeWorker())
        self.assertIn('Restart',restarted.s['lanes']['0DTE']['pending']['cancel_reason'])
        self.assertFalse(restarted.ai_ready)
        bad=copy.deepcopy(e.s);bad['version']='SPY V10.0'
        with self.assertRaises(ValueError):Engine(bad,worker=FakeWorker())
    def test_profit_lock_still_blocks_ai(self):
        e,w,t,s,q,c,_=fixture();e.s['account_guard']['locked']=True
        self.assertIsNone(e.make_packet(t,s,q,c))
    def test_ai_decides_reentry_without_new_postexit_bar_or_cooldown(self):
        e,w,t,s,q,c,ev=fixture();p=e.make_packet(t,s,q,c);d=decision(p)
        e.s['ai_last_exit']['0DTE']=t-1
        e.s['trades'].append({'lane':'0DTE','symbol':c[0]['symbol'],'sell_id':'closed'})
        e.s['lanes']['0DTE']['cooldown']=t+60  # Historical state cannot gate new AI authority.
        e.s['ai_used_structures']=['0DTE:'+d['decisions'][0]['structure_id']]
        e.apply_decision({'snapshot_id':p['snapshot_id'],'decision':d},t+.1,s,q,c)
        self.assertEqual(len([x for x in w.sent if x['op']=='place']),1)
    def test_no_targets_or_legacy_trail_through_60_percent(self):
        for gain in (.05,.10,.20,.30,.50,.60):
            with self.subTest(gain=gain):
                e,w,t,s,q,c,_=filled();p=e.s['lanes']['0DTE']['position'];qq=q[p['symbol']];qq['bid']=p['entry']*(1+gain);qq['ask']=qq['bid']+.02
                e.manage_positions(t+1,s,q,c,True,(s['bid']+s['ask'])/2,True,session(t)['day'],630)
                self.assertIsNone(e.s['lanes']['0DTE']['pending']);self.assertNotIn('exit_reason',p)
    def test_outage_close_is_latched_without_fresh_quote(self):
        e,w,t,s,q,c,_=filled();p=e.s['lanes']['0DTE']['position']
        e.manage_positions(t+31,s,q,c,False,None,True,session(t)['day'],630)
        self.assertIn('Local protection unavailable',p['exit_reason']);self.assertIsNone(e.s['lanes']['0DTE']['pending'])
        q[p['symbol']].update(ts=t+32,received=t+32)
        e.manage_positions(t+32,s,q,c,False,None,True,session(t)['day'],630)
        # Fresh broker reconciliation is required when grace has expired; seed confirmed holding.
        self.assertTrue(p.get('exit_reason'))
    def test_initial_stop_works_with_model_missing(self):
        e,w,t,s,q,c,_=filled();p=e.s['lanes']['0DTE']['position'];q[p['symbol']]['bid']=1.5;q[p['symbol']]['ask']=1.52
        e.manage_positions(t+1,s,q,c,True,(s['bid']+s['ask'])/2,True,session(t)['day'],630)
        self.assertIn('20%',p['exit_reason']);self.assertEqual(e.s['lanes']['0DTE']['pending']['kind'],'sell')
    def test_structure_stop_independent_of_model(self):
        e,w,t,s,q,c,_=filled();p=e.s['lanes']['0DTE']['position']
        e.manage_positions(t+1,s,q,c,True,p['stop_spy']-.01,True,session(t)['day'],630)
        self.assertIn('structure',p['exit_reason'])
    def test_ai_exit_at_5_percent_and_loss(self):
        for gain in (.05,-.03):
            e,w,t,s,q,c,_=filled();p=e.s['lanes']['0DTE']['position'];q[p['symbol']]['bid']=p['entry']*(1+gain);q[p['symbol']]['ask']=q[p['symbol']]['bid']+.02
            snap=e.make_packet(t+.5,s,q,c);self.assertIsNotNone(snap)
            d={'snapshot_id':snap['snapshot_id'],'regime':'TRANSITION','decisions':[wait('0DTE'),wait('NEXT')]}
            d['decisions'][0].update(action='EXIT',symbol=p['symbol'],position_id=p['buy_id'],reason='Thesis deteriorating')
            self.assertTrue(e.apply_decision({'snapshot_id':snap['snapshot_id'],'decision':d},t+.7,s,q,c))
            self.assertTrue(p['exit_reason'].startswith('AI exit'))
    def test_tighten_uses_known_level_and_cannot_loosen(self):
        e,w,t,s,q,c,_=filled();p=e.s['lanes']['0DTE']['position'];p['stop_spy']-=1
        snap=e.make_packet(t+.5,s,q,c);key=next(k for k in reversed(snap['context']['levels']) if k.startswith('M1:') and k.endswith('low'))
        new_stop=snap['context']['levels'][key]['price']-.05
        d={'snapshot_id':snap['snapshot_id'],'regime':'UPTREND','decisions':[wait('0DTE'),wait('NEXT')]}
        d['decisions'][0].update(action='TIGHTEN',symbol=p['symbol'],position_id=p['buy_id'],stop_level_id=key,stop_spy=new_stop)
        self.assertTrue(e.apply_decision({'snapshot_id':snap['snapshot_id'],'decision':d},t+.7,s,q,c))
        self.assertEqual(p['stop_spy'],new_stop)
    def test_sell_reissue_preserves_ai_position_identity(self):
        e,w,t,s,q,c,_=filled();p=e.s['lanes']['0DTE']['position'];p['exit_reason']='AI exit'
        old={'kind':'sell','time':t,'id':'old','contract':p['contract'],'reason':'AI exit','terminal_at':t+.5,'terminal_status':'CANCELLED'}
        lane=e.s['lanes']['0DTE'];lane['pending']=old
        e.s['broker'].update(positions={p['symbol']:1},positions_at=t+1,positions_started_at=t+.8,
                              open_orders=[],open_orders_at=t+1,open_orders_started_at=t+.8)
        e.recover_terminal_exit('0DTE',lane,old,t+1,q[p['symbol']],True)
        self.assertEqual(lane['pending']['position_id'],p['buy_id']);self.assertEqual(lane['pending']['strategy_owner'],POLICY)
    def test_late_hold_cannot_clear_exit(self):
        e,w,t,s,q,c,_=filled();p=e.s['lanes']['0DTE']['position'];snap=e.make_packet(t+.5,s,q,c)
        d={'snapshot_id':snap['snapshot_id'],'regime':'UPTREND','decisions':[wait('0DTE'),wait('NEXT')]}
        d['decisions'][0].update(action='HOLD',symbol=p['symbol'],position_id=p['buy_id'])
        p['exit_reason']='20% initial premium protection'
        e.apply_decision({'snapshot_id':snap['snapshot_id'],'decision':d},t+.7,s,q,c)
        self.assertEqual(p['exit_reason'],'20% initial premium protection')
    def test_model_cannot_close_new_same_symbol_position(self):
        e,w,t,s,q,c,_=filled();p=e.s['lanes']['0DTE']['position'];snap=e.make_packet(t+.5,s,q,c)
        d={'snapshot_id':snap['snapshot_id'],'regime':'UPTREND','decisions':[wait('0DTE'),wait('NEXT')]}
        d['decisions'][0].update(action='EXIT',symbol=p['symbol'],position_id=p['buy_id'])
        p['buy_id']='new-position'
        self.assertFalse(e.apply_decision({'snapshot_id':snap['snapshot_id'],'decision':d},t+.7,s,q,c));self.assertNotIn('exit_reason',p)

class ModelContractTests(unittest.TestCase):
    def test_spawned_inference_timeout_is_bounded_and_backed_off(self):
        from v11_ai_worker import Worker
        worker=Worker('SYNTHETIC','test',target=stalled_model)
        try:
            self.assertTrue(worker.submit({'snapshot_id':'timeout-test'}))
            worker.started=time.monotonic()-14
            start=time.monotonic();result=worker.poll()
            self.assertLess(time.monotonic()-start,2)
            self.assertFalse(result['ok']);self.assertIsNone(worker.active)
            self.assertFalse(worker.submit({'snapshot_id':'blocked'}))
        finally:worker.close()
    def test_management_context_expiry_does_not_renew_heartbeat(self):
        e,w,t,s,q,c,_=filled();p=e.s['lanes']['0DTE']['position'];before=p['ai_review_at']
        e.context['asof']=t-31
        self.assertIsNone(e.make_packet(t+.5,s,q,c));self.assertEqual(p['ai_review_at'],before)
    def test_close_send_requires_same_position_identity(self):
        e,w,t,s,q,c,_=filled();p=e.s['lanes']['0DTE']['position'];p['exit_reason']='AI exit'
        e.manage_positions(t+1,s,q,c,True,(s['bid']+s['ask'])/2,True,session(t)['day'],630)
        cmd=copy.deepcopy(w.sent[-1]);p['buy_id']='different-position'
        with self.assertRaisesRegex(ValueError,'identity'):transmit(e,cmd,t+1.1,s,q)
    def test_unknown_fields_or_nan_or_extra_lane_rejected(self):
        packet=example();base=decision(packet,())
        for mutate in (lambda d:d.update(quantity=10),lambda d:d['decisions'][0].update(stop_spy=float('nan')),
                       lambda d:d['decisions'].append(wait('NEXT'))):
            d=copy.deepcopy(base);mutate(d)
            with self.assertRaises(ValueError):validate(d,packet)
    def test_refusal_and_incomplete_never_become_decisions(self):
        packet=example()
        for response in ({'status':'incomplete'},{'status':'completed','output':[{'type':'message','content':[{'type':'refusal'}]}]}):
            with self.assertRaises(ValueError):parse_response(response,packet)
    def test_client_uses_exact_endpoint_no_tools_and_no_storage(self):
        p=example();d=decision(p,());seen=[]
        from v113_compact_response import compact
        d=compact(d)
        def fake(req,timeout):
            seen.append(req);return io.BytesIO(json.dumps({'status':'completed','output':[{'type':'message','content':[{'type':'output_text','text':json.dumps(d)}]}]}).encode())
        result=infer(p,'SYNTHETIC-KEY','gpt-6.1-sol',fake)
        self.assertTrue(result['ok']);self.assertEqual(seen[0].full_url,'https://api.openai.com/v1/responses')
        payload=json.loads(seen[0].data);self.assertFalse(payload['store']);self.assertNotIn('tools',payload)
    def test_errors_never_log_api_key(self):
        def bad(*args,**kwargs):raise RuntimeError('SYNTHETIC-KEY')
        r=infer(example(),'SYNTHETIC-KEY','test',bad)
        self.assertFalse(r['ok']);self.assertNotIn('SYNTHETIC-KEY',str(r))
    def test_slow_or_invalid_benchmark_not_activated(self):
        def slow(*args):return {'ok':True,'latency_seconds':10.1,'usage':{}}
        self.assertFalse(run('','',count=2,check_cost=False,client=slow)['passed'])
        self.assertTrue(run('','',count=2,check_cost=False,client=lambda *a:{'ok':True,'latency_seconds':.5,'usage':{}})['passed'])
    def test_export_allowlist_omits_ai_secrets(self):
        source=(Path(__file__).parent/'Export-SPY-V11-Logs.py').read_text()
        self.assertNotIn('ai-key',source);self.assertNotIn('ai-config',source)
    def test_runtime_uses_ai_engine_only(self):
        source=(Path(__file__).parent/'SPY_V11_TRADER.py').read_text()
        self.assertIn('from v11_ai_engine import Engine',source);self.assertNotIn('from v11_engine import Engine',source)

if __name__=='__main__':unittest.main()
