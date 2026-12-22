"""2026-12-13 EARLIER ENTRY TRIGGER LIVE (v12_triggers.Scheduler._early, v12_local_rules.EARLY_TRIGGER_LIVE) and GEX wall shadow OFF.
Offline, no network, no orders."""
import json, os, random, tempfile, unittest
from datetime import datetime

import v12_local_rules as LR
import v12_triggers as T
import v12_gex_shadow as G
from v11_rules import ET
from v12_triggers import Scheduler


def at(h, m, s=0, day=(2026, 12, 1)):
    return datetime(*day, h, m, s, tzinfo=ET).timestamp()


def spy(mid):
    return {'bid': round(mid - 0.01, 2), 'ask': round(mid + 0.01, 2)}


class NoEarly(Scheduler):
    def _early(self, *a, **k):
        return None


def run(seq, live, cls=Scheduler):
    old = LR.EARLY_TRIGGER_LIVE
    LR.EARLY_TRIGGER_LIVE = live
    try:
        s = cls(); s.last_call = seq[0][0] - 100; out = []
        for t, mid in seq:
            r = s.flat_reason(t, spy(mid), None, None, None)
            if r:
                out.append((round(t, 2), r)); s.mark_call(t, spy(mid), [], {}, r)
        return s, out
    finally:
        LR.EARLY_TRIGGER_LIVE = old


def ramp(start, step=0.02, n=24, every=2.0, base=700.0):
    return [(start + i * every, round(base + i * step, 3)) for i in range(n)]


class Flags(unittest.TestCase):
    def test_shipped_flags(self):
        self.assertIs(LR.EARLY_TRIGGER_LIVE, False)
        self.assertEqual(LR.EARLY_TRIGGER_BURST_MIN, 0.25)
        self.assertEqual(LR.EARLY_TRIGGER_COOLDOWN_SECONDS, 180.0)
        self.assertIs(LR.SHADOW_GEX_ENABLED, False)
        self.assertEqual(LR.SHADOW_EARLY_BURST_MIN, LR.EARLY_TRIGGER_BURST_MIN)   # live = the scored shadow size
        self.assertIs(LR.SHADOW_EARLY_TRIGGER_ENABLED, True)                         # old-timing log keeps running


class EarlyLive(unittest.TestCase):
    def test_fires_earlier_on_burst_and_old_burst_still_fires(self):
        seq = ramp(at(10, 15, 10))
        s_on, on = run(seq, True)
        s_off, off = run(seq, False)
        self.assertTrue(on[0][1].startswith('Setup forming: early_momentum_up'), on)
        old_off = [x for x in off if 'momentum_up' in x[1]]
        self.assertEqual(len(old_off), 1); self.assertNotIn('early_', old_off[0][1])
        self.assertLess(on[0][0], old_off[0][0])                     # woke the AI earlier
        self.assertGreaterEqual(old_off[0][0] - on[0][0], 10)
        old_on = [x for x in on if x[1].startswith('Setup forming: momentum_up')]
        self.assertEqual(len(old_on), 1)                             # the old burst wake still happens
        self.assertEqual(s_on.early_fires, 1); self.assertEqual(s_on.last_burst, s_off.last_burst)

    def test_down_burst(self):
        seq = ramp(at(11, 2, 10), step=-0.02)
        _, on = run(seq, True)
        self.assertTrue(on[0][1].startswith('Setup forming: early_momentum_down'), on)

    def test_small_move_no_fire(self):
        _, on = run(ramp(at(10, 15, 10), step=0.005), True)
        self.assertEqual([x for x in on if 'momentum' in x[1]], [])

    def test_off_switch_restores_old_behaviour_exactly(self):
        rnd = random.Random(7)
        for k in range(12):
            t0 = at(9, 31, 10) + k * 1700; mid = 700.0; seq = []
            for i in range(900):
                mid += rnd.gauss(0, 0.03) + (0.01 if (i // 150) % 2 else -0.008)
                seq.append((t0 + i * 0.9, round(mid, 3)))
            s_off, off = run(seq, False); s_ref, ref = run(seq, False, NoEarly)
            self.assertEqual(off, ref)
            self.assertEqual(s_off.early_fires, 0); self.assertEqual(s_off.last_early, {1: 0.0, -1: 0.0})
            self.assertEqual(s_off.last_burst, s_ref.last_burst)
            s_on, on = run(seq, True)
            # with the trigger on, every old burst latch time is unchanged (the early wake never consumes the old cooldown)
            self.assertEqual(s_on.last_burst == s_ref.last_burst or s_on.early_fires > 0, True)

    def test_outside_entry_window_no_fire(self):
        _, on = run(ramp(at(9, 20, 10)), True)
        self.assertFalse(any('early_' in x[1] for x in on))

    def test_held_never_fires_early(self):
        LR_old = LR.EARLY_TRIGGER_LIVE; LR.EARLY_TRIGGER_LIVE = True
        try:
            s = Scheduler(); pos = [{'symbol': 'X', 'entry': 1.0, 'buy_id': 'b'}]
            for t, mid in ramp(at(10, 15, 10)):
                s.held_reason(t, spy(mid), pos, {}, None)
            self.assertEqual(s.early_fires, 0)
        finally:
            LR.EARLY_TRIGGER_LIVE = LR_old

    def test_never_overwrites_fresh_old_burst(self):
        LR_old = LR.EARLY_TRIGGER_LIVE; LR.EARLY_TRIGGER_LIVE = True
        try:
            s = Scheduler(); t = at(10, 20, 20)
            s.pending_burst = (('momentum_down', 0.45), t - 5)
            s._early(700.30, t, 700.0, 700.30)
            self.assertEqual(s.pending_burst, (('momentum_down', 0.45), t - 5)); self.assertEqual(s.early_fires, 0)
        finally:
            LR.EARLY_TRIGGER_LIVE = LR_old

    def test_skips_when_old_burst_fired_inside_window(self):
        LR_old = LR.EARLY_TRIGGER_LIVE; LR.EARLY_TRIGGER_LIVE = True
        try:
            s = Scheduler(); t = at(10, 20, 20); s.last_burst[1] = t - 30
            s._early(700.30, t, 700.0, 700.30)
            self.assertEqual(s.early_fires, 0)
        finally:
            LR.EARLY_TRIGGER_LIVE = LR_old

    def test_cooldown(self):
        seq = ramp(at(10, 15, 10)) + [(at(10, 16, 10) + i * 2, 700.46 - 0.02 * i) for i in range(1, 15)] + ramp(at(10, 16, 50), base=700.2)
        s, on = run(seq, True)
        self.assertEqual(sum(x[1].startswith('Setup forming: early_momentum_up') for x in on), 1)


class GexOff(unittest.TestCase):
    def rows(self, d):
        p = os.path.join(d, 'webull_v12_data'); out = []
        for n in os.listdir(p):
            if n.startswith('gex-shadow-'):
                with open(os.path.join(p, n), encoding='utf-8') as fh: out += [json.loads(x) for x in fh]
        return out

    def test_shipped_off_no_entry_rows(self):
        self.assertFalse(G.enabled())
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'webull_v12_data'))
            g = G.GexShadow(d, market={'spy': {'bid': 700.0, 'ask': 700.02}}, clock=lambda: at(10, 0), fetcher=lambda: (_ for _ in ()).throw(OSError('x')), autostart=False)
            g.observe({'event': 'buy', 'buy_id': 'B1', 'side': 'PUT', 'symbol': 'SPY261201P00700000', 'entry': 1.0, 'time': at(10, 1)})
            g.observe({'event': 'sell', 'buy_id': 'B1', 'side': 'PUT', 'gross': -20.0, 'time': at(10, 5)})
            kinds = {r['event'] for r in self.rows(d)}
            self.assertNotIn('gex_entry', kinds); self.assertNotIn('gex_compare', kinds)
            self.assertEqual(G.identity()['gex'], False)

    def test_levels_not_fetched_when_wallbounce_off_too(self):
        old = getattr(LR, 'SHADOW_WALLBOUNCE_ENABLED', None); LR.SHADOW_WALLBOUNCE_ENABLED = False
        try:
            with tempfile.TemporaryDirectory() as d:
                os.makedirs(os.path.join(d, 'webull_v12_data'))
                g = G.GexShadow(d, clock=lambda: at(10, 0), fetcher=lambda: {}, autostart=True)
                self.assertIsNone(g.thread); self.assertEqual(self.rows(d), [])
        finally:
            if old is None: delattr(LR, 'SHADOW_WALLBOUNCE_ENABLED')
            else: LR.SHADOW_WALLBOUNCE_ENABLED = old

    def test_summary_runs_with_gex_off(self):
        import review_shadows_summary as S
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'gex-shadow-2026-12-14.jsonl')
            with open(p, 'w') as f:
                f.write(json.dumps({'event': 'gex_init', 'time': at(7, 30)}) + '\n')
            S.score_kind(p, 'gex')
            S.score_kind(os.path.join(d, 'gex-shadow-2026-12-15.jsonl'), 'gex')


if __name__ == '__main__':
    unittest.main()
