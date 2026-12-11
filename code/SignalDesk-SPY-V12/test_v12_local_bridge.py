"""2026-11-20: local Ollama decision bridge (v12_local_ai) tests. No network: Ollama is mocked."""
import copy, datetime as dt, socket, time, unittest, urllib.request
from unittest import mock
import v12_local_ai as LA
from v11_ai_policy import validate

DAY = '2026-11-19'

def bars(n=60, last_up=True):
    t0 = dt.datetime.fromisoformat(DAY + ' 09:30').timestamp(); out = []
    for i in range(n):
        c = 700.0 + (0.12 if i % 2 else -0.12)
        if i == n - 2: c = 699.9
        if i == n - 1: c = 700.1 if last_up else 699.9
        o = out[-1]['close'] if out else 700.0
        out.append({'ts': t0 + 60 * i, 'open': o, 'high': max(o, c) + 0.15, 'low': min(o, c) - 0.15, 'close': c,
                    'volume': 1000 + i, 'vwap': 700.0})
    return out

def packet(held=None, evidence=None, mid=700.12):
    b = bars()
    levels = {'M1:%d:low' % b[-3]['ts']: {'price': 699.55, 'kind': 'low', 'known_at': 1, 'bar_start': b[-3]['ts']},
              'M1:%d:high' % b[-3]['ts']: {'price': 700.6, 'kind': 'high', 'known_at': 1, 'bar_start': b[-3]['ts']}}
    def con(side, strike): return {'symbol': 'SPY261119%s00%d000' % (side[0], strike), 'option_type': side, 'strike_price': '%d.0' % strike,
                                   'expiration_date': DAY, 'root_symbol': 'SPY', 'multiplier': '100', 'def_type': 'STANDARD'}
    cands = {}
    for side in ('CALL', 'PUT'):
        for k in (699, 700, 701):
            c = con(side, k); cands[c['symbol']] = {'lane': '0DTE', 'contract': c, 'quote': {'bid': 1.0, 'ask': 1.02}}
    lanes = {'0DTE': {'position': None, 'pending': False, 'management_evidence': {}}, 'NEXT': {'position': None, 'pending': False, 'management_evidence': {}}}
    if held:
        lanes['0DTE']['position'] = held; lanes['0DTE']['quote'] = {'bid': 1.1, 'ask': 1.12}
        lanes['0DTE']['management_evidence'] = {'exit_evidence': evidence or {}}
    return {'snapshot_id': 'e:1', 'seq': 1, 'spy': {'bid': mid - .01, 'ask': mid + .01}, 'session': {'day': DAY}, 'vwap': {'value': 700.0},
            'context': {'frames': {'M1': {'bars': b}}, 'levels': levels}, 'candidates': cands, 'lanes': lanes, 'review_trigger': 'test'}

POS = {'symbol': 'SPY261119C00700000', 'buy_id': 'b1', 'side': 'CALL', 'entry': 1.0, 'entry_time': dt.datetime.fromisoformat(DAY + ' 10:20').timestamp()}
REV = {'pullback_in_m1_atr': 1.4, 'momentum_fade_flags': ['live_spy_through_m1_ema9_against']}

def asker(action, conf=75, calls=None):
    def ask(model, prompt, timeout=0):
        if calls is not None: calls.append(prompt)
        return {'action': action, 'confidence': conf, 'reason': 'test', 'entry_spy': 0, 'stop_spy': 0, 'target_spy': 0}, True, 0.1, 1, 1
    return ask

class Bridge(unittest.TestCase):
    def test_gate_passes_call_on_fixture(self):
        today, warm = LA.packet_bars(packet()); side, info = LA.gate_v1(today, warm, 700.12)
        self.assertEqual(side, 'CALL', info)
    def test_enter_when_gate_and_local_agree_is_valid(self):
        p = packet(); d, meta = LA.decide(p, asker('ENTER_CALL'))
        rows = validate(copy.deepcopy(d), p); r = rows[0]
        self.assertEqual((r['lane'], r['action']), ('0DTE', 'ENTER')); self.assertEqual(rows[1]['action'], 'WAIT')
        self.assertEqual(r['symbol'], 'SPY261119C00700000')
        self.assertLessEqual(r['entry_high'] - r['entry_low'], 0.2); self.assertTrue(r['entry_low'] <= 700.12 <= r['entry_high'])
        self.assertAlmostEqual(r['stop_spy'], p['context']['levels'][r['stop_level_id']]['price'] - .05)
    def test_local_disagrees_or_low_conf_waits(self):
        for ask in (asker('ENTER_PUT'), asker('WAIT'), asker('ENTER_CALL', conf=40)):
            d, _ = LA.decide(packet(), ask); self.assertEqual([x['action'] for x in d['decisions']], ['WAIT', 'WAIT'])
    def test_gate_no_means_no_model_call(self):
        p = packet(); p['context']['frames']['M1']['bars'] = bars()[:3]; calls = []
        d, meta = LA.decide(p, asker('ENTER_CALL', calls=calls))
        self.assertEqual(calls, []); self.assertEqual(d['decisions'][0]['action'], 'WAIT')
    def test_anti_chase_blocks(self):
        today, warm = LA.packet_bars(packet()); today[-3]['high'] = 701.5
        side, info = LA.gate_v1(today, warm, 700.12); self.assertIsNone(side); self.assertIn('anti-chase', info['why'])
    def test_ollama_down_fails_closed(self):
        def boom(*a, **k): raise ConnectionRefusedError()
        r = LA.decide_result(packet(), boom); self.assertFalse(r['ok']); self.assertIn('no entry', r['error'])
    def test_held_default_hold_without_model(self):
        calls = []; p = packet(held=dict(POS), evidence={'pullback_in_m1_atr': 0.3, 'momentum_fade_flags': []})
        d, _ = LA.decide(p, asker('EXIT', calls=calls)); rows = validate(copy.deepcopy(d), p)
        self.assertEqual(rows[0]['action'], 'HOLD'); self.assertEqual(calls, [])
    def test_held_exit_only_with_reversal(self):
        p = packet(held=dict(POS), evidence=REV); d, _ = LA.decide(p, asker('EXIT')); rows = validate(copy.deepcopy(d), p)
        self.assertEqual(rows[0]['action'], 'EXIT')
        d, _ = LA.decide(packet(held=dict(POS), evidence=REV), asker('WAIT')); self.assertEqual(d['decisions'][0]['action'], 'HOLD')
    def test_held_ollama_down_holds(self):
        def boom(*a, **k): raise TimeoutError()
        r = LA.decide_result(packet(held=dict(POS), evidence=REV), boom); self.assertTrue(r['ok']); self.assertEqual(r['decision']['decisions'][0]['action'], 'HOLD')
    def test_invalid_decision_falls_back_safe(self):
        p = packet(); p['context']['levels'] = {}  # no structure -> no entry
        r = LA.decide_result(p, asker('ENTER_CALL')); self.assertTrue(r['ok']); self.assertEqual(r['decision']['decisions'][0]['action'], 'WAIT')
    def test_worker_interface(self):
        w = LA.LocalWorker(ask=asker('ENTER_CALL')); self.assertIsNone(w.poll())
        self.assertTrue(w.submit(packet())); self.assertFalse(w.submit(packet()))
        r = None
        for _ in range(100):
            r = w.poll()
            if r: break
            time.sleep(.02)
        self.assertTrue(r['ok']); self.assertEqual(r['decision']['decisions'][0]['action'], 'ENTER'); self.assertIsNone(w.active); w.close()
    def test_worker_timeout_blocks_briefly(self):
        def slow(*a, **k): time.sleep(1); raise TimeoutError()
        w = LA.LocalWorker(ask=slow, process_seconds=0.1); w.submit(packet()); time.sleep(.2); r = w.poll()
        self.assertFalse(r['ok']); self.assertGreater(w.blocked_until, time.monotonic())
    def test_real_ask_path_only_touches_ollama_never_openai(self):
        urls = []
        class Resp:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s, *a): return b'{"message":{"content":"{\\"reason\\":\\"x\\",\\"action\\":\\"ENTER_CALL\\",\\"confidence\\":80,\\"entry_spy\\":0,\\"stop_spy\\":0,\\"target_spy\\":0}"}}'
        def fake(req, timeout=0):
            urls.append(req.full_url if hasattr(req, 'full_url') else req); return Resp()
        with mock.patch.object(urllib.request, 'urlopen', fake), mock.patch.object(socket, 'create_connection', side_effect=AssertionError('socket')):
            r = LA.decide_result(packet())
        self.assertTrue(r['ok']); self.assertEqual(r['decision']['decisions'][0]['action'], 'ENTER')
        self.assertTrue(urls and all(u.startswith('http://127.0.0.1:11434/') for u in urls), urls)
        self.assertFalse(any('openai' in u for u in urls))

class Wiring(unittest.TestCase):
    def test_trader_local_wiring(self):
        with open('SPY_V12_TRADER.py', encoding='utf-8') as f: s = f.read()
        self.assertIn("local_ai = (AI_PROVIDER == 'local' and LOCAL_DECISIONS_ENABLED)", s)
        self.assertIn('LocalWorker(root=str(ROOT)) if local_ai', s)
        self.assertIn('if local_ai or (api_budget_view', s)
        self.assertIn('next_config, next_note = ai_config, ai_note', s)
    def test_no_daily_caps_in_bridge(self):
        with open('v12_local_ai.py', encoding='utf-8') as f: s = f.read()
        for bad in ('MAX_TRADES', 'DAY_STOP', 'api.openai.com'): self.assertNotIn(bad, s)


def asker_reason(action, reason, conf=85, calls=None):
    def ask(model, prompt, timeout=0):
        if calls is not None: calls.append(prompt)
        return {'action': action, 'confidence': conf, 'reason': reason, 'entry_spy': 0, 'stop_spy': 0, 'target_spy': 0}, True, 0.1, 1, 1
    return ask

PUT_POS = {'symbol': 'SPY261123P00722000', 'buy_id': 'b1', 'side': 'PUT', 'entry': 2.83, 'entry_time': dt.datetime.fromisoformat(DAY + ' 10:46').timestamp()}
REASON_722P = "M1 EMA9 crossed below EMA21, RSI 41, price above VWAP but momentum stalled; 1m bar close at 723.96, no reversal off VWAP or day high; put profit realized, no further move expected"
REASON_721P = "SPY stalled at 721.18, VWAP 722.16 broken, RSI 34, no momentum burst; put profit realized, reversal not confirmed"
REASON_BOUNCE = "Bounced off day low 708.83, price now 710.39 (+0.5 ATR); put follow-through failed"
REASON_CALL_FADE = "Momentum burst down -1.8 ATR over 3 min; VWAP broken; reversal confirmed on the 1-minute chart"

class ExitSanity(unittest.TestCase):
    def test_blocks_722p_confused_red_exit(self):
        ok, why = LA.honor_local_exit('PUT', REASON_722P, 2.69, 2.83)
        self.assertFalse(ok); self.assertTrue(why)
        held = dict(PUT_POS); p = packet(held=held, evidence=REV, mid=723.75)
        p['lanes']['0DTE']['quote'] = {'bid': 2.69, 'ask': 2.71}
        d, meta = LA.decide(p, asker_reason('EXIT', REASON_722P))
        self.assertEqual(d['decisions'][0]['action'], 'HOLD')
        self.assertIn('EXIT rejected', meta['lanes']['0DTE'])
    def test_blocks_721p_reversal_not_confirmed_while_red(self):
        ok, why = LA.honor_local_exit('PUT', REASON_721P, 1.36, 1.58)
        self.assertFalse(ok)
        held = {'symbol': 'SPY261123P00721000', 'buy_id': 'b2', 'side': 'PUT', 'entry': 1.58, 'entry_time': dt.datetime.fromisoformat(DAY + ' 14:49').timestamp()}
        p = packet(held=held, evidence=REV, mid=721.16)
        p['lanes']['0DTE']['quote'] = {'bid': 1.36, 'ask': 1.37}
        d, meta = LA.decide(p, asker_reason('EXIT', REASON_721P))
        self.assertEqual(d['decisions'][0]['action'], 'HOLD')
        self.assertIn('EXIT rejected', meta['lanes']['0DTE'])
    def test_genuine_adverse_put_bounce_still_exits(self):
        ok, why = LA.honor_local_exit('PUT', REASON_BOUNCE, 2.62, 3.00)
        self.assertTrue(ok, why)
        held = {'symbol': 'SPY261120P00708000', 'buy_id': 'b3', 'side': 'PUT', 'entry': 3.00, 'entry_time': dt.datetime.fromisoformat(DAY + ' 10:24').timestamp()}
        p = packet(held=held, evidence=REV, mid=710.39)
        p['lanes']['0DTE']['quote'] = {'bid': 2.62, 'ask': 2.65}
        d, meta = LA.decide(p, asker_reason('EXIT', REASON_BOUNCE))
        self.assertEqual(d['decisions'][0]['action'], 'EXIT')
        self.assertIn('EXIT honoured', meta['lanes']['0DTE'])
        # held prompt tells the model a red bid is not a realized profit
        calls = []
        LA.decide(p, asker_reason('EXIT', REASON_BOUNCE, calls=calls))
        self.assertTrue(calls)
        self.assertIn('AT A LOSS', calls[0])
        self.assertIn('turned UP against the put', calls[0])
    def test_genuine_adverse_call_fade_still_exits(self):
        ok, why = LA.honor_local_exit('CALL', REASON_CALL_FADE, 1.94, 2.41)
        self.assertTrue(ok, why)
        held = dict(POS); held['entry'] = 2.41
        p = packet(held=held, evidence=REV, mid=723.02)
        p['lanes']['0DTE']['quote'] = {'bid': 1.94, 'ask': 1.96}
        d, meta = LA.decide(p, asker_reason('EXIT', REASON_CALL_FADE))
        self.assertEqual(d['decisions'][0]['action'], 'EXIT')

class StillExtended(unittest.TestCase):
    def test_blocks_today_1046_put(self):
        why = LA.still_extended_veto('PUT', 723.495, 721.50, {'trend': 'bull', 'rsi': 70.6}, {'trend': 'bull', 'rsi': 69.97})
        self.assertTrue(why); self.assertIn('PUT', why); self.assertIn('still-extended', why)
    def test_allows_today_1136_put(self):
        why = LA.still_extended_veto('PUT', 723.07, 722.15, {'trend': 'bull', 'rsi': 64.5}, {'trend': 'bull', 'rsi': 68.53})
        self.assertEqual(why, '')
    def test_allows_below_vwap_put_breakdown(self):
        why = LA.still_extended_veto('PUT', 729.86, 735.99, {'trend': 'bull', 'rsi': 72.0}, {'trend': 'bull', 'rsi': 70.0})
        self.assertEqual(why, '')
    def test_symmetric_call_block_and_allow(self):
        blocked = LA.still_extended_veto('CALL', 710.0, 712.0, {'trend': 'bear', 'rsi': 32.0}, {'trend': 'bear', 'rsi': 34.0})
        self.assertTrue(blocked); self.assertIn('CALL', blocked)
        rsi_ok = LA.still_extended_veto('CALL', 710.0, 712.0, {'trend': 'bear', 'rsi': 36.0}, {'trend': 'bear', 'rsi': 34.0})
        self.assertEqual(rsi_ok, '')
        above = LA.still_extended_veto('CALL', 713.5, 712.0, {'trend': 'bear', 'rsi': 32.0}, {'trend': 'bear', 'rsi': 34.0})
        self.assertEqual(above, '')
    def test_missing_indicators_do_not_block(self):
        self.assertEqual(LA.still_extended_veto('PUT', 723.5, 721.5, None, {'trend': 'bull', 'rsi': 70}), '')
        self.assertEqual(LA.still_extended_veto('PUT', 723.5, None, {'trend': 'bull', 'rsi': 70}, {'trend': 'bull', 'rsi': 70}), '')
        self.assertEqual(LA.still_extended_veto('PUT', 723.5, 721.5, {'trend': 'bull', 'rsi': None}, {'trend': 'bull', 'rsi': 70}), '')
    def test_gate_v1_includes_filter_field(self):
        today, warm = LA.packet_bars(packet())
        side, info = LA.gate_v1(today, warm, 700.12)
        self.assertIn('filter', info)

class DeskThinking(unittest.TestCase):
    def test_desk_thinking_never_emits_none(self):
        LA._LAST_REVIEW = {}
        out = LA.desk_thinking({}, {}, time.time())
        self.assertEqual(out['bias']['m1'], '—')
        self.assertEqual(out['bias']['vs_vwap'], 'VWAP waiting')
        self.assertEqual(out['decision']['action'], '—')
        self.assertIsInstance(out['watching'], str)
        self.assertIsInstance(out['details']['candidates'], list)
        self.assertNotIn(None, out['bias'].values())
        # After-hours / populated snapshot stays display-safe
        out2 = LA.desk_thinking(
            {'vwap': {'value': 722.4, 'ready': False}, 'range': {'high': 724.81, 'low': 713.54},
             'status': 'Entries paused: AI entries eligible 09:30 to one hour before session close ET',
             'lanes': {'0DTE': {'position': None}, 'NEXT': {'position': None}},
             'ai': {'next_trigger_note': 'Waiting for a held-position trigger or 15s heartbeat',
                    'last_model_requests': [{'lane': '0DTE', 'action': 'HOLD', 'reason': 'Host-managed hold'}]}},
            {'spy': {'bid': 723.4, 'ask': 723.58}, 'ai_context': {'frames': {
                'M1': {'indicators': {'ema9': 722.0, 'ema21': 721.0}},
                'M5': {'indicators': {'ema9': 721.0, 'ema21': 722.0}},
                'M15': {'indicators': {'ema9': 720.0, 'ema21': 719.0}}}}},
            time.time())
        self.assertEqual(out2['bias']['m1'], 'Bull')
        self.assertEqual(out2['bias']['m5'], 'Bear')
        self.assertEqual(out2['decision']['action'], 'HOLD')
        self.assertIn('Session is closed', out2['watching'])
        self.assertTrue(out2['bias']['vs_vwap'].endswith('VWAP'))
        self.assertNotIn(None, out2['bias'].values())
        self.assertNotIn(None, [out2['details'][k] for k in ('vwap','or_high','or_low','gate')])

if __name__ == '__main__':
    unittest.main()
