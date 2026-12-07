"""2026-11-25 (HNI-15/17): local AI liveness must be proven by a real reply; display-only
extended-hours bars and 200-MA; dashboard quote blanking fix."""
import json, os, socket, subprocess, tempfile, threading, time, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from datetime import datetime

import v12_ollama_guard as G
from v12_ai_provider import LOCAL_MODEL
from v11_rules import ET

ROOT = Path(__file__).resolve().parent


class FakeOllama:
    def __init__(self, models=(LOCAL_MODEL,), reply='READY'):
        self.models, self.reply, self.chats = list(models), reply, []
        outer = self

        class H(BaseHTTPRequestHandler):
            def _send(self, obj):
                b = json.dumps(obj).encode(); self.send_response(200)
                self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(b)))
                self.end_headers(); self.wfile.write(b)
            def do_GET(self):
                self._send({'models': [{'name': m} for m in outer.models]})
            def do_POST(self):
                n = int(self.headers.get('Content-Length') or 0); body = json.loads(self.rfile.read(n) or b'{}')
                outer.chats.append(body); self._send({'message': {'role': 'assistant', 'content': outer.reply}})
            def log_message(self, *a): pass
        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.url = 'http://127.0.0.1:%d' % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown(); self.srv.server_close()


def dead_url():
    s = socket.socket(); s.bind(('127.0.0.1', 0)); port = s.getsockname()[1]; s.close()
    return 'http://127.0.0.1:%d' % port


class OllamaLiveness(unittest.TestCase):
    def test_tags_and_live_reply_prove_a_real_answer(self):
        f = FakeOllama()
        try:
            self.assertEqual(G.tags_ok(url=f.url)[:2], (True, True))
            text, lat = G.live_reply(url=f.url)
            self.assertEqual(text, 'READY')
            body = f.chats[-1]
            self.assertEqual(body['model'], LOCAL_MODEL); self.assertEqual(body['keep_alive'], '8h')
            self.assertEqual(body['options']['num_ctx'], 3072, 'same context as decision calls (no reload)')
        finally:
            f.close()

    def test_model_missing_or_empty_reply_is_not_up(self):
        f = FakeOllama(models=('llama3:8b',), reply='')
        try:
            self.assertEqual(G.tags_ok(url=f.url)[:2], (True, False))
            with self.assertRaises(ValueError):
                G.live_reply(url=f.url)
            st = G.ensure(wait=1, url=f.url, say=lambda m: None, _launch=lambda: 'x', _sleep=lambda s: None)
            self.assertFalse(st['ollama_up'])
        finally:
            f.close()

    def test_down_server_is_down(self):
        self.assertFalse(G.tags_ok(url=dead_url(), timeout=0.5)[0])

    def test_ensure_starts_ollama_when_not_answering_then_warms(self):
        url = dead_url(); port = int(url.rsplit(':', 1)[1]); started = []
        holder = {}

        def fake_launch():
            started.append(1)
            f = FakeOllama(); holder['f'] = f
            return 'ollama app.exe'
        # point ensure at the URL the fake will serve on after launch
        def launch_and_redirect():
            r = fake_launch(); holder['url'] = holder['f'].url; return r
        calls = {'n': 0}
        orig = G.tags_ok
        def tags(timeout=3.0, url=None):
            calls['n'] += 1
            return orig(timeout=0.5, url=holder.get('url', url))
        G.tags_ok = tags
        try:
            orig_live = G.live_reply
            G.live_reply = lambda timeout=60, url=None: orig_live(timeout=5, url=holder['url'])
            try:
                msgs = []
                st = G.ensure(wait=5, url=url, say=msgs.append, _launch=launch_and_redirect, _sleep=lambda s: time.sleep(0.05))
            finally:
                G.live_reply = orig_live
        finally:
            G.tags_ok = orig
            if 'f' in holder: holder['f'].close()
        self.assertEqual(started, [1])
        self.assertTrue(st['ollama_up']); self.assertEqual(st['reply'], 'READY'); self.assertTrue(st['last_reply_at'])
        self.assertTrue(any('answered "READY"' in m for m in msgs))

    def test_guard_restarts_when_down_and_reports_real_liveness(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'ollama-health.json'; launches = []
            g = G.Guard(path=path, url=dead_url(), _launch=lambda: launches.append(1) or 'ollama app.exe')
            G.installer_running_orig = G.installer_running
            G.installer_running = lambda: False
            try:
                g.check_once(); g.check_once()
            finally:
                G.installer_running = G.installer_running_orig
            self.assertEqual(launches, [1], 'restart after 2 failed checks')
            st = G.read_status(path=path)
            self.assertIs(st['ollama_up'], False); self.assertTrue(st['down_since']); self.assertTrue(st['last_checked_at'])
            f = FakeOllama()
            try:
                g.url = f.url; g.check_once()
            finally:
                f.close()
            st = G.read_status(path=path)
            self.assertIs(st['ollama_up'], True); self.assertEqual(st['last_reply'], 'READY')
            self.assertTrue(st['last_reply_at']); self.assertIsNone(st['down_since'])
            # stale status (guard not running) is unknown, never "up"
            st = G.read_status(now=time.time() + 3600, path=path)
            self.assertIsNone(st['ollama_up'])
            self.assertIsNone(G.read_status(path=Path(d) / 'missing.json')['ollama_up'])

    def test_trader_health_uses_live_status_not_config(self):
        src = (ROOT / 'SPY_V12_TRADER.py').read_text(encoding='utf-8')
        self.assertIn("'ollama_up'", src); self.assertIn("'last_real_reply_at'", src); self.assertIn("'ollama_checked_at'", src)
        self.assertIn("live.get('ollama_up') is True", src)
        ctl = (ROOT / 'v12_control.py').read_text(encoding='utf-8')
        self.assertIn('Guard(say=console)', ctl)
        for cmd in ('Start-SPY-V12.cmd', 'INSTALL-AND-START.cmd', 'Restart-SPY-V12.cmd'):
            self.assertIn('v12_ollama_warm.py', (ROOT / cmd).read_text(encoding='utf-8'), cmd)

    def test_safety_rules_untouched(self):
        src = (ROOT / 'v12_local_ai.py').read_text(encoding='utf-8')
        self.assertIn("'Local AI unavailable (%s): no entry'", src)
        self.assertIn('def gate_v1(today, warm, price', src)   # HNI-45 added optional sess/day args


class ExtendedBarsDisplayOnly(unittest.TestCase):
    def ts(self, h, m, day='2026-11-25'):
        return datetime.fromisoformat('%sT%02d:%02d:00' % (day, h, m)).replace(tzinfo=ET).timestamp()

    def test_windows(self):
        from v12_ext_bars import ext_need
        self.assertEqual(ext_need(self.ts(7, 45), set()), 'pre')
        self.assertEqual(ext_need(self.ts(16, 30), {'pre'}), 'post')
        self.assertIsNone(ext_need(self.ts(7, 0), set()))
        tries = {}
        self.assertEqual(ext_need(self.ts(11, 0), set(), tries), 'pre', 'restart mid-day loads premarket once')
        self.assertIsNone(ext_need(self.ts(11, 0), {'pre'}, {}))
        for _ in range(3): ext_need(self.ts(19, 0), {'pre'}, tries)
        self.assertIsNone(ext_need(self.ts(19, 0), {'pre'}, tries), 'bounded retries')
        self.assertIsNone(ext_need(self.ts(8, 0, '2026-11-28'), set()), 'weekend')
        t2 = {}
        self.assertEqual(ext_need(self.ts(16, 20), set(), t2), 'pre', 'after-hours restart still loads premarket')
        self.assertEqual(ext_need(self.ts(16, 21), {'pre'}, t2), 'post')

    def test_parse_and_view_have_no_vwap(self):
        from v12_ext_bars import parse_ext, ext_view
        rows = [{'time': int(self.ts(h, m) * 1000), 'open': 700, 'high': 701, 'low': 699, 'close': 700.5, 'volume': 10}
                for h, m in ((7, 29), (7, 30), (9, 29), (9, 30), (16, 0))]
        payload = {'result': [{'symbol': 'SPY', 'result': rows}]}
        pre = parse_ext(payload, self.ts(9, 31), 'pre')
        self.assertEqual([datetime.fromtimestamp(b['ts'], ET).strftime('%H:%M') for b in pre], ['07:30', '09:29'])
        post = parse_ext(payload, self.ts(16, 5), 'post')
        self.assertEqual(len(post), 1)
        v = ext_view({'pre': pre, 'post': post}, self.ts(16, 6))
        self.assertTrue(all('vwap' not in b and 'upper_1' not in b for b in v['pre'] + v['post']))
        self.assertEqual(ext_view({'pre': pre}, self.ts(8, 0, '2026-11-26'))['pre'], [], 'yesterday never shown')

    def test_ext_bars_never_reach_strategy_bars(self):
        src = (ROOT / 'SPY_V12_TRADER.py').read_text(encoding='utf-8')
        self.assertNotIn("bars.set_rest(parsed", src)
        self.assertEqual(src.count("market.setdefault('ext_bars', {})[need] = parsed"), 1)
        self.assertIn("view['ext_bars'] = ext_view(", src)


class Ma200Display(unittest.TestCase):
    def test_ma200(self):
        import SPY_V12_TRADER as T
        prior = [{'ts': i, 'close': 100.0} for i in range(199)]
        bars = [{'ts': 1000 + i, 'close': 102.0} for i in range(3)]
        T.add_ma200(bars, prior)
        self.assertAlmostEqual(bars[0]['ma200'], (199 * 100 + 102) / 200)
        self.assertAlmostEqual(bars[2]['ma200'], (197 * 100 + 3 * 102) / 200)
        few = [{'ts': 1, 'close': 1.0}]
        T.add_ma200(few, [])
        self.assertNotIn('ma200', few[0])


class QuoteBlankingFix(unittest.TestCase):
    def test_dashboard_gating(self):
        html = (ROOT / 'desk_v11.html').read_text(encoding='utf-8')
        self.assertNotIn('now-oq.ts<=5&&now-oq.received<=5', html)
        self.assertIn('ref-oq.received<=12&&ref-oq.ts<=15', html)
        self.assertIn('const uiNum=n=>n!=null&&n!==\'\'&&Number.isFinite(Number(n));', html)
        self.assertIn('const pct=uiNum(bid)&&entry>0', html)
        self.assertIn('/chart_v11.js?v=20261125a', html)



class OllamaLaunchHidden(unittest.TestCase):
    """Moved from test_v12_chop_shadow.py on 2026-12-06 when the old chop-filter SHADOW and
    runner re-entry watch were deleted. These tests cover hidden Ollama launch, which remains live."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.exe = Path(self.tmp.name) / 'ollama.exe'; self.exe.write_text('x')
        self.app = Path(self.tmp.name) / 'ollama app.exe'; self.app.write_text('x')
        G._APP_WAIT['since'] = None

    def test_serve_launched_hidden_when_tray_app_not_running(self):
        calls = []
        with mock.patch.object(G, '_exe_paths', return_value=(self.app, self.exe)), \
             mock.patch.object(G, '_proc_running', return_value=False), \
             mock.patch.object(subprocess, 'Popen', side_effect=lambda a, **k: calls.append((a, k)) or mock.Mock()):
            label = G.launch()
        self.assertEqual(len(calls), 1); args, kw = calls[0]
        self.assertEqual(args, [str(self.exe), 'serve']); self.assertIn('hidden', label)
        self.assertTrue(kw['creationflags'] & G.CREATE_NO_WINDOW)
        if os.name == 'nt':
            self.assertEqual(kw['startupinfo'].wShowWindow, 0)
        self.assertNotIn('ollama app.exe', ' '.join(map(str, args)))

    def test_never_starts_visible_tray_app(self):
        calls = []
        with mock.patch.object(G, '_exe_paths', return_value=(self.app, self.exe)), \
             mock.patch.object(G, '_proc_running', return_value=False), \
             mock.patch.object(subprocess, 'Popen', side_effect=lambda a, **k: calls.append(a) or mock.Mock()):
            G.launch()
        self.assertTrue(all('app.exe' not in str(a) for a in calls))

    def test_does_not_fight_running_tray_app_then_recovers_after_grace(self):
        calls = []
        with mock.patch.object(G, '_exe_paths', return_value=(self.app, self.exe)), \
             mock.patch.object(G, '_proc_running', return_value=True), \
             mock.patch.object(subprocess, 'Popen', side_effect=lambda a, **k: calls.append(a) or mock.Mock()):
            self.assertIn('waiting', G.launch()); self.assertEqual(calls, [])
            G._APP_WAIT['since'] -= G.APP_GRACE + 1
            self.assertIn('hidden', G.launch()); self.assertEqual(len(calls), 1)

    def test_keep_alive_and_model_unchanged(self):
        self.assertEqual(G.KEEP_ALIVE, '8h'); self.assertEqual(G.NUM_CTX, 3072)

if __name__ == '__main__':
    unittest.main()
