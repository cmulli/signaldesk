"""2026-12-06 review shadows (v12_review_shadows.py): trend-day wider stop, quiet-tape check, SPY 1.0-pt trail, 1-min close trail.
All LOG ONLY. These tests pin the scoring math, the log-only contract and the trader wiring."""
import ast, datetime as dt, glob, json, os, re, tempfile, unittest
from unittest import mock
from pathlib import Path
import v12_review_shadows as R
import v12_local_rules as LR
from v11_rules import ET

HERE = Path(__file__).resolve().parent
DAY = '2026-11-24'


def at(h, m, s=0): return dt.datetime(2026, 11, 24, h, m, s, tzinfo=ET).timestamp()


def bars(closes, start=None, spread=0.05):
    start = start or at(9, 30)
    return [{'ts': start + 60 * i, 'open': c, 'high': c + spread, 'low': c - spread, 'close': c, 'volume': 1000.0} for i, c in enumerate(closes)]


def _old_trail_arm(fn):   # 2026-12-16: the live trail is 30/15 (TRAIL30_LIVE); this test checks the old +20/15 mechanics
    import functools, v12_local_rules as _LR
    @functools.wraps(fn)
    def w(*a, **k):
        old = _LR.OPTION_TRAIL_ARM; _LR.OPTION_TRAIL_ARM = 0.20
        try: return fn(*a, **k)
        finally: _LR.OPTION_TRAIL_ARM = old
    return w


class Strict:
    """An engine that fails the test if the shadows touch it at all."""
    def __getattr__(self, name): raise AssertionError('review shadows touched engine.%s' % name)


class Fx:
    def __init__(self, closes, now):
        self.dir = tempfile.TemporaryDirectory(); os.makedirs(os.path.join(self.dir.name, 'webull_v12_data'))
        self.now = now
        self.market = {'bars': bars(closes), 'spy': None, 'options': {}}
        self.sh = R.ReviewShadows(self.dir.name, market=self.market, engine=Strict(), clock=lambda: self.now)
    def spy(self, px): self.market['spy'] = {'bid': px - .005, 'ask': px + .005, 'received': self.now}
    def quote(self, sym, bid): self.market['options'][sym] = {'bid': bid, 'ask': bid + .02, 'received': self.now, 'delay': 0, 'bid_size': 5}
    def tick(self, dt_s, px=None, sym=None, bid=None):
        self.now += dt_s
        if px is not None: self.spy(px)
        if sym and bid is not None: self.quote(sym, bid)
        return self.sh.step(self.now)
    def buy(self, sym, side, entry, stop, bid_id='B1'):
        self.sh.observe({'event': 'buy', 'time': self.now, 'buy_id': bid_id, 'symbol': sym, 'side': side, 'entry': entry, 'stop_spy': stop, 'qty': 1})
    def sell(self, exit_px, reason, entry, stop, peak, bid_id='B1', sym=None):
        self.sh.observe({'event': 'sell', 'time': self.now, 'buy_id': bid_id, 'symbol': sym, 'entry': entry, 'exit': exit_px, 'qty': 1,
                         'gross': round((exit_px - entry) * 100, 2), 'reason': reason, 'stop_spy': stop, 'peak_bid': peak})
    def rows(self, kind, ev=None):
        out = []
        for p in glob.glob(os.path.join(self.dir.name, 'webull_v12_data', '%s-shadow-*.jsonl' % kind)):
            with open(p, encoding='utf-8') as fh: out += [json.loads(x) for x in fh]
        return [r for r in out if ev is None or r.get('event') == ev]


TREND_UP = [100.0 + 0.03 * i for i in range(40)]     # 09:30-10:09, +1.2 pt: trend day, up
QUIET = [100.0 + (0.05 if i % 2 else 0.0) for i in range(40)]   # range ~0.15%: quiet tape
CALL = 'SPY261124C00101000'


class Flags(unittest.TestCase):
    def test_flags_on_and_log_only(self):
        for f in ('SHADOW_TREND_STOP_ENABLED', 'SHADOW_QUIET_TAPE_ENABLED'):   # switched off 2026-12-10 evening (Cole OK 7:04 PM ET; log-only, losing since Dec 7)
            self.assertIs(getattr(LR, f), False, f)
        for f in ('SHADOW_SPY_TRAIL_ENABLED', 'SHADOW_CLOSE_TRAIL_ENABLED'):
            self.assertIs(getattr(LR, f), True, f)
        self.assertEqual((LR.SHADOW_TREND_STOP_BUFFER_PTS, LR.SHADOW_QUIET_TAPE_PCT, LR.SHADOW_SPY_TRAIL_PTS, LR.SHADOW_SPY_TRAIL_BACKSTOP,
                          LR.SHADOW_CLOSE_TRAIL_FLOOR), (0.5, 0.6, 1.0, 0.25, 0.25))
        self.assertFalse(R.LIVE_REACHABLE); self.assertFalse(R.identity()['live_reachable'])
        self.assertEqual(R.config()['trail_give'], LR.OPTION_TRAIL_GIVEBACK)

    def test_module_has_no_order_or_engine_path(self):
        tree = ast.parse((HERE / 'v12_review_shadows.py').read_text(encoding='utf-8'))
        mods = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import): mods |= {a.name for a in n.names}
            elif isinstance(n, ast.ImportFrom): mods.add(n.module)
        self.assertTrue(mods <= {'datetime', 'json', 'os', 'threading', 'time', 'v11_rules', 'v12_local_rules', 'v11_ai_features'}, mods)
        names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertFalse(names & {'send_order', 'place', 'cancel', 'make_packet', 'event', 'scheduler', 's'}, names)
        self.assertNotIn("'watch_quotes'", (HERE / 'v12_review_shadows.py').read_text(encoding='utf-8'))


class TrendStop(unittest.TestCase):
    def setUp(self):   # the trendstop shadow is off on the desk since 2026-12-10; its scoring math is still tested with it on
        p = mock.patch.object(LR, 'SHADOW_TREND_STOP_ENABLED', True); p.start(); self.addCleanup(p.stop)
    @_old_trail_arm
    def test_with_trend_structure_stop_keeps_holding_with_wider_stop(self):
        fx = Fx(TREND_UP, at(10, 10, 6)); fx.spy(101.2); fx.quote(CALL, 2.00)
        fx.buy(CALL, 'CALL', 2.00, 101.00)
        e = fx.rows('trendstop', 'trendstop_entry')[0]
        self.assertEqual((e['day_type'], e['trend_dir'], e['with_trend']), ('trend', 'up', True))
        fx.tick(2, 100.99, CALL, 1.80); fx.sell(1.80, 'AI structure stop invalidated', 2.00, 101.00, 2.05, sym=CALL)
        c = fx.rows('trendstop', 'trendstop_continue')[0]; self.assertAlmostEqual(c['shadow_stop_spy'], 100.50)
        fx.tick(2, 100.70, CALL, 1.70)             # inside the wider stop: still holding
        self.assertEqual(fx.rows('trendstop', 'trendstop_compare'), [])
        fx.tick(2, 101.60, CALL, 2.50)             # recovers, arms the 20/15 trail
        fx.tick(2, 101.50, CALL, 2.10)             # 2.10 <= 2.50 x 0.85 = 2.125 -> trail
        r = fx.rows('trendstop', 'trendstop_compare')[0]
        self.assertEqual((r['real_pl'], r['shadow_pl'], r['delta_vs_live']), (-20.0, 10.0, 30.0)); self.assertIn('Trail', r['shadow_how'])

    def test_wider_stop_can_lose_more(self):
        fx = Fx(TREND_UP, at(10, 10, 6)); fx.spy(101.2); fx.quote(CALL, 2.00)
        fx.buy(CALL, 'CALL', 2.00, 101.00)
        fx.tick(2, 100.99, CALL, 1.80); fx.sell(1.80, 'AI structure stop invalidated', 2.00, 101.00, 2.05, sym=CALL)
        fx.tick(2, 100.60, CALL, 1.50); fx.tick(2, 100.49, CALL, 1.40)
        r = fx.rows('trendstop', 'trendstop_compare')[0]
        self.assertEqual((r['shadow_pl'], r['delta_vs_live']), (-60.0, -40.0)); self.assertIn('wider', r['shadow_how'])

    def test_counter_trend_or_other_exit_is_same_as_live(self):
        fx = Fx(TREND_UP, at(10, 10, 6)); fx.spy(101.2)
        put = 'SPY261124P00101000'
        fx.buy(put, 'PUT', 2.00, 101.40)
        self.assertFalse(fx.rows('trendstop', 'trendstop_entry')[0]['with_trend'])
        fx.tick(2, 101.41, put, 1.80); fx.sell(1.80, 'AI structure stop invalidated', 2.00, 101.40, 2.0, sym=put)
        r = fx.rows('trendstop', 'trendstop_compare')[0]
        self.assertEqual((r['shadow_pl'], r['delta_vs_live']), (-20.0, 0.0)); self.assertIn('same as live', r['note'])


class QuietTape(unittest.TestCase):
    def setUp(self):   # the quiettape shadow is off on the desk since 2026-12-10; its scoring math is still tested with it on
        p = mock.patch.object(LR, 'SHADOW_QUIET_TAPE_ENABLED', True); p.start(); self.addCleanup(p.stop)
    def test_quiet_entry_would_block_and_scores_minus_real(self):
        fx = Fx(QUIET, at(10, 10, 6)); fx.spy(100.03)
        fx.buy(CALL, 'CALL', 2.0, 99.9)
        e = fx.rows('quiettape', 'quiettape_entry')[0]
        self.assertTrue(e['would_block']); self.assertLess(e['range_pct'], 0.6)
        fx.tick(5, 100.0, CALL, 1.6); fx.sell(1.6, 'AI structure stop invalidated', 2.0, 99.9, 2.0, sym=CALL)
        r = fx.rows('quiettape', 'quiettape_compare')[0]
        self.assertEqual((r['real_pl'], r['shadow_pl'], r['delta_vs_live']), (-40.0, 0.0, 40.0))
        st = fx.rows('quiettape', 'quiettape_state'); self.assertTrue(st and st[0]['quiet'])

    def test_active_tape_not_blocked(self):
        fx = Fx(TREND_UP, at(10, 10, 6)); fx.spy(101.2)
        fx.buy(CALL, 'CALL', 2.0, 101.0)
        self.assertFalse(fx.rows('quiettape', 'quiettape_entry')[0]['would_block'])
        fx.tick(5, 101.3, CALL, 2.3); fx.sell(2.3, 'AI exit: x', 2.0, 101.0, 2.3, sym=CALL)
        self.assertEqual(fx.rows('quiettape', 'quiettape_compare')[0]['delta_vs_live'], 0.0)


class SpyTrail(unittest.TestCase):
    def test_fires_on_one_point_retrace_while_real_open(self):
        fx = Fx(TREND_UP, at(10, 10, 6)); fx.spy(101.2); fx.quote(CALL, 2.0)
        fx.buy(CALL, 'CALL', 2.0, 100.5)
        fx.tick(2, 101.5, CALL, 2.45)              # armed (+22%), best SPY 101.5
        fx.tick(2, 102.4, CALL, 2.90)              # new best
        fx.tick(2, 101.45, CALL, 2.60)             # 0.95 off: not yet
        self.assertEqual(fx.rows('spytrail', 'spytrail_would_exit'), [])
        fx.tick(2, 101.39, None, None)             # 1.01 off -> sells at last bid 2.60
        w = fx.rows('spytrail', 'spytrail_would_exit')[0]; self.assertEqual(w['bid'], 2.60)
        fx.tick(2, 101.2, CALL, 2.40); fx.sell(2.40, 'Trail +20/15: x', 2.0, 100.5, 2.90, sym=CALL)
        r = fx.rows('spytrail', 'spytrail_compare')[0]
        self.assertEqual((r['real_pl'], r['shadow_pl'], r['delta_vs_live']), (40.0, 60.0, 20.0))

    def test_holds_past_live_trail_then_backstop(self):
        fx = Fx(TREND_UP, at(10, 10, 6)); fx.spy(101.2); fx.quote(CALL, 2.0)
        fx.buy(CALL, 'CALL', 2.0, 100.5)
        fx.tick(2, 101.6, CALL, 2.60); fx.tick(2, 101.3, CALL, 2.20)
        fx.sell(2.20, 'Trail +20/15: bid 2.20', 2.0, 100.5, 2.60, sym=CALL)    # live trail sold; shadow keeps holding
        self.assertTrue(fx.rows('spytrail', 'spytrail_continue'))
        fx.tick(2, 101.4, CALL, 2.30); fx.tick(2, 101.3, CALL, 1.95)          # 1.95 <= 2.60 x 0.75 -> backstop
        r = fx.rows('spytrail', 'spytrail_compare')[0]
        self.assertEqual((r['shadow_pl'], r['delta_vs_live']), (-5.0, -25.0)); self.assertIn('backstop', r['shadow_how'])

    def test_real_stop_exit_same_as_live(self):
        fx = Fx(TREND_UP, at(10, 10, 6)); fx.spy(101.2); fx.quote(CALL, 2.0)
        fx.buy(CALL, 'CALL', 2.0, 101.0)
        fx.tick(2, 100.99, CALL, 1.7); fx.sell(1.7, 'AI structure stop invalidated', 2.0, 101.0, 2.0, sym=CALL)
        r = fx.rows('spytrail', 'spytrail_compare')[0]; self.assertEqual(r['delta_vs_live'], 0.0)


class CloseTrail(unittest.TestCase):
    def test_needs_the_minute_close_below_the_trail(self):
        t0 = at(10, 10, 6)
        fx = Fx(TREND_UP, t0); fx.spy(101.2); fx.quote(CALL, 2.0)
        fx.buy(CALL, 'CALL', 2.0, 100.5)
        fx.tick(10, 101.6, CALL, 2.60)                 # armed, trail level 2.21
        fx.tick(10, 101.4, CALL, 2.15)                 # dips below inside the minute ...
        fx.tick(10, 101.5, CALL, 2.40)                 # ... but recovers before the minute closes
        fx.tick(30, 101.5, CALL, 2.40)                 # next minute: last bid 2.40 > 2.21 -> no sell
        self.assertEqual(fx.rows('closetrail', 'closetrail_would_exit'), [])
        fx.tick(20, 101.3, CALL, 2.18)                 # last bid of this minute 2.18 <= 2.21
        fx.tick(45, 101.3, CALL, 2.25)                 # new minute -> sells at 2.25
        w = fx.rows('closetrail', 'closetrail_would_exit')[0]
        self.assertEqual(w['bid'], 2.25); self.assertIn('1-min close', w['how'])

    def test_floor_sells_at_once(self):
        fx = Fx(TREND_UP, at(10, 10, 6)); fx.spy(101.2); fx.quote(CALL, 2.0)
        fx.buy(CALL, 'CALL', 2.0, 100.5)
        fx.tick(5, 101.6, CALL, 2.80); fx.tick(5, 101.2, CALL, 2.09)   # 2.09 <= 2.80 x 0.75 = 2.10
        self.assertIn('floor', fx.rows('closetrail', 'closetrail_would_exit')[0]['how'])


class NeverRaises(unittest.TestCase):
    def test_garbage_and_unwritable_folder(self):
        sh = R.ReviewShadows('/does/not/exist', market={'bars': None, 'spy': 'x', 'options': None}, engine=Strict(), clock=lambda: at(10, 0))
        for row in (None, 1, {}, {'event': 'buy'}, {'event': 'buy', 'buy_id': 'x', 'entry': 'bad'}, {'event': 'sell', 'buy_id': 'x', 'gross': None}):
            self.assertIsNone(sh.observe(row))
        self.assertIsNone(sh.step(at(10, 1)))


class TraderWiring(unittest.TestCase):
    def test_trader_uses_review_shadows_wrapped_and_old_trackers_are_gone(self):
        src = (HERE / 'SPY_V12_TRADER.py').read_text(encoding='utf-8'); lines = src.splitlines()
        hits = [i for i, l in enumerate(lines) if re.search(r'\breview\.(step|observe)\(', l)]
        self.assertEqual(len(hits), 2)
        for i in hits:
            self.assertTrue(lines[i].lstrip().startswith('try:') and lines[i + 1].lstrip().startswith('except Exception'), lines[i])
        for gone in ('import v12_shadow;', 'v12_shadow_trackers', 'trackers.', 'shadow.step('):
            self.assertNotIn(gone, src)
        self.assertIn("'review_shadows': v12_review_shadows.identity() if review else", src)
        for f in ('v12_shadow.py', 'v12_shadow_trackers.py', 'shadow_trackers_summary.py'):
            self.assertFalse((HERE / f).exists(), f)


class Summary(unittest.TestCase):
    def test_scores_from_logs(self):
        import review_shadows_summary as S
        with tempfile.TemporaryDirectory() as d:
            rows = {'trendstop': [{'event': 'trendstop_compare', 'buy_id': 'a', 'real_pl': -20, 'shadow_pl': 10, 'delta_vs_live': 30},
                                  {'event': 'trendstop_compare', 'buy_id': 'b', 'real_pl': 15, 'shadow_pl': 15, 'delta_vs_live': 0},
                                  {'event': 'trendstop_compare', 'buy_id': 'c', 'real_pl': 5, 'shadow_pl': None, 'delta_vs_live': None}],
                    'quiettape': [{'event': 'quiettape_compare', 'buy_id': 'a', 'real_pl': -20, 'shadow_pl': 0, 'delta_vs_live': 20, 'would_block': True}]}
            for k, rs in rows.items():
                with open(os.path.join(d, '%s-shadow-%s.jsonl' % (k, DAY)), 'w') as fh: fh.write(''.join(json.dumps(r) + '\n' for r in rs))
            sc = S.score_day(DAY, d)
            self.assertEqual((sc['trendstop']['live'], sc['trendstop']['shadow'], sc['trendstop']['delta'], sc['trendstop']['changed'],
                              sc['trendstop']['unresolved']), (-5.0, 25.0, 30.0, 1, 1))
            self.assertEqual((sc['quiettape']['delta'], sc['quiettape']['blocked']), (20.0, 1))
            self.assertTrue(sc['spytrail'].get('missing'))


if __name__ == '__main__':
    unittest.main()
