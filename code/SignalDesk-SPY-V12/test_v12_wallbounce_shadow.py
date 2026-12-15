import datetime as dt, glob, json, os, tempfile, unittest
import v12_wallbounce_shadow as W
from v11_rules import ET
def at(h, m, s=0): return dt.datetime(2026, 12, 8, h, m, s, tzinfo=ET).timestamp()


def _old_trail_arm(fn):   # 2026-12-16: the live trail is 30/15 (TRAIL30_LIVE); this test checks the old +20/15 mechanics
    import functools, v12_local_rules as _LR
    @functools.wraps(fn)
    def w(*a, **k):
        old = _LR.OPTION_TRAIL_ARM; _LR.OPTION_TRAIL_ARM = 0.20
        try: return fn(*a, **k)
        finally: _LR.OPTION_TRAIL_ARM = old
    return w


class Signal(unittest.TestCase):
    def test_bounce_and_rejection(self):
        self.assertEqual(W.signal({'open': 720.5, 'high': 720.6, 'low': 720.02, 'close': 720.3}, 720.0, 725.0), ('CALL', 720.0))
        self.assertEqual(W.signal({'open': 724.5, 'high': 724.98, 'low': 724.4, 'close': 724.7}, 720.0, 725.0), ('PUT', 725.0))
        self.assertIsNone(W.signal({'open': 722.0, 'high': 722.5, 'low': 721.5, 'close': 722.2}, 720.0, 725.0))
        self.assertIsNone(W.signal({'open': None}, 720.0, 725.0))

    def test_contract(self):
        self.assertEqual(W.contract_for('CALL', 720.3, '2026-12-08')[0], 'SPY261208C00721000')
        self.assertEqual(W.contract_for('PUT', 724.7, '2026-12-08')[0], 'SPY261208P00724000')


class Gex:
    levels = {'ok': True, 'zero_dte': {'put_wall': 720.0, 'call_wall': 725.0}}


class Live(unittest.TestCase):
    @_old_trail_arm
    def test_pretend_call_entry_and_exit(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'webull_v12_data'))
            bars = []
            for i in range(20):
                ts = at(10, 0) + 60 * i
                bars.append({'ts': ts, 'open': 721.0, 'high': 721.2, 'low': 720.8, 'close': 721.0, 'volume': 1})
            bars[-1].update(open=720.5, high=720.6, low=720.02, close=720.3)
            mk = {'bars': bars, 'options': {}, 'spy': {'bid': 720.3, 'ask': 720.32}}
            sh = W.WallBounceShadow(d, market=mk, clock=lambda: at(10, 20, 1), gex=Gex())
            now = at(10, 20, 6); sh.step(now)
            self.assertIsNotNone(sh.pending)
            sym = 'SPY261208C00721000'
            mk['options'][sym] = {'bid': 1.00, 'ask': 1.02, 'received': now + 2}
            sh.step(now + 3); self.assertIsNotNone(sh.pos); self.assertAlmostEqual(sh.pos['entry'], 1.02)
            mk['options'][sym] = {'bid': 1.30, 'ask': 1.32, 'received': now + 60}; sh.step(now + 61)    # +27% peak
            mk['options'][sym] = {'bid': 1.10, 'ask': 1.12, 'received': now + 120}; sh.step(now + 121)   # 1.30*0.85 = 1.105 -> trail
            rows = [json.loads(x) for p in glob.glob(os.path.join(d, 'webull_v12_data', 'wallbounce-shadow-*.jsonl')) for x in open(p)]
            ev = {r['event']: r for r in rows}
            self.assertIn('wallbounce_signal', ev)
            c = ev['wallbounce_compare']
            self.assertEqual((c['real_pl'], c['shadow_pl'], c['delta_vs_live']), (0.0, 8.0, 8.0))
            self.assertIsNone(sh.pos)

    def test_garbage_never_raises(self):
        sh = W.WallBounceShadow('/does/not/exist', market={'bars': None, 'options': None}, clock=lambda: at(11, 0))
        self.assertIsNone(sh.step())
        self.assertEqual(sh.walls(at(11, 0)), (None, None))


if __name__ == '__main__':
    unittest.main()
