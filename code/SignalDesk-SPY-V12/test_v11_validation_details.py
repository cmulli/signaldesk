"""Failure diagnostics do not change AI authority or trading validation."""
import ast
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from test_v11_ai import decision, wait
from v11_ai_benchmark import example,run,diagnose
from v11_ai_client import infer,body
from v11_ai_diagnostics import MESSAGES,error_detail,summarize
from v11_ai_setup import diagnostic_scenario,execute

SECRET='NEVER-LOG-SECRET'
def response(value):
    from v113_compact_response import compact
    value=compact(value)
    return {'status':'completed','usage':{'input_tokens':100,'output_tokens':10},'service_tier':'default',
            'output':[{'type':'message','content':[{'type':'output_text','text':json.dumps(value)}]}]}
def infer_response(packet,value):
    with patch('v11_ai_client.body',return_value={}):
        return infer(packet,SECRET,'test',lambda *a,**kw:io.BytesIO(json.dumps(value).encode()))

class ValidationDetailsTests(unittest.TestCase):
    def test_invalid_zone_identified_without_logging_model_reason(self):
        packet=example();d=decision(packet);d['decisions'][0].update(entry_high=999,reason=SECRET)
        r=infer_response(packet,response(d))
        self.assertFalse(r['ok']);self.assertEqual(r['validation_code'],'ENTRY_ZONE')
        self.assertIn('Entry zone invalid',r['error']);self.assertNotIn(SECRET,json.dumps(r))
        self.assertEqual(r['usage']['input_tokens'],100)
        self.assertEqual(r['validation_summary']['lanes'][0]['entry_high'],999)

    def test_exact_stop_error_and_expected_value_visible(self):
        packet=example(4);d=decision(packet,side='PUT');d['decisions'][0]['stop_spy']+=.01
        r=infer_response(packet,response(d))
        self.assertFalse(r['ok']);self.assertEqual(r['validation_code'],'STOP_VALUE')
        row=r['validation_summary']['lanes'][0]
        self.assertAlmostEqual(row['stop_spy']-row['expected_stop'],.01)

    def test_text_length_failure_has_no_text_content(self):
        packet=example();d=decision(packet,());d['decisions'][0]['reason']=SECRET*30
        r=infer_response(packet,response(d))
        self.assertEqual(r['validation_code'],'TEXT_FIELD')
        self.assertEqual(r['validation_summary']['lanes'][0]['reason_length'],len(SECRET)*30)
        self.assertNotIn(SECRET,json.dumps(r))

    def test_model_identifiers_not_retained_in_summary(self):
        packet=example();d=decision(packet);d['snapshot_id']=SECRET
        d['decisions'][0].update(symbol=SECRET,structure_id=SECRET,stop_level_id=SECRET,position_id=SECRET)
        r=infer_response(packet,response(d))
        self.assertEqual(r['validation_code'],'SNAPSHOT_ID');self.assertNotIn(SECRET,json.dumps(r))

    def test_refusal_and_incomplete_have_specific_codes(self):
        packet=example()
        for raw,code in [({'status':'incomplete'},'RESPONSE_INCOMPLETE'),
                         ({'status':'completed','output':[{'type':'message','content':[{'type':'refusal','refusal':SECRET}]}]},'OUTPUT_CONTENT')]:
            r=infer_response(packet,raw);self.assertFalse(r['ok']);self.assertEqual(r['validation_code'],code)
            self.assertNotIn(SECRET,json.dumps(r))

    def test_invalid_json_never_exposes_decoder_text_or_body(self):
        raw={'status':'completed','output':[{'type':'message','content':[{'type':'output_text','text':SECRET}]}]}
        r=infer_response(example(),raw);self.assertEqual(r['validation_code'],'INVALID_JSON')
        self.assertNotIn(SECRET,json.dumps(r))

    def test_arbitrary_exception_text_is_never_allowed(self):
        for stage in ('prepare_chart','await_response_headers','validate_response'):
            self.assertEqual(error_detail(ValueError(SECRET),stage),{})
        self.assertEqual(error_detail(ValueError('Entry zone invalid'),'await_response_headers'),{})
        self.assertEqual(error_detail(RuntimeError('Entry zone invalid'),'validate_response'),{})

    def test_all_policy_validation_messages_have_static_codes(self):
        tree=ast.parse(Path(__file__).with_name('v11_ai_policy.py').read_text())
        messages=[n.args[0].value for n in ast.walk(tree) if isinstance(n,ast.Call) and
                  isinstance(n.func,ast.Name) and n.func.id=='ValueError' and n.args and isinstance(n.args[0],ast.Constant)]
        self.assertTrue(messages);self.assertFalse(set(messages)-set(MESSAGES))

    def test_summary_is_bounded_with_invalid_types_and_huge_numbers(self):
        d={'snapshot_id':{},'decisions':[{'lane':[],'action':SECRET,'symbol':{},'structure_id':[],
            'stop_level_id':{},'entry_low':10**400,'entry_high':float('inf'),'stop_spy':True,'reason':SECRET}]*100}
        summary=summarize(d,example());self.assertEqual(len(summary['lanes']),3)
        self.assertIsNone(summary['lanes'][0]['entry_low']);self.assertNotIn(SECRET,json.dumps(summary))

    def test_report_preserves_code_and_usage_stops_without_retry(self):
        packet=example();d=decision(packet);d['decisions'][0]['stop_spy']+=.01
        result=infer_response(packet,response(d));calls=[]
        def client(*a):calls.append(1);return result
        r=run(SECRET,'test',client=client)
        self.assertEqual(calls,[1]);self.assertFalse(r['passed'])
        self.assertEqual(r['attempts'][0]['validation_code'],'STOP_VALUE')
        self.assertIn('STOP_VALUE',r['failure_reason']);self.assertNotIn(SECRET,json.dumps(r))

    def test_failed_fifth_case_selected_for_one_diagnostic(self):
        with tempfile.TemporaryDirectory() as tmp:
            report={'mode':'activation_benchmark','model':'gpt-6.1-sol','setup_revision':'direct-entry-cache-1',
                    'passed':False,'samples':5,'attempts':[{'ok':True}]*4+[{'ok':False,'stage':'validate_response'}]}
            Path(tmp,'AI-CONNECTION-TEST.json').write_text(json.dumps(report))
            self.assertEqual(diagnostic_scenario(tmp,'gpt-6.1-sol'),4)
            self.assertEqual(diagnostic_scenario(tmp,'different-model'),1)
            calls=[]
            def client(p,*a,**kw):
                calls.append(p);return {'ok':True,'latency_seconds':5,'usage':{}}
            r=diagnose('','gpt-6.1-sol',client=client,scenario_index=4)
            self.assertEqual(len(calls),1);self.assertEqual(calls[0],example(4))
            self.assertEqual(r['scenario_index'],4);self.assertFalse(r['passed']);self.assertFalse(r['activation_allowed'])

    def test_diagnostic_cannot_reuse_pass_wrong_policy_or_corrupt_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp,'AI-CONNECTION-TEST.json')
            for text in ('not json','[]',json.dumps({'mode':'activation_benchmark','model':'test','passed':True,'samples':5}),
                         json.dumps({'mode':'activation_benchmark','model':'test','setup_revision':'other','passed':False,'samples':5})):
                p.write_text(text);self.assertEqual(diagnostic_scenario(tmp,'test'),1)

    def test_setup_diagnostic_saves_details_and_never_enables(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved=[];result={'passed':False,'response_valid':False,'failure_reason':'Model output rejected [ENTRY_ZONE]: Entry zone invalid',
                'attempts':[{'validation_code':'ENTRY_ZONE'}]}
            r,name=execute(tmp,'diagnostic',SECRET,'test',5000,runner=lambda *a:result,saver=lambda *a:saved.append(1))
            self.assertFalse(saved);self.assertFalse(json.loads(Path(tmp,'ai-config.json').read_text())['enabled'])
            self.assertEqual(r['diagnostics_revision'],'validation-details-1')
            self.assertNotIn(SECRET,Path(tmp,name).read_text())

if __name__=='__main__':unittest.main()
