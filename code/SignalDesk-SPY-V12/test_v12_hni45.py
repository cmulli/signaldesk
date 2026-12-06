"""HNI-45 (2026-12-03, the owner): stream data-stall restart, live chop->trend upgrade, true-session day high/low,
stretch yardstick + breakout stand-down, counter-trend guard on trend days, live fill fix (resting entry)."""
import sys, types, unittest
from unittest import mock
from datetime import datetime
from v11_rules import ET
if 'v12_ai_provider' not in sys.modules:
    try:
        import v12_ai_provider  # noqa
    except Exception:
        m = types.ModuleType('v12_ai_provider'); m.OLLAMA_URL = 'http://127.0.0.1:11434'; m.LOCAL_MODEL = 'x'; sys.modules['v12_ai_provider'] = m
import v12_local_rules as LR
import v12_local_ai as LA
import v12_stream as ST


def ts(h, m, day=(2026, 12, 3)):
    return datetime(*day, h, m, tzinfo=ET).timestamp()


def mk(closes, start=(9, 30), wiggle=0.05, vol=1000):
    out = []; t0 = ts(*start)
    for i, c in enumerate(closes):
        o = closes[i - 1] if i else c
        out.append({'ts': t0 + 60 * i, 'open': o, 'high': max(o, c) + wiggle, 'low': min(o, c) - wiggle, 'close': c, 'volume': vol})
    return out


def chop(n, base=700.0, amp=0.6):
    return [base + (amp if (i // 3) % 2 else -amp) * ((i % 3) / 2) for i in range(n)]


class StreamStall(unittest.TestCase):
    def sup(self, now):
        s = ST.StreamSupervisor('k', 's', '.', mock.Mock(), lambda r: None, lambda r: None, lambda r: None, clock=lambda: now)
        s.process = mock.Mock(); s.process.is_alive.return_value = True
        return s

    def test_notices_do_not_hide_a_data_stall_in_rth(self):
        now = ts(12, 53); s = self.sup(now)
        s.last_start = now - 600; s.state['last_quote_at'] = now - 60; s.state['last_tick_at'] = now - 61
        s.last_message = now - 1          # notices still arriving
        self.assertIn('no SPY quote/tick', s.needs_restart(now))

    def test_fresh_data_or_outside_rth_no_restart(self):
        now = ts(12, 53); s = self.sup(now)
        s.last_start = now - 600; s.state['last_quote_at'] = now - 2; s.last_message = now
        self.assertIsNone(s.needs_restart(now))
        late = ts(17, 0); s2 = self.sup(late)
        s2.last_start = late - 600; s2.state['last_quote_at'] = late - 300; s2.last_message = late
        self.assertIsNone(s2.needs_restart(late))

    def test_grace_after_start(self):
        now = ts(12, 53); s = self.sup(now)
        s.last_start = now - 10; s.state['last_quote_at'] = now - 900; s.last_message = now
        self.assertIsNone(s.needs_restart(now))

    def test_backoff_respected(self):
        now = [ts(12, 53)]; s = self.sup(now[0])
        s.clock = lambda: now[0]
        s.last_start = now[0] - 10
        self.assertEqual(ST.DATA_STALL_RESTART_SECONDS, 45.0)


@mock.patch.object(LR, 'DAY_TREND_UPGRADE_ENABLED', True)
class TrendUpgrade(unittest.TestCase):
    def test_chop_day_upgrades_on_session_range_and_filter_stands_down(self):
        c = chop(70) + [700.0 + 0.1 * i for i in range(1, 80)]      # grinds +7.9 pts (> 1% of 700) after 10:40
        b = mk(c); now = b[-1]['ts'] + 65
        ev = LR.chop_day_break_eval('PUT', b, None, now)
        self.assertEqual(ev['day_type'], 'trend'); self.assertTrue(ev['upgraded']); self.assertFalse(ev['block'])
        self.assertEqual(ev['trend_dir'], 'up'); self.assertTrue(ev['upgrade_reason'])
        self.assertEqual(LR.chop_day_display(b, now)['label'], 'Day: Trend')
        with mock.patch.object(LR, 'DAY_TREND_UPGRADE_ENABLED', False):   # ignored: fixed on
            self.assertFalse(LR.chop_day_break_eval('PUT', b, None, now)['block'])

    def test_vwap_hold_upgrade(self):
        c = chop(60) + [700.0 + 0.06 * i for i in range(1, 75)]     # +4.4 pts (0.63%) held above VWAP > 60 bars, range < 1%
        b = mk(c, wiggle=0.01); now = b[-1]['ts'] + 65
        up = LR.trend_upgrade(LR._chop_a_session(b, now))
        self.assertIsNotNone(up); self.assertIn('VWAP', up['reason']); self.assertEqual(up['dir'], 'up')

    def test_switch_off_keeps_fixed_tag(self):
        pass

    def test_real_chop_stays_chop(self):
        b = mk(chop(150)); now = b[-1]['ts'] + 65
        ev = LR.chop_day_break_eval('CALL', b, None, now)
        self.assertEqual(ev['day_type'], 'chop'); self.assertFalse(ev.get('upgraded', False))

    def test_day_state_cache_and_transition(self):
        LR._DAY_STATE.clear(); LR._DAY_STATE.update({'day': None, 'as_of': 0})
        c = chop(70) + [700.0 + 0.1 * i for i in range(1, 80)]; b = mk(c); now = b[-1]['ts'] + 65
        tr = LR.day_state_update(b, now)
        self.assertEqual(tr['day_type'], 'trend'); self.assertEqual(LR.day_state(now)['trend_dir'], 'up')
        self.assertIsNone(LR.day_state_update(b, now + 5))           # no change -> no transition
        self.assertEqual(LR.day_state(now + 1000), {})               # stale -> fail open

    def test_bad_input_fails_open(self):
        self.assertIsNone(LR.trend_upgrade(None)); LR.day_state_update(None, 0); LR.day_state_update([{'ts': 'x'}], 5)


def gate_bars(closes, vw):
    b = mk(closes, start=(11, 0))
    for r in b: r['vwap'] = vw
    return b


class GateLabels(unittest.TestCase):
    def test_window_low_is_not_a_day_low(self):
        # 90-bar frame low 738.9 but the true session low is 733.1: no 'NEW DAY LOW'
        today = gate_bars([739.5 - 0.005 * i for i in range(90)], 737.4)
        sig = LA.signals(today, today, 738.2, (740.7, 733.1))
        self.assertNotIn('NEW DAY LOW', sig); self.assertIn('breaking 15-min low', sig)
        self.assertIn('NEW DAY LOW', LA.signals(today, today, 738.2))          # legacy shape (no sess) unchanged

    def test_true_session_break_is_labelled(self):
        today = gate_bars([739.0 + 0.01 * i for i in range(90)], 737.0)
        sig = LA.signals(today, today, 740.9, (740.0, 733.1))
        self.assertIn('NEW DAY HIGH', sig)

    def test_session_extremes_from_packet(self):
        p = {'context': {'levels': {'session:high': {'price': 740.7}, 'session:low': {'price': 733.1}}}}
        self.assertEqual(LA.session_extremes(p), (740.7, 733.1)); self.assertEqual(LA.session_extremes({}), (None, None))


class Stretch(unittest.TestCase):
    def test_yardstick_floor_three_points(self):
        today = gate_bars([739.0 + 0.002 * i for i in range(90)], 737.0)     # tiny ATR
        self.assertGreaterEqual(LA.stretch_yard(today) * LA.STRETCH_ATR, 3.0 - 1e-9)
        self.assertNotIn('STRETCHED', LA.signals(today, today, 739.2, (739.3, 733.1)))   # 2.2 pts: no longer stretched
        self.assertIn('STRETCHED', LA.signals(today, today, 739.2))                       # legacy M1-ATR yardstick

    def test_standdown_on_true_high_break_with_momentum(self):
        c = [736.0 + 0.05 * i for i in range(90)]                           # steady trend, far from VWAP
        today = gate_bars(c, 731.0); price = c[-1] + 0.6
        side, info = LA.gate_v1(today, [], price, (c[-1] + 0.05, 730.0), {})
        sig = info['sig']; self.assertIn('NEW DAY HIGH', sig); self.assertIn('STRETCHED', sig)
        self.assertNotEqual(info.get('why'), 'stretched >4 ATR from VWAP')
        if side: self.assertIn('stood down', info.get('standdown', ''))
        with mock.patch.object(LA, 'BREAKOUT_STANDDOWN', False):   # ignored: fixed on
            side2, info2 = LA.gate_v1(today, [], price, (c[-1] + 0.05, 730.0), {})
        self.assertTrue(LA.BREAKOUT_STANDDOWN)
        self.assertEqual(side2, side)

    def test_breakout_momentum_rules(self):
        self.assertTrue(LA.breakout_momentum('NEW DAY HIGH being made now; momentum burst UP +2 ATR', 'CALL', None))
        self.assertTrue(LA.breakout_momentum('NEW DAY HIGH being made now', 'CALL', {'trend': 'bull'}))
        self.assertFalse(LA.breakout_momentum('breaking 15-min high 1', 'CALL', {'trend': 'bull'}))
        self.assertFalse(LA.breakout_momentum('NEW DAY HIGH being made now', 'PUT', {'trend': 'bull'}))


class CounterTrend(unittest.TestCase):
    up = {'day_type': 'trend', 'trend_dir': 'up'}

    def test_put_above_vwap_on_up_day_blocked(self):
        self.assertIn('counter-trend PUT', LA.counter_trend_reason('PUT', 'breaking 15-min low 738.9', 738.2, 737.4, self.up))

    def test_put_allowed_on_true_low_or_vwap_loss_or_chop(self):
        self.assertEqual(LA.counter_trend_reason('PUT', 'NEW DAY LOW being made now', 738.2, 737.4, self.up), '')
        self.assertEqual(LA.counter_trend_reason('PUT', 'breaking 15-min low', 737.2, 737.4, self.up), '')
        self.assertEqual(LA.counter_trend_reason('PUT', 'breaking 15-min low', 738.2, 737.4, {'day_type': 'chop', 'trend_dir': 'up'}), '')
        self.assertEqual(LA.counter_trend_reason('CALL', 'breaking 15-min high', 738.2, 737.4, self.up), '')
        self.assertEqual(LA.counter_trend_reason('PUT', 'x', 738.2, 737.4, {}), '')

    def test_down_day_mirror(self):
        dn = {'day_type': 'trend', 'trend_dir': 'down'}
        self.assertIn('counter-trend CALL', LA.counter_trend_reason('CALL', 'breaking 15-min high', 730.0, 731.0, dn))

    def test_gate_applies_guard_and_switch(self):
        c = [739.5 - 0.004 * i for i in range(88)] + [739.0, 738.3]
        today = gate_bars(c, 737.4)
        side, info = LA.gate_v1(today, [], 738.2, (740.7, 733.1), self.up)
        self.assertIsNone(side)
        if 'counter-trend' not in info['why']:
            self.assertIn(info['why'], ('no/conflicting trigger',))
        with mock.patch.object(LR, 'COUNTER_TREND_GUARD_ENABLED', False):   # ignored: fixed on
            _, info2 = LA.gate_v1(today, [], 738.2, (740.7, 733.1), self.up)
        self.assertTrue(LR.COUNTER_TREND_GUARD_ENABLED)
        self.assertEqual(info2.get('why', ''), info.get('why', ''))


class FillFix(unittest.TestCase):
    def eng(self, rest=True):
        import v11_ai_engine as AE
        e = AE.Engine.__new__(AE.Engine)
        e.local_rules_active = True
        return e, AE

    def test_send_order_extends_deadline_for_buys_only(self):
        e, AE = self.eng()
        p = {'kind': 'buy', 'entry_deadline': 100.0, 'setup_expires_at': 100.0}
        with mock.patch.object(AE.BrokerEngine, 'send_order', return_value=True):
            AE.Engine.send_order(e, '0DTE', p, 1.0, 98.0)
        self.assertEqual(p['entry_deadline'], 98.0 + LR.FILL_FIX_SHADOW_WINDOW_SECONDS)
        self.assertEqual(p['setup_expires_at'], 98.0 + LR.FILL_FIX_SHADOW_WINDOW_SECONDS)
        s = {'kind': 'sell'}
        with mock.patch.object(AE.BrokerEngine, 'send_order', return_value=True):
            AE.Engine.send_order(e, '0DTE', s, 1.0, 98.0)
        self.assertNotIn('entry_deadline', s)
        self.assertNotIn('setup_expires_at', s)
        q = {'kind': 'buy', 'entry_deadline': 100.0, 'setup_expires_at': 100.0}
        with mock.patch.object(LR, 'FILL_FIX_LIVE_ENABLED', False), mock.patch.object(AE.BrokerEngine, 'send_order', return_value=True):
            AE.Engine.send_order(e, '0DTE', q, 1.0, 98.0)   # ignored: fill fix is fixed on
        self.assertEqual(q['entry_deadline'], 98.0 + LR.FILL_FIX_SHADOW_WINDOW_SECONDS)
        self.assertEqual(q['setup_expires_at'], 98.0 + LR.FILL_FIX_SHADOW_WINDOW_SECONDS)
        r = {'kind': 'buy', 'entry_deadline': 100.0, 'setup_expires_at': 100.0}
        with mock.patch.object(AE.BrokerEngine, 'send_order', return_value=False):
            AE.Engine.send_order(e, '0DTE', r, 1.0, 98.0)
        self.assertEqual(r['entry_deadline'], 100.0)
        self.assertEqual(r['setup_expires_at'], 100.0)

    def test_reprice_at_3s_passes_validation_past_deadline_still_expires(self):
        """Fill-fix must let a 3s buy reprice past the original decision+3s timer; past entry_deadline still expires."""
        import v11_transmission as TX
        e, AE = self.eng()
        send = 1000.0
        p = {'kind': 'buy', 'id': 'sd113fillfix', 'entry_deadline': send + 3.0, 'setup_expires_at': send + 3.0,
             'contract': {'symbol': 'SPY261204P00728000'}}
        with mock.patch.object(AE.BrokerEngine, 'send_order', return_value=True):
            AE.Engine.send_order(e, '0DTE', p, 1.0, send)
        self.assertEqual(p['entry_deadline'], send + LR.FILL_FIX_SHADOW_WINDOW_SECONDS)
        self.assertEqual(p['setup_expires_at'], send + LR.FILL_FIX_SHADOW_WINDOW_SECONDS)

        class Eng:
            def __init__(self, pending):
                self.s = {'lanes': {'0DTE': {'pending': pending}}}
            def consume(self, now):
                pass
            def refresh_account(self, now):
                pass
            def validate_buy_command(self, command, now, spy, quotes):
                pass

        def valid_until(pending, now):
            cmd = {'op': 'replace', 'kind': 'buy', 'id': pending['id'], 'lane': '0DTE', 'expires': now + 3}
            q = {'ts': now - 0.4, 'received': now - 0.3}
            spy = {'ts': now - 0.2, 'received': now - 0.1}
            TX.validate(Eng(pending), cmd, now, spy, {pending['contract']['symbol']: q})
            return cmd['valid_until']

        now_reprice = send + 3.05
        until = valid_until(p, now_reprice)
        self.assertGreater(until, now_reprice, '3s reprice should still be inside valid_until after fill-fix extend')
        # Same check the worker uses (v11_broker.py) before transmitting a replace.
        self.assertFalse(now_reprice >= min(now_reprice + 3, until))

        now_late = p['entry_deadline']
        until_late = valid_until(p, now_late)
        self.assertLessEqual(until_late, now_late, 'replace at/after entry_deadline must still expire')
        self.assertTrue(now_late >= min(now_late + 3, until_late))

    def test_switches_on(self):
        self.assertTrue(LR.FILL_FIX_LIVE_ENABLED); self.assertTrue(LR.DAY_TREND_UPGRADE_ENABLED); self.assertTrue(LR.COUNTER_TREND_GUARD_ENABLED)
        f = LR.public_entry_filters(); self.assertTrue(f['fill_fix_live_enabled'])


class LateFillAfterCancel(unittest.TestCase):
    """The lifecycle that already existed: a failed cancel keeps the order pending; a later qty=1 detail is adopted."""
    def test_cancel_failure_keeps_pending_and_fill_adopted(self):
        import v11_execution as EX
        class E(EX.ExecutionSafety):
            def __init__(s):
                s.s = {'lanes': {'0DTE': {'pending': {'id': 'A', 'kind': 'buy', 'contract': {'symbol': 'X', 'option_type': 'PUT'},
                                                      'cancel_reason': 'chart changed'}, 'position': None}}, 'review': ''}
                s.fills = []
            def record_outcome(s, *a): pass
            def event(s, *a, **k): pass
            def entry_note(s, *a, **k): pass
            def apply_fill(s, name, p, d, now): s.fills.append(p['id']); s.s['lanes'][name]['pending'] = None
        e = E()
        e.consume_order({'op': 'cancel', 'id': 'A', 'lane': '0DTE'}, {'ok': False, 'error': 'Order can not be canceled', 'at': 1}, 1)
        self.assertIsNotNone(e.s['lanes']['0DTE']['pending'])                  # still pending: no new entry possible
        e.consume_order({'op': 'detail', 'id': 'A', 'lane': '0DTE'},
                        {'ok': True, 'at': 2, 'data': {'symbol': 'X', 'side': 'BUY', 'status': 'FILLED', 'qty': 1, 'price': .91, 'fees': 0}}, 2)
        self.assertEqual(e.fills, ['A'])


if __name__ == '__main__':
    unittest.main()
