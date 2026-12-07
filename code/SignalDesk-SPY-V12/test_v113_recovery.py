"""Bounded recovery, strict freshness and capped activation; no real API calls."""
import copy,io,json,queue,unittest
from unittest.mock import patch, Mock
from v11_ai_benchmark import run,cache_examples,fresh_retry_packet
from v11_ai_client import infer
from v11_ai_worker import Worker
from test_v11_cache_cost import low_cost_results,result
from test_v11_ai import decision
from v113_compact_response import compact

BUDGET={'available':True,'limit_dollars':20,'management_reserve_dollars':2}
def timeout(**kw):
    return {'ok':False,'latency_seconds':8.12,'retryable_transport':True,'error':'Synthetic timeout',
            'api_budget':dict(BUDGET),'usage':None,**kw}

class RecoveryAcceptance(unittest.TestCase):
    def simulate(self,failures):
        rows=low_cost_results();seen=[];sleeps=[]
        def client(packet,*args):
            index=packet['seq']-1
            if index>=100:index-=100
            seen.append(copy.deepcopy(packet))
            return copy.deepcopy(failures.get(len(seen),rows[index]))
        report=run('','gpt-6.1-sol',client=client,sleeper=sleeps.append)
        return report,seen,sleeps
    def test_all_ten_pass_without_retry(self):
        r,p,s=self.simulate({});self.assertTrue(r['passed']);self.assertEqual(len(p),10);self.assertEqual(s,[])
    def test_reported_seventh_call_timeout_gets_one_fresh_retry(self):
        r,p,s=self.simulate({7:timeout()})
        self.assertTrue(r['passed']);self.assertEqual((r['samples'],r['valid']),(11,10));self.assertEqual(s,[10])
        self.assertNotEqual(p[6]['snapshot_id'],p[7]['snapshot_id'])
        self.assertGreater(p[7]['captured_at'],p[6]['captured_at'])
        self.assertEqual(r['usage_unknown_attempts'],1)
        self.assertEqual(r['attempts'][6]['ok'],False)
    def test_held_timeout_uses_existing_quick_recovery_policy(self):
        r,p,s=self.simulate({2:timeout()});self.assertTrue(r['passed']);self.assertEqual(s,[.25])
    def test_second_timeout_stops_even_if_nonconsecutive(self):
        for failures in ({2:timeout(),3:timeout()},{2:timeout(),8:timeout()}):
            r,p,s=self.simulate(failures);self.assertFalse(r['passed']);self.assertEqual(len(s),1)
    def test_429_auth_budget_validation_failures_never_retry(self):
        for kwargs in ({'http_status':429},{'http_status':401,'retryable_transport':False},
                       {'budget_error_code':'dollar_limit'},{'retryable_transport':False}):
            r,p,s=self.simulate({1:timeout(**kwargs)})
            self.assertFalse(r['passed']);self.assertEqual(len(p),1);self.assertEqual(s,[])
    def test_late_valid_response_is_discarded_and_not_accepted(self):
        late=result();late['latency_seconds']=8.12;late['decision']={'must':'not execute'}
        r,p,s=self.simulate({2:late});self.assertTrue(r['passed'])
        self.assertFalse(r['attempts'][1]['ok']);self.assertTrue(r['attempts'][1]['deadline_expired'])
    def test_late_recovery_never_passes(self):
        late=result();late['latency_seconds']=8.01
        r,p,s=self.simulate({2:timeout(),3:late});self.assertFalse(r['passed'])
    def test_request_longer_than_process_limit_cannot_recover_into_activation(self):
        r,p,s=self.simulate({1:timeout(latency_seconds=9.1)});self.assertFalse(r['passed']);self.assertEqual(len(p),1)
    def test_missing_budget_or_wrong_cap_blocks(self):
        for budget in (None,{'available':True,'limit_dollars':30,'management_reserve_dollars':2}):
            good=result(reads=15800,output=80);good['api_budget']=budget
            r,p,s=self.simulate({1:good});self.assertFalse(r['passed']);self.assertFalse(r['budget_enforcement_verified'])
    def test_high_cost_forecast_is_visible_and_not_claimed_passed(self):
        rows=[result(reads=15000,output=1600) for _ in range(10)]
        iterator=iter(rows)
        r=run('','gpt-6.1-sol',client=lambda *a:next(iterator),sleeper=lambda _:None)
        self.assertTrue(r['passed']);self.assertFalse(r['coverage_target_passed']);self.assertFalse(r['cost_acceptance']['passed'])
        self.assertIn('stop early',r['budget_policy'])
    def test_retry_keeps_complete_chart_and_exact_position_identity(self):
        a=cache_examples()[1];b=fresh_retry_packet(a,8.5)
        self.assertEqual(a['context']['frames'],b['context']['frames'])
        for lane in a['lanes']:
            self.assertEqual(a['lanes'][lane]['position'],b['lanes'][lane]['position'])
            self.assertEqual(a['lanes'][lane]['quote']['symbol'],b['lanes'][lane]['quote']['symbol'])
        self.assertNotEqual(a['evidence_hash'],b['evidence_hash'])
    def test_crashed_held_worker_gets_one_bounded_recovery(self):
        w=Worker.__new__(Worker);w.active='original';w.held=True;w.transport_failures=0
        w.blocked_until=0;w.started=0;w.outbox=queue.Queue()
        w.process=Mock();w.process.is_alive.return_value=False;w.close=Mock();w._start=Mock()
        with patch('v11_ai_worker.time.monotonic',return_value=100):r=w.poll()
        self.assertFalse(r['ok']);self.assertEqual(r['scheduled_backoff'],.25)
        self.assertTrue(r['retryable_transport']);w.close.assert_called_once();w._start.assert_called_once()

    def test_transport_discards_late_complete_decision_but_retains_usage(self):
        packet=cache_examples()[0];d=compact(decision(packet,()))
        raw=json.dumps({'status':'completed','usage':{'input_tokens':100,'output_tokens':20},
            'output':[{'type':'message','content':[{'type':'output_text','text':json.dumps(d)}]}]}).encode()
        clock=[0]
        class Reply(io.BytesIO):
            def read(self,*a):clock[0]=8.01;return super().read(*a)
        with patch('v11_ai_client.time.monotonic',side_effect=lambda:clock[0]):
            r=infer(packet,'secret','gpt-6.1-sol',opener=lambda *a,**k:Reply(raw))
        self.assertFalse(r['ok']);self.assertTrue(r['deadline_expired']);self.assertNotIn('decision',r)
        self.assertEqual(r['usage']['output_tokens'],20)

if __name__=='__main__':unittest.main()
