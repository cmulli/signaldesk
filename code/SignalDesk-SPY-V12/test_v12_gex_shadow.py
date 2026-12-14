import ast, datetime as dt, glob, json, os, re, tempfile, unittest
from pathlib import Path
import v12_gex_shadow as G
from v11_rules import ET
HERE = Path(__file__).resolve().parent
TODAY = dt.date(2026, 12, 8)
def at(h, m, s=0, day=(2026, 12, 8)): return dt.datetime(*day, h, m, s, tzinfo=ET).timestamp()


def chain(spot=720.0, extra=None):
    opts = []
    def add(strike, side, oi, gamma=0.05, exp='261208'):
        opts.append({'option': 'SPY%s%s%08d' % (exp, side, int(strike * 1000)), 'open_interest': oi, 'gamma': gamma, 'iv': 0.15})
    add(715, 'P', 5000); add(716, 'P', 1000); add(720, 'P', 500); add(720, 'C', 400)
    add(724, 'C', 6000); add(725, 'C', 1000); add(718, 'C', 100); add(718, 'P', 100)
    add(710, 'P', 99999, exp='261211')            # week-only, huge
    add(715, 'P', 99999, exp='261231')            # beyond 7 days: ignored
    opts.append({'option': 'B1SPY261208C00720000', 'open_interest': 9e9, 'gamma': 1.0})   # adjusted root: ignored
    opts.append({'option': 'SPY261208C00721000', 'open_interest': 0, 'gamma': 0.05})      # no OI: ignored
    opts += extra or []
    return {'timestamp': '2026-12-08 11:43:22', 'data': {'current_price': spot, 'options': opts}}


class Compute(unittest.TestCase):
    def test_walls_and_flip(self):
        lv = G.compute_levels(chain(), TODAY)
        self.assertTrue(lv['ok']); z = lv['zero_dte']
        self.assertEqual((z['call_wall'], z['put_wall']), (724.0, 715.0))
        self.assertIsNotNone(z['flip']); self.assertTrue(724 < z['flip'] < 725)
        self.assertEqual(lv['week']['put_wall'], 710.0)      # the 7-day set sees the Dec 11 strike

    def test_gex_formula(self):
        lv = G.compute_levels({'data': {'current_price': 100.0, 'options': [
            {'option': 'SPY261208C00100000', 'open_interest': 10, 'gamma': 0.1},
            {'option': 'SPY261208P00099000', 'open_interest': 20, 'gamma': 0.1}]}}, TODAY)
        self.assertEqual(lv['zero_dte']['call_wall'], 100.0); self.assertEqual(lv['zero_dte']['put_wall'], 99.0)
        # call 0.1*10*100*100^2*0.01 = 10000 ; put -20000 -> net total -10000
        self.assertAlmostEqual(lv['zero_dte']['net_gex_total'], -10000.0)

    def test_bs_gamma_fallback(self):
        lv = G.compute_levels({'data': {'current_price': 100.0, 'options': [
            {'option': 'SPY261208C00100000', 'open_interest': 10, 'gamma': 0.0, 'iv': 0.2}]}}, TODAY)
        self.assertTrue(lv['ok']); self.assertEqual(lv['gamma_bs'], 1)
        g = G.bs_gamma(100.0, 100.0, 0.25 / 365, 0.2); self.assertTrue(g and g > 0)

    def test_garbage_never_raises(self):
        for bad in (None, {}, {'data': None}, {'data': {'options': 5}}, {'data': {'current_price': 'x'}}, {'data': {'current_price': 100, 'options': [None, 3, {}]}}):
            self.assertFalse(G.compute_levels(bad, TODAY)['ok'])

    def test_symbol_parse(self):
        self.assertEqual(G.parse_symbol('SPY261208C00720000'), (TODAY, 'CALL', 720.0))
        self.assertEqual(G.parse_symbol('SPY261208P00720500')[2], 720.5)
        self.assertIsNone(G.parse_symbol('B1SPY261208C00720000')); self.assertIsNone(G.parse_symbol(None))


class Rule(unittest.TestCase):
    def setUp(self): self.lv = G.compute_levels(chain(), TODAY)

    def test_put_just_above_put_wall_flagged(self):
        e = G.evaluate('PUT', 715.5, self.lv); self.assertTrue(e['would_block']); self.assertEqual(e['wall'], 715.0)
        self.assertTrue(G.evaluate('PUT', 715.0, self.lv)['would_block'])

    def test_put_far_or_below_wall_not_flagged(self):
        self.assertFalse(G.evaluate('PUT', 718.0, self.lv)['would_block'])
        self.assertFalse(G.evaluate('PUT', 714.5, self.lv)['would_block'])

    def test_call_just_below_call_wall_flagged(self):
        self.assertTrue(G.evaluate('CALL', 723.5, self.lv)['would_block'])
        self.assertTrue(G.evaluate('CALL', 724.0, self.lv)['would_block'])
        self.assertFalse(G.evaluate('CALL', 720.0, self.lv)['would_block'])
        self.assertFalse(G.evaluate('CALL', 724.5, self.lv)['would_block'])

    def test_no_levels_never_blocks(self):
        for lv in (None, {}, {'ok': False}):
            e = G.evaluate('PUT', 715.0, lv); self.assertFalse(e['would_block'])
        self.assertFalse(G.evaluate('PUT', None, self.lv)['would_block']); self.assertFalse(G.evaluate('X', 715.0, self.lv)['would_block'])


class Strict:
    def __setattr__(self, n, v): raise AssertionError('gex shadow wrote engine.%s' % n)
    def __getattr__(self, n): raise AssertionError('gex shadow touched engine.%s' % n)


class Logging(unittest.TestCase):
    def setUp(self):   # 2026-12-13: the shipped switch is OFF; these tests exercise the module itself with it on
        import v12_local_rules as LR
        self._gex = getattr(LR, 'SHADOW_GEX_ENABLED', None); LR.SHADOW_GEX_ENABLED = True

    def tearDown(self):
        import v12_local_rules as LR
        LR.SHADOW_GEX_ENABLED = self._gex

    def rows(self, d):
        out = []
        for p in glob.glob(os.path.join(d, 'webull_v12_data', 'gex-shadow-*.jsonl')):
            with open(p, encoding='utf-8') as fh: out += [json.loads(x) for x in fh]
        return out

    def make(self, d, fetcher, market):
        os.makedirs(os.path.join(d, 'webull_v12_data'), exist_ok=True)
        return G.GexShadow(d, market=market, engine=Strict(), clock=lambda: at(10, 0), fetcher=fetcher, autostart=False)

    def test_refresh_cache_entry_and_compare(self):
        with tempfile.TemporaryDirectory() as d:
            sh = self.make(d, lambda: chain(), {'spy': {'bid': 715.4, 'ask': 715.6}})
            self.assertTrue(sh.refresh())
            self.assertTrue(os.path.exists(os.path.join(d, 'webull_v12_data', 'gex-levels-2026-12-08.json')))
            sh.observe({'event': 'buy', 'time': at(10, 1), 'buy_id': 'B1', 'symbol': 'SPY261208P00715000', 'side': 'PUT', 'entry': 1.0})
            sh.observe({'event': 'sell', 'time': at(10, 5), 'buy_id': 'B1', 'symbol': 'SPY261208P00715000', 'entry': 1.0, 'exit': 0.8, 'gross': -20.0})
            rs = {r['event']: r for r in self.rows(d)}
            en = rs['gex_entry']
            self.assertTrue(en['would_block']); self.assertEqual((en['call_wall'], en['put_wall']), (724.0, 715.0)); self.assertIsNotNone(en['flip'])
            self.assertEqual(en['spy'], 715.5); self.assertAlmostEqual(en['dist_to_wall_pct'], 0.07, places=2)
            c = rs['gex_compare']; self.assertEqual((c['real_pl'], c['shadow_pl'], c['delta_vs_live']), (-20.0, 0.0, 20.0))
            self.assertIn('gex_levels', rs)

    def test_network_failure_is_silent_and_logged_once(self):
        def boom(): raise OSError('403')
        with tempfile.TemporaryDirectory() as d:
            sh = self.make(d, boom, {'spy': {'bid': 715.4, 'ask': 715.6}})
            self.assertFalse(sh.refresh()); self.assertFalse(sh.refresh())
            self.assertEqual([r['kind'] for r in self.rows(d) if r['event'] == 'gex_error'], ['fetch'])
            sh.observe({'event': 'buy', 'time': at(10, 1), 'buy_id': 'B1', 'symbol': 'SPY261208P00715000', 'side': 'PUT', 'entry': 1.0})
            en = [r for r in self.rows(d) if r['event'] == 'gex_entry'][0]; self.assertFalse(en['would_block'])

    def test_cache_reused_when_fresh(self):
        with tempfile.TemporaryDirectory() as d:
            sh = self.make(d, lambda: chain(), {}); sh.refresh()
            sh2 = G.GexShadow(d, market={}, engine=Strict(), clock=lambda: at(10, 10), fetcher=lambda: 1 / 0, autostart=False)
            self.assertTrue(sh2.levels and sh2.levels['ok'])

    def test_garbage_never_raises(self):
        sh = G.GexShadow('/does/not/exist', market={'spy': None}, engine=Strict(), clock=lambda: at(13, 0), fetcher=lambda: None, autostart=False)
        for row in (None, 1, {}, {'event': 'buy'}, {'event': 'buy', 'buy_id': 'x', 'side': 'PUT'}, {'event': 'sell', 'buy_id': 'x'}):
            self.assertIsNone(sh.observe(row))
        self.assertFalse(sh.refresh())


class Contract(unittest.TestCase):
    def test_module_has_no_order_or_engine_path(self):
        tree = ast.parse((HERE / 'v12_gex_shadow.py').read_text(encoding='utf-8'))
        mods = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import): mods |= {a.name for a in n.names}
            elif isinstance(n, ast.ImportFrom): mods.add(n.module)
        self.assertTrue(mods <= {'datetime', 'json', 'math', 'os', 're', 'threading', 'time', 'urllib.request', 'v11_rules', 'v12_local_rules'}, mods)
        names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertFalse(names & {'send_order', 'place', 'cancel', 'make_packet', 'event', 'scheduler', 's'}, names)
        self.assertFalse(G.LIVE_REACHABLE); self.assertFalse(G.identity()['live_reachable'])

    def test_trader_wiring_wrapped(self):
        src = (HERE / 'SPY_V12_TRADER.py').read_text(encoding='utf-8'); lines = src.splitlines()
        hits = [i for i, l in enumerate(lines) if re.search(r'\bgex_shadow\.observe\(', l)]
        self.assertEqual(len(hits), 1)
        self.assertTrue(lines[hits[0]].lstrip().startswith('try:') and lines[hits[0] + 1].lstrip().startswith('except Exception'))
        self.assertIn('gex_shadow = None', src)

    def test_summary_scores_gex(self):
        import review_shadows_summary as S
        self.assertIn('gex', S.NAMES)
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'gex-shadow-2026-12-08.jsonl'), 'w') as f:
                for i, (wb, pl) in enumerate(((True, -30.0), (False, 50.0))):
                    f.write(json.dumps({'event': 'gex_compare', 'buy_id': 'B%d' % i, 'would_block': wb, 'real_pl': pl, 'shadow_pl': 0.0 if wb else pl, 'delta_vs_live': 30.0 if wb else 0.0}) + '\n')
            s = S.score_kind(os.path.join(d, 'gex-shadow-2026-12-08.jsonl'), 'gex')
            self.assertEqual((s['trades'], s['blocked'], s['live'], s['shadow'], s['delta']), (2, 1, 20.0, 50.0, 30.0))


if __name__ == '__main__':
    unittest.main()
