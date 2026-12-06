"""V11.3 incident-derived and new-policy checks; synthetic, no paid/broker calls."""
import copy,json,queue,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import test_v111_reliability as old
from test_v11_ai import fixture,filled,wait
from v11_ai_client import body,model_packet
from v11_ai_benchmark import cache_examples
from v11_ai_worker import Worker
from v11_ai_wire import join,split
from v113_evidence import describe,lane_evidence,event_reason,event_key
from v112_checkpoints import CheckpointStore

class ReviewIncidents(unittest.TestCase):
    def case(self):
        x=old.Reviews();x.setUp();return x
    def test_two_nov4_quotes_just_after_eight_seconds_apply(self):
        for response,quote in [(5.516,8.068),(7.777,8.058)]:
            x=self.case();x.defer(response);x.update(x.t+quote)
            x.e.retry_management(x.t+quote,x.s,x.q)
            self.assertEqual(x.p['ai_review_at'],x.t);self.assertFalse(x.p.get('exit_reason'))
    def test_valid_reply_at_eight_can_wait_only_until_ten(self):
        x=self.case();x.defer(7.99);before=x.p['ai_review_at'];x.update(x.t+10.001)
        x.e.retry_management(x.t+10.001,x.s,x.q)
        self.assertEqual(before,x.p['ai_review_at']);self.assertFalse(x.e.deferred_reviews)
    def test_late_reply_does_not_use_quote_grace(self):
        x=self.case();before=x.p['ai_review_at'];x.update(x.t+8.01)
        self.assertFalse(x.e.apply_decision(x.result,x.t+8.01,x.s,x.q,x.c));self.assertEqual(before,x.p['ai_review_at'])
    def test_isolated_timeout_recovery_before_thirty(self):
        x=self.case();x.e.pending_packet=None;x.e.next_request=x.t+10;x.p['ai_review_at']=x.t
        # First request ten seconds after last valid capture, eight-second timeout.
        x.update(x.t+18);x.e.model_failure(x.t+18,'transport timeout')
        self.assertLessEqual(x.e.next_request,x.t+18.25)
        packet=x.e.make_packet(x.t+18.25,x.s,x.q,x.c);self.assertIsNotNone(packet)
        result=copy.deepcopy(x.result);result['snapshot_id']=packet['snapshot_id'];result['decision']['snapshot_id']=packet['snapshot_id']
        x.update(x.t+26.0);self.assertTrue(x.e.apply_decision(result,x.t+26,x.s,x.q,x.c))
        self.assertEqual(x.p['ai_review_at'],x.t+18.25)
    def test_continuous_failure_still_latches_close(self):
        x=self.case();x.p['ai_review_at']=x.t;x.e.model_failure(x.t+18,'timeout');x.update(x.t+30)
        from v11_ai_features import session
        x.e.manage_positions(x.t+30,x.s,x.q,x.c,True,(x.s['bid']+x.s['ask'])/2,True,session(x.t)['day'],630)
        self.assertIn('Local protection unavailable',x.p['exit_reason'])
    def test_host_event_keeps_model_request_distinct(self):
        x=self.case();x.defer(4)
        self.assertEqual(x.e.s['ai']['last_model_requests'][0]['action'],'HOLD')
        self.assertEqual(x.e.s['ai']['lane_outcomes']['0DTE']['event'],'ai_review_wait')

class RetryTests(unittest.TestCase):
    def worker(self,held=True):
        w=Worker.__new__(Worker);w.active='one';w.held=held;w.transport_failures=0;w.blocked_until=0;w.outbox=queue.Queue();return w
    def result(self,w,**kw):
        w.active='one';w.outbox.put({'ok':False,'backoff':10,**kw})
        with patch('v11_ai_worker.time.monotonic',return_value=100):return w.poll()
    def test_one_fast_retry_then_backoff(self):
        w=self.worker();r=self.result(w,retryable_transport=True);self.assertEqual(w.blocked_until,100.25)
        r=self.result(w,retryable_transport=True);self.assertEqual(w.blocked_until,100.25)
    def test_429_never_shortens(self):
        w=self.worker();self.result(w,http_status=429,retryable_transport=True,backoff=60.1);self.assertAlmostEqual(w.blocked_until,160.1)
    def test_flat_and_invalid_responses_not_fast_retried(self):
        for held,retry in [(False,True),(True,False)]:
            w=self.worker(held);self.result(w,retryable_transport=retry);self.assertEqual(w.blocked_until,110)
    def test_success_resets_failure_count(self):
        w=self.worker();w.transport_failures=2;w.outbox.put({'ok':True});w.poll();self.assertEqual(w.transport_failures,0)

class EvidenceTests(unittest.TestCase):
    def bars(self,chop=False):
        return [{'ts':i*60,'open':100+i if not chop else 100,'close':100+i if not chop else 100+(i%2)*.1,
                 'high':100+i+.2 if not chop else 101,'low':100+i-.2 if not chop else 99} for i in range(16)]
    def test_trend_and_overlap_descriptors(self):
        for chop,state in [(True,'range_evidence'),(False,'directional_evidence')]:
            value=describe({'frames':{'M1':{'bars':self.bars(chop)}}})['frames']['M1'];self.assertEqual(value['state'],state)
    def test_incomplete_history_not_called_chop(self):
        self.assertEqual(describe({'frames':{'M1':{'bars':[]}}})['frames']['M1']['state'],'insufficient_complete_bars')
    def test_flat_has_visible_evidence_without_model(self):
        self.assertEqual(lane_evidence({},None,None,100)['position_state'],'flat')
    def test_stale_premium_cannot_be_presented_current(self):
        e,w,t,s,q,c,ev=filled();p=e.s['lanes']['0DTE']['position'];value=lane_evidence(e.s['lanes']['0DTE'],q[p['symbol']],s,t+10)
        self.assertIsNone(value['current_bid_gain_percent']);self.assertFalse(value['option_evidence_fresh'])
    def test_quote_change_and_new_bar_trigger_without_periodic_wait(self):
        e,w,t,s,q,c,ev=fixture();packet=e.make_packet(t,s,q,c);self.assertIsNotNone(packet);e.pending_packet=None
        s.update(bid=s['bid']+.16,ask=s['ask']+.16,ts=t+7.99,received=t+7.99);e.context['asof']=t+7.99
        for v in q.values():v.update(ts=t+7.99,received=t+7.99)
        self.assertIsNone(e.make_packet(t+7.99,s,q,c))
        p=e.make_packet(t+8,s,q,c);self.assertIsNotNone(p);self.assertIn('$0.15',p['review_trigger'])
        self.assertEqual(event_reason({'mid':1,'bar':0},{'mid':1,'bar':60}),'New completed M1 bar')
    def test_no_new_move_does_not_spend_extra(self):
        self.assertIsNone(event_reason({'mid':1,'bar':0},{'mid':1.1,'bar':0}))
    def test_all_bars_and_exact_execution_fields_retained_without_image(self):
        for p in cache_examples():
            v=model_packet(p);self.assertEqual(join(*split(v)),v)
            self.assertEqual(v['candidates'],p['candidates']);self.assertEqual(v['context']['levels'],p['context']['levels'])
            self.assertEqual([len(f['bars']) for f in v['context']['frames'].values()],[90]*3)
            payload=body(p,'gpt-6.1-sol');self.assertFalse(any(c['type']=='input_image' for m in payload['input'] for c in m['content']))
            self.assertIn('market_evidence',p);self.assertTrue(all('management_evidence' in l for l in p['lanes'].values()))
    def test_newest_checkpoint_wins_over_stale_mirror_during_upgrade(self):
        x=old.Upgrade();x.setUp()
        try:
            store=CheckpointStore(x.old/'webull_v112_data');store.load();state=copy.deepcopy(x.state)
            state['broker']['positions']={'unexpected':1};store.commit(state)
            x.write_state() # stale flat mirror must not authorize transfer
            with self.assertRaises(ValueError):old.migrate(x.new)
            self.assertFalse((x.new/'ai-key.dpapi').exists())
        finally:x.doCleanups()

if __name__=='__main__':unittest.main()
