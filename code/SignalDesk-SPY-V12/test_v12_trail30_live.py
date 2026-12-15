"""2026-12-16 TRAIL 30/15 LIVE (v12_local_rules.TRAIL30_LIVE / OPTION_TRAIL_ARM; Cole OK Tue Dec 15 6:19 PM ET).
The live option trail must now be exactly the scored log-only trail30 shadow (v12_alttrail_shadow): arm +30%, 15% giveback,
profit lock unchanged at +40% / 35%. Prices below are the real Dec 15 trades as the trail30 shadow logged them."""
import itertools, pathlib, unittest
import v12_local_rules as LR
import v12_alttrail_shadow as AT


def P(entry, peak): return {'entry': entry, 'peak_bid': peak}
def live_sell(entry, peak, bid): return LR.profit_lock_reason(P(entry, peak), bid) or LR.option_trail_reason(P(entry, peak), bid)


class Trail30Live(unittest.TestCase):
    def test_flags(self):
        self.assertIs(LR.TRAIL30_LIVE, True)
        self.assertEqual((LR.OPTION_TRAIL_ENABLED, LR.OPTION_TRAIL_ARM, LR.OPTION_TRAIL_GIVEBACK), (True, 0.30, 0.15))
        self.assertEqual((LR.PROFIT_LOCK_ENABLED, LR.PROFIT_LOCK_ACTIVATE, LR.PROFIT_LOCK_GIVEBACK), (True, 0.40, 0.35))
        self.assertEqual(LR.public_exit_rules()['option_trail_arm'], 0.30)

    def test_off_switch_restores_old_arm(self):
        src = pathlib.Path(LR.__file__).read_text(encoding='utf-8')
        self.assertEqual(src.count('OPTION_TRAIL_ARM = 0.30 if TRAIL30_LIVE else 0.20'), 1)

    def test_live_equals_shadow_rule(self):
        self.assertEqual(AT.TRAIL30, (LR.OPTION_TRAIL_ARM, LR.OPTION_TRAIL_GIVEBACK))
        cfg = AT.config()
        self.assertEqual((cfg['live_arm'], cfg['live_give'], cfg['lock_arm'], cfg['lock_give']), (0.30, 0.15, 0.40, 0.35))
        self.assertIs(AT.trail_params('trail30', 2.0, cfg)[2], False)     # the shadow now reads 'same as live'

    def test_grid_live_sells_exactly_when_shadow_sells(self):
        cfg = AT.config(); n = 0
        for entry in (0.80, 1.14, 1.47, 1.91, 2.25, 2.57, 3.10):
            for pk, bk in itertools.product(range(100, 181, 1), range(40, 181, 1)):
                peak = round(entry * pk / 100, 2); bid = round(entry * bk / 100, 2)
                if bid > peak: continue
                shadow = AT.trail_or_lock(entry, peak, bid, AT.TRAIL30[0], AT.TRAIL30[1], cfg)
                self.assertEqual(bool(live_sell(entry, peak, bid)), bool(shadow), (entry, peak, bid)); n += 1
        self.assertGreater(n, 40000)

    def test_peak_between_20_and_30_no_longer_trails(self):
        # Dec 15 09:47 put: entry 2.25, peak 2.77 (+23%); the old live trail sold at bid 2.32
        self.assertEqual(live_sell(2.25, 2.77, 2.32), '')
        # 09:54 put: entry 2.57, peak 3.23 (+26%) when the old trail sold at 2.73
        self.assertEqual(live_sell(2.57, 3.23, 2.73), '')
        # 11:35 put: entry 1.91, peak 2.45 (+28%), old trail sold at 2.08
        self.assertEqual(live_sell(1.91, 2.45, 2.08), '')
        # 12:15 put: entry 1.47, peak 1.77 (+20%), old trail sold at 1.50
        self.assertEqual(live_sell(1.47, 1.77, 1.50), '')
        # +29.9% peak and a deep giveback: still no trail
        self.assertEqual(LR.option_trail_reason(P(2.00, 2.598), 2.10), '')

    def test_reaching_30_trails_on_15_giveback(self):
        r = live_sell(2.57, 3.55, 2.98)          # 09:54 put, shadow sold 10:00:44 at bid 2.98
        self.assertTrue(r.startswith('Trail +30/15'), r)
        self.assertEqual(live_sell(2.57, 3.55, 3.02), '')          # 3.55 x 0.85 = 3.0175
        self.assertTrue(live_sell(2.37, 3.15, 2.58).startswith('Trail +30/15'))   # 10:12 put, same moment as live
        self.assertTrue(live_sell(1.47, 1.95, 1.65).startswith('Trail +30/15'))   # 12:15 put, shadow 12:43:44
        self.assertTrue(LR.option_trail_reason(P(2.00, 2.60), 2.21).startswith('Trail +30/15'))   # exactly +30%, exactly 15% off

    def test_profit_lock_unchanged(self):
        self.assertEqual(LR.profit_lock_reason(P(2.00, 2.79), 2.20), '')        # +39.5%: lock not armed
        self.assertTrue(LR.profit_lock_reason(P(2.00, 3.00), 2.65).startswith('Profit lock'))   # floor 3.00 - 0.35 x 1.00
        self.assertEqual(LR.profit_lock_reason(P(2.00, 3.00), 2.66), '')


if __name__ == '__main__':
    unittest.main()
