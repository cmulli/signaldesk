"""Conditional plans and dollar budget: synthetic prices and mocked HTTP only."""
import copy
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from datetime import datetime
from unittest.mock import patch
from test_v11_ai import fixture, decision, filled, wait
from v11_ai_budget import Ledger, BudgetError, reservation, estimate, CAP, RESERVE
from v11_ai_client import body, infer
from v11_ai_benchmark import example, run
from v11_ai_plans import chart_key
from v11_ai_features import session
from v11_ai_engine import Engine
from v11_ai_config import fingerprint
from v11_rules import ET
from test_v11 import FakeWorker
from v11_transmission import validate as transmit
from test_v11_ai import submit

def reserve_and_stall(inbox,outbox,key,model):
    packet=inbox.get()
    Ledger(packet['test_root']).reserve(packet['test_payload'],'entry')
    time.sleep(60)

class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.ledger=Ledger(self.root)
        self.payload=body(example(),'gpt-6.1-sol')
    def tearDown(self):self.tmp.cleanup()

    def test_actual_report_cost_and_conservative_accounting(self):
        cost=estimate({'input_tokens':16169,'output_tokens':218})
        self.assertEqual(cost['standard_estimate_micro'],34518)
        self.assertEqual(cost['charged_micro'],83025)

    def test_durable_reservation_survives_restart_before_send(self):
        ticket=self.ledger.reserve(self.payload,'entry')
        v=Ledger(self.root).snapshot()
        self.assertGreaterEqual(v['budget_used_dollars'],.25);self.assertEqual(v['unknown_or_inflight'],1)
        self.assertIn(ticket['id'],json.loads(self.ledger.path.read_text())['days'][ticket['day']]['calls'])

    def test_usage_settlement_idempotent_and_unknown_not_free(self):
        ticket=self.ledger.reserve(self.payload,'setup');before=self.ledger.snapshot()['budget_used_dollars']
        self.ledger.settle(ticket,None);self.assertEqual(before,self.ledger.snapshot()['budget_used_dollars'])
        self.ledger.settle(ticket,{'input_tokens':16169,'output_tokens':218})
        self.ledger.settle(ticket,{'input_tokens':0,'output_tokens':0})
        self.assertEqual(self.ledger.snapshot()['budget_used_dollars'],.042603)

    def test_entry_cannot_spend_management_reserve(self):
        while True:
            try:self.ledger.reserve(self.payload,'entry')
            except BudgetError:break
        used=self.ledger.snapshot()['budget_used_dollars'];self.assertLessEqual(used,18)
        self.ledger.reserve(self.payload,'management')
        self.assertGreater(self.ledger.snapshot()['budget_used_dollars'],used)
        while True:
            try:self.ledger.reserve(self.payload,'management')
            except BudgetError:break
        self.assertLessEqual(self.ledger.snapshot()['budget_used_dollars'],20)

    def test_setup_uses_same_day_and_same_reserve(self):
        a=self.ledger.reserve(self.payload,'setup');b=Ledger(self.root).reserve(self.payload,'entry')
        self.assertEqual(a['day'],b['day']);self.assertEqual(self.ledger.snapshot()['requests'],2)

    def test_new_york_rollover_keeps_previous_day_unknown_and_late_usage(self):
        old=datetime(2026,11,2,23,59,59,tzinfo=ET).timestamp();new=old+2
        ticket=self.ledger.reserve(self.payload,'setup',now=old)
        self.assertEqual(self.ledger.snapshot(new)['requests'],0)
        self.ledger.reserve(self.payload,'entry',now=new)
        self.ledger.settle(ticket,{'input_tokens':100,'output_tokens':10})
        self.assertEqual(self.ledger.snapshot(old)['budget_used_dollars'],.00035)
        self.assertEqual(self.ledger.snapshot(new)['requests'],1)

    def test_corrupt_ledger_fails_closed(self):
        for raw in ('broken','{"version":1,"days":{"x":{"calls":{"x":{"charged_micro":-1}}}}}'):
            self.ledger.path.write_text(raw)
            self.assertFalse(self.ledger.snapshot()['available'])
            with self.assertRaises((ValueError,KeyError)):self.ledger.reserve(self.payload,'entry')

    def test_lock_contention_fails_closed(self):
        with self.ledger.locked():
            with self.assertRaises(BudgetError):Ledger(self.root).reserve(self.payload,'entry')

    def test_unpriced_model_tier_or_tools_refused(self):
        for change in ({'model':'gpt-6-astra'},{'service_tier':'priority'},{'tools':[{}]}):
            value=copy.deepcopy(self.payload);value.update(change)
            with self.assertRaises(BudgetError):self.ledger.reserve(value,'setup')

    def test_request_cap_includes_setup_and_unknown_requests(self):
        with patch('v11_ai_budget.reservation',return_value=1):
            for _ in range(100):self.ledger.reserve(self.payload,'setup',100)
            with self.assertRaises(BudgetError):self.ledger.reserve(self.payload,'entry',100)

    def test_unexpected_tier_or_underreservation_blocks_more_spend(self):
        for mode in ('tier','excess'):
            with tempfile.TemporaryDirectory() as tmp:
                l=Ledger(tmp);ticket=l.reserve(self.payload,'entry')
                l.settle(ticket,{'input_tokens':999999 if mode=='excess' else 100,'output_tokens':1},
                         'priority' if mode=='tier' else 'default')
                self.assertFalse(l.snapshot()['available'])
                with self.assertRaises(BudgetError):l.reserve(self.payload,'management')

    def test_http_called_only_after_durable_reservation_and_invalid_response_charged(self):
        seen=[]
        def opener(req,**kwargs):
            seen.append(1);self.assertEqual(self.ledger.snapshot()['requests'],1)
            return io.BytesIO(json.dumps({'status':'incomplete','usage':{'input_tokens':100,'output_tokens':10}}).encode())
        r=infer(example(),'SECRET','gpt-6.1-sol',opener,budget_root=self.root)
        self.assertFalse(r['ok']);self.assertEqual(seen,[1]);self.assertEqual(self.ledger.snapshot()['budget_used_dollars'],.00035)
        self.assertNotIn('SECRET',self.ledger.path.read_text())

    def test_timeout_keeps_reservation_and_no_automatic_retry(self):
        calls=[]
        def opener(*a,**k):calls.append(1);raise TimeoutError('SECRET')
        r=infer(example(),'SECRET','gpt-6.1-sol',opener,budget_root=self.root)
        self.assertFalse(r['ok']);self.assertEqual(calls,[1]);self.assertEqual(self.ledger.snapshot()['unknown_or_inflight'],1)
        self.assertGreater(self.ledger.snapshot()['budget_used_dollars'],0)

    def test_exhausted_budget_sends_nothing(self):
        calls=[]
        with patch('v11_ai_budget.reservation',return_value=CAP+1):
            r=infer(example(),'','gpt-6.1-sol',lambda *a,**k:calls.append(1),budget_root=self.root)
        self.assertFalse(calls);self.assertFalse(r['ok'])

    def test_payload_keeps_model_tier_and_no_tools(self):
        self.assertEqual(self.payload['model'],'gpt-6.1-sol');self.assertEqual(self.payload['service_tier'],'default')
        self.assertNotIn('tools',self.payload);self.assertFalse(self.payload['store'])

    def test_process_kill_cannot_release_or_lose_reservation(self):
        from v11_ai_worker import Worker
        worker=Worker('SYNTHETIC','test',target=reserve_and_stall)
        try:
            worker.submit({'snapshot_id':'kill','test_root':str(self.root),'test_payload':self.payload})
            deadline=time.monotonic()+4
            while not self.ledger.path.exists() and time.monotonic()<deadline:time.sleep(.02)
            self.assertTrue(self.ledger.path.exists())
            before=self.ledger.snapshot()['budget_used_dollars']
            worker.started=time.monotonic()-14
            self.assertFalse(worker.poll()['ok'])
            self.assertEqual(Ledger(self.root).snapshot()['budget_used_dollars'],before)
            self.assertEqual(Ledger(self.root).snapshot()['unknown_or_inflight'],1)
        finally:worker.close()

if __name__=='__main__':unittest.main()
