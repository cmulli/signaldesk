"""FAST day tag SHADOW (2026-12-08 evening, log only): v12_fasttag_shadow.py."""
import ast, copy, datetime as dt, json, os, re, tempfile, unittest
from pathlib import Path
import v12_fasttag_shadow as F
import v12_local_rules as lr
from v11_rules import ET
HERE = Path(__file__).resolve().parent
DAY = (2026, 12, 8)
def at(h, m, s=0): return dt.datetime(*DAY, h, m, s, tzinfo=ET).timestamp()


def bars(spec, n=120, base=722.0, start=(9, 30)):
    """spec: {minute index: (high, low, close)}; other minutes flat at base."""
    out = []
    for i in range(n):
        h, m = divmod(start[0] * 60 + start[1] + i, 60)
        hi, lo, c = spec.get(i, (base + 0.02, base - 0.02, base))
        out.append({'ts': at(h, m), 'open': base if i == 0 else out[-1]['close'], 'high': hi, 'low': lo, 'close': c, 'volume': 1000.0})
    return out


def flow_line(t, spy, mid):
    k = round(spy)
    return {'event': 'option_flow', 'time': t, 'spy': spy, 'rows': [
        {'symbol': 'SPY261208C%08d' % (k * 1000), 'bid': mid - 0.01, 'ask': mid + 0.01},
        {'symbol': 'SPY261208P%08d' % (k * 1000), 'bid': mid - 0.01, 'ask': mid + 0.01}]}


def tags(trans): return [(F.hhmm(m), t) for m, t, _ in trans]


class Curve(unittest.TestCase):
    def test_monotone_and_knots(self):
        v = [F.curve(m) for m in range(0, 400)]
        self.assertTrue(all(b >= a for a, b in zip(v, v[1:])))
        self.assertAlmostEqual(F.curve(30), 0.90); self.assertAlmostEqual(F.curve(390), 1.53); self.assertAlmostEqual(F.curve(45), 0.99)


class Series(unittest.TestCase):
    EM = 4.0

    def test_quiet_open_is_chop_at_945_then_upgrades_the_minute_range_expands(self):
        b = bars({50: (725.5, 722.0, 725.4)})          # 10:20 bar breaks out: range 3.52 = 0.88 x EM vs ~1.02 x EM expected -> pace 0.86
        tag, det, tr, checks = F.series(b, self.EM)
        self.assertEqual(tags(tr)[0], ('09:45', 'chop'))
        self.assertIn(('10:21', 'normal'), tags(tr))   # upgraded on the first completed minute, not at the next 30-minute step
        self.assertEqual(F.series(b, self.EM, upto=600)[0], 'chop')

    def test_pending_before_945_without_premarket_call(self):
        b = bars({}, n=14)
        self.assertEqual(F.series(b, self.EM)[0], 'pending')

    def test_trend_when_ahead_of_pace_and_sticky_at_1_6_em(self):
        b = bars({5: (726.0, 722.0, 725.9), 6: (729.0, 725.9, 728.5)}, n=60)    # 7 pts = 1.75 x EM in 7 minutes
        tag, det, tr, checks = F.series(b, self.EM)
        self.assertEqual(tag, 'trend'); self.assertTrue(det['sticky'])
        self.assertEqual(tags(tr)[0], ('09:40', 'trend'))     # sticky trend is called at the 09:40 early check (before the 09:45 first check)

    def test_downgrade_needs_two_checks(self):
        b = bars({16: (724.0, 721.9, 722.0)}, n=200)          # 09:46 spike, then flat: pace decays over time
        tag, det, tr, checks = F.series(b, self.EM)
        downs = [(F.hhmm(m), t, w) for m, t, w in tr if w and w.startswith('downgrade')]
        self.assertTrue(downs)
        for at_, t, w in downs:
            self.assertIn('(2 checks)', w)

    def test_gap_day_early_normal_and_no_chop_before_1030(self):
        b = bars({}, n=90)
        pm = {'gap_day': True, 'gap_x_em': 1.3}
        tag, det, tr, checks = F.series(b, self.EM, pm)
        self.assertEqual(tags(tr)[0], ('09:35', 'normal'))
        self.assertEqual(F.series(b, self.EM, pm, upto=629)[0], 'normal')
        chops = [m for m, t, _ in tr if t == 'chop']
        self.assertTrue(chops and min(chops) >= 630, chops)     # flat tape: chop only from 10:30 on a gap day

    def test_bad_inputs(self):
        self.assertEqual(F.series([], 4.0)[0], 'pending'); self.assertEqual(F.series(bars({}), None)[0], 'pending')
        self.assertEqual(F.series(bars({}), -1)[0], 'pending')


class Premarket(unittest.TestCase):
    def test_features(self):
        pre = [{'ts': at(8, 0) + 60 * i, 'open': 720.0 + 0.1 * i, 'high': 720.1 + 0.1 * i, 'low': 719.9 + 0.1 * i, 'close': 720.0 + 0.1 * i, 'volume': 100} for i in range(10)]
        rows = bars({}, n=20, base=726.0)
        p = F.premarket(pre, 720.0, rows, 4.0)
        self.assertAlmostEqual(p['gap_x_em'], 1.5); self.assertTrue(p['gap_day'])
        self.assertAlmostEqual(p['pm_range_x_em'], (721.0 - 719.9) / 4.0, 3)
        self.assertAlmostEqual(p['hold_0945'], 0.0, 3)
        self.assertEqual(F.premarket(None, None, [], None), {'pm_bars': 0})


class Strict:
    def __setattr__(self, n, v): raise AssertionError('fast tag shadow wrote engine.%s' % n)
    def __getattr__(self, n): raise AssertionError('fast tag shadow touched engine.%s' % n)


class Logging(unittest.TestCase):
    def mk(self, d, b):
        os.makedirs(os.path.join(d, 'webull_v12_data'), exist_ok=True)
        with open(os.path.join(d, 'webull_v12_data', 'option-flow-2026-12-08.jsonl'), 'w') as f:
            for i in range(4): f.write(json.dumps(flow_line(at(9, 31, 10 + 10 * i), 722.0, 2.0)) + '\n')   # EM = $4.00
        mk = {'bars': b, 'ext_bars': {'pre': []}, 'm1_prior': [{'ts': at(9, 0) - 86400, 'close': 721.5}]}
        return F.FastTagShadow(d, market=mk, engine=Strict(), clock=lambda: at(10, 40))

    def rows(self, d):
        with open(os.path.join(d, 'webull_v12_data', 'fasttag-shadow-2026-12-08.jsonl'), encoding='utf-8') as fh:
            return [json.loads(x) for x in fh]

    def test_checks_eval_compare(self):
        with tempfile.TemporaryDirectory() as d:
            b = bars({30: (726.0, 722.0, 725.9)}, n=70)          # 10:00 breakout: 4 pts = 1.0 x EM -> fast normal at 10:39 (pace 0.89)
            sh = self.mk(d, b)
            for m in range(575, 641): sh.step(at(m // 60, m % 60, 2))
            sh.observe({'event': 'chop_day_break', 'time': at(10, 39, 5), 'side': 'PUT', 'symbol': 'SPY261208P00724000', 'snapshot_id': 'S1',
                        'block': True, 'day_type': 'chop', 'break_hold': False})
            sh.observe({'event': 'buy', 'time': at(10, 39, 9), 'buy_id': 'B1', 'ai_snapshot_id': 'S1', 'symbol': 'SPY261208P00724000', 'side': 'PUT'})
            sh.observe({'event': 'sell', 'time': at(10, 50), 'buy_id': 'B1', 'symbol': 'SPY261208P00724000', 'side': 'PUT', 'gross': -12.0})
            rows = self.rows(d); kinds = [r['event'] for r in rows]
            self.assertEqual(kinds[0], 'fasttag_init'); self.assertEqual(kinds.count('fasttag_premarket'), 1)
            marks = [r['mark'] for r in rows if r['event'] == 'fasttag_check']
            self.assertEqual(marks, ['%02d:%02d' % divmod(m, 60) for m in range(575, 641, 5)])   # once per 5-minute mark
            pm = next(r for r in rows if r['event'] == 'fasttag_premarket')
            self.assertAlmostEqual(pm['gap_x_em'], 0.125)
            ev = next(r for r in rows if r['event'] == 'fasttag_eval')
            self.assertEqual((ev['fast_tag'], ev['shadow_block'], ev['changed']), ('normal', False, 'allow'))
            c = next(r for r in rows if r['event'] == 'fasttag_compare')
            self.assertEqual((c['would_block'], c['real_pl'], c['shadow_pl'], c['delta_vs_live']), (False, -12.0, -12.0, 0.0))
            self.assertTrue(any(r['event'] == 'fasttag_transition' for r in rows))

    def test_garbage_never_raises(self):
        sh = F.FastTagShadow('/does/not/exist', market={'bars': None, 'ext_bars': None}, engine=Strict(), clock=lambda: at(11, 0))
        for row in (None, 1, {}, {'event': 'chop_day_break'}, {'event': 'buy', 'buy_id': 'x'}, {'event': 'sell', 'buy_id': 'x'}):
            self.assertIsNone(sh.observe(row))
        self.assertIsNone(sh.step(at(11, 0))); self.assertIsNone(sh.step(None))
        sh2 = F.FastTagShadow('/does/not/exist', market=None, clock=lambda: at(11, 0)); self.assertIsNone(sh2.step(at(11, 5)))


class NeverChangesLive(unittest.TestCase):
    """Proof the shadow cannot move a live decision: the live chop filter / day state give identical answers with the shadow
    observing and stepping on every check, and the shadow never writes v12_local_rules state or the engine."""
    def test_live_decisions_identical(self):
        keep = (lr.EM_PROVIDER, lr.EM_DATA_DIR, dict(lr._EM), dict(lr._DAY_STATE))
        try:
            with tempfile.TemporaryDirectory() as d:
                lr.EM_DATA_DIR = d; lr.EM_PROVIDER = lambda day: {'em_pct': 0.554, 'em_dollars': 4.0}
                b = bars({30: (725.0, 722.0, 724.9), 75: (722.5, 719.0, 719.2)}, n=200)
                times = [at(10, 0, 5) + 300 * i for i in range(20)]
                def live_run():
                    lr._EM.update(day=None, em=None, next_try=0.0, fb_logged=False); out = []
                    for t in times:
                        for side in ('CALL', 'PUT'):
                            e = lr.chop_day_break_eval(side, b, None, t); out.append((e['block'], e['day_type'], e.get('upgraded')))
                    return out
                base = live_run()
                os.makedirs(os.path.join(d, 'webull_v12_data'))
                sh = F.FastTagShadow(d, market={'bars': b}, engine=Strict(), clock=lambda: times[0])
                lr._EM.update(day=None, em=None, next_try=0.0, fb_logged=False); with_shadow = []
                for t in times:
                    for side in ('CALL', 'PUT'):
                        b_copy = copy.deepcopy(b)
                        e = lr.chop_day_break_eval(side, b, None, t)
                        state = (dict(lr._EM), dict(lr._DAY_STATE))
                        sh.step(t); sh.observe(dict(e, event='chop_day_break', time=t, side=side))
                        self.assertEqual(state, (dict(lr._EM), dict(lr._DAY_STATE)))     # shadow wrote no live-rule state
                        self.assertEqual(b, b_copy)                                       # shadow did not mutate the bars
                        with_shadow.append((e['block'], e['day_type'], e.get('upgraded')))
                self.assertEqual(base, with_shadow)
        finally:
            lr.EM_PROVIDER, lr.EM_DATA_DIR = keep[:2]; lr._EM.clear(); lr._EM.update(keep[2]); lr._DAY_STATE.clear(); lr._DAY_STATE.update(keep[3])


class Contract(unittest.TestCase):
    def test_fixed_flags(self):
        self.assertFalse(F.LIVE_REACHABLE)
        self.assertEqual((F.CHOP_PACE, F.TREND_PACE, F.U, F.DOWN_CONFIRM, F.GAP_DAY_X, F.UP_MARGIN, F.TREND_NET), (0.70, 1.3, 1.6, 2, 1.0, 0.0, 0.0))
        self.assertEqual((F.START_MIN, F.EARLY_MINS, F.GAP_NO_CHOP_UNTIL), (585, (575, 580), 630))
        self.assertTrue(getattr(lr, 'SHADOW_FASTTAG_ENABLED', None) is True)
        self.assertEqual(F.identity()['live_reachable'], False)

    def test_module_has_no_order_or_engine_path(self):
        tree = ast.parse((HERE / 'v12_fasttag_shadow.py').read_text(encoding='utf-8'))
        mods = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import): mods |= {a.name for a in n.names}
            elif isinstance(n, ast.ImportFrom): mods.add(n.module)
        self.assertTrue(mods <= {'sys', 'v12_fixed_flags', 'datetime', 'json', 'os', 're', 'threading', 'time', 'v11_rules', 'v12_local_rules', 'v12_daytag_shadow'}, mods)
        names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertFalse(names & {'send_order', 'place', 'cancel', 'make_packet', 'scheduler', 's', 'engine', 'day_state_update', 'daytag_em'}, names)
        assigns = [n for n in ast.walk(tree) if isinstance(n, (ast.Assign, ast.AugAssign)) for t in (n.targets if isinstance(n, ast.Assign) else [n.target])
                   if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == 'lr']
        self.assertEqual(assigns, [])                                   # never assigns into v12_local_rules

    def test_trader_wiring_wrapped(self):
        src = (HERE / 'SPY_V12_TRADER.py').read_text(encoding='utf-8'); lines = src.splitlines()
        for pat in (r'\bfast_tag\.observe\(', r'\bfast_tag\.step\('):
            hits = [i for i, l in enumerate(lines) if re.search(pat, l)]
            self.assertEqual(len(hits), 1, pat)
            self.assertTrue(lines[hits[0]].lstrip().startswith('try:') and lines[hits[0] + 1].lstrip().startswith('except Exception'))
        self.assertIn('fast_tag = None', src)
        self.assertIn("'fasttag_shadow': v12_fasttag_shadow.identity() if fast_tag else", src)

    def test_trader_compiles(self):
        compile((HERE / 'SPY_V12_TRADER.py').read_text(encoding='utf-8'), 'SPY_V12_TRADER.py', 'exec')


class Summary(unittest.TestCase):
    def test_scorecard_section(self):
        import review_shadows_summary as S
        self.assertIn('fasttag', S.NAMES)
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'fasttag-shadow-2026-12-08.jsonl'), 'w') as f:
                for mark, tag, live, up in (('09:45', 'chop', 'unknown', False), ('09:50', 'normal', 'unknown', False), ('10:00', 'normal', 'chop', False),
                                            ('10:30', 'trend', 'chop', False), ('10:45', 'trend', 'trend', True)):
                    f.write(json.dumps({'event': 'fasttag_check', 'mark': mark, 'tag': tag, 'live_day_type': live, 'live_upgraded': up}) + '\n')
                f.write(json.dumps({'event': 'fasttag_eval', 'time': 1000.0, 'changed': 'allow'}) + '\n')
                f.write(json.dumps({'event': 'fasttag_compare', 'buy_id': 'B1', 'would_block': True, 'real_pl': -20.0, 'shadow_pl': 0.0, 'delta_vs_live': 20.0}) + '\n')
            with open(os.path.join(d, 'chop-block-pricing-2026-12-08.jsonl'), 'w') as f:
                f.write(json.dumps({'type': 'setup', 'status': 'priced', 'block_ts': 1000.04, 'pretend_pnl': 115.0, 'symbol': 'X'}) + '\n')
            s = S.score_day('2026-12-08', d)['fasttag']
            self.assertEqual((s['allowed'], s['delta'], s['blocked']), (1, 135.0, 1))
            tm = s['timing']
            self.assertEqual((tm['fast_first_trend'], tm['live_first_trend'], tm['trend_minutes_earlier']), ('10:30', '10:45', 15))
            self.assertEqual((tm['fast_unblocked'], tm['live_unblocked'], tm['unblock_minutes_earlier']), ('09:50', '10:45', 55))


if __name__ == '__main__':
    unittest.main()
