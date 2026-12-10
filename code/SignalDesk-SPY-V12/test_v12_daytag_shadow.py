import ast, datetime as dt, glob, json, os, re, tempfile, unittest
from pathlib import Path
import v12_daytag_shadow as D
from v11_rules import ET
HERE = Path(__file__).resolve().parent
DAY = (2026, 12, 8)
def at(h, m, s=0): return dt.datetime(*DAY, h, m, s, tzinfo=ET).timestamp()


def bars(closes, start, spread=0.05):
    out = []
    for i, c in enumerate(closes):
        ts = start + 60 * i
        out.append({'ts': ts, 'open': c, 'high': c + spread, 'low': c - spread, 'close': c, 'volume': 1000.0})
    return out


def flow_line(t, spy, c_mid, p_mid, k=None):
    k = k or round(spy)
    return {'event': 'option_flow', 'time': t, 'spy': spy, 'rows': [
        {'symbol': 'SPY261208C%08d' % (k * 1000), 'bid': c_mid - 0.01, 'ask': c_mid + 0.01},
        {'symbol': 'SPY261208P%08d' % (k * 1000), 'bid': p_mid - 0.01, 'ask': p_mid + 0.01},
        {'symbol': 'SPY261209C%08d' % (k * 1000), 'bid': 9.0, 'ask': 9.1}]}


class EM(unittest.TestCase):
    def test_straddle_median_in_window(self):
        lines = [flow_line(at(9, 30, 30), 700.0, 9.0, 9.0), flow_line(at(9, 31, 10), 700.2, 2.0, 2.2),
                 flow_line(at(9, 32, 10), 700.1, 2.1, 2.1), flow_line(at(9, 33, 10), 700.0, 2.2, 2.0), flow_line(at(9, 36), 700.0, 9.0, 9.0)]
        em = D.expected_move(lines, '2026-12-08')
        self.assertEqual(em['samples'], 3); self.assertAlmostEqual(em['em_dollars'], 4.2); self.assertAlmostEqual(em['em_pct'], 0.6, places=2)

    def test_no_data(self):
        self.assertIsNone(D.expected_move([], '2026-12-08')); self.assertIsNone(D.expected_move([None, {'time': 'x'}], '2026-12-08'))


class Tag(unittest.TestCase):
    def test_flat_morning_is_chop_then_trend_when_range_beats_em_scaled(self):
        b = bars([700.0 + (0.1 if i % 2 else 0.0) for i in range(30)] + [700.0 + 0.1 * i for i in range(40)], at(9, 30))
        rows = [r for r in b if r['ts'] + 60 <= at(10, 5)]
        t, _, det = D.tag(rows, at(10, 5), 0.6)          # 09:30-09:59 range 0.2/700 = 0.03% < 0.6%
        self.assertEqual(t, 'chop')
        rows = [r for r in b if r['ts'] + 60 <= at(10, 35)]
        t, _, det = D.tag(rows, at(10, 35), 0.3)         # 09:30-10:29 range ~3.05 pt = 0.43% >= 0.8 x 0.3%
        self.assertEqual(t, 'trend')

    def test_before_ten_unknown_and_bad_em(self):
        b = bars([700.0] * 20, at(9, 30))
        self.assertEqual(D.tag(b, at(9, 50), 0.6)[0], 'unknown')
        self.assertEqual(D.tag(b, at(10, 50), None)[0], 'unknown')
        self.assertEqual(D.tag([], at(10, 50), 0.6)[0], 'unknown')


class Strict:
    def __setattr__(self, n, v): raise AssertionError('day tag shadow wrote engine.%s' % n)
    def __getattr__(self, n): raise AssertionError('day tag shadow touched engine.%s' % n)


class Logging(unittest.TestCase):
    def test_eval_allow_and_compare(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'webull_v12_data'))
            with open(os.path.join(d, 'webull_v12_data', 'option-flow-2026-12-08.jsonl'), 'w') as f:
                for i in range(4): f.write(json.dumps(flow_line(at(9, 31, 10 + i * 30 % 50), 700.0, 1.0, 1.0)) + '\n')
            b = bars([700.0 + (0.1 if i % 2 else 0.0) for i in range(30)] + [700.0 + 0.1 * i for i in range(40)], at(9, 30))
            sh = D.DayTagShadow(d, market={'bars': b}, engine=Strict(), clock=lambda: at(10, 40))
            # live blocked (chop), EM 2.0/700 = 0.29% -> shadow trend after 10:30 -> 'allow'
            sh.observe({'event': 'chop_day_break', 'time': at(10, 40), 'side': 'CALL', 'symbol': 'SPY261208C00701000', 'snapshot_id': 'S1',
                        'block': True, 'day_type': 'chop', 'break_hold': False})
            sh.observe({'event': 'buy', 'time': at(10, 40, 5), 'buy_id': 'B1', 'ai_snapshot_id': 'S1', 'symbol': 'SPY261208C00701000', 'side': 'CALL', 'entry': 1.0})
            sh.observe({'event': 'sell', 'time': at(10, 50), 'buy_id': 'B1', 'symbol': 'SPY261208C00701000', 'side': 'CALL', 'entry': 1.0, 'exit': 1.3, 'gross': 30.0})
            rows = [json.loads(x) for x in open(os.path.join(d, 'webull_v12_data', 'daytag-shadow-2026-12-08.jsonl'))]
            ev = {r['event']: r for r in rows}
            self.assertIn('daytag_em', ev); self.assertEqual(ev['daytag_eval']['changed'], 'allow'); self.assertEqual(ev['daytag_eval']['shadow_tag'], 'trend')
            self.assertEqual((ev['daytag_compare']['would_block'], ev['daytag_compare']['delta_vs_live']), (False, 0.0))

    def test_garbage_never_raises(self):
        sh = D.DayTagShadow('/does/not/exist', market={'bars': None}, engine=Strict(), clock=lambda: at(11, 0))
        for row in (None, 1, {}, {'event': 'chop_day_break'}, {'event': 'buy', 'buy_id': 'x'}, {'event': 'sell', 'buy_id': 'x'}):
            self.assertIsNone(sh.observe(row))


class Summary(unittest.TestCase):
    def test_allowed_setups_priced(self):
        import review_shadows_summary as S
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'daytag-shadow-2026-12-08.jsonl'), 'w') as f:
                f.write(json.dumps({'event': 'daytag_eval', 'time': 1000.0, 'changed': 'allow'}) + '\n')
                f.write(json.dumps({'event': 'daytag_compare', 'buy_id': 'B1', 'would_block': True, 'real_pl': -20.0, 'shadow_pl': 0.0, 'delta_vs_live': 20.0}) + '\n')
            with open(os.path.join(d, 'chop-block-pricing-2026-12-08.jsonl'), 'w') as f:
                f.write(json.dumps({'type': 'setup', 'status': 'priced', 'block_ts': 1000.04, 'pretend_pnl': 115.0, 'symbol': 'X'}) + '\n')
                f.write(json.dumps({'type': 'setup', 'status': 'priced', 'block_ts': 2000.0, 'pretend_pnl': -50.0, 'symbol': 'Y'}) + '\n')
            s = S.score_day('2026-12-08', d)['daytag']
            self.assertEqual((s['allowed'], s['delta'], s['blocked']), (1, 135.0, 1))


class Extras(unittest.TestCase):
    def test_option_flow_pc5(self):
        import v12_option_flow_log as F
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'webull_v12_data'))
            lg = F.OptionFlowLog(d)
            row = lambda cv, pv: [{'symbol': 'SPY261208C00700000', 'volume': cv}, {'symbol': 'SPY261208P00700000', 'volume': pv}]
            lg.record(row(100, 100), 700, at(10, 0)); lg.record(row(150, 250), 700, at(10, 1)); lg.record(row(150, 250), 700, at(10, 2))
            lines = [json.loads(x) for x in open(os.path.join(d, 'webull_v12_data', 'option-flow-2026-12-08.jsonl'))]
            self.assertEqual(lines[0]['pc_5m'], None); self.assertEqual(lines[1]['pc_5m'], 3.0); self.assertEqual(lines[2]['call_volume_5m'], 50.0)

    def test_gex_spot_flip_and_iv30(self):
        import v12_gex_shadow as G
        ch = {'data': {'current_price': 100.0, 'iv30': 17.5, 'options': [
            {'option': 'SPY261208C00102000', 'open_interest': 1000, 'gamma': 0.1, 'iv': 0.2},
            {'option': 'SPY261208P00098000', 'open_interest': 1000, 'gamma': 0.1, 'iv': 0.2}]}}
        lv = G.compute_levels(ch, dt.date(2026, 12, 8), now=at(10, 0))
        self.assertEqual(lv['iv30'], 17.5)
        self.assertIsNotNone(lv['flip_spot']); self.assertTrue(98 < lv['flip_spot'] < 102)
        self.assertIsNone(G.spot_flip(None, dt.date(2026, 12, 8), 100.0))


class Contract(unittest.TestCase):
    def test_module_has_no_order_or_engine_path(self):
        tree = ast.parse((HERE / 'v12_daytag_shadow.py').read_text(encoding='utf-8'))
        mods = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import): mods |= {a.name for a in n.names}
            elif isinstance(n, ast.ImportFrom): mods.add(n.module)
        self.assertTrue(mods <= {'sys', 'v12_fixed_flags', 'datetime', 'json', 'os', 're', 'threading', 'time', 'v11_rules', 'v12_local_rules'}, mods)
        names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertFalse(names & {'send_order', 'place', 'cancel', 'make_packet', 'scheduler', 's'}, names)
        self.assertFalse(D.LIVE_REACHABLE)

    def test_trader_wiring_wrapped(self):
        src = (HERE / 'SPY_V12_TRADER.py').read_text(encoding='utf-8'); lines = src.splitlines()
        hits = [i for i, l in enumerate(lines) if re.search(r'\bday_tag\.observe\(', l)]
        self.assertEqual(len(hits), 1)
        self.assertTrue(lines[hits[0]].lstrip().startswith('try:') and lines[hits[0] + 1].lstrip().startswith('except Exception'))
        self.assertIn('day_tag = None', src)


if __name__ == '__main__':
    unittest.main()
