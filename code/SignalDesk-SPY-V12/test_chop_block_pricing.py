"""Tests for chop_block_pricing.py (after-close log-only analysis). Synthetic events, no desk code touched."""
import json, os, sys, tempfile, unittest, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import chop_block_pricing as C
import v12_local_rules as LR
from v11_rules import ET

DAY = '2026-12-02'
def ts(h, m, s=0): return dt.datetime(2026, 12, 2, h, m, s, tzinfo=ET).timestamp()

def block(t, side, sym, stop):
    return {'event': 'chop_day_break', 'time': t, 'block': True, 'side': side, 'symbol': sym, 'stop_spy': stop, 'day_type': 'chop'}
def oq(t, sym, bid, ask, **k):
    q = {'symbol': sym, 'bid': bid, 'ask': ask, 'received': t, 'delay': 0.0, 'bid_size': 10.0}; q.update(k)
    return {'event': 'option_quotes', 'time': t, 'quotes': [q]}
def spy(t, mid):
    return {'event': 'telemetry', 'time': t, 'spy': {'bid': mid - 0.01, 'ask': mid + 0.01}}

def run(events):
    d = tempfile.mkdtemp()
    with open(os.path.join(d, 'events-%s.jsonl' % DAY), 'w') as fh:
        for e in events: fh.write(json.dumps(e) + '\n')
    r = C.run_day(DAY, folder=d)
    return r, d

def _old_trail_arm(fn):   # 2026-12-16: the live trail is 30/15 (TRAIL30_LIVE); this test checks the old +20/15 mechanics
    import functools, v12_local_rules as _LR
    @functools.wraps(fn)
    def w(*a, **k):
        old = _LR.OPTION_TRAIL_ARM; _LR.OPTION_TRAIL_ARM = 0.20
        try: return fn(*a, **k)
        finally: _LR.OPTION_TRAIL_ARM = old
    return w


class T(unittest.TestCase):
    CALL = 'SPY261202C00739000'
    def base(self):
        t = ts(11, 0)
        return [spy(t - 5, 739.5), block(t, 'CALL', self.CALL, 738.9), oq(t + 10, self.CALL, 1.00, 1.10), spy(t + 10, 739.5)]

    @_old_trail_arm
    def test_trail_exit_uses_live_rules_and_ask_entry(self):
        t = ts(11, 0)
        ev = self.base() + [oq(t + 40, self.CALL, 1.40, 1.50), spy(t + 40, 739.6), oq(t + 70, self.CALL, 1.19, 1.25)]  # peak 1.40 -> 1.19 is 15%
        (rows, s), d = run(ev)
        r = rows[0]
        self.assertEqual(r['status'], 'priced'); self.assertEqual(r['entry_ask'], 1.10)
        self.assertEqual(r['exit_bid'], 1.19); self.assertIn('Trail', r['exit_reason'])
        self.assertAlmostEqual(r['pretend_pnl'], 9.0); self.assertAlmostEqual(s['filter_effect'], -9.0)
        self.assertTrue(os.path.exists(os.path.join(d, 'chop-block-pricing-%s.json' % DAY)))

    def test_spy_stop_exit(self):
        t = ts(11, 0)
        (rows, s), _ = run(self.base() + [oq(t + 30, self.CALL, 0.90, 1.0), spy(t + 31, 738.80)])
        r = rows[0]
        self.assertIn('SPY stop', r['exit_reason']); self.assertEqual(r['exit_bid'], 0.90); self.assertAlmostEqual(s['filter_effect'], 20.0)

    def test_forced_close_and_dedupe_one_trade_per_side(self):
        t = ts(11, 0)
        ev = self.base() + [block(t + 60, 'CALL', self.CALL, 738.9), block(t + 400, 'CALL', self.CALL, 738.9), oq(t + 500, self.CALL, 1.05, 1.1),
                            oq(ts(15, 54), self.CALL, 1.02, 1.08), oq(ts(15, 56), self.CALL, 0.10, 0.20)]
        (rows, s), _ = run(ev)
        self.assertEqual(len(rows), 1)                       # 2nd block is in the same cluster, 3rd arrives while the pretend trade is open
        self.assertEqual(rows[0]['blocks_merged'], 2); self.assertEqual(s['ignored_while_pretend_open'], 1)
        self.assertIn('Forced close', rows[0]['exit_reason']); self.assertEqual(rows[0]['exit_bid'], 1.02)

    def test_missing_quotes_skipped_and_said_so(self):
        t = ts(11, 0)
        (rows, s), _ = run([spy(t, 739.5), block(t, 'CALL', self.CALL, 738.9)])
        self.assertEqual(rows[0]['status'], 'skipped'); self.assertIn('no option quotes', rows[0]['note'])
        self.assertEqual(s['skipped_no_quotes'], 1); self.assertEqual(s['pretend_total_pnl'], 0)
        (rows, s), _ = run([spy(t, 739.5), block(t, 'CALL', self.CALL, 738.9), oq(t + 600, self.CALL, 1.0, 1.1)])
        self.assertEqual(rows[0]['status'], 'skipped')       # first quote too late

    def test_stale_stop_falls_back_to_proxy(self):
        t = ts(11, 0)
        ev = [spy(t - 5, 738.0), block(t, 'CALL', self.CALL, 738.9), oq(t + 10, self.CALL, 1.00, 1.10), spy(t + 10, 738.0)]  # SPY already below the call stop
        (rows, s), _ = run(ev)
        self.assertEqual(rows[0]['stop_source'], 'proxy'); self.assertAlmostEqual(rows[0]['stop_spy_used'], 738.0 - C.PROXY_STOP_DIST)

    def test_rules_come_from_live_module(self):
        self.assertEqual((LR.OPTION_TRAIL_ARM, LR.OPTION_TRAIL_GIVEBACK, LR.PROFIT_LOCK_ACTIVATE, LR.PROFIT_LOCK_GIVEBACK), (0.30, 0.15, 0.40, 0.35))   # 2026-12-16 trail 30/15 live

if __name__ == '__main__':
    unittest.main()