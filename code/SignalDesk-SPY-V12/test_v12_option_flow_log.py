import ast, datetime as dt, json, os, re, tempfile, unittest
from pathlib import Path
import v12_option_flow_log as F
from v11_rules import ET
HERE = Path(__file__).resolve().parent
def at(h, m, s=0): return dt.datetime(2026, 12, 8, h, m, s, tzinfo=ET).timestamp()
SAMPLE = {"symbol": "SPY261208C00724000", "volume": "27776", "imp_vol": "0.2137", "open_interest": "128", "deal_amount": "68603.77",
          "delta": "0.5057", "gamma": "0.0657", "bid": "1.72", "ask": "1.74", "strike_price": "724.00"}
PUT = {"symbol": "SPY261208P00720000", "volume": "13888", "deal_amount": "1000.00", "strike_price": "720.00"}


class Parse(unittest.TestCase):
    def test_num(self):
        self.assertEqual(F.num("27776"), 27776.0); self.assertEqual(F.num("1,000.5"), 1000.5)
        for bad in (None, "", "abc", True, float('nan'), float('inf'), [1]): self.assertIsNone(F.num(bad))

    def test_side_strike(self):
        self.assertEqual(F.side_strike("SPY261208P00720500"), ('PUT', 720.5))
        self.assertEqual(F.side_strike("junk"), (None, None))

    def test_sample_row(self):
        r = F.build_record([SAMPLE, PUT], 723.8, at(10, 0))
        row = r['rows'][0]
        self.assertEqual((row['side'], row['strike_price'], row['volume'], row['imp_vol'], row['open_interest'], row['deal_amount']),
                         ('CALL', 724.0, 27776.0, 0.2137, 128.0, 68603.77))
        self.assertIsNone(row['quote_time'])
        self.assertEqual((r['call_volume'], r['put_volume'], r['put_call_volume_ratio']), (27776.0, 13888.0, 0.5))
        self.assertEqual((r['call_premium'], r['put_premium']), (68603.77, 1000.0))
        self.assertEqual(r['spy'], 723.8)

    def test_zero_call_volume_ratio_none(self):
        r = F.build_record([PUT], 723.8, at(10, 0)); self.assertIsNone(r['put_call_volume_ratio'])

    def test_bad_rows_skipped(self):
        r = F.build_record([None, 3, {}, {"symbol": 5}, SAMPLE, dict(SAMPLE)], "x", at(10, 0))
        self.assertEqual(r['n'], 1); self.assertIsNone(r['spy'])
        self.assertEqual(F.build_record(None, 1, at(10, 0))['n'], 0)


class Throttle(unittest.TestCase):
    def test_30s_throttle_and_file(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'webull_v12_data'))
            lg = F.OptionFlowLog(d)
            self.assertTrue(lg.record([SAMPLE], 723.0, at(10, 0, 0)))
            self.assertFalse(lg.record([SAMPLE], 723.0, at(10, 0, 20)))
            self.assertTrue(lg.record([SAMPLE], 723.0, at(10, 0, 30)))
            p = os.path.join(d, 'webull_v12_data', 'option-flow-2026-12-08.jsonl')
            with open(p) as fh: lines = [json.loads(x) for x in fh]
            self.assertEqual(len(lines), 2); self.assertEqual(lines[0]['event'], 'option_flow')

    def test_never_raises(self):
        lg = F.OptionFlowLog('/does/not/exist')
        self.assertFalse(lg.record([SAMPLE], 1, at(10, 0)))
        self.assertFalse(lg.record(None, None, at(10, 0)))


class Wiring(unittest.TestCase):
    def test_trader_wrapped_and_no_quote_change(self):
        src = (HERE / 'SPY_V12_TRADER.py').read_text(encoding='utf-8'); lines = src.splitlines()
        hits = [i for i, l in enumerate(lines) if re.search(r'\boption_flow\.record\(', l)]
        self.assertEqual(len(hits), 1)
        self.assertTrue(lines[hits[0]].lstrip().startswith('try:') and lines[hits[0] + 1].lstrip().startswith('except Exception'))
        self.assertIn('option_flow = None', src)
        self.assertFalse(F.LIVE_REACHABLE)

    def test_module_imports(self):
        tree = ast.parse((HERE / 'v12_option_flow_log.py').read_text(encoding='utf-8'))
        mods = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import): mods |= {a.name for a in n.names}
            elif isinstance(n, ast.ImportFrom): mods.add(n.module)
        self.assertTrue(mods <= {'sys', 'v12_fixed_flags', 'datetime', 'json', 'math', 'os', 're', 'threading', 'v11_rules', 'v12_local_rules'}, mods)


if __name__ == '__main__':
    unittest.main()
