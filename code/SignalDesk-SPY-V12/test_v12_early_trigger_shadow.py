"""2026-12-06 earlier entry trigger SHADOW (v12_early_trigger_shadow + v12_local_rules flags). Offline unit tests, no network, no orders.

Rules under test: the shadow is LOG ONLY. Flag off = nothing written. Flag on = one early_trigger_shadow row when a smaller burst
happens before the live burst trigger, and a follow-up row after SHADOW_EARLY_FOLLOW_SECONDS. The live scheduler's decisions and
state are identical with the shadow running, and no shadow error (bad folder, junk market, broken quotes) ever escapes step()/observe().
"""
import ast, copy, json, tempfile, unittest
from datetime import datetime
from pathlib import Path

import v12_local_rules as LR
import v12_triggers as T
import v12_early_trigger_shadow as E
from v11_rules import ET
from v12_triggers import Scheduler

HERE = Path(__file__).resolve().parent


def at(h, m, s=0, day=(2026, 12, 1)):
    return datetime(*day, h, m, s, tzinfo=ET).timestamp()


def spy_q(mid, t):
    return {'bid': round(mid - 0.01, 2), 'ask': round(mid + 0.01, 2), 'received': t, 'ts': t}


class FakeEngine:
    def __init__(self, flat=True):
        self.scheduler = Scheduler()
        self.s = {'lanes': {'0DTE': {} if flat else {'position': {'symbol': 'X'}}}, 'vwap': {'ready': True, 'value': 700.0}}


def contracts(day='2026-12-01'):
    out = []
    for k in (698, 699, 700, 701, 702):
        for typ in ('CALL', 'PUT'):
            out.append({'symbol': 'SPY261201%s%08d' % (typ[0], k * 1000), 'expiration_date': day, 'option_type': typ, 'strike_price': str(k)})
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self._saved = {k: getattr(LR, k, None) for k in ('SHADOW_EARLY_TRIGGER_ENABLED', 'SHADOW_EARLY_BURST_MIN', 'SHADOW_EARLY_BURST_EXTRA',
                                                           'SHADOW_EARLY_FOLLOW_SECONDS', 'SHADOW_EARLY_COOLDOWN_SECONDS')}
        LR.SHADOW_EARLY_TRIGGER_ENABLED = True
        LR.SHADOW_EARLY_BURST_MIN = 0.25
        LR.SHADOW_EARLY_BURST_EXTRA = (0.30,)
        LR.SHADOW_EARLY_FOLLOW_SECONDS = 180.0
        LR.SHADOW_EARLY_COOLDOWN_SECONDS = 180.0
        self.tmp = tempfile.TemporaryDirectory()
        (Path(self.tmp.name) / 'webull_v12_data').mkdir()
        self.root = self.tmp.name

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(LR, k, v)
        self.tmp.cleanup()

    def make(self, engine=None, flat=True):
        self.market = {'spy': None, 'contracts': contracts(),
                       'options': {c['symbol']: {'bid': 1.00, 'ask': 1.05, 'received': at(10, 30), 'delay': 0.0, 'bid_size': 10, 'ask_size': 10}
                                   for c in contracts()}}
        self.engine = engine or FakeEngine(flat)
        return E.EarlyTriggerShadow(self.root, market=self.market, engine=self.engine, clock=lambda: at(10, 30))

    def tick(self, sh, t, mid):
        self.market['spy'] = spy_q(mid, t)
        sh.step(t)

    def rows(self, day='2026-12-01'):
        p = Path(self.root) / 'webull_v12_data' / ('earlytrigger-shadow-%s.jsonl' % day)
        if not p.exists():
            return []
        return [json.loads(l) for l in p.read_text(encoding='utf-8').splitlines() if l.strip()]

    def events(self, name, day='2026-12-01'):
        return [r for r in self.rows(day) if r.get('event') == name]


class TestFlag(Base):
    def test_flag_cannot_be_turned_off(self):
        LR.SHADOW_EARLY_TRIGGER_ENABLED = False   # ignored: the log-only shadow is fixed on
        self.assertTrue(LR.SHADOW_EARLY_TRIGGER_ENABLED)
        sh = self.make()
        t0 = at(10, 30)
        for i, mid in enumerate((700.0, 700.1, 700.2, 700.3, 700.4, 700.5)):
            self.tick(sh, t0 + i * 5, mid)
        self.assertTrue(self.events('early_trigger_shadow'))
        self.assertTrue(E.config()[0])
        E.LIVE_REACHABLE = True
        self.assertFalse(E.LIVE_REACHABLE)

    def test_flag_on_logs_one_row_per_size_with_context(self):
        sh = self.make()
        t0 = at(10, 30)
        for i, mid in enumerate((700.00, 700.05, 700.12, 700.20, 700.27, 700.32)):
            self.tick(sh, t0 + i * 5, mid)
        rows = self.events('early_trigger_shadow')
        self.assertEqual([(r['side'], r['threshold']) for r in rows], [('CALL', 0.25), ('CALL', 0.3)])
        r = rows[0]
        self.assertEqual(r['episode'], rows[1]['episode'])
        self.assertAlmostEqual(r['burst_pts'], 0.27, places=2)
        self.assertEqual(r['live_need_pts'], 0.40)
        self.assertEqual(r['day_tag'], 'Pending')
        self.assertAlmostEqual(r['vwap'], 700.0)
        self.assertEqual(r['option_symbol'], 'SPY261201C00700000')
        self.assertEqual((r['option_bid'], r['option_ask']), (1.0, 1.05))
        self.assertIn('LOG ONLY', r['note'])

    def test_put_side_and_cooldown(self):
        sh = self.make()
        t0 = at(10, 30)
        for i, mid in enumerate((700.0, 699.9, 699.8, 699.7, 699.72, 699.6, 699.5)):
            self.tick(sh, t0 + i * 5, mid)
        puts = [r for r in self.events('early_trigger_shadow') if r['side'] == 'PUT']
        self.assertEqual([r['threshold'] for r in puts], [0.25, 0.3])      # one row per size inside the cooldown
        self.assertEqual(self.events('early_trigger_shadow')[-1]['side'], 'PUT')

    def test_live_size_burst_is_not_shadow_logged(self):
        """A single jump past the live threshold is the live trigger's move: nothing to log (shadow only fires when earlier)."""
        sh = self.make()
        t0 = at(10, 30)
        self.tick(sh, t0, 700.0)
        self.tick(sh, t0 + 5, 700.6)
        self.assertEqual(self.events('early_trigger_shadow'), [])

    def test_not_flat_or_outside_entry_window_logs_nothing(self):
        sh = self.make(flat=False)
        t0 = at(10, 30)
        for i, mid in enumerate((700.0, 700.15, 700.3)):
            self.tick(sh, t0 + i * 5, mid)
        self.assertEqual(self.events('early_trigger_shadow'), [])
        sh = self.make()
        t1 = at(8, 0)
        for i, mid in enumerate((700.0, 700.15, 700.3)):
            self.tick(sh, t1 + i * 5, mid)
        self.assertEqual(self.events('early_trigger_shadow'), [])

    def test_stale_or_repeated_quote_is_ignored(self):
        sh = self.make()
        t0 = at(10, 30)
        self.market['spy'] = spy_q(700.0, t0 - 10)
        sh.step(t0)
        self.assertEqual(len(sh.core.ticks), 0)


class TestFollowUp(Base):
    def test_followup_row_records_live_burst_and_path(self):
        sh = self.make()
        t0 = at(10, 30)
        for i, mid in enumerate((700.00, 700.12, 700.27)):
            self.tick(sh, t0 + i * 5, mid)
        self.assertEqual(len(self.events('early_trigger_shadow')), 1)
        t_shadow = t0 + 10
        self.engine.scheduler.last_burst[1] = t0 + 25      # the live scheduler latched its burst 15 s later
        self.tick(sh, t0 + 25, 700.45)
        sh.observe({'event': 'ai_request_summary', 'time': t0 + 26, 'trigger': 'Setup forming: momentum_up 0.45', 'spy_bid': 700.44, 'spy_ask': 700.46})
        sh.observe({'event': 'ai_request_summary', 'time': t0 + 27, 'trigger': 'Flat safety check (every 600s)', 'spy_bid': 700.0, 'spy_ask': 700.1})
        for k, t in enumerate(range(35, 230, 30)):
            self.tick(sh, t0 + t, 700.5)
        fu = self.events('early_trigger_shadow_followup')
        self.assertEqual(len(fu), 1)
        f = fu[0]
        self.assertTrue(f['live_burst_fired'])
        self.assertAlmostEqual(f['live_burst_after_s'], 15.0, places=1)
        self.assertAlmostEqual(f['live_burst_pts_after'], 0.18, places=2)
        self.assertTrue(f['live_ai_asked'])
        self.assertTrue(f['live_ai_trigger'].startswith('Setup forming'))
        self.assertAlmostEqual(f['live_ai_after_s'], 16.0, places=1)
        self.assertAlmostEqual(f['live_ai_pts_after'], 0.18, places=2)
        self.assertIn('30', f['spy_pts_after'])
        self.assertAlmostEqual(f['best_pts'], 0.23, places=2)

    def test_false_start_followup_has_no_live_trigger(self):
        sh = self.make()
        t0 = at(10, 30)
        for i, mid in enumerate((700.00, 700.12, 700.27)):
            self.tick(sh, t0 + i * 5, mid)
        for t in range(15, 230, 20):
            self.tick(sh, t0 + t, 700.05)
        f = self.events('early_trigger_shadow_followup')[0]
        self.assertFalse(f['live_burst_fired'])
        self.assertFalse(f['live_ai_asked'])
        self.assertLessEqual(f['worst_pts'], 0.0)


class TestLiveUntouched(Base):
    SCRIPT = [(0, 700.00), (5, 700.10), (10, 700.22), (15, 700.31), (20, 700.38), (25, 700.45), (30, 700.52), (40, 700.40), (60, 700.20), (80, 699.90), (100, 699.60)]

    def run_sched(self, with_shadow):
        eng = FakeEngine()
        sh = None
        if with_shadow:
            self.market = {'spy': None, 'contracts': contracts(), 'options': {}}
            sh = E.EarlyTriggerShadow(self.root, market=self.market, engine=eng, clock=lambda: at(10, 30))
        out, snaps = [], []
        t0 = at(10, 30)
        eng.scheduler.last_call = t0 - 1000
        ctx = {'frames': {'M1': {'bars': []}}}
        for dt_, mid in self.SCRIPT:
            t = t0 + dt_
            r = eng.scheduler.flat_reason(t, spy_q(mid, t), ctx, 700.0, None)
            if sh:
                self.market['spy'] = spy_q(mid, t)
                sh.step(t)
            out.append(r)
            snaps.append(repr((sorted(eng.scheduler.last_burst.items()), eng.scheduler.pending_burst, eng.scheduler.ticks[-3:], eng.scheduler.last_call, sorted(eng.scheduler.key_seen.items()))))
        return out, snaps, sh

    def test_live_decisions_and_state_identical_with_shadow_on(self):
        a, sa, _ = self.run_sched(False)
        b, sb, sh = self.run_sched(True)
        self.assertEqual(a, b)
        self.assertEqual(sa, sb)
        self.assertTrue(any(r for r in a), 'script must exercise the live burst trigger')
        self.assertTrue(self.events('early_trigger_shadow'), 'script must exercise the shadow')

    def test_live_constants_and_scheduler_source_unchanged(self):
        self.assertEqual((T.BURST_MIN, T.BURST_ATR, T.BURST_WINDOW, T.BURST_COOLDOWN), (0.40, 0.8, 60.0, 180.0))
        src = (HERE / 'v12_triggers.py').read_text(encoding='utf-8')
        self.assertNotIn('early_trigger', src)
        self.assertNotIn('SHADOW_EARLY', src)

    def test_shadow_module_has_no_order_or_ai_path(self):
        tree = ast.parse((HERE / 'v12_early_trigger_shadow.py').read_text(encoding='utf-8'))
        mods = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                mods |= {a.name for a in n.names}
            elif isinstance(n, ast.ImportFrom):
                mods.add(n.module)
        self.assertTrue(mods <= {'datetime', 'json', 'os', 'threading', 'time', 'v11_rules', 'v12_local_rules', 'v12_triggers', 'sys', 'v12_fixed_flags'}, mods)
        self.assertFalse(E.LIVE_REACHABLE)
        names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertFalse(names & {'send_order', 'place', 'cancel', 'make_packet', 'mark_call', 'flat_reason', 'held_reason'}, names)

    def test_trader_calls_are_wrapped_in_try_except(self):
        lines = (HERE / 'SPY_V12_TRADER.py').read_text(encoding='utf-8').splitlines()
        hits = [i for i, l in enumerate(lines) if 'early_trigger.step(' in l or 'early_trigger.observe(' in l]
        self.assertEqual(len(hits), 2)
        for i in hits:
            self.assertTrue(lines[i].lstrip().startswith('try:') and lines[i + 1].lstrip().startswith('except Exception'), lines[i])


class TestFailuresSwallowed(Base):
    def test_unwritable_folder_never_raises(self):
        sh = E.EarlyTriggerShadow(str(Path(self.root) / 'does' / 'not' / 'exist'), market={'spy': None, 'contracts': [], 'options': {}}, engine=FakeEngine())
        t0 = at(10, 30)
        for i, mid in enumerate((700.0, 700.15, 700.3, 700.35)):
            sh.market['spy'] = spy_q(mid, t0 + i * 5)
            self.assertIsNone(sh.step(t0 + i * 5))

    def test_junk_market_engine_and_rows_never_raise(self):
        for market, engine in ((None, None), ({}, object()), ({'spy': 'x'}, FakeEngine()), ({'spy': {'bid': 'a', 'ask': None}}, FakeEngine()),
                               ({'spy': spy_q(700, at(10, 30)), 'contracts': [{'expiration_date': 1}, None], 'options': 5}, FakeEngine())):
            sh = E.EarlyTriggerShadow(self.root, market=market, engine=engine, clock=lambda: at(10, 30))
            self.assertIsNone(sh.step(at(10, 30)))
            for row in (None, 5, {}, {'event': 'ai_request_summary'}, {'event': 'ai_request_summary', 'trigger': 'Setup forming: x', 'time': 'bad'}):
                self.assertIsNone(sh.observe(row))

    def test_broken_option_lookup_and_broken_log_are_swallowed(self):
        sh = self.make()
        sh._option = lambda *a, **k: 1 / 0
        t0 = at(10, 30)
        for i, mid in enumerate((700.0, 700.12, 700.27)):
            self.market['spy'] = spy_q(mid, t0 + i * 5)
            self.assertIsNone(sh.step(t0 + i * 5))
        self.assertGreaterEqual(sh.errors, 1)
        sh2 = self.make()
        sh2.log = lambda rec: 1 / 0
        for i, mid in enumerate((700.0, 700.12, 700.27)):
            self.market['spy'] = spy_q(mid, t0 + 100 + i * 5)
            self.assertIsNone(sh2.step(t0 + 100 + i * 5))

    def test_junk_config_values_are_dropped(self):
        saved = LR.day_state
        try:
            LR.SHADOW_EARLY_BURST_MIN = 'abc'
            en, mins, _, _ = E.config()
            self.assertEqual(mins, (0.3,))        # junk size dropped, valid extra kept
            LR.SHADOW_EARLY_BURST_EXTRA = None
            self.assertEqual(E.config()[1], E.DEFAULT_MINS)
        finally:
            LR.day_state = saved


if __name__ == '__main__':
    unittest.main()
