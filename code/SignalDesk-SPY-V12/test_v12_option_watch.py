"""V12.6 wide strike pricing: 10 0DTE strikes each way, batches of <= 20, nothing dropped."""
import unittest
from pathlib import Path
import v12_option_watch as W

DAY, NEXT = '2026-11-23', '2026-11-24'
def sym(day, side, k): return 'SPY%s%s%08d' % (day[2:4] + day[5:7] + day[8:10], side[0], k * 1000)
def chain(spot=713, width=15):
    out = []
    for day in (DAY, NEXT):
        for side in ('CALL', 'PUT'):
            for k in range(spot - width, spot + width + 1):
                out.append({'symbol': sym(day, side, k), 'expiration_date': day, 'option_type': side, 'strike_price': '%d.0000000000' % k})
    return out

class Wide(unittest.TestCase):
    def setUp(self):
        self.c = chain(); self.spot = 713.4; W.WIDE_ENABLED = True
    def test_ten_strikes_each_way_calls_and_puts_0dte_only(self):
        w = W.wide_symbols(self.c, self.spot, DAY)
        self.assertEqual(len(w), 40)
        for side in ('CALL', 'PUT'):
            ks = sorted(int(s[-8:]) // 1000 for s in w if s[-9] == side[0])
            self.assertEqual(ks, list(range(704, 724)))
        self.assertFalse([s for s in w if NEXT[2:4] + NEXT[5:7] + NEXT[8:10] in s])

    def test_every_batch_at_most_20_and_required_every_slot(self):
        p = W.Planner(); held = [sym(DAY, 'PUT', 690)]
        seen = set()
        for _ in range(16):
            kind, b = p.plan(self.c, self.spot, DAY, held, [], {}, 1000.0)
            self.assertTrue(all(len(x) <= 20 for x in b)); flat = [s for x in b for s in x]
            self.assertIn(held[0], flat); self.assertEqual(len(flat), len(set(flat))); seen |= set(flat)
        self.assertTrue(set(W.wide_symbols(self.c, self.spot, DAY)) <= seen, 'wide set not fully re-priced in 16 slots')

    def test_fast_slot_keeps_old_near_set_including_next_day(self):
        kind, b = W.Planner().plan(self.c, self.spot, DAY, [], [], {}, 1000.0)
        flat = [s for x in b for s in x]
        self.assertEqual(kind, 'fast'); self.assertTrue(set(W.near_symbols(self.c, self.spot)) <= set(flat))
        self.assertEqual(sum(1 for s in flat if s[3:9] == '261124'), 8)

    def test_frontier_keeps_nearest_in_band_strike_fresh(self):
        # Nov 20 09:36 shape: the 4 nearest calls cost > $3, 716/717 trade under $3
        opts = {sym(DAY, 'CALL', k): {'ask': a, 'received': 990.0} for k, a in ((712, 4.71), (713, 4.20), (714, 3.70), (715, 3.21), (716, 2.76), (717, 2.33))}
        p = W.Planner()
        for _ in range(8):
            kind, b = p.plan(self.c, 713.7, DAY, [], [], opts, 1000.0); flat = [s for x in b for s in x]
            self.assertIn(sym(DAY, 'CALL', 716), flat, kind)

    def test_stale_frontier_ignored(self):
        opts = {sym(DAY, 'CALL', 720): {'ask': 1.0, 'received': 0.0}}
        self.assertEqual(W.frontier_symbols(self.c, self.spot, DAY, opts, 1000.0), [])

    def test_overflow_is_split_not_dropped(self):
        req = [sym(DAY, 'CALL', k) for k in range(698, 723)]          # 25 required
        for _ in range(4):
            kind, b = W.Planner().plan(self.c, self.spot, DAY, req, [], {}, 1000.0)
            flat = [s for x in b for s in x]
            self.assertTrue(set(req) <= set(flat)); self.assertTrue(all(len(x) <= 20 for x in b))

    def test_disabled_restores_old_behaviour(self):
        W.WIDE_ENABLED = False
        try:
            kind, b = W.Planner().plan(self.c, self.spot, DAY, [], ['X1'], {}, 1000.0)
            self.assertEqual((kind, len(b)), ('near', 1)); self.assertEqual(set(b[0]), set(W.near_symbols(self.c, self.spot)) | {'X1'})
        finally:
            W.WIDE_ENABLED = True

    def test_empty_chain_is_safe(self):
        self.assertEqual(W.Planner().plan([], 0, DAY, [], [], {}, 0)[1], [])

class Wiring(unittest.TestCase):
    def test_trader_uses_planner_and_batches(self):
        src = Path(W.__file__).with_name('SPY_V12_TRADER.py').read_text(encoding='utf-8')
        self.assertIn('option_planner.plan(', src); self.assertIn('for batch in plan:', src)
        self.assertNotIn("key=lambda x: abs(number(x['strike_price']) - spot))[:4]", src)
    def test_defaults(self):
        self.assertEqual((W.WIDE_ENABLED, W.WIDE_STRIKES, W.BATCH), (True, 10, 20))

if __name__ == '__main__':
    unittest.main()
