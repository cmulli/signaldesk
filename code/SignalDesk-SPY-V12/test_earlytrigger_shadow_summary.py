"""2026-12-06 earlytrigger_shadow_summary.py (after-close pricer for the earlier-trigger shadow). Offline, synthetic one-day logs, no orders."""
import json, tempfile, unittest
from datetime import datetime
from pathlib import Path

import earlytrigger_shadow_summary as S
from v11_rules import ET

DAY = '2026-12-01'


def at(h, m, s=0):
    return datetime(2026, 12, 1, h, m, s, tzinfo=ET).timestamp()


def spy_of(t):
    t0 = at(10, 30)
    if t <= t0 + 20: return 700.00 + 0.015 * (t - t0)
    if t <= t0 + 120: return 700.30 + 0.01 * (t - t0 - 20)
    if t <= t0 + 400: return 701.30
    if t <= t0 + 590: return 701.30 - 0.0058 * (t - t0 - 400)
    return 700.20


class TestPricer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.dir = self.tmp.name
        ev, t0 = [], at(10, 30)
        for k in range(0, 1800, 10):
            t = t0 + k; m = spy_of(t)
            ev.append({'event': 'telemetry', 'time': t, 'spy': {'bid': m - 0.01, 'ask': m + 0.01}})
            ask = round(1.0 + 0.5 * (m - 700.0), 3)
            ev.append({'event': 'option_quotes', 'time': t, 'quotes': [{'symbol': 'SPY261201C00700000', 'bid': round(ask - 0.05, 3), 'ask': ask, 'received': t + 0.5, 'delay': 0.0, 'bid_size': 10}]})
        ev.append({'event': 'ai_request_summary', 'time': t0 + 60, 'captured_at': t0 + 60, 'snapshot_id': 's1', 'trigger': 'Setup forming: momentum_up 0.45', 'spy_bid': 700.59, 'spy_ask': 700.61})
        ev.append({'event': 'buy', 'time': t0 + 75, 'side': 'CALL', 'symbol': 'SPY261201C00700000', 'entry': 1.3, 'ai_snapshot_id': 's1', 'buy_id': 'b1'})
        ev.append({'event': 'sell', 'time': t0 + 500, 'buy_id': 'b1', 'gross': 12.0})
        (Path(self.dir) / ('events-%s.jsonl' % DAY)).write_text(''.join(json.dumps(e) + '\n' for e in ev), encoding='utf-8')
        sh = [{'event': 'early_trigger_shadow', 'time': t0 + 20, 'episode': 1, 'side': 'CALL', 'threshold': 0.25, 'burst_pts': 0.27, 'spy': 700.30,
               'option_symbol': 'SPY261201C00700000', 'day_tag': 'Normal', 'live_need_pts': 0.4},
              {'event': 'early_trigger_shadow', 'time': t0 + 20, 'episode': 1, 'side': 'CALL', 'threshold': 0.30, 'burst_pts': 0.31, 'spy': 700.30, 'option_symbol': 'SPY261201C00700000'},
              {'event': 'early_trigger_shadow', 'time': t0 + 900, 'episode': 2, 'side': 'CALL', 'threshold': 0.25, 'burst_pts': 0.26, 'spy': 700.20,
               'option_symbol': 'SPY261201C00700000', 'day_tag': 'Chop', 'live_need_pts': 0.4}]
        (Path(self.dir) / ('earlytrigger-shadow-%s.jsonl' % DAY)).write_text(''.join(json.dumps(e) + '\n' for e in sh), encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def test_matched_real_entry_and_false_start(self):
        rows, s = S.run_day(DAY, self.dir, write=False)
        trig = [r for r in rows if r['type'] == 'trigger']
        self.assertEqual([r['kind'] for r in trig], ['burst_matched', 'shadow_only_false_start'])
        self.assertEqual(trig[0]['lead_s'], 40.0)
        self.assertGreater(trig[0]['delta'], 0)                      # same exit, cheaper (earlier) entry
        self.assertAlmostEqual(trig[0]['spy_pts_given_up'], 0.30, places=2)
        real = [r for r in rows if r['type'] == 'real_entry']
        self.assertEqual(len(real), 1)
        self.assertEqual(real[0]['status'], 'priced')
        self.assertEqual(real[0]['lead_s'], 40.0)
        self.assertGreater(real[0]['delta'], 0)
        self.assertEqual(s['false_starts'], 1)
        self.assertEqual(s['real_entries_with_earlier_shadow'], 1)
        self.assertEqual(s['threshold'], 0.25)
        self.assertEqual(s['thresholds_logged'], [0.25, 0.3])
        self.assertIn('Earlier trigger', s['scorecard_line'])

    def test_writes_files_and_other_threshold(self):
        S.run_day(DAY, self.dir, thr=0.30)
        self.assertTrue((Path(self.dir) / ('earlytrigger-pricing-%s.json' % DAY)).exists())
        rows, s = S.run_day(DAY, self.dir, thr=0.30, write=False)
        self.assertEqual(s['shadow_rows_at_threshold'], 1)

    def test_missing_logs_are_reported_not_raised(self):
        self.assertIsNone(S.run_day('2026-11-02', self.dir, write=False))
        (Path(self.dir) / ('earlytrigger-shadow-%s.jsonl' % DAY)).unlink()
        rows, s = S.run_day(DAY, self.dir, write=False)
        self.assertEqual(s['shadow_rows_total'], 0)

    def test_live_kind(self):
        self.assertEqual(S.live_kind('Setup forming: momentum_up 0.5', 'CALL'), 'burst')
        self.assertEqual(S.live_kind('Setup forming: momentum_up 0.5', 'PUT'), 'opposite')
        self.assertEqual(S.live_kind('Setup forming: M1_break_down 1', 'PUT'), 'other')


if __name__ == '__main__':
    unittest.main()
