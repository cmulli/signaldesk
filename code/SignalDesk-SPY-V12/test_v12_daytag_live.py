"""Expected-move (EM) day tag LIVE (2026-12-08 evening). Switch v12_local_rules.DAYTAG_EM_LIVE; old 0.6% / 1.0% rule runs as a log-only shadow."""
import datetime as dt, glob, json, os, tempfile, unittest
import v12_local_rules as lr
import v12_daytag_shadow as DS
from v11_rules import ET


def ts(h, m, s=0, day=(2026, 12, 8)): return dt.datetime(*day, h, m, s, tzinfo=ET).timestamp()


def bars(spec, day=(2026, 12, 8)):
    """spec: {(h, m): (high, low)}; every other minute 09:30-10:59 is a flat 722.0 bar. 'now' must be after the last bar."""
    out = []
    for i in range(0, 90):
        h, m = divmod(570 + i, 60)
        hi, lo = spec.get((h, m), (722.0, 722.0))
        out.append({'ts': ts(h, m, 0, day), 'open': 722.0, 'high': hi, 'low': lo, 'close': 722.0, 'volume': 1000})
    return out


# Dec 8 profile: 09:30-09:59 range 3.75 pts (0.519%), 09:30-10:29 range 4.18 pts (0.579%), EM 0.59%
DEC8 = {(9, 35): (724.0, 722.0), (9, 45): (722.0, 720.25), (10, 10): (724.43, 722.0)}


class Base(unittest.TestCase):
    def setUp(self):
        self.keep = (lr.DAYTAG_EM_LIVE, lr.EM_PROVIDER, lr.EM_DATA_DIR, dict(lr._EM))
        self.tmp = tempfile.mkdtemp(); lr.EM_DATA_DIR = self.tmp
        lr.DAYTAG_EM_LIVE = True; lr.EM_PROVIDER = lambda day: {'em_pct': 0.59, 'em_dollars': 4.27}
        lr._EM.update(day=None, em=None, next_try=0.0, fb_logged=False)

    def tearDown(self):
        lr.DAYTAG_EM_LIVE, lr.EM_PROVIDER, lr.EM_DATA_DIR = self.keep[:3]
        lr._EM.clear(); lr._EM.update(self.keep[3])

    def ev(self, spec, h, m, s=5, side='CALL', day=(2026, 12, 8), rule=None):
        lr._EM.update(day=None, em=None, next_try=0.0, fb_logged=False)
        return lr.chop_day_break_eval(side, bars(spec, day), None, ts(h, m, s, day), _rule=rule)


class Live(Base):
    def test_default_switch_is_on(self):
        self.assertTrue(self.keep[0])

    def test_dec8_chop_until_1030_then_trend(self):
        for h, m in ((10, 0), (10, 15), (10, 29)):
            e = self.ev(DEC8, h, m)
            self.assertEqual((e['day_type'], e['tag_rule']), ('chop', 'em'), (h, m))
            self.assertAlmostEqual(e['limit_pct'], 0.59, 3)               # 10:00-10:29: 1.0 x EM
        e = self.ev(DEC8, 10, 30)
        self.assertEqual((e['day_type'], e['tag_rule'], e['basis']), ('trend', 'em', '09:30-10:29'))
        self.assertAlmostEqual(e['limit_pct'], 0.472, 3)                  # from 10:30: 0.8 x EM
        self.assertFalse(e['block'])

    def test_old_rule_shadow_beside_it(self):
        e = self.ev(DEC8, 10, 31)
        self.assertEqual(e['day_type'], 'trend')
        self.assertEqual(e['old_rule']['day_type'], 'chop'); self.assertEqual(e['old_rule']['limit_pct'], 1.0)
        self.assertTrue(e['old_rule']['would_block'])                      # old rule would have blocked the (non break-and-hold) CALL
        self.assertFalse(e['block'])                                       # live (EM) does not

    def test_before_1000_pending(self):
        e = self.ev(DEC8, 9, 59, 50)
        self.assertEqual(e['day_type'], 'unknown'); self.assertFalse(e['block'])

    def test_chop_blocks_non_breakout(self):
        e = self.ev({(9, 35): (722.5, 722.0), (9, 40): (722.0, 721.8)}, 10, 31)     # tiny range: chop even at 10:30
        self.assertEqual(e['day_type'], 'chop'); self.assertTrue(e['block']); self.assertTrue(e['would_block'])

    def test_upgrade_at_1_6x_em(self):
        # chop at 10:30 (range 0.40% < 0.472); then the session range widens to 0.97% (>= 1.6 x 0.59 = 0.944, but < old 1.0%)
        spec = {(9, 35): (723.5, 721.0), (10, 40): (728.0, 722.0)}
        e = self.ev(spec, 10, 35)
        self.assertEqual(e['day_type'], 'chop')
        e = self.ev(spec, 10, 45)
        self.assertEqual(e['day_type'], 'trend'); self.assertTrue(e['upgraded']); self.assertIn('x EM', e['upgrade_reason'])
        self.assertEqual(e['old_rule']['day_type'], 'chop')               # old needed 1.0%
        lr.DAYTAG_EM_LIVE = False                       # package 2026-12-08: the switch is fixed, a flip is ignored
        self.assertTrue(lr.DAYTAG_EM_LIVE)
        e = self.ev(spec, 10, 45, rule='old')           # the old rule still exists as the log-only side-by-side
        self.assertEqual(e['day_type'], 'chop'); self.assertFalse(e.get('upgraded'))

    def test_fallback_when_em_missing(self):
        lr.EM_PROVIDER = lambda day: None
        e = self.ev(DEC8, 10, 31)
        self.assertEqual(e['tag_rule'], 'fallback_0.6pct'); self.assertTrue(e['em_fallback'])
        self.assertEqual((e['day_type'], e['limit_pct']), ('chop', 1.0))   # exactly the old rule
        e = self.ev(DEC8, 10, 5)
        self.assertEqual((e['day_type'], e['limit_pct']), ('chop', 0.6))
        rows = [json.loads(x) for p in glob.glob(os.path.join(self.tmp, 'daytag-live-*.jsonl')) for x in open(p)]
        self.assertTrue(any(r['event'] == 'daytag_live_fallback' for r in rows))

    def test_em_logged_once_found(self):
        self.ev(DEC8, 10, 5)
        rows = [json.loads(x) for p in glob.glob(os.path.join(self.tmp, 'daytag-live-*.jsonl')) for x in open(p)]
        self.assertTrue(any(r['event'] == 'daytag_live_em' and r['em_pct'] == 0.59 for r in rows))

    def test_provider_error_never_raises(self):
        def boom(day): raise RuntimeError('x')
        lr.EM_PROVIDER = boom
        e = self.ev(DEC8, 10, 31)
        self.assertEqual(e['tag_rule'], 'fallback_0.6pct')


class SwitchOff(Base):
    def test_off_is_exactly_the_old_rule(self):
        lr.DAYTAG_EM_LIVE = False
        self.assertTrue(lr.DAYTAG_EM_LIVE)              # fixed ON in this package; the old rule is exercised as _rule='old'
        e = self.ev(DEC8, 10, 31, rule='old')           # EM is available but must be ignored
        self.assertEqual((e['day_type'], e['tag_rule'], e['limit_pct']), ('chop', 'old', 1.0))
        self.assertNotIn('old_rule', e); self.assertNotIn('em_pct', e); self.assertTrue(e['block'])
        e = self.ev(DEC8, 10, 5, rule='old')
        self.assertEqual((e['day_type'], e['limit_pct']), ('chop', 0.6))
        wide = {(9, 35): (726.0, 722.0)}                # 09:30-09:59 range 4.0 pts = 0.554% < 0.6 -> chop (old)
        self.assertEqual(self.ev(wide, 10, 5, rule='old')['day_type'], 'chop')
        wider = {(9, 35): (726.5, 722.0)}               # 4.5 pts = 0.623% >= 0.6 -> trend (old)
        self.assertEqual(self.ev(wider, 10, 5, rule='old')['day_type'], 'trend')
        lr.DAYTAG_EM_LIVE = True                        # EM: 0.623% vs 1.0 x 0.59 = 0.59 -> trend too; 0.554 < 0.59 chop
        self.assertEqual(self.ev(wider, 10, 5)['day_type'], 'trend'); self.assertEqual(self.ev(wide, 10, 5)['day_type'], 'chop')

    def test_off_never_reads_em(self):
        called = []
        lr.EM_PROVIDER = lambda day: called.append(day) or {'em_pct': 0.5}
        lr.DAYTAG_EM_LIVE = False
        self.ev(DEC8, 10, 31, rule='old')
        self.assertEqual(called, [])


class Wiring(Base):
    def test_day_state_and_display_use_live_tag(self):
        lr._DAY_STATE.clear(); lr._DAY_STATE.update({'day': None, 'day_type': None, 'trend_dir': None, 'upgraded': False, 'as_of': 0})
        b = bars(DEC8); now = ts(10, 31, 5)
        tr = lr.day_state_update(b, now)
        self.assertEqual((tr['day_type'], tr['tag_rule'], tr['old_day_type'], tr['em_pct']), ('trend', 'em', 'chop', 0.59))
        d = lr.chop_day_display(b, now)
        self.assertEqual((d['day_type'], d['label'], d['tag_rule'], d['em_pct']), ('trend', 'Day: Normal', 'em', 0.59))
        self.assertEqual(lr.day_state(now)['day_type'], 'trend')
        lr.DAYTAG_EM_LIVE = False                       # fixed in this package: flip ignored, display stays on the EM tag
        d = lr.chop_day_display(b, now)
        self.assertEqual((d['day_type'], d['label'], d['tag_rule']), ('trend', 'Day: Normal', 'em'))

    def test_public_filters_show_switch(self):
        f = lr.public_entry_filters(); self.assertTrue(f['daytag_em_live']); self.assertEqual(f['daytag_em_b'], 0.8)

    def test_real_em_from_option_flow_log(self):
        lr.EM_PROVIDER = None
        day = '2026-12-08'; t0 = ts(9, 32)
        rows = [{'event': 'option_flow', 'time': t0 + 30 * i, 'spy': 723.1, 'rows': [
            {'symbol': 'SPY261208C00723000', 'bid': 2.0, 'ask': 2.1}, {'symbol': 'SPY261208P00723000', 'bid': 2.1, 'ask': 2.2}]} for i in range(4)]
        with open(os.path.join(self.tmp, 'option-flow-%s.jsonl' % day), 'w') as f:
            for r in rows: f.write(json.dumps(r) + '\n')
        e = self.ev(DEC8, 10, 31)
        self.assertEqual(e['tag_rule'], 'em'); self.assertAlmostEqual(e['em_dollars'], 4.2, 2); self.assertAlmostEqual(e['em_pct'], 0.581, 3)

    def test_trader_imports_and_wiring(self):
        from pathlib import Path
        here = Path(__file__).resolve().parent
        src = (here / 'v12_local_rules.py').read_text(encoding='utf-8')
        self.assertIn('DAYTAG_EM_LIVE = True', src)
        eng = (here / 'v11_ai_engine.py').read_text(encoding='utf-8')
        self.assertIn('chop_day_break_eval(', eng)           # the engine's chop filter and day-state both go through the one function
        self.assertIn('day_state_update(', eng)


class OldTagShadow(unittest.TestCase):
    def test_logs_old_rule_and_scores_in_dollars(self):
        d = tempfile.mkdtemp(); os.makedirs(os.path.join(d, 'webull_v12_data'))
        sh = DS.DayTagShadow(d, market={'bars': []}, clock=lambda: ts(10, 31))
        def chk(tm, snap, live_block, old_block):
            sh.observe({'event': 'chop_day_break', 'time': tm, 'side': 'CALL', 'symbol': 'SPY261208C00724000', 'snapshot_id': snap,
                        'block': live_block, 'day_type': 'trend', 'tag_rule': 'em', 'em_pct': 0.59, 'break_hold': False,
                        'old_rule': {'day_type': 'chop', 'would_block': old_block}})
        # 1) live allowed, old would block, real trade taken (+$40): old shadow = $0 -> -40
        chk(ts(10, 40), 's1', False, True)
        sh.observe({'event': 'buy', 'time': ts(10, 40, 3), 'buy_id': 'B1', 'ai_snapshot_id': 's1', 'symbol': 'SPY261208C00724000'})
        sh.observe({'event': 'sell', 'time': ts(10, 50), 'buy_id': 'B1', 'symbol': 'SPY261208C00724000', 'side': 'CALL', 'gross': 40.0})
        # 2) live BLOCKED, old would allow: pretend P/L from chop-block-pricing counts for the old rule
        chk(ts(11, 0), 's2', True, False)
        # 3) both agree
        chk(ts(11, 10), 's3', True, True)
        sh.observe({'event': 'day_type_transition', 'time': ts(10, 30), 'day_type': 'trend', 'old_day_type': 'chop', 'tag_rule': 'em', 'em_pct': 0.59})
        fol = os.path.join(d, 'webull_v12_data')
        rows = [json.loads(x) for x in open(os.path.join(fol, 'oldtag-shadow-2026-12-08.jsonl'))]
        ev = [r for r in rows if r['event'] == 'oldtag_eval']
        self.assertEqual([r['changed'] for r in ev], ['block', 'allow', None])
        self.assertTrue(any(r['event'] == 'oldtag_transition' and r['to'] == 'chop' for r in rows))
        cmp_ = [r for r in rows if r['event'] == 'oldtag_compare']
        self.assertEqual((cmp_[0]['real_pl'], cmp_[0]['shadow_pl'], cmp_[0]['delta_vs_live']), (40.0, 0.0, -40.0))
        with open(os.path.join(fol, 'chop-block-pricing-2026-12-08.jsonl'), 'w') as f:
            f.write(json.dumps({'type': 'setup', 'status': 'priced', 'block_ts': ts(11, 0), 'block_time': '11:00:00', 'symbol': 'SPY261208C00724000', 'pretend_pnl': 25.0}) + '\n')
            f.write(json.dumps({'type': 'setup', 'status': 'priced', 'block_ts': ts(11, 10), 'block_time': '11:10:00', 'symbol': 'SPY261208C00724000', 'pretend_pnl': 99.0}) + '\n')
        import review_shadows_summary as S
        sc = S.score_day('2026-12-08', fol)['oldtag']
        self.assertEqual((sc['live'], sc['shadow'], sc['delta'], sc['blocked'], sc['allowed']), (40.0, 25.0, -15.0, 1, 1))
        self.assertIn('oldtag', S.NAMES)

    def test_no_old_rule_field_no_rows(self):
        d = tempfile.mkdtemp(); os.makedirs(os.path.join(d, 'webull_v12_data'))
        sh = DS.DayTagShadow(d, market={'bars': []}, clock=lambda: ts(10, 31))
        sh.observe({'event': 'chop_day_break', 'time': ts(10, 40), 'side': 'CALL', 'snapshot_id': 'x', 'block': False, 'day_type': 'trend'})
        self.assertFalse(glob.glob(os.path.join(d, 'webull_v12_data', 'oldtag-shadow-*.jsonl')))


if __name__ == '__main__':
    unittest.main()
