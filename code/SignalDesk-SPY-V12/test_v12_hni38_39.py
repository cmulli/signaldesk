"""HNI-38 (day tag, display only) and HNI-39 (fill-fix shadow, log only) tests."""
import copy, hashlib, json, tempfile, unittest
from unittest import mock
from datetime import datetime
from pathlib import Path
import v12_local_rules as LR
import v12_fillfix_shadow as FS
from v11_rules import ET

ROOT = Path(__file__).resolve().parent
BK = ROOT / 'backups' / 'hni38-39-20261202-164047'


def ts(h, m, day=(2026, 12, 2)):
    return datetime(*day, h, m, tzinfo=ET).timestamp()


def bars(n, base=700.0, step=0.01):
    t0 = ts(9, 30); out = []
    for i in range(n):
        c = base + (i % 5) * step
        out.append({'ts': t0 + 60 * i, 'open': c, 'high': c + .05, 'low': c - .05, 'close': c, 'volume': 1000})
    return out


class DayTag(unittest.TestCase):
    def test_pending_before_10(self):
        b = bars(20); t = LR.chop_day_display(b, b[-1]['ts'] + 65)   # 09:50
        self.assertEqual(t['label'], 'Day: Pending'); self.assertEqual(t['day_type'], 'pending')
        self.assertIsNotNone(t['call_level'])      # levels still live

    def test_chop_and_normal_with_range(self):
        b = bars(70); t = LR.chop_day_display(b, b[-1]['ts'] + 65)   # 10:40
        self.assertEqual(t['label'], 'Day: Chop'); self.assertEqual(t['limit_pct'], LR.CHOP_DAY_H60_PCT); self.assertLess(t['open_range_pct'], 1.0)
        wide = bars(70)
        for i, r in enumerate(wide[:60]):
            r['high'] += i * 0.2
        t2 = LR.chop_day_display(wide, wide[-1]['ts'] + 65)
        self.assertEqual(t2['label'], 'Day: Normal'); self.assertEqual(t2['day_type'], 'trend')

    def test_levels_match_break_eval(self):
        b = bars(80); now = b[-1]['ts'] + 65
        tag = LR.chop_day_display(b, now)
        self.assertEqual(tag['level_bars'], LR.CHOP_DAY_BREAK_BARS)
        # next completed bar: the eval's range_edge (prior 60 bars) must equal the displayed level
        nxt = dict(b[-1]); nxt['ts'] = b[-1]['ts'] + 60; nxt['close'] = 701.0; nxt['high'] = 701.1
        b2 = b + [nxt]; now2 = nxt['ts'] + 65
        self.assertEqual(LR.chop_day_break_eval('CALL', b2, None, now2)['range_edge'], round(tag['call_level'], 3))
        self.assertEqual(LR.chop_day_break_eval('PUT', b2, None, now2)['range_edge'], round(tag['put_level'], 3))

    def test_shadow_upgrade_note(self):
        b = bars(100)
        for r in b[60:]:
            r['high'] += 10; r['close'] += 9
        with mock.patch.object(LR, 'DAY_TREND_UPGRADE_ENABLED', True):
            t = LR.chop_day_display(b, b[-1]['ts'] + 65)
        self.assertEqual(t['label'], 'Day: Trend'); self.assertTrue(t['upgraded'])   # HNI-45: live upgrade (session range >= 1.0%)
        with mock.patch.object(LR, 'DAY_TREND_UPGRADE_ENABLED', False):   # ignored: upgrade is fixed on
            t = LR.chop_day_display(b, b[-1]['ts'] + 65)
        self.assertEqual(t['label'], 'Day: Trend'); self.assertTrue(t['upgraded'])

    def test_fail_open_and_no_decision_change(self):
        self.assertEqual(LR.chop_day_display(None, 0)['label'], 'Day: Pending')
        self.assertEqual(LR.chop_day_display([{'ts': 'x'}], 5)['label'], 'Day: Pending')
        b = bars(80); now = b[-1]['ts'] + 65; before = LR.chop_day_break_eval('CALL', b, None, now)
        LR.chop_day_display(b, now)
        self.assertEqual(before, LR.chop_day_break_eval('CALL', b, None, now))


def mkq(ask):
    return {'ask': ask, 'bid': ask - .02, 'ts': 1}


class FakeEngine:
    def __init__(self, pending):
        self.s = {'lanes': {'0DTE': {'pending': pending, 'position': None}}}


class FillFix(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.old = FS.LOG_DIR; FS.LOG_DIR = Path(self.tmp.name); FS._TRACKS.clear()
        self.old_flag = LR.FILL_FIX_SHADOW_ENABLED

    def tearDown(self):
        FS.LOG_DIR = self.old; LR.FILL_FIX_SHADOW_ENABLED = self.old_flag; self.tmp.cleanup()

    def pend(self, **kw):
        p = {'kind': 'buy', 'id': 'o1', 'sent_at': 1000.0, 'contract': {'symbol': 'SPY261202C00700000'}, 'confirmed_limit': 1.05,
             'entry_price_cap': 1.15, 'attempt': 1}
        p.update(kw); return p

    def rows(self):
        out = []
        for f in Path(self.tmp.name).glob('fillfix-shadow-*.jsonl'):
            out += [json.loads(l) for l in f.read_text().splitlines()]
        return out

    def run_scenario(self, asks, cancel_reason='AI entry decision expired'):
        p = self.pend(); eng = FakeEngine(p); sym = p['contract']['symbol']
        for i, a in enumerate(asks):
            t = 1000.0 + i
            if i == 3: p['cancel_reason'] = cancel_reason; p['cancel_at'] = t
            if i == 4: eng.s['lanes']['0DTE']['pending'] = None     # live engine abandoned the order
            FS.observe(eng, t, {sym: mkq(a)})
        return self.rows()

    def test_fills_when_resting(self):
        r = self.run_scenario([1.04, 1.04, 1.05, 1.05, 1.05, 1.04, 1.04, 1.04, 1.04, 1.04])
        self.assertEqual(len(r), 1); self.assertTrue(r[0]['would_fill']); self.assertEqual(r[0]['would_fill_price'], 1.04)
        self.assertEqual(r[0]['live_cancel_reason'], 'AI entry decision expired')

    def test_reprice_once_within_cap(self):
        r = self.run_scenario([1.10, 1.10, 1.10, 1.10, 1.10, 1.10, 1.10, 1.10, 1.10, 1.10])
        self.assertTrue(r[0]['would_fill']); self.assertTrue(r[0]['repriced']); self.assertEqual(r[0]['reprice_limit'], 1.11)
        self.assertEqual(r[0]['would_fill_price'], 1.10)

    def test_cap_blocks_reprice(self):
        r = self.run_scenario([1.30] * 10)
        self.assertFalse(r[0]['would_fill']); self.assertTrue(r[0]['reprice_blocked_by_cap'])

    def test_chart_changed_logged_other_reasons_ignored(self):
        self.assertEqual(len(self.run_scenario([1.04] * 10, 'Completed chart changed after AI decision')), 1)
        FS._TRACKS.clear()
        self.assertEqual(len(self.rows()), 1)
        self.run_scenario([1.04] * 10, 'Entry unfilled for 8 seconds after acknowledgement')
        self.assertEqual(len(self.rows()), 1)    # nothing new

    def test_does_not_mutate_engine_and_fails_open(self):
        p = self.pend(cancel_reason='AI entry decision expired'); eng = FakeEngine(p); snap = copy.deepcopy(eng.s)
        for i in range(12):
            FS.observe(eng, 1000.0 + i, {p['contract']['symbol']: mkq(1.04)})
        self.assertEqual(snap, eng.s)
        for bad in (None, object(), FakeEngine('x'), FakeEngine({'kind': 'buy', 'id': 1, 'sent_at': 'z'})):
            self.assertIsNone(FS.observe(bad, 5.0, None))
        FS.LOG_DIR = Path(self.tmp.name) / 'a' / 'b'; FS.LOG_DIR.parent.mkdir(); (FS.LOG_DIR.parent / 'b').write_text('file blocks mkdir')
        FS._TRACKS.clear(); n0 = len(self.rows()); self.run_scenario([1.04] * 10); self.assertEqual(len(self.rows()), n0)    # write failure swallowed, no exception

    def test_live_order_path_untouched(self):
        if not BK.exists():
            self.skipTest('needs the source desk backup folder, which is not shipped')
        sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
        for f in ('v11_entries.py', 'v11_ai_limits.py', 'v11_execution.py', 'v12_ai_provider.py'):
            if (BK / f).exists():
                self.assertEqual(sha(ROOT / f), sha(BK / f), f)
        import v11_ai_limits
        self.assertEqual(v11_ai_limits.ENTRY_SEND_SECONDS, 3.0)
        cur = (ROOT / 'v11_ai_engine.py').read_text(encoding='utf-8'); old = (BK / 'v11_ai_engine.py').read_text(encoding='utf-8')
        # HNI-45 (2026-12-03) deliberately changed the live entry path (fill fix, day-state hook), tested in test_v12_hni45.
        # The HNI-38/39 invariant is checked on HNI-45's own pre-change backup; HNI-45 may replace at most 2 old lines.
        # 2026-12-06: the 4-line chop filter A hook was removed from apply_decision (the owner-approved); exclude those lines here.
        bk45 = sorted((ROOT / 'backups').glob('hni45-*/v11_ai_engine.py'))
        if bk45:
            pre = bk45[0].read_text(encoding='utf-8')
            removed = set(pre.splitlines()) - set(cur.splitlines())
            removed -= {l for l in removed if 'CHOP_FILTER_A' in l or 'chop_filter_a' in l}
            self.assertLessEqual(len(removed), 2, removed)
            cur = pre
        added = [l for l in cur.splitlines() if l not in old.splitlines() and not any(k in l for k in ('c15', 'chase15', 'HNI-43'))]  # HNI-43 chase-filter hook lines are tested in test_v12_hni43_chase15
        self.assertEqual(len(added), 2); self.assertTrue(any('fillfix' in l for l in added)); self.assertTrue(all(l in cur.splitlines() for l in old.splitlines()))
        self.assertEqual(len([l for l in cur.splitlines() if not any(k in l for k in ('c15', 'chase15', 'HNI-43'))]) - len(old.splitlines()), 3)

    def test_flag_exposed(self):
        self.assertTrue(LR.FILL_FIX_SHADOW_ENABLED); self.assertTrue(LR.public_entry_filters()['fill_fix_shadow_enabled'])


if __name__ == '__main__':
    unittest.main()