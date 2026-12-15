import datetime as dt, glob, json, os, re, tempfile, unittest
from pathlib import Path
import v12_alttrail_shadow as A
from v11_rules import ET
HERE = Path(__file__).resolve().parent
def at(h, m, s=0): return dt.datetime(2026, 12, 8, h, m, s, tzinfo=ET).timestamp()


def _old_trail_arm(fn):   # 2026-12-16: the live trail is 30/15 (TRAIL30_LIVE); this test checks the old +20/15 mechanics
    import functools, v12_local_rules as _LR
    @functools.wraps(fn)
    def w(*a, **k):
        old = _LR.OPTION_TRAIL_ARM; _LR.OPTION_TRAIL_ARM = 0.20
        try: return fn(*a, **k)
        finally: _LR.OPTION_TRAIL_ARM = old
    return w


class M:
    def __init__(self): self.market = {'options': {}, 'spy': {'bid': 720.0, 'ask': 720.02, 'received': 0}}
    def q(self, sym, bid, t): self.market['options'][sym] = {'symbol': sym, 'bid': bid, 'ask': bid + 0.01, 'received': t, 'delay': 0, 'bid_size': 5}


class Alt(unittest.TestCase):
    def rows(self, d, k):
        out = []
        for p in glob.glob(os.path.join(d, 'webull_v12_data', k + '-shadow-*.jsonl')):
            out += [json.loads(x) for x in open(p)]
        return out

    def run_trade(self, entry, path, sell_reason='Trail +20/15: bid x'):
        """path = [(minute_offset, bid)] after entry at 10:00; real sell at the last point."""
        d = tempfile.mkdtemp(); os.makedirs(os.path.join(d, 'webull_v12_data'))
        m = M(); sh = A.AltTrailShadows(d, market=m.market, clock=lambda: at(10, 0))
        sym = 'SPY261208C00720000'
        sh.observe({'event': 'buy', 'time': at(10, 0), 'buy_id': 'B1', 'symbol': sym, 'side': 'CALL', 'entry': entry, 'stop_spy': 719.0})
        for off, bid in path:
            t = at(10, 0) + off * 60; m.q(sym, bid, t); sh.step(t)
        t = at(10, 0) + path[-1][0] * 60 + 1
        last = path[-1][1]
        sh.observe({'event': 'sell', 'time': t, 'buy_id': 'B1', 'symbol': sym, 'side': 'CALL', 'entry': entry, 'exit': last,
                    'gross': round((last - entry) * 100, 2), 'reason': sell_reason, 'peak_bid': max(b for _, b in path)})
        return d, sh, m, sym

    def test_params(self):
        c = A.config()
        self.assertEqual(A.trail_params('trail30', 2.0, c)[:2], (0.30, 0.15))
        self.assertEqual(A.trail_params('cheaptrail', 1.0, c)[:3], (0.30, 0.25, True))
        self.assertFalse(A.trail_params('cheaptrail', 1.8, c)[2])

    @_old_trail_arm
    def test_trail30_holds_past_live_trail_exit_then_sells_on_its_own_trail(self):
        # entry 1.00: peak 1.25 (+25%) then 1.06 -> live 20/15 trail sold (1.25*0.85=1.0625); shadow trail30 not armed (< +30%)
        d, sh, m, sym = self.run_trade(1.00, [(1, 1.10), (2, 1.25), (3, 1.06)])
        cont = [r for r in self.rows(d, 'trail30') if r['event'] == 'trail30_continue']
        self.assertEqual(len(cont), 1)
        for off, bid in ((4, 1.40), (5, 1.18)):      # +40% peak, then 1.18 <= 1.40*0.85=1.19
            t = at(10, 0) + off * 60; m.q(sym, bid, t); m.market['spy']['received'] = t; sh.step(t)
        c = [r for r in self.rows(d, 'trail30') if r['event'] == 'trail30_compare'][0]
        self.assertEqual((c['real_pl'], c['shadow_pl'], c['delta_vs_live']), (6.0, 18.0, 12.0))

    def test_cheaptrail_not_applied_over_150(self):
        d, sh, m, sym = self.run_trade(2.00, [(1, 2.50), (2, 2.10)])
        c = [r for r in self.rows(d, 'cheaptrail') if r['event'] == 'cheaptrail_compare'][0]
        self.assertEqual(c['delta_vs_live'], 0.0); self.assertFalse(c['applies'])

    def test_structure_stop_is_same_as_live(self):
        d, sh, m, sym = self.run_trade(1.00, [(1, 1.05), (2, 0.80)], sell_reason='AI structure stop invalidated')
        for k in ('trail30', 'cheaptrail'):
            c = [r for r in self.rows(d, k) if r['event'] == k + '_compare'][0]
            self.assertEqual(c['delta_vs_live'], 0.0); self.assertIn('same as live', c['note'])

    def test_garbage_never_raises(self):
        sh = A.AltTrailShadows('/does/not/exist', market={'options': None}, clock=lambda: at(11, 0))
        for row in (None, 1, {}, {'event': 'buy'}, {'event': 'sell', 'buy_id': 'x'}): self.assertIsNone(sh.observe(row))
        self.assertIsNone(sh.step())

class FillConvention(unittest.TestCase):
    """Dec 8 09:57 724P: bought 1.77, peak 2.48 at 10:00:00, profit-lock trigger 10:00:06 (bid 2.23), live sell fill 2.42 at
    10:00:11. The old scoring used the trigger bid 2.23 -> shadow +46 vs live +65 = -$19 bid-vs-fill artifact."""
    PATH = [(0, 1.78), (20, 1.81), (49, 1.89), (104, 1.75), (115, 1.87), (144, 2.06), (151, 2.46), (168, 2.24),
            (169, 2.48), (172, 2.24), (175, 2.23), (178, 2.33), (180, 2.46)]

    def replay(self, live_trigger_at=175, live_sell_at=180, live_exit=2.42, extra_shadow_bids=()):
        d = tempfile.mkdtemp(); os.makedirs(os.path.join(d, 'webull_v12_data'))
        m = M(); sh = A.AltTrailShadows(d, market=m.market, clock=lambda: at(9, 57, 11))
        sym = 'SPY261208P00724000'; t0 = at(9, 57, 11)
        sh.observe({'event': 'buy', 'time': t0, 'buy_id': 'B957', 'symbol': sym, 'side': 'PUT', 'entry': 1.77, 'stop_spy': 724.52})
        for off, bid in self.PATH:
            t = t0 + off; m.q(sym, bid, t); sh.step(t)
            if off == live_trigger_at:
                sh.observe({'event': 'exit_trigger', 'time': t, 'symbol': sym, 'reason': 'Profit lock: bid 2.23 gave back 35% of the gain from peak 2.48'})
        t = t0 + live_sell_at
        sh.observe({'event': 'sell', 'time': t, 'buy_id': 'B957', 'symbol': sym, 'side': 'PUT', 'entry': 1.77, 'exit': live_exit,
                    'gross': round((live_exit - 1.77) * 100, 2), 'peak_bid': 2.48,
                    'reason': 'Profit lock: bid 2.23 gave back 35% of the gain from peak 2.48 (entry 1.77)'})
        for off, bid in extra_shadow_bids:
            m.q(sym, bid, t0 + off); sh.step(t0 + off)
        return {k: [r for r in self.rows(d, k) if r['event'] == k + '_compare'] for k in ('trail30', 'cheaptrail')}

    def rows(self, d, k):
        out = []
        for p in glob.glob(os.path.join(d, 'webull_v12_data', k + '-shadow-*.jsonl')):
            out += [json.loads(x) for x in open(p)]
        return out

    def test_957_724p_same_exit_moment_uses_live_fill(self):
        res = self.replay()
        for k, rows in res.items():
            self.assertEqual(len(rows), 1, k)
            c = rows[0]
            self.assertIn('shadow sold first', c['note'])
            self.assertEqual((c['real_pl'], c['shadow_pl'], c['delta_vs_live']), (65.0, 65.0, 0.0), k)
            self.assertIn('live fill', c['note'])

    def test_shadow_sold_first_earlier_uses_bid_at_trigger_plus_2s(self):
        # live exit trigger 10 s after the shadow trigger -> not the same moment: bid at shadow trigger +2 s = 2.33
        res = self.replay(live_trigger_at=None)
        for k, rows in res.items():
            c = rows[0]
            self.assertEqual((c['shadow_exit_bid'], c['shadow_pl'], c['delta_vs_live']), (2.33, 56.0, -9.0), k)


class Wiring(unittest.TestCase):
    def test_trader_wrapped(self):
        src = (HERE / 'SPY_V12_TRADER.py').read_text(encoding='utf-8'); lines = src.splitlines()
        for pat in (r'\balt_trail\.observe\(', r'\balt_trail\.step\(', r'\bwall_bounce\.step\('):
            hits = [i for i, l in enumerate(lines) if re.search(pat, l)]
            self.assertEqual(len(hits), 1, pat)
            self.assertTrue(lines[hits[0]].lstrip().startswith('try:') and lines[hits[0] + 1].lstrip().startswith('except Exception'), pat)
        self.assertIn('alt_trail = None', src); self.assertIn('wall_bounce = None', src)
        self.assertFalse(A.LIVE_REACHABLE)

    def test_summary_has_new_kinds(self):
        import review_shadows_summary as S
        for k in ('trail30', 'cheaptrail', 'wallbounce', 'daytag'): self.assertIn(k, S.NAMES)


if __name__ == '__main__':
    unittest.main()
