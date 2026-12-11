"""Shipped strategy flags cannot be turned on or off (package 2026-12-10)."""
import unittest
import v12_ai_provider as P
import v12_local_rules as LR
import v12_local_ai as LA
import v12_triggers as T
import v12_early_trigger_shadow as E
import v12_review_shadows as R
import v12_tightrange_shadow as TR
import v12_gex_shadow as GX
import v12_option_flow_log as OF
import v12_wallbounce_shadow as WB
import v12_alttrail_shadow as AT
import v12_daytag_shadow as DT
import v12_fasttag_shadow as FT
import v12_entryq_shadow as EQ
import v11_account as A
import v11_protection as PR
import v12_option_watch as W

SHIPPED = {'CHOP_GUARD_ENABLED': False, 'PROFIT_LOCK_ENABLED': True, 'OPTION_TRAIL_ENABLED': True, 'REVERSAL_EXIT_ENABLED': False, 'AI_EXIT_EVIDENCE_ENABLED': True, 'AI_FAST_REVIEWS_ENABLED': True, 'AI_FLAT_MONITOR_ENABLED': False, 'AI_REASK_AFTER_MISS_ENABLED': False, 'AI_BAR_SETTLE_DELAY_ENABLED': True, 'AI_BAR_SETTLE_EARLY_WAKE_ENABLED': True, 'ENTRY_ZONE_TOLERANCE_ENABLED': True, 'DAY_LOCK_ENABLED': True, 'DAY_LOCK_ENFORCE': False, 'CHOP_DAY_BREAK_ENABLED': True, 'DAILY_SAFETY_CAP_ENABLED': False, 'DAY_TREND_UPGRADE_ENABLED': True, 'COUNTER_TREND_GUARD_ENABLED': True, 'FILL_FIX_LIVE_ENABLED': True, 'FILL_FIX_SHADOW_ENABLED': True, 'SHADOW_EARLY_TRIGGER_ENABLED': True, 'SHADOW_TREND_STOP_ENABLED': False, 'SHADOW_QUIET_TAPE_ENABLED': False, 'SHADOW_SPY_TRAIL_ENABLED': True, 'SHADOW_CLOSE_TRAIL_ENABLED': True, 'SHADOW_TIGHT_RANGE_ENABLED': True, 'CHASE15_FILTER_ENABLED': True, 'CHASE15_PULLBACK_EXEMPT_ENABLED': True, 'DAYTAG_EM_LIVE': True, 'SHADOW_FASTTAG_ENABLED': True, 'SHADOW_ENTRYQ_ENABLED': True}


class FixedFlags(unittest.TestCase):
    def test_cloud_ai_cannot_be_enabled(self):
        self.assertFalse(P.cloud_allowed())
        P.CLOUD_AI_ENABLED = True
        P.AI_PROVIDER = 'cloud'
        P.LOCAL_DECISIONS_ENABLED = False
        self.assertFalse(P.CLOUD_AI_ENABLED)
        self.assertEqual(P.AI_PROVIDER, 'local')
        self.assertTrue(P.LOCAL_DECISIONS_ENABLED)
        self.assertFalse(P.cloud_allowed())

    def test_every_local_rules_flag_is_fixed(self):
        for name, value in SHIPPED.items():
            setattr(LR, name, not value)
            self.assertIs(getattr(LR, name), value, name)

    def test_shadows_stay_log_only(self):
        for mod in (E, R, TR, GX, OF, WB, AT, DT, FT, EQ):
            mod.LIVE_REACHABLE = True
            self.assertFalse(mod.LIVE_REACHABLE)

    def test_other_shipped_flags(self):
        A.DAILY_PROFIT_LOCK_ENABLED = True
        PR.BROKER_STOPS_ENABLED = True
        W.WIDE_ENABLED = False
        LA.BREAKOUT_STANDDOWN = False
        T.CHOP_SKIP = False
        self.assertFalse(A.DAILY_PROFIT_LOCK_ENABLED)
        self.assertFalse(PR.BROKER_STOPS_ENABLED)
        self.assertTrue(W.WIDE_ENABLED)
        self.assertTrue(LA.BREAKOUT_STANDDOWN)
        self.assertTrue(T.CHOP_SKIP)


if __name__ == '__main__':
    unittest.main()
