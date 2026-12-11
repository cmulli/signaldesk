import unittest
import v12_local_rules as LR
NOW = 1_800_000_000.0
def mk(closes, now=NOW):
    n = len(closes)
    return [{'ts': now - 60 * (n - i), 'close': c, 'high': c, 'low': c} for i, c in enumerate(closes)]
def series(c15, last, mid=700.5, n=17):
    """n completed bars; the bar 15 before the last (prior[-16]) closes at c15."""
    return mk([mid] * (n - 16) + [c15] + [mid] * 14 + [last])
class Chase15(unittest.TestCase):
    def test_call_blocks(self):
        e = LR.chase15_eval('CALL', series(700.0, 702.5), NOW)
        self.assertTrue(e['block']); self.assertAlmostEqual(e['mom15'], 2.5)
    def test_call_no_block_below(self):
        self.assertFalse(LR.chase15_eval('CALL', series(700.0, 701.99), NOW)['block'])
    def test_put_blocks(self):
        e = LR.chase15_eval('PUT', series(700.0, 697.5), NOW)
        self.assertTrue(e['block']); self.assertAlmostEqual(e['mom15'], 2.5)
    def test_wrong_direction_never_blocks(self):
        self.assertFalse(LR.chase15_eval('PUT', series(700.0, 703.0), NOW)['block'])
        self.assertFalse(LR.chase15_eval('CALL', series(700.0, 697.0), NOW)['block'])
    def test_threshold_edge(self):
        self.assertTrue(LR.chase15_eval('CALL', series(700.0, 702.0), NOW)['block'])
        self.assertTrue(LR.chase15_eval('PUT', series(700.0, 698.0), NOW)['block'])
        self.assertTrue(LR.chase15_eval('CALL', series(700.10, 702.10), NOW)['block'])
        self.assertFalse(LR.chase15_eval('PUT', series(700.0, 698.01), NOW)['block'])
    def test_too_few_bars_fails_open(self):
        e = LR.chase15_eval('CALL', series(700.0, 710.0)[1:], NOW)  # 16 bars
        self.assertFalse(e['block']); self.assertIsNone(e['mom15'])
        self.assertFalse(LR.chase15_eval('CALL', series(700.0, 710.0)[2:], NOW)['block'])
        self.assertFalse(LR.chase15_eval('CALL', [], NOW)['block'])
        self.assertFalse(LR.chase15_eval('CALL', None, NOW)['block'])
    def test_exactly_17_bars_evaluates(self):
        self.assertTrue(LR.chase15_eval('CALL', series(700.0, 703.0, n=17), NOW)['block'])
        self.assertTrue(LR.chase15_eval('CALL', series(700.0, 703.0, n=40), NOW)['block'])
    def test_incomplete_bar_ignored(self):
        b = series(700.0, 701.0) + [{'ts': NOW - 30, 'close': 710.0}]
        self.assertFalse(LR.chase15_eval('CALL', b, NOW)['block'])
    def test_flag_off_logs_would_block_only(self):
        LR.CHASE15_FILTER_ENABLED = False
        try:
            e = LR.chase15_eval('CALL', series(700.0, 703.0), NOW)
            self.assertFalse(e['block']); self.assertTrue(e['would_block']); self.assertEqual(LR.chase15_reason(e), '')
        finally:
            LR.CHASE15_FILTER_ENABLED = True
    def test_bad_side_and_reason(self):
        self.assertFalse(LR.chase15_eval(None, series(700.0, 703.0), NOW)['block'])
        self.assertIn('Chase filter', LR.chase15_reason(LR.chase15_eval('CALL', series(700.0, 703.0), NOW)))
    def test_public_flags(self):
        p = LR.public_entry_filters(); self.assertTrue(p['chase15_filter_enabled']); self.assertEqual(p['chase15_points'], 2.0)

class Chase15Pullback(unittest.TestCase):
    def runner(self, last, n=17):
        # bars climb 700 -> 706, then the last completed close is `last`
        return mk([700.0] * (n - 16) + [700.0 + 6 * i / 14 for i in range(15)] + [last])
    def test_six_point_run_one_point_pullback_allowed(self):
        e = LR.chase15_eval('CALL', self.runner(705.0), NOW, spy_mid=705.0)
        self.assertGreaterEqual(e['mom15'], 2.0); self.assertTrue(e['exempt_pullback'])
        self.assertFalse(e['block']); self.assertFalse(e['would_block']); self.assertAlmostEqual(e['pullback'], 1.0)
    def test_still_running_at_the_high_is_blocked(self):
        e = LR.chase15_eval('CALL', self.runner(706.0), NOW, spy_mid=706.0)
        self.assertTrue(e['block']); self.assertFalse(e['exempt_pullback'])
    def test_pullback_edge_half_point(self):
        self.assertFalse(LR.chase15_eval('CALL', self.runner(706.0), NOW, spy_mid=705.5)['block'])
        self.assertTrue(LR.chase15_eval('CALL', self.runner(706.0), NOW, spy_mid=705.51)['block'])
    def test_put_runner_pullback_allowed_and_blocked(self):
        b = mk([700.0] + [700.0 - 6 * i / 14 for i in range(1, 15)] + [694.0, 694.0])
        b = mk([700.0] * 1 + [700.0] + [700.0 - 6 * i / 14 for i in range(15)] + [694.0])[-17:]
        # 15-bar low is 694; price 694.9 = 0.9 off the low -> allowed; price 694.2 -> blocked
        self.assertTrue(LR.chase15_eval('PUT', b, NOW, spy_mid=694.2)['block'])
        e = LR.chase15_eval('PUT', b, NOW, spy_mid=694.9)
        self.assertFalse(e['block']); self.assertTrue(e['exempt_pullback'])
    def test_exemption_flag_off_restores_block(self):
        LR.CHASE15_PULLBACK_EXEMPT_ENABLED = False
        try:
            self.assertTrue(LR.chase15_eval('CALL', self.runner(705.0), NOW, spy_mid=705.0)['block'])
        finally:
            LR.CHASE15_PULLBACK_EXEMPT_ENABLED = True
    def test_no_spy_mid_uses_last_close_and_public_flag(self):
        self.assertFalse(LR.chase15_eval('CALL', self.runner(705.0), NOW)['block'])
        self.assertEqual(LR.public_entry_filters()['chase15_pullback_points'], 0.5)

class Chase15RipPullbackRip(unittest.TestCase):
    """Cole's scenario: SPY rips, 3-5 min pullback (>= 0.5 off the 15-bar high), then another 4-6 pt rip."""
    def bars(self):
        rip1 = [700.0 + 0.8 * i for i in range(1, 8)]                      # 700.8 .. 705.6 (rip, +5.6)
        pull = [705.0, 704.6, 704.9, 705.0]                                # 4-minute pullback, ~1 pt off the 705.6 high
        pre = [700.0] * 20
        return mk(pre + rip1 + pull)
    def test_entry_on_pullback_allowed(self):
        b = self.bars()
        e = LR.chase15_eval('CALL', b, NOW, spy_mid=704.9)
        self.assertGreaterEqual(e['mom15'], 2.0); self.assertTrue(e['exempt_pullback']); self.assertFalse(e['block'])
        self.assertGreaterEqual(e['pullback'], 0.5)
    def test_chasing_the_first_rip_still_blocked(self):
        b = self.bars()[:27]                                              # up to the top of the rip, no pullback yet
        e = LR.chase15_eval('CALL', b, NOW - 60 * 4, spy_mid=705.6)
        self.assertTrue(e['block'])
    def test_second_rip_after_pullback_entry_then_chase_blocked(self):
        b = self.bars() + mk([706.5, 708.5, 710.5, 711.0], NOW + 240)
        e_late = LR.chase15_eval('CALL', b, NOW + 240, spy_mid=711.0)   # now chasing the second leg at its high
        self.assertTrue(e_late['block'])
if __name__ == '__main__': unittest.main()

