"""Offline verification: synthetic data and a fake broker; sends no orders."""
import copy
import json
import queue
import sys
import tempfile
import threading
import time
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from v11_rules import ET
from v11_indicators import (parse_bars, session_metrics, opening_range_from_bars,
    continuation_pattern, chart_reversal, timestamp, current_structure_bars)
from v11_broker import Gateway, BrokerError, Worker, order_payload, parse_detail, numeric, HOST
from v11_engine import Engine
from v11_storage import atomic_json


def at(h, m, s=0):
    return datetime(2026, 10, 12, h, m, s, tzinfo=ET).timestamp()


def spy(t, price=100.58):
    return dict(bid=price-.01, ask=price+.01, ts=t, received=t, source='stream')


def option(t, bid=1, ask=1.02):
    return dict(bid=bid, ask=ask, ts=t, received=t, delay=0, bid_size=10, ask_size=10)


def contract(side='CALL', date='2026-10-12'):
    return dict(symbol='SPY'+date[2:].replace('-', '')+side[0]+'00100000',
                root_symbol='SPY', multiplier='100', strike_price='100',
                expiration_date=date, option_type=side)


def bars_fixture(side='CALL'):
    rows=[]
    for i in range(20):
        t=at(9,30)+60*i
        o,h,l,c=100,100.1,99.9,100
        if i>=15:
            o,h,l,c=[(100.2,100.36,100.16,100.3),
                     (100.3,100.46,100.26,100.4),
                     (100.4,100.56,100.36,100.5),
                     (100.5,100.51,100.30,100.4),
                     (100.4,100.48,100.32,100.42)][i-15]
        if side=='PUT': o,h,l,c=200-o,200-l,200-h,200-c
        rows.append(dict(time=datetime.fromtimestamp(t,ET).isoformat(),
                         open=o,high=h,low=l,close=c,volume=100))
    return {'result':[{'symbol':'SPY','result':rows}]}


class FakeWorker:
    def __init__(self): self.results=queue.Queue(); self.sent=[]
    def send(self, command, priority=1): self.sent.append(copy.deepcopy(command))
    def result(self, command, t, data=None, **extra):
        self.results.put(dict(command=command,at=t,ok=True,data=data,**extra))


def ready(side='CALL', emit=None, t=None):
    t=at(9,50) if t is None else t
    w=FakeWorker(); e=Engine(worker=w,emit=emit or (lambda r:None))
    b=parse_bars(bars_fixture(side),at(9,50))
    e.bars=b; e.bar_received=t
    e.s.update(day='2026-10-12',range=opening_range_from_bars(b,t),
               healthy_since=t-90,armed=False,vwap=session_metrics(b,t,t))
    e.s['broker'].update(balance_at=t,positions_at=t,open_orders_at=t,
        balance=dict(cash=1e6,equity=1e6,option_buying_power=1e6,settled_cash=1e6),
        positions={},open_orders=[])
    e.s['account_guard'].update(day='2026-10-12',start_equity=1e6,reason='',baseline_source='Test baseline',baseline_trade_count=0,baseline_fill_count=0)
    return e,w,b


def pending_buy(e, t, side='CALL'):
    c=contract(side)
    p=dict(kind='buy',time=t,contract=c,level=100.1 if side=='CALL' else 99.9,
           stop_spy=99.8 if side=='CALL' else 100.2,entry_type='ORB',
           source_ts=t,vwap_entry=100)
    e.s['lanes']['0DTE']['pending']=p
    return p


def detail(identifier, price=1.02, qty=1, status='FILLED', side='BUY', fees=.05):
    return dict(id=identifier,status=status,qty=qty,price=price,
                symbol=contract()['symbol'],side=side,fees=fees,filled_time=at(9,50),leg_id='broker-leg-test')


def open_position(e,t,entry=1,side='CALL'):
    p=pending_buy(e,t-900,side)
    p['id']='sd113'+'a'*27
    f=detail(p['id'],entry);f['filled_time']=t-900
    e.apply_fill('0DTE',p,f,t-900)
    e.s['broker']['positions']={contract(side)['symbol']:1}
    return e.s['lanes']['0DTE']['position']


def manage(e,t,bid=1.1,mid=100.58,quote_time=None):
    c=contract(); quotes={c['symbol']:option(quote_time or t,bid,bid+.02)}
    e.manage_positions(t,spy(t,mid),quotes,[c],True,mid,True,'2026-10-12',
                       datetime.fromtimestamp(t,ET).hour*60+datetime.fromtimestamp(t,ET).minute)


class BarsTests(unittest.TestCase):
    def test_completed_regular_session_vwap(self):
        p=bars_fixture(); p['result'][0]['result'] += [dict(time=at(9,29),open=1,high=1,low=1,close=1,volume=99),dict(time=at(9,50),open=1,high=1,low=1,close=1,volume=99)]
        b=parse_bars(p,at(9,50));self.assertEqual(len(b),20)
        expected=sum((x['high']+x['low']+x['close'])/3*x['volume'] for x in b)/sum(x['volume'] for x in b)
        self.assertAlmostEqual(b[-1]['vwap'],expected)
        self.assertTrue(session_metrics(b,at(9,50),at(9,50))['ready'])
        self.assertEqual(opening_range_from_bars(b,at(9,50))['high'],100.1)

    def test_gaps_staleness_and_timezone(self):
        b=parse_bars(bars_fixture(),at(9,50))
        self.assertFalse(session_metrics(b[1:],at(9,50),at(9,50))['ready'])
        self.assertFalse(session_metrics(b,at(9,49),at(9,50))['ready'])
        self.assertFalse(session_metrics(b,at(9,53),at(9,53))['ready'])
        with self.assertRaises(ValueError): timestamp('2026-10-12T09:30:00')
        self.assertTrue(current_structure_bars(b[10:],at(9,50),at(9,50)))

    def test_vwap_weights_volume(self):
        rows=[dict(time=at(9,30),open=100,high=100,low=100,close=100,volume=1),
              dict(time=at(9,31),open=102,high=102,low=102,close=102,volume=3)]
        b=parse_bars({'result':[{'symbol':'SPY','result':rows}]},at(9,32))
        self.assertEqual(b[-1]['vwap'],101.5)

    def test_call_and_put_continuation_patterns(self):
        for side in ('CALL','PUT'):
            b=parse_bars(bars_fixture(side),at(9,50))
            p=continuation_pattern(b,opening_range_from_bars(b,at(9,50)))
            self.assertEqual(p['side'],side);self.assertEqual(p['bars'],2)
            self.assertTrue(p['level']>100.1 if side=='CALL' else p['level']<99.9)

    def test_reversal_closes_before_vwap_cross(self):
        b=[dict(ts=at(10,i),low=lo,high=hi,close=c,vwap=98)
           for i,lo,hi,c in [(0,100.5,101,100.8),(1,100.3,100.8,100.5),
                             (2,100.4,101,100.8),(3,100.15,100.7,100.2)]]
        p=dict(side='CALL',time=at(10,0),stop_spy=99)
        self.assertFalse(chart_reversal(p,b[:2]));self.assertEqual(p['reversal_level'],99)
        self.assertFalse(chart_reversal(p,b[:3]));self.assertEqual(p['reversal_level'],100.3)
        self.assertTrue(chart_reversal(p,b));self.assertGreater(b[-1]['close'],b[-1]['vwap'])
        self.assertFalse(chart_reversal(p,b))
        mirror=[{**x,'low':200-x['high'],'high':200-x['low'],'close':200-x['close']} for x in b]
        self.assertTrue(chart_reversal(dict(side='PUT',time=at(10,0),stop_spy=101),mirror))


class EntryTests(unittest.TestCase):
    def test_both_sides_continue_without_or_reset(self):
        for side,price in [('CALL',100.61),('PUT',99.39)]:
            e,w,b=ready(side);t=at(9,50);c=contract(side)
            e.continuation_step(t,spy(t,100.54 if side=='CALL' else 99.46),{c['symbol']:option(t)},[c])
            for elapsed in (1,2,3,4):
                e.continuation_step(t+elapsed,spy(t+elapsed,price),{c['symbol']:option(t+elapsed)},[c])
            p=e.s['lanes']['0DTE']['pending']
            self.assertEqual(p['entry_type'],'CONTINUATION');self.assertEqual(p['contract']['option_type'],side)
            self.assertFalse(e.s['armed']);self.assertEqual(len(e.s['used_pullbacks']),1)
            e.s['lanes']['0DTE']['pending']=None
            e.continuation_step(t+4,spy(t+4,price),{c['symbol']:option(t+4)},[c])
            self.assertIsNone(e.s['lanes']['0DTE']['pending'])

    def test_no_chase_no_same_tick_and_cooldown(self):
        e,w,b=ready();t=at(9,50);c=contract();q={c['symbol']:option(t)}
        for dt in (0,1,2,3): e.continuation_step(t+dt,spy(t,100.61),q,[c])
        self.assertIsNone(e.s['lanes']['0DTE']['pending'])
        e.s['lanes']['0DTE']['cooldown']=t+60
        for dt in range(4,8): e.continuation_step(t+dt,spy(t+dt,100.61),{c['symbol']:option(t+dt)},[c])
        self.assertIsNone(e.s['lanes']['0DTE']['pending'])
        e.s['lanes']['0DTE']['cooldown']=0
        for dt in range(8,12): e.continuation_step(t+dt,spy(t+dt,100.90),{c['symbol']:option(t+dt)},[c])
        self.assertIsNone(e.s['lanes']['0DTE']['pending'])

    def test_vwap_contract_and_broker_gates(self):
        e,w,b=ready();t=at(9,50);c=contract();q={c['symbol']:option(t)}
        self.assertIsNotNone(e.candidate('CALL','0DTE',[c],q,100.5,t))
        self.assertIsNone(e.candidate('CALL','0DTE',[c],q,99,t))
        e.s['broker']['open_orders']=['foreign']
        self.assertIsNone(e.candidate('CALL','0DTE',[c],q,100.5,t))
        e.s['broker']['open_orders']=[];e.s['broker']['positions']={c['symbol']:1}
        self.assertIn('differs',e.broker_problem(t))
        e.s['broker']['positions']={};q[c['symbol']]['delay']=15
        self.assertIsNone(e.candidate('CALL','0DTE',[c],q,100.5,t))

    def test_opposite_entry_waits_until_previous_direction_closed(self):
        e,w,b=ready();t=at(9,50);open_position(e,t)
        self.assertFalse(e.entry_gate('PUT',99,t))
        self.assertTrue(e.entry_gate('CALL',100.5,t))

    def test_recent_quote_avoids_unnecessary_extra_snapshot_wait(self):
        e,w,b=ready();t=at(9,50);p=pending_buy(e,t)
        manage(e,t+1,quote_time=t)
        self.assertEqual(len([c for c in w.sent if c['op']=='place']),1)
        manage(e,t+2,quote_time=t+2)
        self.assertEqual(w.sent[0]['op'],'place');self.assertEqual(p['limit'],1.13)
        self.assertIsNone(e.s['lanes']['0DTE']['position'])

    def test_late_start_backfills_invalid_range(self):
        e,w,b=ready();e.s['range']['max_gap']=30;t=at(9,50)
        e.step(t,spy(t),{},[],b,t)
        self.assertEqual(e.s['range']['source'],'Completed Webull 1m bars')
        self.assertEqual(e.s['range']['max_gap'],0)

    def test_opening_range_retest_is_retained(self):
        e,w,b=ready();e.s['armed']=True;t=at(9,50);c=contract()
        for elapsed,price in [(0,100.16),(5,100.16),(6,100.12),(7,100.22),(10,100.22)]:
            e.step(t+elapsed,spy(t+elapsed,price),{c['symbol']:option(t+elapsed)},[c],b,t+elapsed)
        self.assertEqual(e.s['lanes']['0DTE']['pending']['entry_type'],'ORB')


class LifecycleTests(unittest.TestCase):
    def test_ack_never_fill_and_confirmed_fill_exactly_once(self):
        e,w,b=ready();t=at(9,50);p=pending_buy(e,t);e.send_order('0DTE',p,1.03,t)
        w.result(w.sent[-1],t+1,{'acknowledged':True});e.consume(t+1)
        self.assertIsNone(e.s['lanes']['0DTE']['position'])
        command=dict(op='detail',id=p['id'],lane='0DTE',kind='buy')
        w.result(command,t+2,detail(p['id']));e.consume(t+2)
        self.assertEqual(e.s['lanes']['0DTE']['position']['entry'],1.02)
        self.assertEqual(len(e.s['cash_debits']),1)
        self.assertAlmostEqual(e.s['cash_debits'][0]['cost'],102.05)
        w.result(command,t+3,detail(p['id']));e.consume(t+3)
        self.assertEqual(len(e.s['cash_debits']),1)
        self.assertAlmostEqual(e.s['cash_debits'][0]['cost'],102.05)

    def test_timeout_and_restart_query_never_resubmit(self):
        e,w,b=ready();t=at(9,50);p=pending_buy(e,t);e.send_order('0DTE',p,1.03,t)
        w.results.put(dict(command=w.sent[-1],at=t+1,ok=False,error='Network timeout',rejected=False))
        e.consume(t+1);self.assertIsNotNone(e.s['lanes']['0DTE']['pending'])
        w2=FakeWorker();r=Engine(copy.deepcopy(e.s),worker=w2)
        r.step(t+3,spy(t+3),{contract()['symbol']:option(t+3)},[contract()],b,t+3)
        self.assertFalse(any(c['op']=='place' for c in w2.sent))
        self.assertTrue(any(c['op']=='detail' and c['id']==p['id'] for c in w2.sent))

    def test_cancel_ack_does_not_discard_racing_fill(self):
        e,w,b=ready();t=at(9,50);p=pending_buy(e,t);e.send_order('0DTE',p,1.03,t)
        w.result(w.sent[-1],t+1,{'acknowledged':True});e.consume(t+1)
        manage(e,t+6)
        cancels=[c for c in w.sent if c['op']=='cancel'];self.assertEqual(len(cancels),1)
        w.result(cancels[0],t+7,{});e.consume(t+7)
        self.assertIsNotNone(e.s['lanes']['0DTE']['pending'])
        w.result(dict(op='detail',id=p['id'],lane='0DTE',kind='buy'),t+8,detail(p['id']))
        e.consume(t+8);self.assertIsNotNone(e.s['lanes']['0DTE']['position'])

    def test_request_rejection_waits_for_terminal_broker_confirmation(self):
        e,w,b=ready();t=at(9,50);p=pending_buy(e,t);e.send_order('0DTE',p,1.03,t)
        w.results.put(dict(command=w.sent[-1],at=t+1,ok=False,error='HTTP 403',rejected=True))
        e.consume(t+1);self.assertIsNotNone(e.s['lanes']['0DTE']['pending'])
        self.assertEqual(e.s.get('cash_debits',[]),[])
        w.result(dict(op='detail',id=p['id'],lane='0DTE',kind='buy'),t+2,detail(p['id'],qty=0,status='FAILED'))
        e.consume(t+2);self.assertEqual(e.s['lanes']['0DTE']['pending']['terminal_status'],'FAILED')

    def test_persist_intent_before_broker_queue(self):
        e,w,b=ready();t=at(9,50)
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'state.json'
            e.emit=lambda row:atomic_json(path,e.s)
            p=pending_buy(e,t)
            def check(command,priority):
                saved=json.loads(path.read_text())
                self.assertEqual(saved['lanes']['0DTE']['pending']['id'],command['id'])
            w.send=check;e.send_order('0DTE',p,1.03,t)

    def test_identity_mismatch_freezes_and_does_not_fill(self):
        e,w,b=ready();t=at(9,50);p=pending_buy(e,t);e.send_order('0DTE',p,1.03,t)
        f=detail(p['id']);f['side']='SELL'
        w.result(dict(op='detail',id=p['id'],lane='0DTE',kind='buy'),t+1,f);e.consume(t+1)
        self.assertIn('mismatch',e.s['review']);self.assertIsNone(e.s['lanes']['0DTE']['position'])


class ExitTests(unittest.TestCase):
    def test_no_fifteen_minute_timeout(self):
        e,w,b=ready();t=at(9,50);p=open_position(e,t)
        p['time']=t-1200;manage(e,t,bid=1.05)
        self.assertIsNone(e.s['lanes']['0DTE']['pending'])

    def test_trail_activation_and_existing_target_and_stop(self):
        for bid,expected in [(1.10,'10% premium target'),(.79,'20% premium stop')]:
            e,w,b=ready();t=at(9,50);open_position(e,t);manage(e,t,bid=bid)
            self.assertEqual(e.s['lanes']['0DTE']['pending']['reason'],expected)
        e,w,b=ready();t=at(9,50);p=open_position(e,t)
        from unittest.mock import patch
        self.addCleanup(patch.stopall)
        patch.dict('v11_engine.TARGETS',{'0DTE':1.30}).start()
        manage(e,t,bid=1.19);self.assertFalse(p['trail_active'])
        manage(e,t+1,bid=1.21);self.assertTrue(p['trail_active'])
        manage(e,t+2,bid=1.02)
        self.assertEqual(e.s['lanes']['0DTE']['pending']['reason'],'10% trailing stop after +20%')

    def test_stale_entry_broker_state_does_not_disable_stop(self):
        e,w,b=ready();t=at(9,50);open_position(e,t)
        e.s['broker']['balance_at']=t-40;manage(e,t,bid=.79)
        self.assertEqual(e.s['lanes']['0DTE']['pending']['kind'],'sell')

    def test_exit_waits_for_fresh_quote_and_confirmed_fill(self):
        e,w,b=ready();t=at(9,50);open_position(e,t)
        manage(e,t,mid=99.5,quote_time=t-20)
        self.assertIsNone(e.s['lanes']['0DTE']['pending'])
        manage(e,t+1,bid=.95);p=e.s['lanes']['0DTE']['pending']
        self.assertEqual(p['kind'],'sell');self.assertTrue(e.s['lanes']['0DTE']['position'])
        w.result(dict(op='detail',id=p['id'],lane='0DTE',kind='sell'),t+2,detail(p['id'],.94,side='SELL'))
        e.consume(t+2)
        self.assertIsNone(e.s['lanes']['0DTE']['position'])
        self.assertEqual(e.s['trades'][0]['gross'],-6)
        self.assertEqual(e.s['trades'][0]['net'],-6.1)

    def test_external_close_does_not_send_another_sell(self):
        e,w,b=ready();t=at(9,50);open_position(e,t);e.s['broker']['positions']={}
        manage(e,t,bid=.79)
        self.assertIn('outside V11',e.s['review']);self.assertFalse(w.sent)

    def test_session_exit_and_repeated_rejections_stop(self):
        t=at(15,45);e,w,b=ready(t=t);p=open_position(e,t)
        manage(e,t);self.assertEqual(e.s['lanes']['0DTE']['pending']['reason'],'Session exit')
        e.s['lanes']['0DTE']['pending']=None;p['exit_attempts']=6
        manage(e,t+1);self.assertIn('rejected repeatedly',e.s['review'])


class AdapterTests(unittest.TestCase):
    def response(self,payload,status=200):
        return types.SimpleNamespace(status_code=status,json=lambda:payload)

    def test_payload_limits_and_close_intent(self):
        identifier='sd113'+'a'*27
        for kind,intent in [('buy','BUY_TO_OPEN'),('sell','SELL_TO_CLOSE')]:
            p=order_payload(contract(),kind,1.03,identifier)
            self.assertEqual(p['position_intent'],intent);self.assertEqual(p['quantity'],'1')
            self.assertEqual(p['legs'][0]['symbol'],'SPY');self.assertEqual(p['order_type'],'LIMIT')
        for c,price in [({**contract(),'symbol':'WRONG'},1),({**contract(),'multiplier':10},1),(contract(),3.02)]:
            with self.assertRaises(BrokerError):order_payload(c,'buy',price,identifier)
        with self.assertRaises(BrokerError):numeric('1e9999')

    def test_account_is_pinned_to_paper_cash(self):
        rows=[dict(account_class='INDIVIDUAL_CASH',account_type='CASH',account_number='DEV11<WEBULL_ACCOUNT_LAST4>',account_id='sandbox-id'),
              dict(account_class='INDIVIDUAL_MARGIN',account_type='MARGIN',account_number='DEV110000',account_id='other')]
        fake=types.ModuleType('webull.trade.trade_client')
        fake.TradeClient=lambda client:types.SimpleNamespace(account_v2=types.SimpleNamespace(get_account_list=lambda:self.response(rows)))
        client=types.SimpleNamespace(add_endpoint=lambda region,host:self.assertEqual(host,HOST))
        with patch.dict(sys.modules,{'webull':types.ModuleType('webull'),'webull.trade':types.ModuleType('webull.trade'),'webull.trade.trade_client':fake}):
            self.assertEqual(Gateway(client).account_id,'sandbox-id')
            rows[0]['account_number']='OTHER'
            with self.assertRaises(BrokerError):Gateway(client)

    def test_detail_schema_fees_and_quantity(self):
        identifier='sd113'+'a'*27;p=order_payload(contract(),'buy',1.03,identifier)
        row={**p,'total_quantity':'1','filled_quantity':'1','filled_price':'1.02','status':'FILLED',
             'filled_time':int(at(9,50)*1000),'commission':{'actual_commission':'.05'},'fees':[{'actual_value':'.02'}]}
        f=parse_detail({'orders':[row]},identifier);self.assertAlmostEqual(f['fees'],.07)
        self.assertEqual(f['symbol'],contract()['symbol']);self.assertEqual(f['filled_time'],at(9,50))
        row.pop('commission');self.assertIsNone(parse_detail({'orders':[row]},identifier)['fees'])
        row['filled_quantity']='0'
        with self.assertRaises(BrokerError):parse_detail({'orders':[row]},identifier)

    def test_error_response_never_leaks_payload(self):
        with self.assertRaises(BrokerError) as c:
            Gateway.call(lambda:self.response({'error_code':'INVALID_PERMISSION','message':'SECRET'},403))
        self.assertTrue(c.exception.rejected);self.assertNotIn('SECRET',str(c.exception))

    def test_worker_endpoint_throttle_does_not_block_other_endpoints(self):
        stop=threading.Event();seen=[]
        gateway=types.SimpleNamespace(execute=lambda c:seen.append((c['op'],time.monotonic())) or {})
        w=Worker(gateway,stop)
        w.budget.limit=1;w.budget.window=.25
        try:
            w.send({'op':'detail'});w.results.get(timeout=1)
            w.send({'op':'detail'});w.send({'op':'place','expires':time.time()+1},priority=0)
            self.assertEqual(w.results.get(timeout=1)['command']['op'],'place')
            self.assertEqual(w.results.get(timeout=3)['command']['op'],'detail')
            detail_times=[t for op,t in seen if op=='detail']
            self.assertGreaterEqual(detail_times[1]-detail_times[0],.24)
        finally:stop.set();w.thread.join(1)

    def test_expired_queued_order_is_never_sent(self):
        stop=threading.Event();seen=[]
        w=Worker(types.SimpleNamespace(execute=lambda c:seen.append(c)),stop)
        try:
            w.send(dict(op='place',expires=time.time()-1))
            self.assertTrue(w.results.get(timeout=1)['skipped']);self.assertFalse(seen)
        finally:stop.set();w.thread.join(1)


if __name__=='__main__':unittest.main(verbosity=2)
