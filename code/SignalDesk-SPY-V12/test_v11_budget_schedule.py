"""Offline regressions: real saved evidence, expiry, cadence and independent exits."""
import copy
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from v11_ai_saved_test import recheck
from v11_ai_setup import execute
from v11_ai_config import save, load
from v11_ai_benchmark import cost_projection
from v11_ai_features import session
from test_v11_ai import fixture, filled, wait
from test_v11_direct_entry import thinking, accept, tick

EVIDENCE=Path(__file__).resolve().parent/'test-data/reviewed-cloud-test.json'
STAMP=datetime.fromisoformat(json.loads(EVIDENCE.read_text())['tested_at']).timestamp()

class SavedEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.path=self.root/'AI-CONNECTION-TEST.json'
        self.path.write_bytes(EVIDENCE.read_bytes())
    def test_old_report_cannot_authorize_changed_inputs(self):
        before=self.path.read_bytes();r=recheck(self.root,'gpt-6.1-sol',now=STAMP+60)
        self.assertFalse(r['passed']);self.assertEqual(r['new_api_requests'],0)
        self.assertEqual(self.path.read_bytes(),before)
    def test_wrong_model_expired_future_and_changed_evidence_fail(self):
        for model,now in [('other',STAMP+60),('gpt-6.1-sol',STAMP+7*86400+1),('gpt-6.1-sol',STAMP-6)]:
            self.assertFalse(recheck(self.root,model,now=now)['passed'])
        report=json.loads(self.path.read_text());report['attempts'][0]['latency_seconds']=0
        self.path.write_text(json.dumps(report));self.assertFalse(recheck(self.root,'gpt-6.1-sol',now=STAMP+60)['passed'])
    def test_missing_or_malformed_report_fails(self):
        self.path.unlink();self.assertFalse(recheck(self.root,'gpt-6.1-sol',now=STAMP+60)['passed'])
        self.path.write_text('{bad');self.assertFalse(recheck(self.root,'gpt-6.1-sol',now=STAMP+60)['passed'])
    def test_changed_model_code_prevents_reuse(self):
        with patch('v11_ai_saved_test.MODEL_SOURCE_SHA256',{'v11_ai_policy.py':'changed'}):
            self.assertFalse(recheck(self.root,'gpt-6.1-sol',now=STAMP+60)['passed'])
    def test_reuse_never_invokes_network_runner_and_disables_before_save(self):
        saved=[]
        def saver(*args):
            self.assertFalse(json.loads((self.root/'ai-config.json').read_text())['enabled']);saved.append(args)
        with patch('v11_ai_saved_test.time.time',return_value=STAMP+60):
            r,name=execute(self.root,'reuse','SECRET','gpt-6.1-sol',5000,
                           runner=lambda *a: self.fail('Network runner called'),saver=saver)
        self.assertFalse(r['passed']);self.assertEqual(len(saved),0)
        self.assertEqual(name,'AI-SAVED-TEST-RECHECK.json');self.assertNotIn('SECRET',(self.root/name).read_text())
    def test_old_test_cannot_write_key_or_enable(self):
        r=recheck(self.root,'gpt-6.1-sol',now=STAMP+60)
        with self.assertRaises(ValueError):save(self.root,'SECRET','gpt-6.1-sol',r,5000)
        self.assertFalse((self.root/'ai-key.dpapi').exists())
    def test_failure_keeps_disabled_without_paid_fallback(self):
        self.path.unlink();saved=[]
        r,_=execute(self.root,'reuse','','gpt-6.1-sol',5000,
                    runner=lambda *a:self.fail('Network called'),saver=lambda *a:saved.append(1))
        self.assertFalse(r['passed']);self.assertFalse(saved)
        self.assertFalse(json.loads((self.root/'ai-config.json').read_text())['enabled'])
    def test_full_session_is_required_and_missing_cache_fails(self):
        rows=json.loads(EVIDENCE.read_text())['attempts'];r=cost_projection(rows)
        self.assertEqual(r['required_held_minutes_during_entry_window'],330)
        self.assertEqual([s['requests'] for s in r['scenarios']],[1082,1298,1514,2270,2833])
        for row in rows:row['usage']['output_tokens']*=4
        self.assertFalse(cost_projection(rows)['passed'])

class ScheduleTests(unittest.TestCase):
    def fresh(self,e,s,q,now):
        s.update(ts=now,received=now)
        for v in q.values():v.update(ts=now,received=now)
        e.context['asof']=now
        for k in ('balance_at','positions_at','open_orders_at'):e.s['broker'][k]=now
        e.refresh_account(now)
    def test_flat_25_and_held_10_intervals(self):
        for factory,interval in ((fixture,25),(filled,10)):
            e,w,t,s,q,c,_=factory();t+=.5;self.fresh(e,s,q,t)
            p=e.make_packet(t,s,q,c);self.assertIsNotNone(p)
            self.assertEqual(e.next_request,t+interval)
            e.pending_packet=None
            self.fresh(e,s,q,t+interval-.01);self.assertIsNone(e.make_packet(t+interval-.01,s,q,c))
            self.fresh(e,s,q,t+interval);self.assertIsNotNone(e.make_packet(t+interval,s,q,c))
    def test_fill_can_request_immediately_without_waiting_for_flat_interval(self):
        e,w,t,s,q,c,_=filled();self.assertEqual(e.next_request,0)
        self.assertIsNotNone(e.make_packet(t+.5,s,q,c))
    def test_response_after_eight_seconds_rejected(self):
        e,w,t,s,q,c,ev,p,d,mid=thinking(age=8.01)
        self.assertFalse(accept(e,p,d,t+8.01,s,q,c));self.assertFalse(w.sent)
    def test_valid_hold_before_outage_and_missing_review_closes_at_thirty(self):
        e,w,t,s,q,c,_=filled();t+=.5;self.fresh(e,s,q,t);p=e.make_packet(t,s,q,c)
        position=e.s['lanes']['0DTE']['position']
        d={'snapshot_id':p['snapshot_id'],'regime':'UPTREND','decisions':[wait('0DTE'),wait('NEXT')]}
        d['decisions'][0].update(action='HOLD',symbol=position['symbol'],position_id=position['buy_id'])
        self.fresh(e,s,q,t+7.9)
        self.assertTrue(e.apply_decision({'snapshot_id':p['snapshot_id'],'decision':d},t+7.9,s,q,c))
        self.fresh(e,s,q,t+29.9)
        e.manage_positions(t+29.9,s,q,c,True,(s['bid']+s['ask'])/2,True,session(t)['day'],630)
        self.assertNotIn('exit_reason',position)
        e.manage_positions(t+30,s,q,c,True,(s['bid']+s['ask'])/2,True,session(t)['day'],630)
        self.assertIn('Local protection unavailable',position['exit_reason'])
    def test_local_stop_does_not_wait_for_next_review(self):
        e,w,t,s,q,c,_=filled();e.next_request=t+20
        pos=e.s['lanes']['0DTE']['position'];q[pos['symbol']]['bid']=1.5
        e.manage_positions(t+1,s,q,c,True,(s['bid']+s['ask'])/2,True,session(t)['day'],630)
        self.assertIn('20%',pos['exit_reason']);self.assertEqual(e.s['lanes']['0DTE']['pending']['kind'],'sell')

if __name__=='__main__':unittest.main()
