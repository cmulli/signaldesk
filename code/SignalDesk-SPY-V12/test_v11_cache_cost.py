"""No paid calls: full-information caching, budget persistence and cost gating."""
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from v11_ai_client import body,model_packet,infer,_usage
from v11_ai_benchmark import example,cache_examples,cost_projection,run
from v11_ai_wire import split,join
from v11_ai_budget import Ledger,estimate,PRICING,BudgetError,reservation
from v11_ai_config import save,load,fingerprint

MODEL='gpt-6.1-sol'

def result(reads=13000,writes=0,output=160):
    return {'ok':True,'latency_seconds':2,'api_budget':{'available':True,'limit_dollars':20,'management_reserve_dollars':2},'usage':{'input_tokens':16000,'output_tokens':output,
             'cached_tokens':reads,'cache_write_tokens':writes}}

def low_cost_results():
    rows=[result(reads=15800,output=80) for _ in range(10)]
    for i,r,w in [(0,0,14000),(3,12000,3000),(5,8000,7000),(7,0,15000),(9,8000,7000)]:
        rows[i]=result(r,w)
    return rows

class WireTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.packets=cache_examples()
    def test_roundtrip_all_values_no_history_loss(self):
        for p in self.packets:
            before=copy.deepcopy(p);v=model_packet(p);frames,catalog,live=split(v)
            self.assertEqual(join(frames,catalog,live),v);self.assertEqual(p,before)
            self.assertEqual(set(frames),{'M1','M5','M15'})
            self.assertTrue(all(len(f['bars'])==90 for f in frames.values()))
    def test_receipts_with_different_arrivals_preserved(self):
        v=model_packet(example());ids=list(v['context']['levels']);v['context']['levels'][ids[2]]['known_at']-=17
        self.assertEqual(join(*split(v)),v)
        v['context']['levels']={};self.assertEqual(join(*split(v)),v)
    def test_quote_time_position_changes_leave_whole_prefix_stable(self):
        first=body(self.packets[0],MODEL);second=body(self.packets[1],MODEL)
        # A newly held position changes cached entry metadata, not completed charts.
        self.assertEqual(first['input'][:3],second['input'][:3])
        self.assertNotEqual(first['input'][-1],second['input'][-1])
        for i in (2,4,6,8):
            previous={2:1,4:3,6:5,8:7}[i]
            self.assertEqual(body(self.packets[i],MODEL)['input'][:-1],body(self.packets[previous],MODEL)['input'][:-1])
    def test_m1_change_preserves_m15_m5_prefix(self):
        a=body(self.packets[0],MODEL)['input'];b=body(self.packets[3],MODEL)['input']
        self.assertEqual(a[:2],b[:2]);self.assertNotEqual(a[2],b[2]);self.assertNotEqual(a[3],b[3])
    def test_m5_and_m15_refresh_invalidate_at_correct_boundary(self):
        a=body(self.packets[0],MODEL)['input'];b=body(self.packets[5],MODEL)['input'];c=body(self.packets[7],MODEL)['input']
        self.assertEqual(a[0],b[0]);self.assertNotEqual(a[1],b[1]);self.assertNotEqual(a[0],c[0])
    def test_revision_in_old_bar_invalidates_without_waiting_for_new_bar(self):
        p=copy.deepcopy(self.packets[0]);a=body(p,MODEL)['input'];p['context']['frames']['M5']['bars'][0]['close']+=.01
        b=body(p,MODEL)['input'];self.assertEqual(a[0],b[0]);self.assertNotEqual(a[1],b[1])
    def test_same_data_after_restart_has_same_prefix(self):
        p=self.packets[0];q=json.loads(json.dumps(p));q['epoch']='restart';q['snapshot_id']='restart:1'
        self.assertEqual(body(p,MODEL)['input'][:-1],body(q,MODEL)['input'][:-1])
    def test_explicit_four_breakpoints_and_live_never_cached(self):
        b=body(self.packets[0],MODEL)
        self.assertEqual(b['prompt_cache_options'],{'mode':'explicit','ttl':'30m'})
        contents=[c for m in b['input'] for c in m['content']]
        self.assertEqual(sum('prompt_cache_breakpoint' in c for c in contents),4)
        self.assertNotIn('prompt_cache_breakpoint',contents[-1]);self.assertNotIn('previous_response_id',b)
        self.assertFalse(b['store']);self.assertNotIn('tools',b)
    def test_recent_trades_cached_but_updated_immediately_after_close(self):
        p=copy.deepcopy(self.packets[0]);a=body(p,MODEL)['input']
        p['lanes']['0DTE']['recent_trades'][0]['gross']=37
        b=body(p,MODEL)['input'];self.assertEqual(a[:3],b[:3]);self.assertNotEqual(a[3],b[3])
        self.assertEqual(join(*split(model_packet(p))),model_packet(p))
    def test_original_snapshot_identity_preserved_in_live_tail(self):
        p=self.packets[0];tail=json.loads(body(p,MODEL)['input'][-1]['content'][0]['text'])['live_snapshot']
        for k in ('snapshot_id','captured_at','evidence_hash','spy','account'):self.assertEqual(tail[k],model_packet(p)[k])

class AccountingTests(unittest.TestCase):
    def test_rates_and_rounding_read_write_ordinary_separated(self):
        u={'input_tokens':16000,'output_tokens':200,'cached_tokens':12000,'cache_write_tokens':3000}
        c=estimate(u,PRICING)
        self.assertEqual(c['charged_micro'],12700);self.assertEqual(c['provider_estimate_micro'],12700)
        self.assertEqual(estimate({'input_tokens':1,'output_tokens':0,'cached_tokens':1,'cache_write_tokens':0},PRICING)['charged_micro'],1)
    def test_missing_breakdown_is_upper_bound_not_free(self):
        c=estimate({'input_tokens':16000,'output_tokens':200,'cached_tokens':12000},PRICING)
        self.assertEqual(c['charged_micro'],13200);self.assertIsNone(c['provider_estimate_micro'])
        self.assertEqual(estimate({'input_tokens':16000,'output_tokens':200},PRICING)['charged_micro'],42000)
    def test_invalid_breakdown_refuses_settlement(self):
        for fields in ({'cached_tokens':True},{'cached_tokens':-1},{'cached_tokens':10001},
                       {'cached_tokens':8000,'cache_write_tokens':3000},{'cache_details_invalid':True}):
            self.assertIsNone(estimate({'input_tokens':10000,'output_tokens':200,**fields},PRICING))
    def test_usage_reader_keeps_write_count_and_invalid_flag(self):
        self.assertEqual(_usage({'usage':{'input_tokens':10,'output_tokens':1,'input_tokens_details':{'cached_tokens':2,'cache_write_tokens':3}}})['cache_write_tokens'],3)
        self.assertTrue(_usage({'usage':{'input_tokens':10,'output_tokens':1,'input_tokens_details':{'cached_tokens':-1}}})['cache_details_invalid'])
    def test_new_ledger_prices_reads_and_preserves_legacy_day_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            l=Ledger(tmp);p=body(example(),MODEL);t=l.reserve(p,'setup');l.settle(t,{'input_tokens':16000,'output_tokens':200,'cached_tokens':12000,'cache_write_tokens':3000})
            data=l.read();old=copy.deepcopy(data['days'][t['day']]['calls'][t['id']]);old.pop('pricing');old['charged_micro']=83025;old.pop('provider_estimate_micro')
            data['days'][t['day']]['calls']['old']=old;l.path.write_text(json.dumps(data))
            view=Ledger(tmp).snapshot();self.assertEqual(view['requests'],2);self.assertAlmostEqual(view['budget_used_dollars'],.095725)
            self.assertEqual(view['provider_estimate_known_requests'],1)
    def test_invalid_cache_usage_keeps_full_reservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            l=Ledger(tmp);t=l.reserve(body(example(),MODEL),'setup');reserved=l.snapshot()['budget_used_dollars']
            l.settle(t,{'input_tokens':10,'output_tokens':1,'cached_tokens':11})
            self.assertEqual(l.snapshot()['budget_used_dollars'],reserved);self.assertEqual(l.snapshot()['unknown_or_inflight'],1)
    def test_unpriced_cache_mode_and_ttl_blocked(self):
        p=body(example(),MODEL)
        for options in (None,{'mode':'implicit','ttl':'30m'},{'mode':'explicit','ttl':'12h'}):
            q=copy.deepcopy(p);q['prompt_cache_options']=options
            with self.assertRaises(BudgetError):reservation(q)
        q=copy.deepcopy(p);q['input'][0]['content'][0]['prompt_cache_breakpoint']['ttl']='12h'
        with self.assertRaises(BudgetError):reservation(q)
    def test_old_unknown_ticket_keeps_old_pricing_on_late_settlement(self):
        with tempfile.TemporaryDirectory() as tmp:
            l=Ledger(tmp);t=l.reserve(body(example(),MODEL),'setup');data=l.read();data['days'][t['day']]['calls'][t['id']].pop('pricing');l.path.write_text(json.dumps(data))
            l.settle(t,{'input_tokens':100,'output_tokens':10,'cached_tokens':100,'cache_write_tokens':0})
            self.assertEqual(l.snapshot()['budget_used_dollars'],.0006)

class CostAcceptanceTests(unittest.TestCase):
    def test_zero_cache_unknown_usage_and_expensive_replies_fail(self):
        for rows in ([result(0) for _ in range(10)], [result() for _ in range(9)],
                     [result(15000,output=1600) for _ in range(10)]):
            self.assertFalse(cost_projection(rows)['passed'])
        rows=low_cost_results();rows[2]['usage']={};self.assertFalse(cost_projection(rows)['passed'])
    def test_projection_reports_assumptions_and_all_held_sensitivity(self):
        c=cost_projection(low_cost_results());self.assertTrue(c['passed']);self.assertEqual(c['buffer_percent'],10)
        self.assertEqual([s['requests'] for s in c['scenarios']],[1082,1298,1514,2270,2833])
        self.assertGreater(c['scenarios'][-1]['projected_dollars_with_buffer'],c['scenarios'][0]['projected_dollars_with_buffer'])
    def test_speed_pass_alone_cannot_activate(self):
        r=run('',MODEL,client=lambda *a:result(0))
        self.assertTrue(r['speed_passed']);self.assertFalse(r['passed']);self.assertEqual(r['samples'],10)
    def test_measured_cache_and_cost_plus_speed_can_pass(self):
        rows=iter(low_cost_results());r=run('',MODEL,client=lambda *a:next(rows))
        self.assertTrue(r['passed']);self.assertTrue(r['cost_acceptance']['passed'])
    def test_first_error_stops_without_extra_cost(self):
        calls=[]
        def fail(*args):calls.append(1);return {'ok':False,'latency_seconds':1,'error':'synthetic'}
        r=run('',MODEL,client=fail);self.assertFalse(r['passed']);self.assertEqual(calls,[1])
    def test_saver_rejects_old_speed_only_test(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):save(tmp,'SECRET',MODEL,{'passed':True},5000)
            self.assertFalse((Path(tmp)/'ai-key.dpapi').exists())

if __name__=='__main__':unittest.main()
