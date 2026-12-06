"""V11 focused regressions. All data/brokers synthetic; no network orders."""
import copy
import unittest
from test_v11 import ready, at, spy, option, contract, manage, open_position
import test_v11_execution as recovery
from v11_continuation import advance_setup
from v11_broker import replacement_payload, parse_detail, order_payload, BrokerError


class AmendmentTests(unittest.TestCase):
    def test_option_detail_leg_round_trip(self):
        identifier = 'sd113'+'a'*27
        row = order_payload(contract(), 'sell', 2.02, identifier)
        row.update(total_quantity='1', filled_quantity='0', status='SUBMITTED')
        row['legs'][0]['id'] = 'verified-leg-abc'
        d = parse_detail({'orders':[row]}, identifier)
        p = replacement_payload(dict(id=identifier, kind='sell', price=1.89, leg_id=d['leg_id']))
        self.assertEqual(p['legs'], [{'id':'verified-leg-abc','quantity':'1'}])
        self.assertEqual(p['client_order_id'], identifier)
        self.assertEqual(p['limit_price'], '1.89')

    def test_no_unknown_leg_or_buy_amendment(self):
        for extra in ({}, {'leg_id':''}, {'leg_id':None}, {'leg_id':'ok','kind':'unknown'}):
            cmd = dict(id='sd113'+'a'*27, kind='sell', price=1.00)
            cmd.update(extra)
            with self.assertRaises(BrokerError): replacement_payload(cmd)

    def test_missing_leg_uses_cancel_reconcile_not_blind_replace(self):
        helper = recovery.RecoveryTests(); e,w,p,t,_ = helper.setup_exit()
        p.pop('leg_id')
        manage(e,t+7,bid=1.90)
        self.assertFalse(any(c['op']=='replace' for c in w.sent))
        self.assertEqual(len([c for c in w.sent if c['op']=='cancel']),1)
        self.assertEqual(len([c for c in w.sent if c['op']=='place']),1)

    def test_broker_leg_change_pauses_before_fill_or_replace(self):
        helper = recovery.RecoveryTests(); e,w,p,t,_ = helper.setup_exit()
        p['leg_id'] = 'different-leg'
        helper.order_detail(e,w,p,t+2)
        self.assertIn('identity changed', e.s['review'])
        manage(e,t+7,bid=1.90)
        self.assertFalse(any(c['op']=='replace' for c in w.sent))


class SetupMemoryTests(unittest.TestCase):
    def fixture(self,side='CALL'):
        e,w,b = ready(side)
        setup,_,_ = advance_setup(None,b,at(9,50),[])
        return e,w,b,setup

    def append(self,b,offset,side='CALL',resume=False):
        row = dict(ts=at(9,50)+offset*60,open=100.4,high=100.50,low=100.28,
                   close=100.41,volume=100,vwap=100.05)
        if resume: row.update(high=100.68,low=100.39,close=100.62)
        if side=='PUT':
            row.update(open=200-row['open'],high=200-row['low'],low=200-row['high'],
                       close=200-row['close'],vwap=200-row['vwap'])
        b.append(row)

    def test_fourth_pullback_and_resumption_retained_both_sides(self):
        for side in ('CALL','PUT'):
            e,w,b,s = self.fixture(side); initial_level=s['level']; retired=[]
            for i in range(2):
                self.append(b,i,side)
                s,reason,_=advance_setup(s,b,at(9,51)+i*60,retired)
            self.assertEqual(s['bars'],4)
            self.append(b,2,side,resume=True)
            s,reason,_=advance_setup(s,b,at(9,53),retired)
            self.assertIsNotNone(s);self.assertEqual(s['stage'],'resumption')
            self.assertEqual(s['level'],initial_level)
            e.s['continuation']=s;e.bars=b;e.bar_received=at(9,53)
            e.s['vwap']={'ready':True,'value':100.05 if side=='CALL' else 99.95}
            for k in ('balance_at','positions_at','open_orders_at'):e.s['broker'][k]=at(9,53)
            c=contract(side)
            pre=at(9,53);price=initial_level+(.04 if side=='CALL' else -.04)
            e.continuation_step(pre,spy(pre,price),{c['symbol']:option(pre)},[c])
            for elapsed in (1,2,3,4):
                t=at(9,53)+elapsed; price=100.63 if side=='CALL' else 99.37
                e.continuation_step(t,spy(t,price),{c['symbol']:option(t)},[c])
            self.assertIsNotNone(e.s['lanes']['0DTE']['pending'])

    def test_expiry_and_sixth_bar_cannot_rearm_same_setup(self):
        e,w,b,s=self.fixture();retired=[]
        identifier=s['id']
        s,reason,_=advance_setup(s,b,s['expires_at'],retired)
        self.assertIsNone(s);self.assertIn(identifier,retired)
        self.assertIsNone(advance_setup(None,b,at(9,55),retired)[0])
        e,w,b,s=self.fixture();retired=[]
        for i in range(4):
            self.append(b,i)
            s,reason,_=advance_setup(s,b,at(9,51)+i*60,retired)
        self.assertIsNone(s);self.assertIn('5 pullback',reason)

    def test_vwap_structure_and_gap_retire(self):
        for mode in ('vwap','structure','gap'):
            e,w,b,s=self.fixture(); self.append(b,0)
            if mode=='vwap':b[-1]['vwap']=101
            if mode=='structure':b[-1]['low']=99.9
            if mode=='gap':b[-1]['ts']+=60
            out,reason,_=advance_setup(s,b,at(9,52),[])
            self.assertIsNone(out,mode)

    def test_new_pullback_bar_resets_live_confirmation(self):
        e,w,b,s=self.fixture();s.update(confirm=at(9,50)-2,confirm_source=at(9,50)-2)
        self.append(b,0)
        s,_,_=advance_setup(s,b,at(9,51),[])
        self.assertEqual(s['confirm'],0)
        self.assertAlmostEqual(s['stop_spy'],100.23)

    def test_failed_resumption_and_chase_do_not_rearm(self):
        e,w,b,s=self.fixture();self.append(b,0,resume=True)
        s,_,_=advance_setup(s,b,at(9,51),[])
        self.append(b,1);b[-1]['low']=100.20
        self.assertIsNone(advance_setup(s,b,at(9,52),[])[0])
        e,w,b,s=self.fixture();c=contract();t=at(9,50)
        e.continuation_step(t,spy(t,100.90),{c['symbol']:option(t)},[c])
        self.assertIn(s['id'],e.s['used_pullbacks'])
        for i in (1,4):e.continuation_step(t+i,spy(t+i,100.63),{c['symbol']:option(t+i)},[c])
        self.assertIsNone(e.s['lanes']['0DTE']['pending'])

    def test_new_candidate_never_widens_open_position_stop(self):
        e,w,b,s=self.fixture();p=open_position(e,at(9,50));before=p['stop_spy']
        e.s['continuation']=s;self.append(b,0)
        e.bars=b;e.bar_received=at(9,51)
        e.continuation_step(at(9,51),spy(at(9,51),100.4),{},[])
        self.assertEqual(p['stop_spy'],before)

    def test_overlapping_old_pullback_cannot_become_a_new_entry(self):
        e,w,b,s=self.fixture();t=at(9,50);c=contract()
        e.s['continuation_after']=at(9,49)
        for elapsed in (0,3,4):
            e.continuation_step(t+elapsed,spy(t+elapsed,100.63),
                                {c['symbol']:option(t+elapsed)},[c])
        self.assertIsNone(e.s['lanes']['0DTE']['pending'])
        self.assertIn(s['id'],e.s['used_pullbacks'])


class HealthTests(unittest.TestCase):
    def test_transitions_record_age_spread_and_recovery(self):
        events=[];e,w,b=ready(emit=events.append);t=at(10,0)
        e.record_health(t,spy(t));e.record_health(t+.2,spy(t))
        e.record_health(t+4,spy(t));e.record_health(t+4.2,spy(t+4.2))
        events=[x for x in events if x['event']=='feed_health_transition']
        self.assertEqual(len(events),3)
        self.assertEqual(events[1]['source_age'],4)
        self.assertEqual(events[-1]['reason'],'Healthy')


if __name__=='__main__':unittest.main()
