"""V11 regressions; synthetic quotes / fake broker only."""
import copy
import unittest
from unittest.mock import patch
from test_v11 import ready, at, spy, option, contract, pending_buy, manage, detail, open_position
from v11_indicators import reversal_pattern
from v11_engine import Engine


def reversal_bars(side='CALL'):
    # Pivot low is only confirmed when its right-hand bar closes.
    values=[(99.8,100,99.7,99.8),(99.8,99.9,99.5,99.7),
            (99.7,100,99.6,99.9),(99.9,100.2,99.8,100.1),
            (100.1,100.25,100,100.2),(100.2,100.4,100.1,100.35)]
    bars=[]
    for i,(o,h,l,c) in enumerate(values):
        if side=='PUT':o,h,l,c=200-o,200-l,200-h,200-c
        bars.append(dict(ts=at(10,i),open=o,high=h,low=l,close=c,volume=100,vwap=100))
    return bars


class ReversalTests(unittest.TestCase):
    def test_both_directions_confirm_local_structure(self):
        for side in ('CALL','PUT'):
            b=reversal_bars(side); p=reversal_pattern(b)
            self.assertEqual(p['side'],side)
            self.assertAlmostEqual(p['level'],100.25 if side=='CALL' else 99.75)
            self.assertAlmostEqual(p['stop_spy'],99.45 if side=='CALL' else 100.55)
            self.assertIsNone(reversal_pattern(b[:-1]))

    def test_no_signal_without_cross_or_confirmation_or_with_gap(self):
        b=reversal_bars(); b[-1]['close']=100.26
        self.assertIsNone(reversal_pattern(b))
        b=reversal_bars()
        for row in b:row['vwap']=99
        self.assertIsNone(reversal_pattern(b))
        b=reversal_bars();b[2]['ts']+=1
        self.assertIsNone(reversal_pattern(b))

    def test_id_stable_and_signal_expires(self):
        b=reversal_bars();p=reversal_pattern(b)
        for i in range(6,9):
            b.append(dict(ts=at(10,i),open=100.35,high=100.42,low=100.3,close=100.38,volume=100,vwap=100))
            q=reversal_pattern(b)
            if i<8:self.assertEqual(q['id'],p['id'])
            else:self.assertIsNone(q)

    def engine(self, side='CALL'):
        t=at(10,6);e,w,_=ready(side,t=t);e.bars=reversal_bars(side);e.bar_received=t
        e.s['range']={'high':110,'low':90} # deliberately incomplete / unbroken
        e.s['armed']=False;e.s['setup']={'stage':'retest','side':'PUT'}
        return e,w,t

    def test_reversal_bypasses_or_boundary_reset_and_retest(self):
        for side,price in [('CALL',100.35),('PUT',99.65)]:
            e,w,t=self.engine(side);c=contract(side)
            e.s['vwap']={'ready':True,'value':100}
            e.reversal_step(t,spy(t,100.29 if side=='CALL' else 99.71),{c['symbol']:option(t)},[c])
            for n in (1,2,3,4):
                e.reversal_step(t+n,spy(t+n,price),{c['symbol']:option(t+n)},[c])
            p=e.s['lanes']['0DTE']['pending']
            self.assertEqual(p['entry_type'],'REVERSAL')
            self.assertEqual(len(e.s['used_reversals']),1)
            e.s['lanes']['0DTE']['pending']=None
            e.reversal_step(t+4,spy(t+4,price),{c['symbol']:option(t+4)},[c])
            self.assertIsNone(e.s['lanes']['0DTE']['pending'])

    def test_reversal_still_obeys_data_vwap_position_cooldown_and_chase(self):
        for mode in ('stale','vwap','opposite','cooldown','chase','cutoff'):
            e,w,t=self.engine(); c=contract();e.s['vwap']={'ready':True,'value':100}
            price=100.35
            if mode=='stale':e.bar_received=t-40
            if mode=='vwap':e.s['vwap']['value']=101
            if mode=='opposite':e.s['lanes']['NEXT']['position']={'side':'PUT','symbol':'other'}
            if mode=='cooldown':e.s['lanes']['0DTE']['cooldown']=t+90
            if mode=='chase':price=100.6
            if mode=='cutoff':t=at(15,0)
            for n in (0,3):e.reversal_step(t+n,spy(t+n,price),{c['symbol']:option(t+n)},[c])
            self.assertIsNone(e.s['lanes']['0DTE']['pending'],mode)



class AuditAndTimingTests(unittest.TestCase):
    def test_event_time_does_not_become_entry_time(self):
        events=[];e,w,b=ready(emit=events.append);t=at(10,0)
        e.event('sell',t,time=t-600,exit_time=t-1)
        self.assertEqual(events[-1]['time'],t)
        self.assertEqual(events[-1]['entry_time'],t-600)
        self.assertEqual(events[-1]['exit_time'],t-1)

    def test_ack_clock_excludes_queue_delay(self):
        e,w,b=ready();t=at(9,50);p=pending_buy(e,t)
        e.send_order('0DTE',p,1.03,t)
        w.result(w.sent[-1],t+3,{'acknowledged':True},started_at=t+2);e.consume(t+3)
        manage(e,t+6)
        self.assertFalse(any(c['op']=='cancel' for c in w.sent))
        cmd=next(c for c in w.sent if c['op']=='detail')
        w.result(cmd,t+7,detail(p['id'],qty=0,status='SUBMITTED'));e.consume(t+7)
        manage(e,t+8)
        self.assertEqual(len([c for c in w.sent if c['op']=='cancel']),1)
        self.assertEqual(p['transmit_at'],t+2)

    def test_inflight_detail_does_not_starve_cancel_and_racing_fill_wins(self):
        e,w,b=ready();t=at(9,50);p=pending_buy(e,t);e.send_order('0DTE',p,1.03,t)
        w.result(w.sent[-1],t+1,{'acknowledged':True});e.consume(t+1)
        e.dispatch('detail',t+5,p,'0DTE');manage(e,t+7)
        self.assertTrue(any(c['op']=='cancel' for c in w.sent))
        cmd=next(c for c in w.sent if c['op']=='detail')
        w.result(cmd,t+8,detail(p['id']));e.consume(t+8)
        self.assertIsNone(e.s['lanes']['0DTE']['pending'])
        self.assertIsNotNone(e.s['lanes']['0DTE']['position'])

    def test_cancel_failure_then_fill_reconciles_once(self):
        e,w,b=ready();t=at(9,50);p=pending_buy(e,t);e.send_order('0DTE',p,1.03,t)
        w.result(w.sent[-1],t+1,{'acknowledged':True});e.consume(t+1);manage(e,t+6)
        cmd=next(c for c in w.sent if c['op']=='cancel')
        w.results.put(dict(command=cmd,at=t+7,ok=False,error='ServerException'));e.consume(t+7)
        self.assertIsNotNone(e.s['lanes']['0DTE']['pending'])
        dcmd=next(c for c in w.sent if c['op']=='detail')
        for n in (8,9):w.result(dcmd,t+n,detail(p['id']));e.consume(t+n)
        self.assertEqual(len(e.s['cash_debits']),1)
        self.assertAlmostEqual(e.s['cash_debits'][0]['cost'],102.05)

    def test_reject_previous_version_state(self):
        e,w,b=ready();old=copy.deepcopy(e.s);old['version']='SPY V2.0'
        with self.assertRaises(ValueError):Engine(old,worker=w)


class FolderIsolationTests(unittest.TestCase):
    def test_keys_migrate_once_without_old_state_or_other_env_values(self):
        import tempfile,json
        from pathlib import Path
        from paper_credentials import ensure_local_keys,read_keys,NAMES
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);old=root/'SPY-V1';new=root/'SignalDesk-SPY-V11'
            old.mkdir();new.mkdir()
            body='\n'.join(k+'='+json.dumps(v) for k,v in zip(NAMES,('dummy-key','dummy-secret')))+'\nUNRELATED=leave-behind\n'
            (old/'.env').write_text(body);(old/'state.json').write_text('OLD_STATE')
            self.assertTrue(ensure_local_keys(new))
            self.assertEqual(read_keys(new/'.env'),('dummy-key','dummy-secret'))
            self.assertNotIn('UNRELATED',(new/'.env').read_text())
            self.assertFalse((new/'state.json').exists())
            (old/'.env').write_text('INVALID')
            self.assertTrue(ensure_local_keys(new))
            self.assertEqual(read_keys(new/'.env'),('dummy-key','dummy-secret'))

    def test_missing_keys_create_nothing(self):
        import tempfile
        from pathlib import Path
        from paper_credentials import ensure_local_keys
        with tempfile.TemporaryDirectory() as directory:
            new=Path(directory)/'SignalDesk-SPY-V11';new.mkdir()
            self.assertFalse(ensure_local_keys(new));self.assertEqual(list(new.iterdir()),[])

if __name__=='__main__':unittest.main()
