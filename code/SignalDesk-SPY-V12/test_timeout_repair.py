import copy
import io
import json
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch
from v11_ai_benchmark import diagnose,example,usage_summary
from v11_ai_client import infer,model_packet,probe_access
from v11_ai_setup import execute,isolated

class Response(io.BytesIO):
    def __enter__(self):return self
    def __exit__(self,*args):self.close()

def stall(outbox,kind,key,model):time.sleep(30)
def fast_result(outbox,kind,key,model):outbox.put(('result',{'ok':True,'passed':False}))

class TimeoutRepairTests(unittest.TestCase):
    def test_timeout_phase_unknown_cost_and_no_secret(self):
        for wrapped in (False,True):
            def opener(*args,**kwargs):
                if wrapped:raise urllib.error.URLError(TimeoutError('SECRET'))
                raise TimeoutError('SECRET')
            with patch('v11_ai_client.body',return_value={}):r=infer(example(),'SECRET','test',opener)
            self.assertEqual(r['stage'],'await_response_headers');self.assertIsNone(r['usage'])
            self.assertFalse(r['usage_known']);self.assertNotIn('SECRET',json.dumps(r))
            self.assertEqual(r['network_timeout_seconds'],8);self.assertIn('timed out',r['error'])

    def test_body_read_timeout_is_distinct(self):
        class Slow(Response):
            def read(self,*args):raise TimeoutError()
        with patch('v11_ai_client.body',return_value={}):r=infer(example(),'','test',lambda *a,**k:Slow())
        self.assertEqual(r['stage'],'read_response');self.assertIn('await_response_headers',r['timings_seconds'])

    def test_render_failure_makes_no_request(self):
        calls=[]
        with patch('v11_ai_client.body',side_effect=ValueError('SECRET')):
            r=infer(example(),'SECRET','test',lambda *a,**k:calls.append(1))
        self.assertFalse(calls);self.assertEqual(r['stage'],'prepare_chart');self.assertNotIn('SECRET',json.dumps(r))

    def test_usage_retained_for_invalid_response(self):
        response={'status':'incomplete','usage':{'input_tokens':22,'output_tokens':8,'total_tokens':30,
                  'input_tokens_details':{'cached_tokens':10},'output_tokens_details':{'reasoning_tokens':3}}}
        with patch('v11_ai_client.body',return_value={}):
            r=infer(example(),'','test',lambda *a,**k:Response(json.dumps(response).encode()))
        self.assertFalse(r['ok']);self.assertEqual(r['usage']['input_tokens'],22)
        self.assertEqual(r['usage']['cached_tokens'],10);self.assertEqual(r['usage']['reasoning_tokens'],3)

    def test_diagnostic_one_longer_request_never_activates(self):
        for latency in (.1,8):
            calls=[]
            def client(*args,**kwargs):
                calls.append(kwargs);return {'ok':True,'latency_seconds':latency,'usage':{'input_tokens':10,'output_tokens':4}}
            r=diagnose('','test',client=client)
            self.assertEqual(len(calls),1);self.assertEqual(calls[0]['timeout'],30)
            self.assertTrue(r['response_valid']);self.assertFalse(r['passed']);self.assertFalse(r['activation_allowed'])

    def test_partial_unknown_usage_not_zero(self):
        r=usage_summary([{'usage':{'input_tokens':10,'output_tokens':4}},{'usage':None}])
        self.assertIsNone(r['input_tokens']);self.assertEqual(r['usage_unknown_attempts'],1)
        self.assertEqual(r['known_usage_subtotal'],{'input_tokens':10,'output_tokens':4})

    def test_metadata_get_without_generation_or_retry(self):
        calls=[]
        def opener(req,**kwargs):
            calls.append((req.get_method(),req.full_url,req.data,kwargs['timeout']))
            return Response(b'{"id":"test"}')
        r=probe_access('SECRET','test',opener)
        self.assertTrue(r['ok']);self.assertEqual(calls,[('GET','https://api.openai.com/v1/models/test',None,10)])
        self.assertNotIn('SECRET',json.dumps(r))

    def test_access_mismatch_and_timeout_fail_closed(self):
        r=probe_access('','test',lambda *a,**k:Response(b'{"id":"wrong"}'));self.assertFalse(r['ok'])
        calls=[]
        def opener(*a,**k):calls.append(1);raise TimeoutError('SECRET')
        r=probe_access('SECRET','test',opener)
        self.assertFalse(r['ok']);self.assertEqual(len(calls),1);self.assertNotIn('SECRET',json.dumps(r))

    def test_diagnostics_disable_old_activation_never_save_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);(p/'ai-config.json').write_text('{"enabled":true}');saved=[]
            def runner(*args):
                self.assertFalse(json.loads((p/'ai-config.json').read_text())['enabled'])
                return {'passed':True,'ok':True}
            for kind in ('access','diagnostic'):
                r,name=execute(p,kind,'SECRET','test',5000,runner=runner,saver=lambda *a:saved.append(1))
                self.assertTrue((p/name).exists());self.assertNotIn('SECRET',(p/name).read_text())
            self.assertFalse(saved);self.assertFalse((p/'ai-key.dpapi').exists())

    def test_activation_saves_only_after_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved=[]
            for passed in (False,True):
                execute(tmp,'activation','','test',5000,runner=lambda *a:{'passed':passed},saver=lambda *a:saved.append(1))
            self.assertEqual(saved,[1])

    def test_compaction_preserves_bars_and_executable_data(self):
        p=example(1);before=copy.deepcopy(p);wire=model_packet(p);self.assertEqual(p,before)
        for key in ('lanes','candidates','spy','account','snapshot_id'):self.assertEqual(wire[key],p[key])
        self.assertEqual(wire['context']['levels'],p['context']['levels'])
        for name,f in p['context']['frames'].items():
            out=wire['context']['frames'][name];self.assertEqual(len(f['bars']),len(out['bars']))
            for orig,row in zip(f['bars'],out['bars']):
                for k,n in zip(out['bars_columns'],row):
                    old=orig.get(k)
                    if old is None:self.assertIsNone(n)
                    else:self.assertLessEqual(abs(n-old),.0000005001)
        old=copy.deepcopy(p);cols=['ts','open','high','low','close','volume','ema9','ema21','vwap']
        for f in old['context']['frames'].values():f['bars']=[[b.get(k) for k in cols] for b in f['bars']]
        self.assertLess(len(json.dumps(wire)),len(json.dumps(old))*.85)

    def test_spawn_watchdog_terminates_stall(self):
        start=time.monotonic();r=isolated('diagnostic','SECRET','test',target=stall,deadline=.3)
        self.assertLess(time.monotonic()-start,3);self.assertFalse(r['passed'])
        self.assertEqual(r['usage_unknown_attempts'],1);self.assertNotIn('SECRET',json.dumps(r))

    def test_spawn_result_returns(self):
        r=isolated('access','','test',target=fast_result,deadline=5)
        self.assertTrue(r['ok']);self.assertFalse(r['passed'])

if __name__=='__main__':unittest.main()
