import io
import json
import unittest
import urllib.error
from unittest.mock import patch
from v11_ai_client import http_diagnostic, infer
from v11_ai_benchmark import run, example


def error(status, code, param=None):
    return urllib.error.HTTPError('https://api.openai.com/v1/responses',status,
        'NEVER-LOG-SECRET',{},io.BytesIO(json.dumps({'error':{'code':code,
        'param':param,'message':'NEVER-LOG-SECRET'}}).encode()))


class ConnectionDiagnosticsTests(unittest.TestCase):
    def test_billing_and_rate_limit_distinguished(self):
        for code in ('insufficient_quota','credit_balance_exhausted','rate_limit_exceeded',
                     'project_spend_limit_exceeded','organization_spend_limit_exceeded'):
            with self.subTest(code=code):
                d=http_diagnostic(error(429,code))
                self.assertEqual(d['error_code'],code)
                self.assertNotIn('NEVER-LOG-SECRET',json.dumps(d))

    def test_model_and_invalid_key_distinguished(self):
        self.assertIn('model',http_diagnostic(error(404,'model_not_found'))['error'])
        self.assertIn('key rejected',http_diagnostic(error(401,'invalid_api_key'))['error'])

    def test_unrecognized_server_content_never_echoed(self):
        d=http_diagnostic(error(400,'NEVER-LOG-SECRET','NEVER-LOG-SECRET'))
        self.assertIsNone(d['error_code']);self.assertIsNone(d['error_param'])
        self.assertNotIn('NEVER-LOG-SECRET',json.dumps(d))

    def test_malformed_or_oversize_error_body_is_bounded(self):
        for raw in (b'not-json NEVER-LOG-SECRET',b'x'*16385):
            d=http_diagnostic(urllib.error.HTTPError('u',403,'hidden',{},io.BytesIO(raw)))
            self.assertEqual(d['http_status'],403)
            self.assertNotIn('NEVER-LOG-SECRET',json.dumps(d))

    def test_allowed_parameter_retained(self):
        d=http_diagnostic(error(400,'unsupported_parameter','reasoning.effort'))
        self.assertEqual(d['error_param'],'reasoning.effort')

    def test_failed_request_saved_once_and_no_key_or_response(self):
        def bad(*args,**kwargs):raise error(401,'invalid_api_key')
        with patch('v11_ai_client.body',return_value={}):
            result=infer(example(),'NEVER-LOG-SECRET','test',bad)
        calls=[]
        def client(*args):calls.append(1);return result
        report=run('NEVER-LOG-SECRET','test',client=client)
        self.assertEqual(len(calls),1);self.assertFalse(report['passed'])
        self.assertEqual(report['attempts'][0]['http_status'],401)
        self.assertIn('key rejected',report['failure_reason'])
        self.assertNotIn('NEVER-LOG-SECRET',json.dumps(report))
        self.assertNotIn('decision',report['attempts'][0])

    def test_slow_success_stops_at_new_conditional_plan_limit(self):
        calls=[]
        def client(*args):calls.append(1);return {'ok':True,'latency_seconds':10.01,'usage':{}}
        report=run('','',client=client)
        self.assertFalse(report['passed']);self.assertEqual(len(calls),1)
        self.assertIn('10.01s',report['failure_reason']);self.assertEqual(report['required_samples'],10)

    def test_ten_valid_fast_responses_required(self):
        report=run('','',check_cost=False,client=lambda *args:{'ok':True,'latency_seconds':1,'usage':{}})
        self.assertTrue(report['passed']);self.assertEqual(report['valid'],10)
        self.assertIsNone(report['failure_reason']);self.assertEqual(len(report['attempts']),10)


if __name__=='__main__':unittest.main()
