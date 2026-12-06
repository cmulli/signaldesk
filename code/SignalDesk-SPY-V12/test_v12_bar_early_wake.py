"""2026-12-06 bar-settle early wake (v12_triggers + v12_local_rules). Offline unit tests, no network, no orders.

Rule under test: a flat entry wake that waits in seconds 0..AI_BAR_SETTLE_SECONDS-1 of a minute is released as soon as the
just-closed minute's M1 bar is Webull's official REST bar (source == 'rest'); if REST has not landed by the cap the
behaviour is exactly the old fixed :05 wait. Held reviews/exits are never delayed. Flag: AI_BAR_SETTLE_EARLY_WAKE_ENABLED.
"""
import unittest
from datetime import datetime
from pathlib import Path

import v12_local_rules as LR
import v12_triggers as T
from v11_rules import ET
from v12_triggers import Scheduler

HERE = Path(__file__).resolve().parent
TICK = 0.1


def at(h, m, day=(2026, 12, 1)):
    return datetime(*day, h, m, 0, tzinfo=ET).timestamp()


def spy(mid):
    return {'bid': mid - 0.01, 'ask': mid + 0.01}


def bars_to(closed_ts, source, volume, n=20, px=700.0):
    out = []
    for i in range(n, 0, -1):
        ts = closed_ts - 60.0 * (i - 1)
        last = (i == 1)
        out.append({'ts': ts, 'open': px, 'high': px + 0.10, 'low': px - 0.10, 'close': px,
                    'volume': volume if last else 1000.0, 'source': source if last else 'rest'})
    return out


def ctx(closed_ts, source, volume, asof=0.0):
    return {'frames': {'M1': {'bars': bars_to(closed_ts, source, volume)}}, 'asof': asof}


def run_minute(start, rest_at=None, flag_early=True, settle=True, pending=True, stop_after=7.0):
    """Tick a flat scheduler every 0.1 s through one minute close. REST bar appears at start+rest_at (None = never).
    Returns (wake offset in seconds or None, scheduler, context at wake)."""
    LR.AI_BAR_SETTLE_DELAY_ENABLED = settle
    LR.AI_BAR_SETTLE_SECONDS = 5.0
    LR.AI_BAR_SETTLE_EARLY_WAKE_ENABLED = flag_early
    LR.AI_FLAT_MONITOR_ENABLED = LR.AI_REASK_AFTER_MISS_ENABLED = False
    s = Scheduler(); s.last_call = start - 1000
    closed = start - 60.0
    n = int(round(stop_after / TICK))
    # one pre-minute tick so the M1 watcher has seen the previous bar
    s.flat_reason(start - 5, spy(700.0), ctx(closed - 60.0, 'rest', 1000.0), None, None)
    if pending:
        s.pending_m5 = (('M5_breakout_up', 1.0), start + 0.05)
    for k in range(n):
        off = k * TICK
        now = start + off
        landed = rest_at is not None and off >= rest_at - 1e-9
        c = ctx(closed, 'rest' if landed else 'stream', 2500.0 if landed else 1000.0, asof=now)
        r = s.flat_reason(now, spy(700.0), c, None, None)
        if r is not None:
            return round(off, 1), s, c
    return None, s, None


class EarlyWake(unittest.TestCase):
    def setUp(self):
        self._old = (LR.AI_BAR_SETTLE_DELAY_ENABLED, LR.AI_BAR_SETTLE_SECONDS, LR.AI_BAR_SETTLE_EARLY_WAKE_ENABLED,
                     LR.AI_FLAT_MONITOR_ENABLED, LR.AI_REASK_AFTER_MISS_ENABLED)
        self.start = at(9, 41)

    def tearDown(self):
        (LR.AI_BAR_SETTLE_DELAY_ENABLED, LR.AI_BAR_SETTLE_SECONDS, LR.AI_BAR_SETTLE_EARLY_WAKE_ENABLED,
         LR.AI_FLAT_MONITOR_ENABLED, LR.AI_REASK_AFTER_MISS_ENABLED) = self._old

    def test_flag_is_on_in_the_source_and_logged_at_start(self):
        src = (HERE / 'v12_local_rules.py').read_text(encoding='utf-8')
        self.assertIn('AI_BAR_SETTLE_EARLY_WAKE_ENABLED = True', src)
        self.assertIn('AI_BAR_SETTLE_DELAY_ENABLED = True', src)
        self.assertIn('AI_BAR_SETTLE_SECONDS = 5.0', src)
        tr = (HERE / 'SPY_V12_TRADER.py').read_text(encoding='utf-8')
        self.assertIn("'ai_bar_settle_early_wake'", tr)
        self.assertIn('engine.scheduler.drain_settle_events()', tr)

    def test_wakes_at_rest_arrival_not_at_05(self):
        for rest_at in (3.1, 3.7, 4.2, 4.9):
            wake, s, c = run_minute(self.start, rest_at=rest_at)
            self.assertEqual(wake, round(rest_at, 1), rest_at)       # first tick at/after REST arrival
            self.assertLess(wake, 5.0)
            ev = s.drain_settle_events()
            self.assertEqual(len(ev), 1)
            self.assertEqual(ev[0]['event'], 'bar_settle_wake'); self.assertEqual(ev[0]['mode'], 'rest')
            self.assertAlmostEqual(ev[0]['saved_seconds'], 5.0 - rest_at, places=1)

    def test_rest_late_falls_back_to_exactly_05(self):
        for rest_at in (None, 5.0, 5.4, 6.5):
            wake, s, c = run_minute(self.start, rest_at=rest_at)
            self.assertEqual(wake, 5.0, rest_at)
            ev = s.drain_settle_events()
            self.assertEqual(len(ev), 1)
            self.assertEqual(ev[0]['mode'], 'cap'); self.assertEqual(ev[0]['saved_seconds'], 0.0)

    def test_early_wake_cannot_be_turned_off(self):
        for rest_at in (3.3, 4.0):
            wake, s, c = run_minute(self.start, rest_at=rest_at, flag_early=False)   # assignment is ignored (fixed on)
            self.assertTrue(LR.AI_BAR_SETTLE_EARLY_WAKE_ENABLED)
            self.assertEqual(wake, rest_at)
            ev = s.drain_settle_events()[0]
            self.assertEqual(ev['mode'], 'rest'); self.assertTrue(ev['early_wake_enabled'])

    def test_bar_the_ai_gets_is_identical_to_today(self):
        early_wake, s1, c_early = run_minute(self.start, rest_at=3.6, flag_early=True)
        old_wake, s2, c_old = run_minute(self.start, rest_at=3.6, flag_early=False)   # flag fixed on: same wake
        self.assertEqual(early_wake, 3.6); self.assertEqual(old_wake, 3.6)
        keys = ('ts', 'open', 'high', 'low', 'close', 'volume', 'source')
        a = {k: c_early['frames']['M1']['bars'][-1][k] for k in keys}
        b = {k: c_old['frames']['M1']['bars'][-1][k] for k in keys}
        self.assertEqual(a, b)
        self.assertEqual(a['source'], 'rest')
        self.assertEqual(c_early['frames']['M1']['bars'], c_old['frames']['M1']['bars'])

    def test_stream_bar_or_older_rest_bar_never_wakes_early(self):
        wake, s, c = run_minute(self.start, rest_at=None)
        self.assertEqual(wake, 5.0)
        # a REST bar for the wrong minute (two minutes back) does not count
        LR.AI_BAR_SETTLE_DELAY_ENABLED = True; LR.AI_BAR_SETTLE_EARLY_WAKE_ENABLED = True
        old_ctx = ctx(self.start - 120.0, 'rest', 1000.0)
        self.assertFalse(T.rest_bar_landed(old_ctx, self.start + 1))
        self.assertTrue(T.bar_settling(self.start + 1, old_ctx))
        self.assertTrue(T.rest_bar_landed(ctx(self.start - 60.0, 'rest', 1.0), self.start + 1))
        self.assertFalse(T.rest_bar_landed(ctx(self.start - 60.0, 'stream', 1.0), self.start + 1))
        self.assertFalse(T.rest_bar_landed({}, self.start + 1))
        self.assertFalse(T.rest_bar_landed(None, self.start + 1))

    def test_no_settle_after_cap_and_master_flag_off(self):
        wake, s, c = run_minute(self.start, rest_at=None, settle=False)   # settle delay is fixed on: still waits to the 5 s cap
        self.assertTrue(LR.AI_BAR_SETTLE_DELAY_ENABLED)
        self.assertEqual(wake, 5.0)
        self.assertEqual(len(s.drain_settle_events()), 1)
        LR.AI_BAR_SETTLE_DELAY_ENABLED = True; LR.AI_BAR_SETTLE_EARLY_WAKE_ENABLED = True
        for off in (5.0, 6.0, 30.0, 59.9):
            self.assertFalse(T.bar_settling(self.start + off))
        for off in (0, 1, 3, 4.9):
            self.assertTrue(T.bar_settling(self.start + off))         # no context -> clock only, as before

    def test_held_reviews_are_never_delayed(self):
        LR.AI_BAR_SETTLE_DELAY_ENABLED = True; LR.AI_BAR_SETTLE_EARLY_WAKE_ENABLED = True
        s = Scheduler(); s.last_call = self.start - 20
        pos = [{'symbol': 'SPY261201C00700000', 'entry': 1.0, 'stop_spy': 0.0, 'buy_id': 'x'}]
        r = s.held_reason(self.start + 1.0, spy(700.0), pos, {'SPY261201C00700000': {'bid': 1.0}}, ctx(self.start - 60.0, 'stream', 1.0))
        self.assertIn('heartbeat', (r or '').lower())

    def test_event_row_fields(self):
        wake, s, c = run_minute(self.start, rest_at=3.7)
        ev = s.drain_settle_events()[0]
        for k in ('event', 'time', 'mode', 'early_wake_enabled', 'bar_ts', 'minute_close_at', 'rest_seen_at',
                  'rest_seen_after_close_s', 'wake_at', 'wake_after_close_s', 'old_wake_at', 'old_wake_after_close_s',
                  'saved_seconds', 'would_save_seconds', 'pending', 'bar'):
            self.assertIn(k, ev)
        self.assertEqual(ev['bar_ts'], self.start - 60.0)
        self.assertEqual(ev['old_wake_at'], self.start + 5.0)
        self.assertAlmostEqual(ev['rest_seen_after_close_s'], 3.7, places=1)
        self.assertAlmostEqual(ev['wake_after_close_s'], 3.7, places=1)
        self.assertAlmostEqual(ev['saved_seconds'], 1.3, places=1)
        self.assertEqual(ev['bar']['source'], 'rest')
        self.assertEqual(ev['pending'], ['m5'])
        self.assertEqual(s.drain_settle_events(), [])              # drained once

    def test_no_event_outside_entry_window(self):
        pre = at(8, 0)
        wake, s, c = run_minute(pre, rest_at=3.5)
        self.assertEqual(s.drain_settle_events(), [])

    def test_event_log_is_bounded(self):
        s = Scheduler()
        for i in range(500):
            s.settle_events.append({'i': i})
        s._settle_done({'start': self.start, 'first_seen': self.start, 'rest_seen': None, 'rest_asof': None}, self.start + 5, {}, LR, 'cap')
        self.assertLessEqual(len(s.settle_events), 101)


if __name__ == '__main__':
    unittest.main()
