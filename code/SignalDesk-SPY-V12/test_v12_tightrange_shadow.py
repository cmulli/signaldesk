"""2026-12-07 afternoon tight-range entry SHADOW (v12_tightrange_shadow.py). LOG ONLY. Pins the rule math, the log-only
contract and the trader wiring."""
import ast, datetime as dt, glob, json, os, re, tempfile, unittest
from pathlib import Path
import v12_tightrange_shadow as T
import v12_local_rules as LR
from v11_rules import ET

HERE = Path(__file__).resolve().parent


def at(h, m, s=0, day=(2026, 12, 7)): return dt.datetime(*day, h, m, s, tzinfo=ET).timestamp()


def bars(closes, start, spread=0.05):
    return [{'ts': start + 60 * i, 'open': c, 'high': c + spread, 'low': c - spread, 'close': c, 'volume': 1000.0} for i, c in enumerate(closes)]


def trend_bars(start, n=70, step=-0.05):
    out = []
    for i in range(n):
        c = 100 + step * i
        out.append({'ts': start + 60 * i, 'open': c, 'high': c + 0.02, 'low': c - 0.02, 'close': c, 'volume': 1000.0})
    return out


class Strict:
    def __setattr__(self, n, v): raise AssertionError('tight-range shadow wrote engine.%s' % n)
    def __getattr__(self, n): raise AssertionError('tight-range shadow touched engine.%s' % n)


class Rule(unittest.TestCase):
    def test_switches(self):
        self.assertIs(LR.SHADOW_TIGHT_RANGE_ENABLED, True)
        self.assertEqual((LR.SHADOW_TIGHT_RANGE_START_MIN, LR.SHADOW_TIGHT_RANGE_PCT, LR.SHADOW_TIGHT_RANGE_BARS), (720, 0.40, 60))
        self.assertFalse(T.LIVE_REACHABLE); self.assertFalse(T.identity()['live_reachable'])

    def test_tight_afternoon_put_without_break_would_block(self):
        b = bars([100.0 + (0.05 if i % 2 else 0.0) for i in range(70)], at(12, 30))   # 12:30-13:39, range ~0.15%
        ev = T.evaluate('PUT', b, at(13, 40, 5))
        self.assertTrue(ev['active']); self.assertTrue(ev['tight']); self.assertFalse(ev['break_hold']); self.assertTrue(ev['would_block'])

    def test_before_noon_never_blocks(self):
        b = bars([100.0] * 70, at(9, 30))
        ev = T.evaluate('PUT', b, at(11, 0))
        self.assertFalse(ev['active']); self.assertFalse(ev['would_block'])

    def test_trending_afternoon_not_tight(self):
        b = trend_bars(at(12, 30))   # -3.45 pt over 70 bars = ~3.5%
        ev = T.evaluate('PUT', b, at(13, 40, 5))
        self.assertFalse(ev['tight']); self.assertFalse(ev['would_block'])

    def test_break_and_hold_exempts(self):
        closes = [100.0 + (0.05 if i % 2 else 0.0) for i in range(69)] + [99.80]   # last close below the prior 60-bar low
        b = bars(closes, at(12, 30))
        ev = T.evaluate('PUT', b, at(13, 40, 5))
        self.assertTrue(ev['tight']); self.assertTrue(ev['break_hold']); self.assertFalse(ev['would_block'])
        ev = T.evaluate('CALL', b, at(13, 40, 5))
        self.assertTrue(ev['would_block'])


class Logging(unittest.TestCase):
    def rows(self, d):
        out = []
        for p in glob.glob(os.path.join(d, 'webull_v12_data', 'tightrange-shadow-*.jsonl')):
            with open(p, encoding='utf-8') as fh: out += [json.loads(x) for x in fh]
        return out

    def test_entry_and_compare_rows(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'webull_v12_data'))
            b = bars([100.0 + (0.05 if i % 2 else 0.0) for i in range(70)], at(12, 30))
            sh = T.TightRangeShadow(d, market={'bars': b}, engine=Strict(), clock=lambda: at(13, 40, 5))
            sh.observe({'event': 'buy', 'time': at(13, 40, 5), 'buy_id': 'B1', 'symbol': 'SPY261207P00100000', 'side': 'PUT', 'entry': 0.90})
            sh.observe({'event': 'sell', 'time': at(13, 45), 'buy_id': 'B1', 'symbol': 'SPY261207P00100000', 'entry': 0.90, 'exit': 0.70, 'gross': -20.0})
            rs = {r['event']: r for r in self.rows(d)}
            self.assertTrue(rs['tightrange_entry']['would_block'])
            c = rs['tightrange_compare']
            self.assertEqual((c['real_pl'], c['shadow_pl'], c['delta_vs_live']), (-20.0, 0.0, 20.0))

    def test_garbage_never_raises(self):
        sh = T.TightRangeShadow('/does/not/exist', market={'bars': None}, engine=Strict(), clock=lambda: at(13, 0))
        for row in (None, 1, {}, {'event': 'buy'}, {'event': 'buy', 'buy_id': 'x', 'side': 'PUT'}, {'event': 'sell', 'buy_id': 'x'}):
            self.assertIsNone(sh.observe(row))


class Contract(unittest.TestCase):
    def test_module_has_no_order_or_engine_path(self):
        tree = ast.parse((HERE / 'v12_tightrange_shadow.py').read_text(encoding='utf-8'))
        mods = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import): mods |= {a.name for a in n.names}
            elif isinstance(n, ast.ImportFrom): mods.add(n.module)
        self.assertTrue(mods <= {'sys', 'v12_fixed_flags', 'datetime', 'json', 'os', 'threading', 'time', 'v11_rules', 'v12_local_rules'}, mods)
        names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertFalse(names & {'send_order', 'place', 'cancel', 'make_packet', 'event', 'scheduler', 's'}, names)

    def test_trader_wiring_wrapped(self):
        src = (HERE / 'SPY_V12_TRADER.py').read_text(encoding='utf-8'); lines = src.splitlines()
        hits = [i for i, l in enumerate(lines) if re.search(r'\btight_range\.observe\(', l)]
        self.assertEqual(len(hits), 1)
        self.assertTrue(lines[hits[0]].lstrip().startswith('try:') and lines[hits[0] + 1].lstrip().startswith('except Exception'))
        self.assertIn('tight_range = None', src)
        # observe only: the shadow returns nothing the trader uses
        self.assertNotIn('tight_range.step(', src)


if __name__ == '__main__':
    unittest.main()
