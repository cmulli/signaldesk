"""HNI-36 fixes (2026-12-01): chop-day break-and-hold entry filter + daily safety cap. Entries only."""
import unittest
from unittest import mock
from datetime import datetime
from pathlib import Path
import v12_local_rules as LR
from v11_rules import ET

ROOT = Path(__file__).resolve().parent


def ts(h, m, day=(2026, 12, 2)):
    return datetime(*day, h, m, tzinfo=ET).timestamp()


def bars(closes, start=(9, 30), wiggle=0.05):
    out = []; t0 = ts(*start)
    for i, c in enumerate(closes):
        o = closes[i - 1] if i else c
        out.append({'ts': t0 + 60 * i, 'open': o, 'high': max(o, c) + wiggle, 'low': min(o, c) - wiggle, 'close': c, 'volume': 1000})
    return out


def chop_closes(n, base=700.0, amp=0.6):
    # first hour range ~1.3 pts on 700 (= 0.19% < 1.0%): a chop day
    return [base + (amp if (i // 3) % 2 else -amp) * ((i % 3) / 2) for i in range(n)]


class ChopDayMath(unittest.TestCase):
    def test_flags_live_by_default(self):
        self.assertTrue(LR.CHOP_DAY_BREAK_ENABLED); self.assertFalse(LR.DAILY_SAFETY_CAP_ENABLED)   # off per the owner
        self.assertEqual((LR.CHOP_DAY_H60_PCT, LR.CHOP_DAY_OR30_PCT, LR.CHOP_DAY_BREAK_BARS), (1.0, 0.6, 60))
        self.assertEqual((LR.DAILY_LOSS_CAP_DOLLARS, LR.DAILY_MAX_STRUCTURE_STOPS), (250.0, 5))
        f = LR.public_entry_filters(); self.assertTrue(f['chop_day_break_enabled']); self.assertFalse(f['daily_safety_cap_enabled'])

    def test_chop_day_mid_range_entry_blocked(self):
        b = bars(chop_closes(90)); now = b[-1]['ts'] + 65
        ev = LR.chop_day_break_eval('CALL', b, {'bid': 700, 'ask': 700.01}, now)
        self.assertEqual(ev['day_type'], 'chop'); self.assertFalse(ev['break_hold']); self.assertTrue(ev['block'])
        self.assertIn('Chop-day break filter', LR.chop_day_break_reason(ev))

    def test_chop_day_break_and_hold_allowed(self):
        c = chop_closes(89) + [702.5]; b = bars(c); now = b[-1]['ts'] + 65
        ev = LR.chop_day_break_eval('CALL', b, None, now)
        self.assertEqual(ev['day_type'], 'chop'); self.assertTrue(ev['break_hold']); self.assertFalse(ev['block'])
        self.assertTrue(LR.chop_day_break_eval('PUT', b, None, now)['block'])   # a put into an upside break is not a break-and-hold

    def test_trend_day_never_blocked(self):
        c = [700 + 0.15 * i for i in range(60)] + chop_closes(30, base=709)
        b = bars(c); now = b[-1]['ts'] + 65
        ev = LR.chop_day_break_eval('PUT', b, None, now)
        self.assertEqual(ev['day_type'], 'trend'); self.assertFalse(ev['block']); self.assertFalse(ev['would_block'])

    def test_before_ten_unknown(self):
        b = bars(chop_closes(20)); now = b[-1]['ts'] + 65
        ev = LR.chop_day_break_eval('CALL', b, None, now)
        self.assertEqual(ev['day_type'], 'unknown'); self.assertFalse(ev['block'])

    def test_provisional_or30_window(self):
        b = bars(chop_closes(40)); now = b[-1]['ts'] + 65   # ~10:10
        ev = LR.chop_day_break_eval('CALL', b, None, now)
        self.assertEqual(ev['basis'], '09:30-09:59'); self.assertTrue(ev['block'])

    def test_switch_cannot_be_turned_off(self):
        b = bars(chop_closes(90)); now = b[-1]['ts'] + 65
        with mock.patch.object(LR, 'CHOP_DAY_BREAK_ENABLED', False):   # ignored: fixed on
            ev = LR.chop_day_break_eval('CALL', b, None, now)
        self.assertTrue(LR.CHOP_DAY_BREAK_ENABLED)
        self.assertTrue(ev['would_block']); self.assertTrue(ev['block']); self.assertTrue(LR.chop_day_break_reason(ev))

    def test_shadow_fields_never_change_block(self):
        b = bars(chop_closes(90)); now = b[-1]['ts'] + 65
        ev = LR.chop_day_break_eval('CALL', b, None, now)
        self.assertIn('session_range_pct', ev); self.assertFalse(ev['shadow_upgrade_trend']); self.assertTrue(ev['block'])
        with mock.patch.object(LR, 'CHOP_DAY_SHADOW_UPGRADE_PCT', 0.0), mock.patch.object(LR, 'DAY_TREND_UPGRADE_ENABLED', False):
            ev2 = LR.chop_day_break_eval('CALL', b, None, now)   # HNI-45: live upgrade off -> shadow field still log-only
        self.assertTrue(ev2['shadow_upgrade_trend']); self.assertTrue(ev2['block'])

    def test_bad_data_fails_open(self):
        self.assertFalse(LR.chop_day_break_eval('CALL', None, None, ts(11, 0))['block'])
        self.assertFalse(LR.chop_day_break_eval('CALL', [{'ts': 'x'}], None, ts(11, 0))['block'])
        self.assertFalse(LR.chop_day_break_eval(None, bars(chop_closes(90)), None, ts(11, 0))['block'])


def tr(h, m, gross, reason='AI structure stop invalidated', day=(2026, 12, 2)):
    return {'exit_time': ts(h, m, day), 'gross': gross, 'reason': reason}


class SafetyCap(unittest.TestCase):
    def setUp(self):
        x = mock.patch.object(LR, 'DAILY_SAFETY_CAP_ENABLED', True); x.start(); self.addCleanup(x.stop)   # ignored: the cap is fixed off in paper

    def test_five_structure_losses_in_a_row(self):
        s = {'trades': [tr(10, i, -20) for i in range(4)]}
        self.assertEqual(LR.daily_safety_cap_block(s, ts(11, 0)), '')
        s['trades'].append(tr(10, 5, -20))
        self.assertFalse(LR.DAILY_SAFETY_CAP_ENABLED)
        self.assertEqual(LR.daily_safety_cap_block(s, ts(11, 0)), '')   # fixed off: never blocks

    def test_winner_resets_streak(self):
        s = {'trades': [tr(10, i, -10) for i in range(4)] + [tr(10, 5, 15, 'Trail +20/15')] + [tr(10, 6 + i, -10) for i in range(4)]}
        self.assertEqual(LR.daily_safety_cap_block(s, ts(11, 0)), '')

    def test_loss_cap(self):
        s = {'trades': [tr(10, 0, -130, 'Trail'), tr(10, 5, -125, 'estop')]}
        self.assertEqual(LR.daily_safety_cap_block(s, ts(11, 0)), '')   # fixed off: never blocks

    def test_yesterday_ignored_and_off_switch(self):
        s = {'trades': [tr(10, i, -60, day=(2026, 12, 1)) for i in range(6)]}
        self.assertEqual(LR.daily_safety_cap_block(s, ts(10, 0)), '')
        s = {'trades': [tr(10, i, -60) for i in range(6)]}
        with mock.patch.object(LR, 'DAILY_SAFETY_CAP_ENABLED', False):
            self.assertEqual(LR.daily_safety_cap_block(s, ts(11, 0)), '')


class InEngine(unittest.TestCase):
    def _run(self, cd=None, cap=''):
        from test_v11_ai import fixture, decision
        x = mock.patch.object(LR, 'AI_BAR_SETTLE_DELAY_ENABLED', False); x.start(); self.addCleanup(x.stop)
        e, w, t, s, q, c, events = fixture(); e.local_rules_active = True
        p = e.make_packet(t, s, q, c); self.assertIsNotNone(p)
        patches = [mock.patch.object(LR, 'daily_safety_cap_block', return_value=cap)]
        if cd is not None: patches.append(mock.patch.object(LR, 'chop_day_break_eval', return_value=cd))
        for x in patches: x.start(); self.addCleanup(x.stop)
        e.apply_decision({'snapshot_id': p['snapshot_id'], 'decision': decision(p)}, t + .1, s, q, c)
        return e, events

    def test_chop_block_refuses_and_logs(self):
        e, ev = self._run({'enabled': True, 'block': True, 'would_block': True, 'day_type': 'chop', 'why': 'chop day x'})
        self.assertIsNone(e.s['lanes']['0DTE']['pending'])
        rej = [x for x in ev if x.get('event') == 'ai_action_rejected']
        self.assertTrue(rej and 'Chop-day break filter' in rej[-1]['reason'])
        cd = [x for x in ev if x.get('event') == 'chop_day_break']; self.assertEqual(len(cd), 1); self.assertTrue(cd[0]['decisive'])

    def test_pass_lets_entry_through(self):
        e, ev = self._run({'enabled': True, 'block': False, 'would_block': False, 'day_type': 'trend', 'why': 'trend day'})
        self.assertIsNotNone(e.s['lanes']['0DTE']['pending'])

    def test_real_eval_on_fixture_does_not_raise(self):
        e, ev = self._run(None)
        self.assertTrue([x for x in ev if x.get('event') == 'chop_day_break'])

    def test_safety_cap_refuses(self):
        e, ev = self._run({'block': False}, cap='Daily safety cap: test')
        self.assertIsNone(e.s['lanes']['0DTE']['pending'])
        rej = [x for x in ev if x.get('event') == 'ai_action_rejected']
        self.assertTrue(rej and 'Daily safety cap' in rej[-1]['reason'])

    def test_only_in_enter_branch(self):
        src = (ROOT / 'v11_ai_engine.py').read_text(encoding='utf-8')
        for key in ('chop_day_break', 'daily_safety_cap'):
            idx = src.index(key); self.assertGreater(idx, src.index("elif action=='ENTER':")); self.assertLess(idx, src.index('def apply_management'))


if __name__ == '__main__':
    unittest.main()
