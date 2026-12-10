"""2026-12-09 evening entry-quality SHADOWS (v12_entryq_shadow.py). LOG ONLY. Pins the rule math, the log-only contract and the trader wiring."""
import ast, datetime as dt, glob, json, os, re, tempfile, unittest
from pathlib import Path
import v12_entryq_shadow as E
import v12_local_rules as LR
from v11_rules import ET

HERE = Path(__file__).resolve().parent


def at(h, m, s=0, day=(2026, 12, 9)): return dt.datetime(*day, h, m, s, tzinfo=ET).timestamp()


def mk(closes, start, spread=0.05):
    return [{'ts': start + 60 * i, 'open': c, 'high': c + spread, 'low': c - spread, 'close': c, 'volume': 1000.0} for i, c in enumerate(closes)]


UP_THEN_DOWN = [100 + 0.12 * i for i in range(30)] + [103.5 - 0.10 * i for i in range(1, 16)]   # 09:30.. up-leg ~3.6 pt then fade back through VWAP


class Strict:
    def __setattr__(self, n, v): raise AssertionError('entryq shadow wrote engine.%s' % n)
    def __getattr__(self, n): raise AssertionError('entryq shadow touched engine.%s' % n)


class Rules(unittest.TestCase):
    def test_switch_and_identity(self):
        self.assertIs(LR.SHADOW_ENTRYQ_ENABLED, True); self.assertFalse(E.LIVE_REACHABLE); self.assertFalse(E.identity()['live_reachable'])

    def test_reversal_put_after_up_leg_and_close_below_vwap_would_allow(self):
        b = mk(UP_THEN_DOWN, at(9, 30)); now = at(9, 30) + 60 * len(b) + 5
        rows = E.session_rows(b, now); self.assertEqual(len(rows), len(b))
        ev = E.reversal_eval('PUT', rows, now)
        self.assertGreaterEqual(ev['leg'], 1.5); self.assertTrue(ev['vwap_cross']); self.assertTrue(ev['would_allow'])
        self.assertFalse(E.reversal_eval('CALL', rows, now)['would_allow'])   # a CALL needs the close ABOVE vwap after a down leg

    def test_reversal_needs_leg_and_vwap_cross(self):
        flat = [100.0 + (0.02 if i % 2 else 0.0) for i in range(40)]
        b = mk(flat, at(9, 30)); now = at(9, 30) + 60 * len(b) + 5
        self.assertFalse(E.reversal_eval('PUT', E.session_rows(b, now), now)['would_allow'])
        self.assertFalse(E.reversal_eval('PUT', [], now)['would_allow'])

    def test_quality_bar(self):
        rows = [{'ts': 0, 'close': 100.30, 'vw': 100.00}]; n = at(11, 0)
        loss = lambda m, g=-20.0: {'exit_time': n - m * 60, 'gross': g, 'reason': 'AI structure stop invalidated'}
        e = E.quality_eval('CALL', [loss(20), loss(5)], rows, n); self.assertTrue(e['applies']); self.assertFalse(e['would_block'])   # +0.30 >= 0.20
        rows[0]['close'] = 100.10
        e = E.quality_eval('CALL', [loss(20), loss(5)], rows, n); self.assertTrue(e['would_block'])
        e = E.quality_eval('PUT', [loss(20), loss(5)], rows, n); self.assertTrue(e['would_block'])   # put: close ABOVE vwap is the wrong side
        self.assertFalse(E.quality_eval('CALL', [loss(40), loss(5)], rows, n)['applies'])             # older loss 40 min ago
        self.assertFalse(E.quality_eval('CALL', [loss(20, 5.0), loss(5)], rows, n)['applies'])        # one was a winner
        self.assertFalse(E.quality_eval('CALL', [loss(5)], rows, n)['applies'])

    def test_reentry(self):
        n = at(10, 50)
        p = {'exit_time': n - 120, 'gross': -15.0, 'reason': 'AI structure stop invalidated', 'side': 'CALL', 'entry_spy': 725.70}
        self.assertTrue(E.reentry_eval('CALL', [p], 725.65, n)['would_block'])
        e = E.reentry_eval('CALL', [p], 725.80, n); self.assertTrue(e['applies'] and e['cleared'] and not e['would_block'])
        self.assertFalse(E.reentry_eval('PUT', [p], 725.0, n)['applies'])                       # other side
        self.assertFalse(E.reentry_eval('CALL', [dict(p, reason='Trail +20/15: bid ...')], 725.0, n)['applies'])
        self.assertTrue(E.reentry_eval('CALL', [dict(p, reason='AI exit: Local EXIT + reversal: x')], 725.0, n)['applies'])
        self.assertFalse(E.reentry_eval('CALL', [dict(p, exit_time=n - 2400)], 725.0, n)['applies'])
        pu = dict(p, side='PUT', entry_spy=724.80)
        self.assertTrue(E.reentry_eval('PUT', [pu], 724.85, n)['would_block']); self.assertFalse(E.reentry_eval('PUT', [pu], 724.70, n)['would_block'])


class Logging(unittest.TestCase):
    def rows(self, d, kind):
        out = []
        for p in glob.glob(os.path.join(d, 'webull_v12_data', '%s-shadow-*.jsonl' % kind)):
            with open(p, encoding='utf-8') as fh: out += [json.loads(x) for x in fh]
        return out

    def make(self, d, bars_, spy=None, options=None):
        os.makedirs(os.path.join(d, 'webull_v12_data'), exist_ok=True)
        return E.EntryQShadow(d, market={'bars': bars_, 'spy': spy, 'options': options or {}}, engine=Strict(), clock=lambda: at(10, 0))

    def test_chop_block_row_has_changed_allow(self):
        with tempfile.TemporaryDirectory() as d:
            b = mk(UP_THEN_DOWN, at(9, 30)); t = at(9, 30) + 60 * len(b) + 3
            sh = self.make(d, b, options={'SPY261209P00725000': {'bid': 2.5, 'ask': 2.52}})
            sh.observe({'event': 'chop_day_break', 'time': t, 'side': 'PUT', 'symbol': 'SPY261209P00725000', 'block': True, 'snapshot_id': 's1', 'stop_spy': 725.3, 'day_type': 'chop'})
            sh.observe({'event': 'chop_day_break', 'time': t + 1, 'side': 'PUT', 'symbol': 'SPY261209P00725000', 'block': False})
            r = self.rows(d, 'chopreversal'); self.assertEqual(len(r), 1)
            self.assertEqual(r[0]['event'], 'chopreversal_eval'); self.assertEqual(r[0]['changed'], 'allow'); self.assertEqual(r[0]['time'], t)
            self.assertEqual((r[0]['option_ask'], r[0]['stop_spy']), (2.52, 725.3))

    def test_buy_sell_sequence_quality_and_reentry(self):
        with tempfile.TemporaryDirectory() as d:
            b = mk([100.0] * 40, at(9, 30)); spy = {'bid': 100.04, 'ask': 100.06}
            mkt = {'bars': b, 'spy': spy, 'options': {}}
            os.makedirs(os.path.join(d, 'webull_v12_data'))
            sh = E.EntryQShadow(d, market=mkt, engine=Strict(), clock=lambda: at(10, 0))
            t0 = at(10, 10)
            for i, (g, rs, side) in enumerate([(-20.0, 'AI structure stop invalidated', 'CALL'), (-15.0, 'AI structure stop invalidated', 'CALL')]):
                tb = t0 + i * 300
                sh.observe({'event': 'buy', 'time': tb, 'buy_id': 'B%d' % i, 'symbol': 'SPY261209C00100000', 'side': side, 'entry': 2.0})
                sh.observe({'event': 'sell', 'time': tb + 60, 'exit_time': tb + 60, 'buy_id': 'B%d' % i, 'symbol': 'SPY261209C00100000', 'side': side, 'gross': g, 'reason': rs})
            tb = t0 + 700; mkt['spy'] = {'bid': 99.90, 'ask': 99.92}
            sh.observe({'event': 'buy', 'time': tb, 'buy_id': 'B2', 'symbol': 'SPY261209C00100000', 'side': 'CALL', 'entry': 2.0})
            sh.observe({'event': 'sell', 'time': tb + 60, 'exit_time': tb + 60, 'buy_id': 'B2', 'symbol': 'SPY261209C00100000', 'side': 'CALL', 'gross': -10.0, 'reason': 'x'})
            qb = {r['buy_id']: r for r in self.rows(d, 'qualitybar') if r['event'] == 'qualitybar_compare'}
            re_ = {r['buy_id']: r for r in self.rows(d, 'reentry') if r['event'] == 'reentry_compare'}
            self.assertFalse(qb['B0']['would_block']); self.assertFalse(qb['B1']['would_block'])
            self.assertTrue(qb['B2']['would_block']); self.assertEqual((qb['B2']['real_pl'], qb['B2']['shadow_pl'], qb['B2']['delta_vs_live']), (-10.0, 0.0, 10.0))
            self.assertTrue(re_['B1']['applies'] is True)            # B1 followed B0's structure stop on the same side
            self.assertTrue(re_['B2']['would_block'])                # SPY 99.91 did not clear B1's entry 100.05

    def test_quote_age_probe_and_result(self):
        with tempfile.TemporaryDirectory() as d:
            t = at(12, 55, 8)
            opts = {'SPY261209P00723000': {'bid': 2.73, 'ask': 2.74, 'ts': t - 3.2, 'received': t - 2.5, 'delay': 0.0}}
            sh = self.make(d, [], spy={'bid': 722.6, 'ask': 722.62, 'ts': t - 0.4, 'received': t - 0.3}, options=opts)
            sh.observe({'event': 'order_intent', 'time': t - 0.1, 'kind': 'buy', 'id': 'sdX', 'symbol': 'SPY261209P00723000', 'limit': 2.75})
            sh.probe_transmit({'op': 'place', 'kind': 'buy', 'id': 'sdX', 'lane': '0DTE'}, t, sh.market)
            self.assertEqual(self.rows(d, 'quoteage'), [])           # the probe does no file I/O; the next observe() writes it
            sh.observe({'event': 'broker_result', 'time': t + 0.03, 'op': 'place', 'id': 'sdX', 'ok': False, 'skipped': True, 'transmitted_at': None,
                        'error': 'Command not transmitted: Option quote older than 3 seconds or invalid'})
            r = {x['event']: x for x in self.rows(d, 'quoteage')}
            self.assertAlmostEqual(r['quoteage_probe']['option_ts_age'], 3.2, 2); self.assertFalse(r['quoteage_probe']['passes_3s_rule'])
            self.assertEqual(r['quoteage_probe']['age_bucket'], '3-4'); self.assertEqual(r['quoteage_probe']['limit'], 2.75)
            self.assertTrue(r['quoteage_result']['skipped']); self.assertFalse(r['quoteage_result']['sent'])
            # sells and non-buy commands are not probed
            sh.probe_transmit({'op': 'place', 'kind': 'sell', 'id': 'sdY'}, t, sh.market); sh.probe_transmit({'op': 'cancel', 'kind': 'buy', 'id': 'sdX'}, t, sh.market)
            self.assertEqual(sh.pending_rows, [])

    def test_garbage_never_raises(self):
        sh = E.EntryQShadow('/does/not/exist', market={'bars': None, 'spy': None, 'options': None}, engine=Strict(), clock=lambda: at(13, 0))
        for row in (None, 1, {}, {'event': 'buy'}, {'event': 'buy', 'buy_id': 'x', 'side': 'PUT'}, {'event': 'sell', 'buy_id': 'x'}, {'event': 'chop_day_break', 'block': True},
                    {'event': 'order_intent', 'kind': 'buy'}, {'event': 'broker_result', 'id': 1}):
            self.assertIsNone(sh.observe(row))
        for c in (None, {}, {'kind': 'buy', 'op': 'place'}, {'kind': 'buy', 'op': 'place', 'id': 'zz'}):
            self.assertIsNone(sh.probe_transmit(c, at(13, 0), None))


class Contract(unittest.TestCase):
    def test_module_has_no_order_or_engine_path(self):
        tree = ast.parse((HERE / 'v12_entryq_shadow.py').read_text(encoding='utf-8'))
        mods = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import): mods |= {a.name for a in n.names}
            elif isinstance(n, ast.ImportFrom): mods.add(n.module)
        self.assertTrue(mods <= {'sys', 'v12_fixed_flags', 'datetime', 'json', 'os', 'threading', 'time', 'v11_rules', 'v12_local_rules'}, mods)
        names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertFalse(names & {'send_order', 'place', 'cancel', 'make_packet', 'event', 'scheduler', 's', 'worker', 'dispatch'}, names)

    def test_trader_wiring_wrapped_and_read_only(self):
        src = (HERE / 'SPY_V12_TRADER.py').read_text(encoding='utf-8'); lines = src.splitlines()
        for pat in (r'\bentryq\.observe\(', r'\bentryq\.probe_transmit\('):
            hits = [i for i, l in enumerate(lines) if re.search(pat, l)]
            self.assertEqual(len(hits), 1, pat)
            self.assertTrue(lines[hits[0]].lstrip().startswith('try:') and lines[hits[0] + 1].lstrip().startswith('except Exception'))
        i = [k for k, l in enumerate(lines) if 'entryq.probe_transmit(' in l][0]
        j = [k for k, l in enumerate(lines) if 'validate_transmission(engine, command' in l][0]
        self.assertEqual(j, i + 2)   # probe runs immediately before the live validation and cannot change it
        self.assertIn('entryq = None', src)


if __name__ == '__main__':
    unittest.main()
