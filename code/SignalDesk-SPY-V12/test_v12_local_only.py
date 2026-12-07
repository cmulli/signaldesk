"""2026-11-20 local-only switch: prove no paid OpenAI request can leave V12."""
import unittest, urllib.request
from unittest import mock
import v12_ai_provider as P
import v11_ai_client as C

class NoCloud(unittest.TestCase):
    def test_flags(self):
        self.assertEqual(P.AI_PROVIDER, 'local'); self.assertFalse(P.CLOUD_AI_ENABLED); self.assertFalse(P.cloud_allowed())
    def test_infer_makes_no_network_call(self):
        opener = mock.Mock(side_effect=AssertionError('network used'))
        with mock.patch.object(urllib.request, 'urlopen', side_effect=AssertionError('network used')):
            r = C.infer({'snapshot_id': 's1', 'lanes': {}}, 'k', 'm', opener=opener, budget_root='.')
        self.assertFalse(r['ok']); self.assertTrue(r['cloud_disabled']); opener.assert_not_called()
    def test_probe_makes_no_network_call(self):
        opener = mock.Mock(side_effect=AssertionError('network used'))
        r = C.probe_access('k', 'm', opener=opener)
        self.assertFalse(r['ok']); opener.assert_not_called()
    def test_worker_child_path_refuses(self):
        import v11_ai_worker, queue
        class Q(list):
            def get(self): return self.pop(0)
            def put(self, v): self.append(v)
        inbox = Q([{'snapshot_id': 's2', 'lanes': {}}, None]); out = Q()
        v11_ai_worker._run(inbox, out, 'k', 'm', root='.')
        self.assertTrue(out[0]['cloud_disabled'])
    def test_budget_zero(self):
        import v11_ai_limits as L
        self.assertEqual(L.DAILY_DOLLARS, 0.0)
    def test_trader_guards_worker(self):
        src = open('SPY_V12_TRADER.py', encoding='utf-8').read()
        self.assertEqual(src.count('if not cloud_allowed():'), 2)

if __name__ == '__main__':
    unittest.main()
