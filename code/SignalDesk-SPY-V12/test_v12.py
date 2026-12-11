"""SignalDesk V12 tests. Synthetic data / fake broker only; no network, no orders."""
import copy, json, os, tempfile, time, unittest
from datetime import datetime
from pathlib import Path
from v11_rules import ET
from v11_ai_features import session
from test_v11_ai import fixture, submit, filled, decision
import v12_triggers as T
from v12_triggers import Scheduler
from v12_bars import LocalBars
from v12_logs import EventLog, ErrorLog, write_health
from v12_estop import estop_price, stop_payload, ESTOP_FRACTION
from v12_stream import decode, FeedClock
from v11_broker import Gateway, BrokerError, order_payload
from v11_ai_policy import validate
import v11_ai_limits as L


def at(h, m, s=0, day='2026-11-16'):
    y, mo, d = map(int, day.split('-'))
    return datetime(y, mo, d, h, m, s, tzinfo=ET).timestamp()


def spy(mid, now):
    return {'symbol': 'SPY', 'bid': mid - .01, 'ask': mid + .01, 'bid_size': 100, 'ask_size': 100, 'ts': now, 'received': now, 'source': 'stream'}


class Limits(unittest.TestCase):
    def test_timeouts_and_caps(self):
        self.assertEqual(L.RESPONSE_SECONDS, 15.0)
        self.assertGreater(L.PROCESS_SECONDS, L.RESPONSE_SECONDS)
        self.assertEqual(L.HELD_REQUEST_SECONDS, 60.0)
        self.assertEqual(L.DAILY_DOLLARS, 0.0)  # 2026-11-20 cloud AI off


class Scheduling(unittest.TestCase):
    def setUp(self):   # legacy watcher behavior: V12.3 clock switches forced OFF here (they may be ON live)
        self._v123 = (LR.AI_FLAT_MONITOR_ENABLED, LR.AI_REASK_AFTER_MISS_ENABLED)
        LR.AI_FLAT_MONITOR_ENABLED = LR.AI_REASK_AFTER_MISS_ENABLED = False

    def tearDown(self):
        LR.AI_FLAT_MONITOR_ENABLED, LR.AI_REASK_AFTER_MISS_ENABLED = self._v123

    def test_flat_quiet_market_rarely_calls(self):
        s = Scheduler(); t = at(15, 1)  # after entry cutoff: only the 20-min fallback
        self.assertIn('Quiet', s.flat_reason(t, spy(700, t), {}, None, None))
        s.mark_call(t, spy(700, t), [], {}, 'Quiet')
        calls = 0
        for i in range(1, 1200):
            if s.flat_reason(t + i, spy(700, t + i), {}, None, None):
                calls += 1
        self.assertEqual(calls, 0)

    def test_quiet_open_only_safety_check(self):
        # V12.1: a flat, motionless market costs one safety check per FLAT_MIN_GAP (10 min), not one per minute.
        s = Scheduler(); t = at(9, 31); n = 0
        for i in range(0, 1200):
            r = s.flat_reason(t + i, spy(700, t + i), {}, None, None)
            if r:
                n += 1; s.mark_call(t + i, spy(700, t + i), [], {}, r)
        self.assertEqual(T.FLAT_MIN_GAP, 600.0)
        self.assertEqual(n, 2)

    def test_flat_safety_check_through_entry_window(self):
        s = Scheduler(); t = at(11, 0); n = 0
        for i in range(0, 1200):
            r = s.flat_reason(t + i, spy(700, t + i), {}, None, None)
            if r:
                self.assertIn('safety check', r.lower())
                n += 1; s.mark_call(t + i, spy(700, t + i), [], {}, r)
        self.assertEqual(n, 2)
        s2 = Scheduler(); t2 = at(14, 59)
        r = s2.flat_reason(t2, spy(700, t2), {}, None, None)
        self.assertIsNotNone(r); self.assertIn('safety check', r.lower())
        s2.mark_call(t2, spy(700, t2), [], {}, r)
        self.assertIsNone(s2.flat_reason(at(15, 0), spy(700, at(15, 0)), {}, None, None))
        self.assertIsNone(s2.flat_reason(at(15, 0) + 60, spy(700, at(15, 0) + 60), {}, None, None))

    def test_near_vwap_and_cooldown(self):
        s = Scheduler(); t = at(11, 0); s.last_call = t - 100
        r = s.flat_reason(t, spy(700.05, t), {}, 700.0, None)
        self.assertIn('VWAP', r); s.mark_call(t, spy(700.05, t), [], {}, r)
        self.assertIsNone(s.flat_reason(t + 30, spy(700.05, t + 30), {}, 700.0, None))  # min gap
        # same key still on cooldown and the 10-min safety check is not due: no paid call
        self.assertIsNone(s.flat_reason(t + 90, spy(700.05, t + 90), {}, 700.0, None))
        r2 = s.flat_reason(t + 600, spy(700.05, t + 600), {}, 700.0, None)
        self.assertIn('VWAP', r2)  # level cooldown (300 s) expired

    def test_vwap_cross(self):
        s = Scheduler(); t = at(11, 0); s.last_call = t - 100
        s.flat_reason(t, spy(699.0, t), {}, 700.0, None)
        s.last_call = t
        r = s.flat_reason(t + 61, spy(701.0, t + 61), {}, 700.0, None)
        self.assertIn('VWAP_cross', r)

    def test_held_heartbeat_and_triggers(self):
        s = Scheduler(); t = at(11, 0)
        p = [{'symbol': 'X', 'stop_spy': 690.0}]
        s.mark_call(t, spy(700, t), p, {'X': {'bid': 2.0}}, 'x')
        self.assertIsNone(s.held_reason(t + 10, spy(700, t + 10), p, {'X': {'bid': 2.0}}, {}))
        self.assertIsNone(s.held_reason(t + 14, spy(700.05, t + 14), p, {'X': {'bid': 2.0}}, {}))
        self.assertIn('heartbeat', s.held_reason(t + 15, spy(700, t + 15), p, {'X': {'bid': 2.0}}, {}))
        self.assertIn('moved', s.held_reason(t + 16, spy(700.3, t + 16), p, {'X': {'bid': 2.0}}, {}))
        self.assertIn('premium', s.held_reason(t + 16, spy(700, t + 16), p, {'X': {'bid': 2.5}}, {}))
        self.assertIn('AI stop', s.held_reason(t + 16, spy(690.05, t + 16), p, {'X': {'bid': 2.0}}, {}))


class Bars(unittest.TestCase):
    def test_ticks_build_complete_bars_and_vwap(self):
        b = LocalBars(); t0 = at(9, 30)
        for i in range(180):
            b.add_tick({'price': 700 + i * .01, 'volume': 10, 'ts': t0 + i}, t0 + i)
        out = b.bars(t0 + 181)
        self.assertEqual([x['ts'] for x in out], [t0, t0 + 60, t0 + 120])
        self.assertAlmostEqual(out[0]['open'], 700); self.assertAlmostEqual(out[0]['close'], 700.59)
        self.assertEqual(out[0]['volume'], 600); self.assertIsNotNone(out[-1]['vwap'])
        self.assertEqual(len(b.bars(t0 + 179)), 2)  # forming bar excluded

    def test_rest_overrides_and_gaps_filled(self):
        b = LocalBars(); t0 = at(9, 30)
        b.add_tick({'price': 700, 'volume': 1, 'ts': t0 + 5}, t0 + 5)
        b.add_tick({'price': 701, 'volume': 1, 'ts': t0 + 185}, t0 + 185)
        b.set_rest([{'ts': t0, 'open': 699, 'high': 700.5, 'low': 698.5, 'close': 700, 'volume': 5000}])
        out = b.bars(t0 + 250)
        self.assertEqual(out[0]['volume'], 5000)
        self.assertEqual([x['ts'] - t0 for x in out], [0, 60, 120, 180])
        self.assertEqual(out[1]['source'], 'gap_fill')

    def test_engine_metrics_accept_local_bars(self):
        from v11_indicators import session_metrics
        b = LocalBars(); t0 = at(9, 30)
        for i in range(600):
            b.add_tick({'price': 700, 'volume': 1, 'ts': t0 + i}, t0 + i)
        now = t0 + 601
        self.assertTrue(session_metrics(b.bars(now), now, now)['ready'])


class Logs(unittest.TestCase):
    def test_snapshot_compaction_and_cap(self):
        with tempfile.TemporaryDirectory() as d:
            log = EventLog(Path(d))
            pk = {'snapshot_id': 'a:1', 'captured_at': 1, 'review_trigger': 'x', 'spy': {'bid': 1, 'ask': 1.01},
                  'candidates': {str(i): {} for i in range(30)}, 'context': {'frames': {'M1': {'bars': list(range(500))}}},
                  'lanes': {'0DTE': {'position': None}}}
            log.write({'event': 'ai_snapshot', 'time': time.time(), 'packet': pk})
            log.write({'event': 'ai_history', 'time': time.time(), 'bars': list(range(1000))})
            files = list(Path(d).glob('events-*.jsonl'))
            rows = [json.loads(x) for f in files for x in f.read_text().splitlines()]
            self.assertEqual([r['event'] for r in rows], ['ai_request_summary'])
            self.assertLess(len(json.dumps(rows[0])), 1500)

    def test_error_log_rotates(self):
        with tempfile.TemporaryDirectory() as d:
            e = ErrorLog(Path(d) / 'errors.log')
            for i in range(20000):
                e.write('s%d' % i, 'x' * 60, throttle=0)
            sizes = [p.stat().st_size for p in Path(d).iterdir()]
            self.assertLessEqual(max(sizes), 600 * 1024); self.assertLessEqual(len(sizes), 4)
            self.assertTrue(e.tail(1))


class StreamDecode(unittest.TestCase):
    def test_sdk_protobuf_quote_and_tick(self):
        from webull.data.quotes.subscribe.message_pb2 import Quote, Tick
        from webull.data.quotes.subscribe.quote_result import QuoteResult
        from webull.data.quotes.subscribe.tick_result import TickResult
        now = time.time()
        q = Quote(); q.basic.symbol = 'SPY'; q.basic.timestamp = str(int(now * 1000) - 300)
        a = q.asks.add(); a.price = '700.02'; a.size = '300'
        b = q.bids.add(); b.price = '700.01'; b.size = '200'
        r = decode('quote', QuoteResult(q), now)
        self.assertEqual((r['kind'], r['bid'], r['ask'], r['source']), ('quote', 700.01, 700.02, 'stream'))
        t = Tick(); t.basic.symbol = 'SPY'; t.basic.timestamp = str(int(now * 1000)); t.time = str(int(now * 1000)); t.price = '700.015'; t.volume = '100'; t.side = 'B'
        r = decode('tick', TickResult(t), now)
        self.assertEqual((r['kind'], r['price'], r['volume']), ('tick', 700.015, 100.0))
        self.assertEqual(decode('notice', {'type': 1001}, now)['type'], '1001')

    def test_feed_verdicts(self):
        f = FeedClock(); now = time.time()
        for i in range(20):
            f.observe(now - 0.5, now)
        self.assertEqual(f.verdict(now), 'realtime')
        f = FeedClock()
        for i in range(20):
            f.observe(now - 900, now)
        self.assertEqual(f.verdict(now), 'delayed_15min')


class EmergencyStop(unittest.TestCase):
    def test_price_and_payload(self):
        self.assertEqual(estop_price(2.01), 1.0); self.assertEqual(estop_price(0.01), 0.01)
        e, w, t, s, q, c, _ = filled()
        p = e.s['lanes']['0DTE']['position']
        cmd = [x for x in w.sent if x['op'] == 'stop_place'][-1]
        self.assertEqual(cmd['price'], 1.0); self.assertTrue(cmd['estop'])
        real = {'symbol': 'SPY261116P00700000', 'root_symbol': 'SPY', 'option_type': 'PUT', 'strike_price': '700',
                'expiration_date': '2026-11-16', 'multiplier': '100'}
        body = stop_payload(real, cmd['price'], cmd['id'])
        self.assertEqual(body['order_type'], 'STOP_LOSS'); self.assertEqual(body['side'], 'SELL')
        self.assertEqual(str(body['stop_price']), '1.0' if isinstance(body['stop_price'], float) else '1.00')
        self.assertLessEqual(len(cmd['id']), 32)

    def _working(self):
        e, w, t, s, q, c, ev = filled()
        cmd = [x for x in w.sent if x['op'] == 'stop_place'][-1]
        w.result(cmd, t + 1, {'acknowledged': True}); e.consume(t + 1)
        p = e.s['lanes']['0DTE']['position']
        self.assertEqual(p['estop']['state'], 'working')
        return e, w, t, s, q, c, ev, p

    def test_ai_exit_cancels_stop_before_sell(self):
        e, w, t, s, q, c, ev, p = self._working()
        p['exit_reason'] = 'AI exit: test'
        mid = (s['bid'] + s['ask']) / 2
        e.manage_positions(t + 1.1, s, q, c, True, mid, True, session(t)['day'], 630)
        ops = [x['op'] for x in w.sent]
        self.assertEqual(ops[-1], 'stop_cancel'); self.assertNotIn('place', ops[-2:])
        cancel = w.sent[-1]
        w.result(cancel, t + 1.2, {'acknowledged': True}); e.consume(t + 1.2)
        detail = {'op': 'stop_detail', 'id': p['estop']['id'], 'lane': '0DTE', 'estop': True, 'budget_op': 'detail'}
        w.result(detail, t + 1.3, {'id': p['estop']['id'], 'status': 'CANCELLED', 'qty': 0, 'price': 0, 'fees': 0, 'filled_time': 0, 'stop_price': 1.0})
        e.consume(t + 1.3)
        self.assertEqual(p['estop']['state'], 'cancelled')
        e.manage_positions(t + 1.4, s, q, c, True, mid, True, session(t)['day'], 630)
        self.assertEqual(w.sent[-1]['op'], 'place'); self.assertEqual(w.sent[-1]['kind'], 'sell')

    def test_stop_fill_closes_position(self):
        e, w, t, s, q, c, ev, p = self._working()
        sid = p['estop']['id']
        detail = {'op': 'stop_detail', 'id': sid, 'lane': '0DTE', 'estop': True, 'budget_op': 'detail'}
        w.result(detail, t + 2, {'id': sid, 'status': 'FILLED', 'qty': 1, 'price': 0.98, 'fees': 0.6, 'filled_time': t + 2, 'stop_price': 1.0})
        e.consume(t + 2)
        self.assertIsNone(e.s['lanes']['0DTE']['position'])
        self.assertIn('emergency stop', e.s['trades'][-1]['reason'])

    def test_no_20_percent_software_stop_and_ai_outage_holds(self):
        e, w, t, s, q, c, ev, p = self._working()
        sym = p['symbol']; mid = (s['bid'] + s['ask']) / 2
        q = copy.deepcopy(q); q[sym].update(bid=p['entry'] * .55, ask=p['entry'] * .57, received=t + 200, ts=t + 200)
        s2 = dict(s, received=t + 200, ts=t + 200)
        e.model_failure(t + 199, 'Request timed out')
        n = len(w.sent)
        e.manage_positions(t + 200, s2, q, c, True, mid, True, session(t)['day'], 630)
        self.assertFalse(p.get('exit_reason'))
        self.assertFalse(any(x.get('kind') == 'sell' for x in w.sent[n:]))
        self.assertIn('HOLD', e.s['ai']['status'])

    def test_session_exit_still_applies(self):
        e, w, t, s, q, c, ev, p = self._working()
        t2 = at(15, 46, day=session(t)['day'])
        e.manage_positions(t2, s, q, c, True, (s['bid'] + s['ask']) / 2, True, session(t2)['day'], 946)
        self.assertEqual(p.get('exit_reason'), 'Session exit')


class Policy(unittest.TestCase):
    def test_snapshot_echo_mismatch_normalized(self):
        e, w, t, s, q, c, _ = fixture()
        p = e.make_packet(t, s, q, c)
        d = decision(p); d['snapshot_id'] = 'wrong:echo'
        validate(d, p)
        self.assertEqual(d['snapshot_id'], p['snapshot_id']); self.assertTrue(d['snapshot_echo_mismatch'])


class DryRun(unittest.TestCase):
    def test_gateway_refuses_order_ops(self):
        g = Gateway.__new__(Gateway); g.dry_run = True; g.account_id = 'x'
        for op in ('place', 'cancel', 'replace', 'stop_place', 'stop_cancel'):
            with self.assertRaises(BrokerError):
                g.execute({'op': op})

    def test_live_locked(self):
        import v11_broker
        self.assertEqual(v11_broker.HOST, 'api.sandbox.webull.com')


class Health(unittest.TestCase):
    def test_atomic_health(self):
        with tempfile.TemporaryDirectory() as d:
            write_health(Path(d) / 'health.json', {'alive': True})
            self.assertTrue(json.loads((Path(d) / 'health.json').read_text())['alive'])


class ProfitLockOff(unittest.TestCase):
    def test_flag_off_and_no_baseline_needed(self):
        import v11_account
        from v11_account import problem
        self.assertFalse(v11_account.DAILY_PROFIT_LOCK_ENABLED)
        e, w, t, s, q, c, _ = fixture()
        e.s['account_guard'].update(start_equity=None, manual_baselines={})
        e.refresh_account(t)
        self.assertEqual(problem(e.s, t), '')
        self.assertEqual(e.eligible_gate(t, s), '')
        self.assertIsNone(e.s['config']['daily_profit_lock_percent'])

    def test_big_gain_never_locks(self):
        from v11_account import problem
        e, w, t, s, q, c, _ = fixture(cash=3000)
        e.s['broker']['balance'].update(equity=3600, cash=3600)
        e.refresh_account(t)
        self.assertFalse(e.s['account_guard']['locked']); self.assertEqual(problem(e.s, t), '')



class ReplayHarness(unittest.TestCase):
    def test_replay_runs_on_small_log(self):
        import json, os, tempfile, io, contextlib
        import replay_v12_day as R
        t0 = at(10, 0); bars = trend_bars(t0, 40, step=-0.05)
        rows = [{'event': 'SPY_bars', 'time': t0, 'bars': bars},
                {'event': 'buy', 'time': t0 + 1500, 'symbol': 'SPYP', 'side': 'PUT', 'entry': 2.0},
                {'event': 'option_quotes', 'time': t0 + 1510, 'quotes': [
                    {'symbol': 'SPYP', 'bid': b, 'received': t0 + 1510 + i} for i, b in enumerate((2.2, 2.8, 2.4, 2.3))]},
                {'event': 'sell', 'time': t0 + 1600, 'symbol': 'SPYP', 'side': 'PUT', 'entry': 2.0, 'exit': 2.1}]
        fd, path = tempfile.mkstemp(suffix='.jsonl'); os.close(fd)
        try:
            with open(path, 'w') as fh:
                fh.write('\n'.join(json.dumps(r) for r in rows))
            D = R.load(path)
            self.assertEqual(len(D['trades']), 1)
            w = R.lock_whatif(D['trades'][0], D['oq']['SPYP'])
            self.assertEqual(w[0], 2.4)          # peak 2.8, floor 2.8-0.4*0.8=2.48
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(R.main(['x', path]), 0)
            self.assertIn('with current profit lock +40', out.getvalue())
        finally:
            os.remove(path)

if __name__ == '__main__':
    unittest.main()


def _fake_child(key, secret, outbox, generation, token_dir):
    import time as _t
    now = _t.time()
    outbox.put({'kind': 'connected', 'received': now})
    outbox.put({'kind': 'subscribed', 'http': 200, 'received': now})
    for i in range(5):
        n = _t.time()
        outbox.put({'kind': 'quote', 'symbol': 'SPY', 'bid': 700.0, 'ask': 700.02, 'bid_size': 1, 'ask_size': 1,
                    'ts': n - .2, 'received': n, 'source': 'stream'})
        _t.sleep(.05)
    _t.sleep(30)


class Supervisor(unittest.TestCase):
    def test_spawned_child_quotes_reach_parent(self):
        import threading
        from v12_stream import StreamSupervisor
        stop = threading.Event(); got = []
        sup = StreamSupervisor('k', 's', tempfile.mkdtemp(), stop, got.append, lambda t: None, lambda r: None, child=_fake_child)
        th = threading.Thread(target=sup.run, daemon=True); th.start()
        deadline = time.time() + 20
        while time.time() < deadline and len(got) < 5:
            time.sleep(.1)
        st = sup.status(time.time()); stop.set(); th.join(5)
        self.assertEqual(len(got), 5); self.assertEqual(st['subscription_http'], 200)
        self.assertEqual(st['feed'], 'realtime'); self.assertFalse(sup.process)


# ---------------------------------------------------------------- V12.1 (2026-11-16 PM)
import v12_local_rules as LR


def m1(ts, o, h, l, c):
    return {'ts': ts, 'open': o, 'high': h, 'low': l, 'close': c, 'volume': 1000}


def trend_bars(t0, n=20, start=700.0, step=-0.10):
    """Clean one-way M1 bars: no failed breaks."""
    out = []; p = start
    for i in range(n):
        o = p; c = p + step
        out.append(m1(t0 + 60 * i, o, max(o, c) + .02, min(o, c) - .02, c)); p = c
    return out


def choppy_bars(t0, n=20, mid=700.0):
    """Range bars that poke above/below the prior 5 bars and close back inside."""
    out = []
    for i in range(n):
        w = .30 + .05 * i   # each poke a little wider than the last
        if i >= 5 and i % 3 == 0:
            out.append(m1(t0 + 60 * i, mid, mid + w, mid - .05, mid + .02))   # failed break up
        elif i >= 5 and i % 3 == 1:
            out.append(m1(t0 + 60 * i, mid, mid + .05, mid - w, mid - .02))   # failed break down
        else:
            out.append(m1(t0 + 60 * i, mid, mid + .10, mid - .10, mid))
    return out


class LocalRules(unittest.TestCase):
    def test_chop_measure_matches_ai_evidence(self):
        from v113_evidence import describe
        for bars in (trend_bars(at(10, 0)), choppy_bars(at(10, 0))):
            ctx = {'frames': {'M1': {'bars': bars}}}
            self.assertEqual(LR.m1_failed_breaks(ctx), describe(ctx)['frames']['M1']['failed_breaks_last_11_vs_prior_5'])

    def test_chop_block(self):
        self.assertFalse(LR.CHOP_GUARD_ENABLED)   # shipped OFF (not proven better on 2026-11-16)
        self.assertEqual(LR.chop_block({'frames': {'M1': {'bars': choppy_bars(at(10, 0))}}}), '')
        old = LR.CHOP_GUARD_ENABLED
        try:
            LR.CHOP_GUARD_ENABLED = True
            self.assertEqual(LR.chop_block({'frames': {'M1': {'bars': trend_bars(at(10, 0))}}}), '')
            self.assertIn('chop guard', LR.chop_block({'frames': {'M1': {'bars': choppy_bars(at(10, 0))}}}))
            self.assertEqual(LR.chop_block({}), '')
        finally:
            LR.CHOP_GUARD_ENABLED = old

    def test_chop_measure_ignores_yesterday(self):
        y = choppy_bars(at(15, 44, day='2026-11-13'), 16)
        today = trend_bars(at(9, 30), 3)
        self.assertGreaterEqual(LR.m1_failed_breaks({'frames': {'M1': {'bars': y}}}), 2)
        self.assertEqual(LR.m1_failed_breaks({'frames': {'M1': {'bars': y + today}}}), 0)

    def test_profit_lock_math(self):
        self.assertEqual((LR.PROFIT_LOCK_ACTIVATE, LR.PROFIT_LOCK_GIVEBACK), (0.40, 0.35))   # 2026-12-07 40/35 trailing lock (was 40/50 from 2026-11-17)
        p = {'entry': 2.00, 'peak_bid': 2.78}           # +39%: not armed yet
        self.assertEqual(LR.profit_lock_reason(p, 2.10), '')
        p['peak_bid'] = 3.00                            # +50%: armed; floor = 3.00 - .35*1.00 = 2.65 (2026-12-07 40/35)
        self.assertEqual(LR.profit_lock_reason(p, 2.66), '')
        self.assertIn('Profit lock', LR.profit_lock_reason(p, 2.65))
        self.assertIn('Profit lock', LR.profit_lock_reason(p, 1.90))
        self.assertEqual(LR.profit_lock_reason({'entry': 2.00, 'peak_bid': 2.80}, 2.53), '')          # exactly +40% arms; floor 2.52 (2026-12-07 40/35)
        self.assertIn('Profit lock', LR.profit_lock_reason({'entry': 2.00, 'peak_bid': 2.80}, 2.52))
        self.assertEqual(LR.profit_lock_reason({'entry': 0, 'peak_bid': 3}, 1), '')
        self.assertEqual(LR.profit_lock_reason(p, None), '')

    def test_ai_exit_min_hold_off_by_default(self):
        self.assertEqual(LR.AI_EXIT_MIN_HOLD_SECONDS, 0)
        self.assertFalse(LR.defer_ai_exit({'time': 100, 'entry': 2, 'peak_bid': 2}, 110))
        old = LR.AI_EXIT_MIN_HOLD_SECONDS
        try:
            LR.AI_EXIT_MIN_HOLD_SECONDS = 300
            self.assertTrue(LR.defer_ai_exit({'time': 100, 'entry': 2, 'peak_bid': 2}, 110))
            self.assertFalse(LR.defer_ai_exit({'time': 100, 'entry': 2, 'peak_bid': 2}, 401))
            self.assertTrue(LR.defer_ai_exit({'time': 100, 'entry': 2, 'peak_bid': 2.6}, 110))   # +30%: lock not armed, still deferred
            self.assertFalse(LR.defer_ai_exit({'time': 100, 'entry': 2, 'peak_bid': 2.8}, 110))  # +40%: profit lock armed
        finally:
            LR.AI_EXIT_MIN_HOLD_SECONDS = old

    def test_trader_turns_local_rules_on(self):
        src = (Path(__file__).resolve().parent / 'SPY_V12_TRADER.py').read_text(encoding='utf-8')
        self.assertIn('engine.local_rules_active = True', src)
        self.assertIn('engine.scheduler.chop_skip_enabled', src)


class LocalRulesInEngine(unittest.TestCase):
    def _choppy_fixture(self):
        e, w, t, s, q, c, ev = fixture()
        self.assertGreaterEqual(LR.m1_failed_breaks(e.context), 2)  # synthetic example chart is choppy
        return e, w, t, s, q, c, ev

    def setUp(self):
        self._old = LR.CHOP_GUARD_ENABLED; LR.CHOP_GUARD_ENABLED = True

    def tearDown(self):
        LR.CHOP_GUARD_ENABLED = self._old

    def test_chop_guard_refuses_enter_only_when_active(self):
        e, w, t, s, q, c, ev = self._choppy_fixture()
        e.local_rules_active = True
        p = e.make_packet(t, s, q, c); self.assertIsNotNone(p)
        e.apply_decision({'snapshot_id': p['snapshot_id'], 'decision': decision(p)}, t + .1, s, q, c)
        self.assertIsNone(e.s['lanes']['0DTE']['pending'])
        rej = [x for x in ev if x.get('event') == 'ai_action_rejected']
        self.assertTrue(rej and 'chop guard' in rej[-1]['reason'])
        e2, w2, t2, s2, q2, c2, ev2 = self._choppy_fixture()   # inactive: V12.0 behavior
        submit(e2, t2, s2, q2, c2)
        self.assertIsNotNone(e2.s['lanes']['0DTE']['pending'])

    def test_profit_lock_latches_exit(self):
        old = LR.OPTION_TRAIL_ENABLED; LR.OPTION_TRAIL_ENABLED = False   # lock in isolation (trail has its own tests)
        self.addCleanup(setattr, LR, 'OPTION_TRAIL_ENABLED', old)
        e, w, t, s, q, c, ev = filled()
        e.local_rules_active = True
        p = e.s['lanes']['0DTE']['position']; sym = p['symbol']
        def step(now, bid):
            qq = copy.deepcopy(q); qq[sym] = dict(qq[sym], bid=bid, ask=bid + .02, ts=now, received=now, delay=0, bid_size=10)
            e.s['broker'].update(positions_at=now, open_orders_at=now, balance_at=now)
            e.manage_positions(now, dict(s, ts=now, received=now), qq, c, True, (s['bid'] + s['ask']) / 2, True, e.s['day'], 600)
        step(t + 5, 2.60); self.assertFalse(p.get('exit_reason'))   # +29% on entry 2.01: not armed
        step(t + 6, 2.40); self.assertFalse(p.get('exit_reason'))   # not armed, so no lock exit on the dip
        step(t + 7, 2.90); self.assertFalse(p.get('exit_reason'))   # +44%: armed, at peak
        step(t + 8, 2.59); self.assertFalse(p.get('exit_reason'))   # floor = 2.90 - .35*.89 = 2.5885 (2026-12-07 40/35)
        step(t + 9, 2.58); self.assertIn('Profit lock', p.get('exit_reason', ''))
        self.assertTrue(any(x.get('event') == 'exit_trigger' and 'Profit lock' in x.get('reason', '') for x in ev))

    def test_profit_lock_inactive_on_bare_engine(self):
        e, w, t, s, q, c, ev = filled()
        p = e.s['lanes']['0DTE']['position']; sym = p['symbol']
        for i, bid in enumerate((2.60, 2.20)):
            now = t + 5 + i
            qq = copy.deepcopy(q); qq[sym] = dict(qq[sym], bid=bid, ask=bid + .02, ts=now, received=now, delay=0, bid_size=10)
            e.manage_positions(now, dict(s, ts=now, received=now), qq, c, True, (s['bid'] + s['ask']) / 2, True, e.s['day'], 600)
        self.assertFalse(p.get('exit_reason'))


class OptionTrail(unittest.TestCase):
    """V12.3 option trail (2026-11-18, Cole's variant A): arm +20%, sell 15% off the peak bid."""
    def test_config(self):
        self.assertEqual((LR.OPTION_TRAIL_ENABLED, LR.OPTION_TRAIL_ARM, LR.OPTION_TRAIL_GIVEBACK), (True, 0.20, 0.15))

    def test_no_fire_before_arm(self):
        p = {'entry': 2.00, 'peak_bid': 2.38}            # +19%: not armed
        self.assertEqual(LR.option_trail_reason(p, 2.02), '')
        self.assertEqual(LR.option_trail_reason(p, 1.50), '')   # deep dip still not the trail's job
        self.assertEqual(LR.option_trail_reason({'entry': 0, 'peak_bid': 3}, 1), '')
        self.assertEqual(LR.option_trail_reason(p, None), '')

    def test_arms_and_fires_at_15pct_off_peak(self):
        p = {'entry': 2.00, 'peak_bid': 2.40}            # exactly +20%: armed; floor 2.04
        self.assertEqual(LR.option_trail_reason(p, 2.05), '')
        r = LR.option_trail_reason(p, 2.04)
        self.assertIn('Trail +20/15', r); self.assertIn('fell 15% from peak 2.40', r)
        self.assertEqual(LR.option_trail_reason({'entry': 2.00, 'peak_bid': 2.38}, 2.40), '')   # bid makes the +20% peak itself: armed, at peak
        p = {'entry': 2.00, 'peak_bid': 4.00}            # runner +100%: floor 3.40
        self.assertEqual(LR.option_trail_reason(p, 3.41), '')
        self.assertIn('Trail +20/15', LR.option_trail_reason(p, 3.40))

    def test_off_switch(self):
        old = LR.OPTION_TRAIL_ENABLED
        try:
            LR.OPTION_TRAIL_ENABLED = False
            self.assertEqual(LR.option_trail_reason({'entry': 2.00, 'peak_bid': 3.00}, 2.00), '')
        finally:
            LR.OPTION_TRAIL_ENABLED = old

    def test_interplay_with_profit_lock(self):
        # peak +40%: lock floor 2.40 is above trail floor 2.38 -> the lock fires first
        p = {'entry': 2.00, 'peak_bid': 2.80}
        self.assertIn('Profit lock', LR.profit_lock_reason(p, 2.40)); self.assertEqual(LR.option_trail_reason(p, 2.40), '')
        # 2026-12-07 40/35: peak +50% -> lock floor 2.65 is now above trail floor 2.55 -> the lock fires first
        p = {'entry': 2.00, 'peak_bid': 3.00}
        self.assertIn('Profit lock', LR.profit_lock_reason(p, 2.55)); self.assertIn('Trail +20/15', LR.option_trail_reason(p, 2.55))
        # peak +100% (1.75x entry is the crossover with a 35% giveback): trail floor 3.40 is above lock floor 3.30 -> the trail fires first
        p = {'entry': 2.00, 'peak_bid': 4.00}
        self.assertEqual(LR.profit_lock_reason(p, 3.40), ''); self.assertIn('Trail +20/15', LR.option_trail_reason(p, 3.40))
        # +30% peak: lock not armed, trail armed
        p = {'entry': 2.00, 'peak_bid': 2.60}
        self.assertEqual(LR.profit_lock_reason(p, 2.21), ''); self.assertIn('Trail', LR.option_trail_reason(p, 2.21))
        # lock switched off: trail still works
        old = LR.PROFIT_LOCK_ENABLED
        try:
            LR.PROFIT_LOCK_ENABLED = False
            self.assertIn('Trail', LR.option_trail_reason({'entry': 2.00, 'peak_bid': 3.00}, 2.50))
        finally:
            LR.PROFIT_LOCK_ENABLED = old

    def _engine(self, active=True):
        e, w, t, s, q, c, ev = filled()
        e.local_rules_active = active
        p = e.s['lanes']['0DTE']['position']; sym = p['symbol']        # entry 2.01
        def step(now, bid, fresh=True):
            qq = copy.deepcopy(q); qq[sym] = dict(qq[sym], bid=bid, ask=bid + .02, ts=now if fresh else now - 30,
                                                 received=now if fresh else now - 30, delay=0, bid_size=10)
            e.s['broker'].update(positions_at=now, open_orders_at=now, balance_at=now)
            e.manage_positions(now, dict(s, ts=now, received=now), qq, c, True, (s['bid'] + s['ask']) / 2, True, e.s['day'], 600)
        return e, t, p, ev, step

    def test_engine_trail_fires_first_on_top_of_lock(self):
        e, t, p, ev, step = self._engine()
        step(t + 5, 2.30); self.assertFalse(p.get('exit_reason'))     # +14%: not armed
        step(t + 6, 2.00); self.assertFalse(p.get('exit_reason'))     # dip before arming: no trail exit
        step(t + 7, 3.00); self.assertFalse(p.get('exit_reason'))     # +49%: trail + lock armed, peak 3.00
        step(t + 8, 4.00, fresh=False); self.assertEqual(p['peak_bid'], 3.00)   # stale quote never moves the peak
        # 2026-12-07 40/35: at a +49% peak the lock floor (2.6535) is above the trail floor (2.55), so the lock fires first here;
        # the trail-first case needs a peak above 1.75x entry (see test_interplay_with_profit_lock)
        step(t + 9, 2.66); self.assertFalse(p.get('exit_reason'))     # above both floors
        step(t + 10, 2.65); self.assertIn('Profit lock', p.get('exit_reason', ''))
        self.assertTrue(any(x.get('event') == 'exit_trigger' and 'Profit lock' in x.get('reason', '') for x in ev))

    def test_engine_lock_still_fires_first_near_40(self):
        e, t, p, ev, step = self._engine()
        step(t + 5, 2.82); step(t + 6, 2.41)                          # peak +40.3%: lock floor 2.415 > trail floor 2.397
        self.assertIn('Profit lock', p.get('exit_reason', ''))

    def test_engine_bare_engine_unchanged(self):
        e, t, p, ev, step = self._engine(active=False)
        step(t + 5, 3.00); step(t + 6, 2.00)
        self.assertFalse(p.get('exit_reason'))

    def test_trader_logs_trail_in_release_identity(self):
        src = (Path(__file__).resolve().parent / 'SPY_V12_TRADER.py').read_text(encoding='utf-8')
        self.assertIn("'option_trail': v12_local_rules.OPTION_TRAIL_ENABLED", src)


class ReversalExit(unittest.TestCase):
    """V12.2 reversal exit (2026-11-18): sell a winner when SPY turns, stop or no stop."""
    def setUp(self):
        self._old = (LR.REVERSAL_EXIT_ENABLED, LR.REVERSAL_EXIT_ARM, LR.REVERSAL_EXIT_ATR)

    def tearDown(self):
        LR.REVERSAL_EXIT_ENABLED, LR.REVERSAL_EXIT_ARM, LR.REVERSAL_EXIT_ATR = self._old

    @staticmethod
    def _bars(t0, n=15, rng=.40, px=700.0):
        return [{'ts': t0 + 60 * i, 'open': px, 'high': px + rng / 2, 'low': px - rng / 2, 'close': px} for i in range(n)]

    def test_off_by_default_and_tunables(self):
        self.assertFalse(self._old[0])                      # ships OFF until Cole approves
        self.assertEqual(self._old[1:], (0.10, 1.25))
        p = {'entry': 2.0, 'side': 'PUT', 'peak_bid': 2.6, 'rev_atr': .4, 'rev_best_spy': 700.0}
        self.assertEqual(LR.reversal_exit_reason(p, 705.0, 2.1), '')
        q = {'entry': 2.0, 'side': 'PUT'}
        LR.reversal_track(q, 700.0, self._bars(1000), 2000)
        self.assertNotIn('rev_best_spy', q)

    def test_m1_atr(self):
        bars = self._bars(1000, 15, .40)
        self.assertAlmostEqual(LR.m1_atr(bars, 1000 + 60 * 15), .40)
        self.assertIsNone(LR.m1_atr(bars[:2], 5000))
        big = bars + [{'ts': 1000 + 60 * 15, 'open': 700, 'high': 710, 'low': 690, 'close': 700}]
        self.assertAlmostEqual(LR.m1_atr(big, 1000 + 60 * 15 + 30), .40)   # forming bar ignored

    def test_put_math_arm_fire_and_handoff(self):
        LR.REVERSAL_EXIT_ENABLED = True
        bars = self._bars(1000); now = 1000 + 60 * 16
        p = {'entry': 2.80, 'side': 'PUT', 'peak_bid': 2.80}
        for mid in (729.85, 729.20, 728.58):
            LR.reversal_track(p, mid, bars, now)
        self.assertAlmostEqual(p['rev_atr'], .40); self.assertEqual(p['rev_best_spy'], 728.58)
        LR.reversal_track(p, 729.50, bars, now); self.assertEqual(p['rev_best_spy'], 728.58)   # a bounce never moves the best
        p['peak_bid'] = 3.05                                            # +8.9%: not armed
        self.assertEqual(LR.reversal_exit_reason(p, 729.50, 2.95), '')
        p['peak_bid'] = 3.43                                            # +22.5%: armed (today's 09:47 put)
        self.assertEqual(LR.reversal_exit_reason(p, 729.07, 3.10), '')   # .49 < 1.25 x .40
        r = LR.reversal_exit_reason(p, 729.08, 3.05)                     # .50 = 1.25 x .40: sell
        self.assertIn('Reversal exit', r); self.assertIn('bounced', r)
        self.assertIn('Reversal exit', LR.reversal_exit_reason(p, 729.08, 2.70))   # fires even below entry once armed
        p['peak_bid'] = 3.92                                            # +40%: profit lock armed, reversal stands down
        self.assertEqual(LR.reversal_exit_reason(p, 730.50, 3.00), '')
        self.assertEqual(LR.reversal_exit_reason({'entry': 2.8, 'side': 'PUT', 'peak_bid': 3.4}, 730, 3), '')  # nothing tracked yet

    def test_call_direction_and_no_atr(self):
        LR.REVERSAL_EXIT_ENABLED = True
        p = {'entry': 2.0, 'side': 'CALL', 'peak_bid': 2.5}
        LR.reversal_track(p, 700.0, self._bars(1000), 1000 + 60 * 16)
        LR.reversal_track(p, 701.0, [], 0)
        self.assertEqual(p['rev_best_spy'], 701.0)
        self.assertEqual(LR.reversal_exit_reason(p, 700.51, 2.2), '')
        self.assertIn('fell', LR.reversal_exit_reason(p, 700.50, 2.2))
        q = {'entry': 2.0, 'side': 'CALL', 'peak_bid': 2.5}
        LR.reversal_track(q, 700.0, [], 0)                              # no bars at entry: rule stays quiet
        self.assertEqual(q['rev_atr'], 0.0)
        self.assertEqual(LR.reversal_exit_reason(q, 690.0, 2.2), '')

    def _run(self, enabled, active=True):
        LR.REVERSAL_EXIT_ENABLED = enabled
        e, w, t, s, q, c, ev = filled()
        e.local_rules_active = active
        e.bars = self._bars(t - 1200, 15, .40, 770.9)                  # ATR .40 -> needs a .50 pullback
        p = e.s['lanes']['0DTE']['position']; sym = p['symbol']        # CALL, entry 2.01, stop 770.735
        def step(now, mid, bid):
            qq = copy.deepcopy(q); qq[sym] = dict(qq[sym], bid=bid, ask=bid + .02, ts=now, received=now, delay=0, bid_size=10)
            e.s['broker'].update(positions_at=now, open_orders_at=now, balance_at=now)
            e.manage_positions(now, dict(s, ts=now, received=now), qq, c, True, mid, True, e.s['day'], 600)
        step(t + 5, 770.905, 2.01)
        step(t + 6, 771.60, 2.30); self.assertFalse(p.get('exit_reason'))    # +14%: armed, at the high
        step(t + 7, 771.15, 2.12); self.assertFalse(p.get('exit_reason'))    # .45 pullback: hold
        step(t + 8, 771.10, 2.10)                                            # .50 pullback; AI stop 770.735 not hit
        return p, ev

    def test_engine_sells_on_reversal_when_enabled(self):
        p, ev = self._run(True)
        self.assertIn('Reversal exit', p.get('exit_reason', ''))
        self.assertTrue(any(x.get('event') == 'exit_trigger' and 'Reversal exit' in x.get('reason', '') for x in ev))

    def test_engine_unchanged_when_off_or_bare(self):
        p, _ = self._run(False); self.assertFalse(p.get('exit_reason'))
        p, _ = self._run(True, active=False); self.assertFalse(p.get('exit_reason'))

    def test_replay_tool_uses_rule(self):
        import replay_reversal_exit as RX
        LR.REVERSAL_EXIT_ENABLED = False
        t0 = at(10, 0)
        bars = self._bars(t0 - 900, 15, .40, 700.0)
        spy = []; oq = []
        path = [700.0, 699.6, 699.2, 699.0, 699.3, 699.5, 699.7, 700.2, 700.6]   # put: falls, then bounces
        for i, m in enumerate(path):
            tt = t0 + 2 * i
            spy.append((tt, m)); oq.append((tt, round(2.00 + (700.0 - m) * .5, 2)))
        D = {'bars': bars, 'spy': spy, 'oq': {'P': oq}, 'trades': []}
        tr = {'sym': 'P', 'side': 'PUT', 'entry': 2.00, 'exit': 1.70, 't0': t0, 't1': t0 + 2 * len(path), 'qty': 1, 'reason': 'AI stop'}
        base = RX.simulate(D, tr, False); rev = RX.simulate(D, tr, True)
        self.assertEqual(base['how'], 'actual'); self.assertEqual(base['pl'], -30.0)
        self.assertEqual(rev['how'], 'reversal'); self.assertGreater(rev['pl'], 0)
        self.assertFalse(LR.REVERSAL_EXIT_ENABLED)                       # replay restores the switch


class AIExitEvidence(unittest.TestCase):
    """V12.2 AI-decided exits (2026-11-18): the AI sees the move fading and decides; nothing here sells."""
    def setUp(self):
        self._old = (LR.AI_EXIT_EVIDENCE_ENABLED, LR.AI_FAST_REVIEWS_ENABLED, LR.AI_FAST_HEARTBEAT_SECONDS, LR.AI_FAST_MIN_GAP_SECONDS)
        LR.AI_EXIT_EVIDENCE_ENABLED = LR.AI_FAST_REVIEWS_ENABLED = False   # tests start from OFF whatever the live file says

    def tearDown(self):
        LR.AI_EXIT_EVIDENCE_ENABLED, LR.AI_FAST_REVIEWS_ENABLED, LR.AI_FAST_HEARTBEAT_SECONDS, LR.AI_FAST_MIN_GAP_SECONDS = self._old

    @staticmethod
    def _put_ctx(t0):
        """Falling M1 trend into a low, then a bounce bar that closes at its high."""
        import v11_ai_features as F
        bars = []; px = 730.0
        for i in range(60):
            o = px; c = px - .10; bars.append({'ts': t0 + 60 * i, 'open': o, 'high': o + .05, 'low': c - .05, 'close': c, 'volume': 1000.0}); px = c
        low = bars[-1]['low']
        bars.append({'ts': t0 + 3600, 'open': px, 'high': px + .60, 'low': low - .20, 'close': px + .60, 'volume': 3000.0})
        e9 = F.ema([b['close'] for b in bars], 9)
        for b, x in zip(bars, e9):
            b['ema9'] = x; b['vwap'] = 735.0
        return {'frames': {'M1': {'bars': bars, 'indicators': {'atr14': .30}}, 'M5': {'bars': []}}}, bars

    def test_flags_off_by_default(self):
        # Reads the live switches (they may be ON in production); only their types/tunables are pinned.
        self.assertIsInstance(self._old[0], bool); self.assertIsInstance(self._old[1], bool)
        self.assertEqual(self._old[2:], (10.0, 5.0))

    def test_evidence_numbers_for_a_put(self):
        import v12_exit_evidence as X
        t0 = at(10, 0); ctx, bars = self._put_ctx(t0)
        best = bars[-1]['low']; now = t0 + 3666
        p = {'side': 'PUT', 'entry': 2.0, 'time': t0 + 1800}
        X.track(p, 726.0, now - 30); X.track(p, best + .01, now - 20); X.track(p, best + .40, now - 5)
        self.assertAlmostEqual(p['mx_best_spy'], best + .01)          # bar low is better than the ticks seen
        spy = {'bid': best + .89, 'ask': best + .91}
        ev = X.exit_evidence(p, ctx, spy, None, now)
        self.assertAlmostEqual(ev['spy_best_since_entry'], best)
        self.assertAlmostEqual(ev['spy_pullback_from_best'], .90, places=3)
        self.assertAlmostEqual(ev['pullback_in_m1_atr'], 3.0, places=2)
        self.assertTrue(ev['last_m1_bar_closed_beyond_prior_bar_against'])
        self.assertTrue(ev['last_m1_bar_rejected_at_best'])            # new low, closed at the top
        self.assertLess(ev['live_vs_m1_ema9_trade_direction'], 0)      # live SPY back above EMA9: against a put
        self.assertIn('live_spy_through_m1_ema9_against', ev['momentum_fade_flags'])
        self.assertIn('owner_management_objective', ev)
        self.assertNotIn('owner_management_objective', X.exit_evidence(p, ctx, spy, None, now, objective=False))
        call = X.exit_evidence(dict(p, side='CALL'), ctx, spy, None, now)
        self.assertGreater(call['live_vs_m1_ema9_trade_direction'], 0)  # same chart is fine for a call

    def test_momentum_turn_wakes_once_per_event(self):
        import v12_exit_evidence as X
        t0 = at(10, 0); ctx, bars = self._put_ctx(t0)
        best = bars[-1]['low']; now = t0 + 3666; seen = {}
        p = {'side': 'PUT', 'entry': 2.0, 'time': t0 + 1800, 'mx_best_spy': best}
        self.assertIn('M1 ATR', X.momentum_turn(p, ctx, best + .16, now, seen))   # first half-ATR step
        r2 = X.momentum_turn(p, ctx, best + .16, now + 1, seen)
        self.assertNotIn('M1 ATR', r2 or '')                                      # same step not repeated
        reasons = {X.momentum_turn(p, ctx, best + .16, now + k, seen) for k in range(2, 6)}
        self.assertEqual(reasons - {None}, set())                                 # every event fired at most once
        self.assertIn('M1 ATR', X.momentum_turn(p, ctx, best + .31, now + 9, seen))  # next half-ATR step

    def _held(self):
        e, w, t, s, q, c, ev = filled()
        e.local_rules_active = True
        p = e.s['lanes']['0DTE']['position']; sym = p['symbol']
        e.scheduler.last_call = 0
        def at_(now, bid):
            qq = copy.deepcopy(q); qq[sym] = dict(qq[sym], bid=bid, ask=bid + .02, ts=now, received=now, delay=0, bid_size=10)
            return dict(s, ts=now, received=now), qq
        return e, t, p, at_, c

    def test_packet_has_exit_evidence_only_when_enabled(self):
        e, t, p, at_, c = self._held()
        s2, q2 = at_(t + 10, 2.30)
        e.manage_positions(t + 10, s2, q2, c, True, (s2['bid'] + s2['ask']) / 2, True, e.s['day'], 600)
        self.assertNotIn('mx_best_spy', p)                                        # OFF: position untouched
        pk = e.make_packet(t + 10, s2, q2, c); self.assertIsNotNone(pk)
        self.assertNotIn('exit_evidence', pk['lanes']['0DTE']['management_evidence'])
        LR.AI_EXIT_EVIDENCE_ENABLED = True
        e.pending_packet = None; e.scheduler.last_call = 0
        s3, q3 = at_(t + 25, 2.30)
        e.manage_positions(t + 25, s3, q3, c, True, (s3['bid'] + s3['ask']) / 2, True, e.s['day'], 600)
        self.assertIn('mx_best_spy', p)
        pk = e.make_packet(t + 25, s3, q3, c); self.assertIsNotNone(pk)
        x = pk['lanes']['0DTE']['management_evidence']['exit_evidence']
        self.assertIn('pullback_in_m1_atr', x); self.assertIn('owner_management_objective', x)
        self.assertNotIn('exit_evidence', pk['lanes']['NEXT']['management_evidence'])

    def test_fast_reviews_only_while_in_profit(self):
        from v12_triggers import Scheduler
        t = at(11, 0); ctx = {'frames': {'M1': {'bars': trend_bars(t - 1200, 20, 700.0, 0.0)}}}
        pos = [{'symbol': 'X', 'entry': 2.0, 'side': 'CALL', 'stop_spy': 690.0, 'buy_id': 'b', 'time': t - 100}]
        def reason(enabled, bid, gap):
            LR.AI_FAST_REVIEWS_ENABLED = enabled
            s = Scheduler(); s.last_call = t; s.last_review_mid = 700.0; s.last_m5_ts = None
            return s.held_reason(t + gap, spy(700.0, t + gap), pos, {'X': {'bid': bid}}, ctx)
        self.assertIsNone(reason(False, 2.5, 11))                 # OFF: 15 s heartbeat as before
        self.assertIn('15s', reason(False, 2.5, 15))
        self.assertIn('10s', reason(True, 2.5, 11))               # ON + in profit: 10 s heartbeat
        self.assertIsNone(reason(True, 2.5, 4))                   # never inside the 5 s minimum gap
        self.assertIsNone(reason(True, 1.9, 11))                  # ON but losing: normal 15 s
        self.assertIn('15s', reason(True, 1.9, 15))

    def test_fast_momentum_wake_up(self):
        from v12_triggers import Scheduler
        t = at(11, 0); ctx = {'frames': {'M1': {'bars': trend_bars(t - 1200, 20, 700.0, 0.0), 'indicators': {'atr14': .40}}}}
        pos = [{'symbol': 'X', 'entry': 2.0, 'side': 'CALL', 'stop_spy': 690.0, 'buy_id': 'b', 'time': t - 100, 'mx_best_spy': 700.6}]
        LR.AI_FAST_REVIEWS_ENABLED = True
        s = Scheduler(); s.last_call = t; s.last_review_mid = 700.4; s.last_m5_ts = None
        r = s.held_reason(t + 6, spy(700.38, t + 6), pos, {'X': {'bid': 2.4}}, ctx)
        self.assertIn('Momentum turn', r)
        LR.AI_FAST_REVIEWS_ENABLED = False
        s = Scheduler(); s.last_call = t; s.last_review_mid = 700.4; s.last_m5_ts = None
        self.assertIsNone(s.held_reason(t + 6, spy(700.38, t + 6), pos, {'X': {'bid': 2.4}}, ctx))

    def test_replay_tool_builds_packets(self):
        import ai_exit_replay as R
        self.assertTrue(callable(R.build_packet)); self.assertTrue(callable(R.replay_trade))


class FlatMonitor(unittest.TestCase):
    """V12.3 (2026-11-18): constant flat AI monitor + re-ask after a missed AI entry. Both OFF by default."""
    KEYS = ('AI_FLAT_MONITOR_ENABLED', 'AI_FLAT_MONITOR_SECONDS', 'AI_FLAT_MONITOR_OFFSET', 'AI_REASK_AFTER_MISS_ENABLED',
            'AI_REASK_FIRST_SECONDS', 'AI_REASK_EVERY_SECONDS', 'AI_REASK_WINDOW_SECONDS')

    def setUp(self):
        self._old = {k: getattr(LR, k) for k in self.KEYS}
        LR.AI_FLAT_MONITOR_ENABLED = LR.AI_REASK_AFTER_MISS_ENABLED = False

    def tearDown(self):
        for k, v in self._old.items():
            setattr(LR, k, v)

    def test_flags_and_tunables(self):
        self.assertIsInstance(self._old['AI_FLAT_MONITOR_ENABLED'], bool)
        self.assertIsInstance(self._old['AI_REASK_AFTER_MISS_ENABLED'], bool)
        self.assertEqual((self._old['AI_FLAT_MONITOR_SECONDS'], self._old['AI_FLAT_MONITOR_OFFSET']), (20.0, 5.0))

    def _ask(self, s, t, ctx, px=700.0):
        return s.flat_reason(t, spy(px, t), ctx, None, None)

    def test_monitor_fixed_clock_aligned_off_minute(self):
        ctx = {'frames': {'M1': {'bars': trend_bars(at(11, 0) - 1200, 20, 700.0, 0.0)}}}
        t0 = at(11, 0)                                     # exact minute boundary
        s = Scheduler(); s.last_call = t0 - 30
        self.assertNotIn('Constant', self._ask(s, t0 + 6, ctx) or '')       # OFF: only 600 s safety check / triggers
        LR.AI_FLAT_MONITOR_ENABLED = True; LR.AI_FLAT_MONITOR_SECONDS = 20.0
        s = Scheduler(); s.last_call = t0 - 30
        self.assertIsNone(self._ask(s, t0 + 1, ctx))      # :01 is not a slot start (slots at :05/:25/:45)
        fired = []
        for k in range(0, 120):
            t = t0 + k
            r = self._ask(s, t, ctx)
            if r:
                fired.append(k); s.mark_call(t, spy(700.0, t), [], {}, r)
                self.assertIn('Constant monitor (every 20s)', r)
        self.assertEqual(fired, [5, 25, 45, 65, 85, 105])

    def test_monitor_only_in_entry_window(self):
        LR.AI_FLAT_MONITOR_ENABLED = True
        ctx = {'frames': {'M1': {'bars': trend_bars(at(15, 30) - 1200, 20, 700.0, 0.0)}}}
        s = Scheduler(); s.last_call = at(15, 30) - 60
        self.assertIsNone(self._ask(s, at(15, 30) + 5, ctx))

    def test_reask_after_missed_entry(self):
        ctx = {'frames': {'M1': {'bars': trend_bars(at(12, 0) - 1200, 20, 700.0, 0.0)}}}
        t = at(12, 0) + 30
        s = Scheduler(); s.last_call = t - 3
        self.assertFalse(s.entry_missed(t, 'SPY left AI approved entry zone'))   # OFF: nothing scheduled
        LR.AI_REASK_AFTER_MISS_ENABLED = True
        self.assertFalse(s.entry_missed(t, 'Pending order'))                     # unrelated reasons ignored
        self.assertTrue(s.entry_missed(t, 'SPY left AI approved entry zone'))
        self.assertIsNone(self._ask(s, t + 4, ctx))
        r = self._ask(s, t + 5, ctx); self.assertIn('Re-ask after missed AI entry', r); s.mark_call(t + 5, spy(700.0, t + 5), [], {}, r)
        self.assertIsNone(self._ask(s, t + 12, ctx))
        r = self._ask(s, t + 20, ctx); self.assertIn('Re-ask', r); s.mark_call(t + 20, spy(700.0, t + 20), [], {}, r)
        self.assertIsNone(self._ask(s, t + 130, ctx))                             # window over after 2 min

    def test_engine_event_feeds_reask(self):
        LR.AI_REASK_AFTER_MISS_ENABLED = True
        import v11_ai_engine
        e = v11_ai_engine.Engine.__new__(v11_ai_engine.Engine)
        e.scheduler = Scheduler(); e.local_rules_active = True
        called = []
        e.scheduler.entry_missed = lambda now, reason: called.append(reason)
        try:
            v11_ai_engine.Engine.event(e, 'ai_action_rejected', 1.0, lane='0DTE', reason='Completed chart changed during inference')
        except Exception:
            pass
        self.assertEqual(called, ['Completed chart changed during inference'])


class Watcher(unittest.TestCase):
    def setUp(self):   # legacy watcher behavior: V12.3 clock switches forced OFF here (they may be ON live)
        self._v123 = (LR.AI_FLAT_MONITOR_ENABLED, LR.AI_REASK_AFTER_MISS_ENABLED)
        LR.AI_FLAT_MONITOR_ENABLED = LR.AI_REASK_AFTER_MISS_ENABLED = False

    def tearDown(self):
        LR.AI_FLAT_MONITOR_ENABLED, LR.AI_REASK_AFTER_MISS_ENABLED = self._v123

    def test_momentum_burst_both_directions(self):
        s = Scheduler(); t = at(11, 0); s.last_call = t - 100
        ctx = {'frames': {'M1': {'bars': trend_bars(t - 1200, 20, 700.0, 0.0)}}}
        self.assertIsNone(s.flat_reason(t, spy(700.00, t), ctx, None, None))
        r = s.flat_reason(t + 20, spy(700.45, t + 20), ctx, None, None)
        self.assertIn('momentum_up', r); s.mark_call(t + 20, spy(700.45, t + 20), [], {}, r)
        r = s.flat_reason(t + 50, spy(700.00, t + 50), ctx, None, None)
        self.assertIn('momentum_down', r)

    def test_small_wiggles_do_not_call(self):
        s = Scheduler(); t = at(11, 0); s.last_call = t - 100
        ctx = {'frames': {'M1': {'bars': trend_bars(t - 1200, 20, 700.0, 0.0)}}}
        s.flat_reason(t, spy(700.0, t), ctx, None, None); s.last_call = t
        for i in range(1, 500):
            self.assertIsNone(s.flat_reason(t + i, spy(700.0 + (.1 if i % 2 else -.1), t + i), ctx, None, None))

    def test_m1_break_trigger(self):
        s = Scheduler(); t = at(11, 0); s.last_call = t - 100
        bars = trend_bars(t - 1200, 20, 700.0, 0.0)
        s.flat_reason(t, spy(700.0, t), {'frames': {'M1': {'bars': bars}}}, None, None)
        bars2 = bars + [m1(t - 60 + 60, 700.0, 700.02, 699.70, 699.75)]
        r = s.flat_reason(t + 20, spy(699.80, t + 20), {'frames': {'M1': {'bars': bars2}}}, None, None)
        self.assertIn('M1_break_down', r)

    def test_chop_skip_only_when_enabled(self):
        t = at(11, 0); ctx = {'frames': {'M1': {'bars': choppy_bars(t - 1200)}}}
        old = LR.CHOP_GUARD_ENABLED; LR.CHOP_GUARD_ENABLED = True
        try:
            s = Scheduler(); s.chop_skip_enabled = True; s.last_call = t - 100
            s.flat_reason(t, spy(700.0, t), ctx, None, None)
            self.assertIsNone(s.flat_reason(t + 20, spy(702.0, t + 20), ctx, None, None))   # burst skipped in chop
            self.assertIn('safety check', s.flat_reason(t + 700, spy(702.0, t + 700), ctx, None, None).lower())
            s2 = Scheduler(); s2.last_call = t - 100   # trader leaves chop skip off unless the guard is on
            s2.flat_reason(t, spy(700.0, t), ctx, None, None)
            self.assertIn('momentum_up', s2.flat_reason(t + 20, spy(702.0, t + 20), ctx, None, None))
        finally:
            LR.CHOP_GUARD_ENABLED = old


class WatchdogLaunch(unittest.TestCase):
    def test_supervisor_never_gets_a_visible_console(self):
        src = (Path(__file__).resolve().parent / 'v12_control.py').read_text(encoding='utf-8')
        self.assertNotIn('flags = subprocess.DETACHED_PROCESS', src)
        self.assertIn('CREATE_NO_WINDOW', src)
        import v12_control
        exe, env = v12_control.supervisor_python()
        self.assertTrue(exe)
        if env is not None:
            self.assertIn('__PYVENV_LAUNCHER__', env)

    def test_child_output_has_its_own_log(self):
        import v12_control
        self.assertNotEqual(v12_control.CHILD_LOG, v12_control.CONSOLE)


class DailyLock(unittest.TestCase):
    """V12.1 daily profit lock: +7% realized; shadow (log-only) in paper, enforce switch for live."""
    def setUp(self):
        self._old = (LR.DAY_LOCK_ENABLED, LR.DAY_LOCK_ENFORCE, LR.DAY_LOCK_PERCENT, LR.DAY_LOCK_FALLBACK_EQUITY)
        LR.DAY_LOCK_ENABLED, LR.DAY_LOCK_ENFORCE, LR.DAY_LOCK_PERCENT = True, False, 7.0

    def tearDown(self):
        LR.DAY_LOCK_ENABLED, LR.DAY_LOCK_ENFORCE, LR.DAY_LOCK_PERCENT, LR.DAY_LOCK_FALLBACK_EQUITY = self._old

    def test_defaults_are_shadow_7_percent(self):
        src = (Path(__file__).resolve().parent / 'v12_local_rules.py').read_text(encoding='utf-8')
        self.assertIn('DAY_LOCK_ENABLED = True', src); self.assertIn('DAY_LOCK_ENFORCE = False', src)
        self.assertIn('DAY_LOCK_PERCENT = 7.0', src)

    @staticmethod
    def state(trades, start=1000.0, day='2026-11-16'):
        return {'account_guard': {'day': day, 'start_equity': start, 'baseline_source': 'First fresh premarket Webull equity'},
                'trades': [{'time': a, 'exit_time': b, 'gross': g, 'net': None} for a, b, g in trades], 'lanes': {}}

    def test_compute_hit_latches_and_counts_after(self):
        t = at(10, 0)
        s = self.state([(t, t + 60, 30.0), (t + 100, t + 200, 45.0), (t + 300, t + 400, -50.0), (t + 500, t + 600, -10.0)])
        d = LR.day_lock_compute(s, t + 700)
        self.assertEqual(d['threshold'], 70.0)
        self.assertTrue(d['hit']); self.assertEqual(d['hit_at'], t + 200); self.assertEqual(d['hit_pl'], 75.0)
        self.assertEqual(d['realized'], 15.0)                       # gave it back, lock stays hit
        self.assertEqual((d['after_trades'], d['after_pl'], d['would_have_saved']), (2, -60.0, 60.0))
        self.assertIn('WOULD HAVE HIT', LR.day_lock_text(d))
        self.assertFalse(LR.day_lock_compute(self.state([(t, t + 60, 69.0)]), t + 100)['hit'])
        self.assertTrue(LR.day_lock_compute(self.state([(t, t + 60, 70.0)]), t + 100)['hit'])

    def test_only_today_and_net_when_reported(self):
        t = at(10, 0); y = at(15, 0, day='2026-11-13')
        s = self.state([(y, y + 60, 500.0)])
        s['trades'].append({'time': t, 'exit_time': t + 60, 'gross': 72.0, 'net': 68.0})
        d = LR.day_lock_compute(s, t + 100)
        self.assertEqual(d['trades_today'], 1); self.assertEqual(d['realized'], 68.0); self.assertFalse(d['hit'])

    def test_fallback_equity_when_no_day_start(self):
        t = at(10, 0); LR.DAY_LOCK_FALLBACK_EQUITY = 2000.0
        s = self.state([(t, t + 60, 150.0)], day='2026-11-13')       # guard is from another day
        d = LR.day_lock_compute(s, t + 100)
        self.assertEqual(d['start_equity'], 2000.0); self.assertTrue(d['equity_source'].startswith('FALLBACK'))
        self.assertTrue(d['hit']); self.assertIn('fallback', LR.day_lock_text(d))
        LR.DAY_LOCK_FALLBACK_EQUITY = None
        d = LR.day_lock_compute(s, t + 100)
        self.assertFalse(d['hit']); self.assertIn('waiting', LR.day_lock_text(d))

    def test_shadow_never_blocks(self):
        t = at(10, 0)
        s = self.state([(t, t + 60, 500.0)])
        self.assertEqual(LR.day_lock_block(s, t + 100), '')
        LR.DAY_LOCK_ENFORCE = True
        self.assertIn('Daily profit lock', LR.day_lock_block(s, t + 100))
        self.assertEqual(LR.day_lock_block(self.state([(t, t + 60, 10.0)]), t + 100), '')

    def _hit_fixture(self):
        e, w, t, s, q, c, ev = fixture()                            # start equity 3000 -> +7% = $210
        e.local_rules_active = True
        e.s['trades'].append({'lane': 'NEXT', 'time': t - 600, 'exit_time': t - 300, 'gross': 250.0, 'net': 250.0})
        return e, w, t, s, q, c, ev

    def test_shadow_in_engine_logs_once_tags_and_still_enters(self):
        e, w, t, s, q, c, ev = self._hit_fixture()
        p = e.make_packet(t, s, q, c); self.assertIsNotNone(p)
        e.apply_decision({'snapshot_id': p['snapshot_id'], 'decision': decision(p)}, t + .1, s, q, c)
        self.assertIsNotNone(e.s['lanes']['0DTE']['pending'])       # NOT blocked in paper
        pending = copy.deepcopy(e.s['lanes']['0DTE']['pending'])
        e.apply_fill('0DTE', pending, {'price': 2.01, 'fees': 0, 'filled_time': t + .2}, t + .3)
        for k in range(3):
            LR.day_lock_update(e, t + 1 + k)
        hits = [x for x in ev if x.get('event') == 'day_lock_would_trigger']
        self.assertEqual(len(hits), 1); self.assertFalse(hits[0]['enforced'])
        self.assertTrue(e.s['lanes']['0DTE']['position'].get('after_would_be_lock'))
        self.assertEqual(len([x for x in ev if x.get('event') == 'day_lock_shadow_entry']), 1)
        self.assertIn('WOULD HAVE HIT', e.s['status'])
        self.assertEqual(e.s['day_lock']['logged_day'], e.s['day'])

    def test_enforced_in_engine_refuses_new_entry(self):
        LR.DAY_LOCK_ENFORCE = True
        e, w, t, s, q, c, ev = self._hit_fixture()
        p = e.make_packet(t, s, q, c); self.assertIsNotNone(p)
        e.apply_decision({'snapshot_id': p['snapshot_id'], 'decision': decision(p)}, t + .1, s, q, c)
        self.assertIsNone(e.s['lanes']['0DTE']['pending'])
        rej = [x for x in ev if x.get('event') == 'ai_action_rejected']
        self.assertTrue(rej and 'Daily profit lock' in rej[-1]['reason'])

    def test_bare_engine_unaffected(self):
        e, w, t, s, q, c, ev = fixture()
        e.s['trades'].append({'lane': 'NEXT', 'time': t - 600, 'exit_time': t - 300, 'gross': 250.0, 'net': 250.0})
        LR.DAY_LOCK_ENFORCE = True
        submit(e, t, s, q, c)
        self.assertIsNotNone(e.s['lanes']['0DTE']['pending'])

    def test_trader_status_and_replay_wiring(self):
        root = Path(__file__).resolve().parent
        self.assertIn("'day_lock':", (root / 'SPY_V12_TRADER.py').read_text(encoding='utf-8'))
        self.assertIn('Daily lock:', (root / 'v12_control.py').read_text(encoding='utf-8'))
        self.assertIn('local_rules.day_lock_update(self,now)', (root / 'v11_ai_engine.py').read_text(encoding='utf-8'))
        import replay_v12_day as R
        t = at(10, 0)
        w = R.day_lock_whatif([(t, t + 60, 150.0), (t + 100, t + 200, 100.0), (t + 300, t + 400, -90.0)], 3000.0, 7)
        self.assertEqual(w['hit_at'], t + 200); self.assertEqual((w['after'], w['after_pl'], w['locked_total']), (1, -90.0, 250.0))
        self.assertIsNone(R.day_lock_whatif([(t, t + 60, 100.0)], 3000.0, 7)['hit_at'])



# 2026-11-19 bar-settle delay. Legacy fixtures above run at exact :00 seconds, so the
# delay is forced OFF module-wide and switched ON only inside BarSettle.
import v12_local_rules as _LR_settle
_SETTLE_SAVED = []


def setUpModule():
    _SETTLE_SAVED.append(_LR_settle.AI_BAR_SETTLE_DELAY_ENABLED)
    _LR_settle.AI_BAR_SETTLE_DELAY_ENABLED = False


def tearDownModule():
    _LR_settle.AI_BAR_SETTLE_DELAY_ENABLED = _SETTLE_SAVED.pop()


class BarSettle(unittest.TestCase):
    def setUp(self):
        self._old = (LR.AI_BAR_SETTLE_DELAY_ENABLED, LR.AI_BAR_SETTLE_SECONDS, LR.AI_FLAT_MONITOR_ENABLED, LR.AI_REASK_AFTER_MISS_ENABLED)
        LR.AI_BAR_SETTLE_DELAY_ENABLED = True; LR.AI_BAR_SETTLE_SECONDS = 5.0
        LR.AI_FLAT_MONITOR_ENABLED = LR.AI_REASK_AFTER_MISS_ENABLED = False

    def tearDown(self):
        (LR.AI_BAR_SETTLE_DELAY_ENABLED, LR.AI_BAR_SETTLE_SECONDS, LR.AI_FLAT_MONITOR_ENABLED, LR.AI_REASK_AFTER_MISS_ENABLED) = self._old

    def test_live_default_is_on_and_logged(self):
        src = (Path(__file__).resolve().parent / 'v12_local_rules.py').read_text(encoding='utf-8')
        self.assertIn('AI_BAR_SETTLE_DELAY_ENABLED = True', src)
        self.assertIn('AI_BAR_SETTLE_SECONDS = 5.0', src)
        tr = (Path(__file__).resolve().parent / 'SPY_V12_TRADER.py').read_text(encoding='utf-8')
        self.assertIn("'ai_bar_settle_delay': v12_local_rules.AI_BAR_SETTLE_DELAY_ENABLED", tr)

    def test_settle_window_boundaries(self):
        t = at(9, 40)
        for s_ in (0, 1, 3, 4.9):
            self.assertTrue(T.bar_settling(t + s_))
        for s_ in (5, 6, 30, 59.9):
            self.assertFalse(T.bar_settling(t + s_))
        LR.AI_BAR_SETTLE_DELAY_ENABLED = False
        self.assertFalse(T.bar_settling(t + 1))

    def test_m1_break_at_close_waits_until_05(self):
        # The 9:40:00 case: bar closes, M1 break latches, AI is asked at :05 (not :00) with the same trigger.
        t = at(9, 40); s = Scheduler(); s.last_call = t - 100
        bars = trend_bars(t - 1200, 20, 700.0, 0.0)
        s.flat_reason(t - 10, spy(700.0, t - 10), {'frames': {'M1': {'bars': bars}}}, None, None)
        ctx = {'frames': {'M1': {'bars': bars + [m1(t, 700.0, 700.02, 699.70, 699.75)]}}}
        for i in range(0, 5):
            self.assertIsNone(s.flat_reason(t + i, spy(699.80, t + i), ctx, None, None))
        r = s.flat_reason(t + 5, spy(699.80, t + 5), ctx, None, None)
        self.assertIsNotNone(r); self.assertIn('M1_break_down', r)

    def test_flag_off_wakes_immediately(self):
        LR.AI_BAR_SETTLE_DELAY_ENABLED = False
        t = at(9, 40); s = Scheduler(); s.last_call = t - 100
        bars = trend_bars(t - 1200, 20, 700.0, 0.0)
        s.flat_reason(t - 10, spy(700.0, t - 10), {'frames': {'M1': {'bars': bars}}}, None, None)
        ctx = {'frames': {'M1': {'bars': bars + [m1(t, 700.0, 700.02, 699.70, 699.75)]}}}
        self.assertIn('M1_break_down', s.flat_reason(t + 1, spy(699.80, t + 1), ctx, None, None))

    def test_held_reviews_not_delayed(self):
        t = at(9, 40); s = Scheduler(); s.last_call = t - 20
        p = [{'symbol': 'X', 'stop_spy': 690.0}]
        r = s.held_reason(t + 1, spy(700, t + 1), p, {'X': {'bid': 2.0}}, {})
        self.assertIsNotNone(r); self.assertIn('heartbeat', r)


class ZoneTolerance(unittest.TestCase):
    """V12.4 (2026-11-19): AI ENTER zone tolerance in the trade direction. Synthetic fixture, fake broker."""
    def setUp(self):
        self._old = (LR.ENTRY_ZONE_TOLERANCE_ENABLED, LR.ENTRY_ZONE_FAVORABLE_TOL, LR.ENTRY_ZONE_ADVERSE_TOL, LR.ENTRY_ZONE_CAP_ADJUST)
        LR.ENTRY_ZONE_TOLERANCE_ENABLED = True; LR.ENTRY_ZONE_FAVORABLE_TOL = 0.30; LR.ENTRY_ZONE_ADVERSE_TOL = 0.05; LR.ENTRY_ZONE_CAP_ADJUST = True

    def tearDown(self):
        (LR.ENTRY_ZONE_TOLERANCE_ENABLED, LR.ENTRY_ZONE_FAVORABLE_TOL, LR.ENTRY_ZONE_ADVERSE_TOL, LR.ENTRY_ZONE_CAP_ADJUST) = self._old

    def run_enter(self, side, shift, active=True):
        """AI ENTER with zone = captured mid +/- .05; SPY then moves by `shift` before the answer is applied."""
        e, w, t, s, q, c, ev = fixture()
        e.local_rules_active = active
        p = e.make_packet(t, s, q, c); self.assertIsNotNone(p)
        d = decision(p, ('0DTE',), side)
        live = copy.deepcopy(s); live['bid'] = round(live['bid'] + shift, 2); live['ask'] = round(live['ask'] + shift, 2)
        live['ts'] = live['received'] = t + .1
        e.apply_decision({'snapshot_id': p['snapshot_id'], 'decision': d}, t + .1, live, q, c)
        rej = [x.get('reason') for x in ev if x.get('event') == 'ai_action_rejected']
        req = [x for x in ev if x.get('event') == 'entry_requested']
        return e, p, d['decisions'][0], rej, req, ev

    def zone_rejected(self, rej):
        return any('AI approved zone' in (r or '') for r in rej)

    def test_put_favorable_accepts(self):
        e, p, row, rej, req, ev = self.run_enter('PUT', -.25)   # .20 below entry_low
        self.assertFalse(self.zone_rejected(rej), rej); self.assertTrue(req, rej)
        used = [x for x in ev if x.get('event') == 'ai_zone_tolerance_used']
        self.assertTrue(used); self.assertAlmostEqual(used[0]['overshoot'], .20, places=2)

    def test_put_adverse_beyond_slack_rejects(self):
        e, p, row, rej, req, ev = self.run_enter('PUT', +.11)   # .06 above entry_high (> .05 slack)
        self.assertTrue(self.zone_rejected(rej), rej); self.assertFalse(req)

    def test_put_adverse_within_slack_accepts(self):
        e, p, row, rej, req, ev = self.run_enter('PUT', +.08)   # .03 above entry_high
        self.assertFalse(self.zone_rejected(rej), rej); self.assertTrue(req)

    def test_call_mirror(self):
        e, p, row, rej, req, ev = self.run_enter('CALL', +.25)  # .20 above entry_high
        self.assertFalse(self.zone_rejected(rej), rej); self.assertTrue(req)
        e, p, row, rej, req, ev = self.run_enter('CALL', -.11)  # .06 below entry_low
        self.assertTrue(self.zone_rejected(rej), rej); self.assertFalse(req)

    def test_over_tolerance_rejects(self):
        e, p, row, rej, req, ev = self.run_enter('PUT', -.40)   # .35 past
        self.assertTrue(self.zone_rejected(rej), rej); self.assertFalse(req)
        e, p, row, rej, req, ev = self.run_enter('CALL', +.40)
        self.assertTrue(self.zone_rejected(rej), rej); self.assertFalse(req)

    def test_flag_off_is_old_strict_behavior(self):
        LR.ENTRY_ZONE_TOLERANCE_ENABLED = False
        e, p, row, rej, req, ev = self.run_enter('PUT', -.10)
        self.assertIn('Current price outside AI approved zone', rej); self.assertFalse(req)
        LR.ENTRY_ZONE_TOLERANCE_ENABLED = True
        e, p, row, rej, req, ev = self.run_enter('PUT', -.10, active=False)  # bare engine keeps V12.0
        self.assertIn('Current price outside AI approved zone', rej); self.assertFalse(req)
        e, p, row, rej, req, ev = self.run_enter('PUT', 0.0, active=False)
        self.assertTrue(req)

    def test_risk_from_live_price_rejects(self):
        # stop just above the zone: adverse slack would put live price AT/THROUGH the stop -> reject
        self.assertEqual(LR.entry_zone_reason('PUT', 700.24, 700.00, 700.20, 700.23), 'AI stop not loss-side of live price')
        self.assertEqual(LR.entry_zone_reason('CALL', 699.96, 700.00, 700.20, 699.97), 'AI stop not loss-side of live price')
        # inside tolerance with a valid stop accepts; live stop distance is computed from the live mid
        self.assertEqual(LR.entry_zone_reason('PUT', 699.75, 700.00, 700.20, 701.00), '')
        self.assertEqual(LR.entry_zone_reason('CALL', 700.45, 700.00, 700.20, 699.00), '')
        # flag off: strict
        LR.ENTRY_ZONE_TOLERANCE_ENABLED = False
        self.assertEqual(LR.entry_zone_reason('PUT', 699.75, 700.00, 700.20, 701.00), 'Current price outside AI approved zone')

    def test_price_cap_follows_favorable_move_only(self):
        e, p, row, rej, req, ev = self.run_enter('PUT', -.25)
        offered = p['candidates'][row['symbol']]['quote']['ask']
        pend = e.s['lanes']['0DTE'].get('pending'); self.assertIsNotNone(pend)
        from v11_entries import price_ceiling
        self.assertAlmostEqual(pend['entry_price_cap'], price_ceiling(round(offered + .01 + .25, 2)), places=2)
        self.assertGreater(pend['entry_price_cap'], price_ceiling(round(offered + .01, 2)))
        self.assertEqual(LR.entry_cap_extra('PUT', 700.10, 700.00), 0.0)      # adverse move: no extra
        self.assertEqual(LR.entry_cap_extra('CALL', 699.90, 700.00), 0.0)
        LR.ENTRY_ZONE_CAP_ADJUST = False
        self.assertEqual(LR.entry_cap_extra('PUT', 699.70, 700.00), 0.0)

    def test_working_order_recheck_uses_tolerance(self):
        pend = {'contract': {'option_type': 'PUT'}, 'entry_low': 700.00, 'entry_high': 700.20, 'stop_spy': 701.0}
        self.assertEqual(LR.entry_zone_reason('PUT', 699.80, 700.00, 700.20, 701.0, True, 'SPY left AI approved entry zone'), '')
        self.assertEqual(LR.entry_zone_reason('PUT', 699.60, 700.00, 700.20, 701.0, True, 'SPY left AI approved entry zone'), 'SPY left AI approved entry zone')

    def test_live_defaults_and_release_identity(self):
        src = (Path(__file__).resolve().parent / 'v12_local_rules.py').read_text(encoding='utf-8')
        for k in ('ENTRY_ZONE_TOLERANCE_ENABLED = True', 'ENTRY_ZONE_FAVORABLE_TOL = 0.30', 'ENTRY_ZONE_ADVERSE_TOL = 0.05'):
            self.assertIn(k, src)
        tr = (Path(__file__).resolve().parent / 'SPY_V12_TRADER.py').read_text(encoding='utf-8')
        self.assertIn("'entry_zone_tolerance': v12_local_rules.ENTRY_ZONE_TOLERANCE_ENABLED", tr)


class VwapBands(unittest.TestCase):
    def test_tradingview_volume_weighted_stdev(self):
        from v11_indicators import vwap_bands
        bars = [
            {'ts': 1, 'open': 10, 'high': 12, 'low': 8, 'close': 10, 'volume': 100},
            {'ts': 2, 'open': 10, 'high': 14, 'low': 10, 'close': 12, 'volume': 300},
        ]
        rows = vwap_bands(bars)
        self.assertAlmostEqual(rows[0]['vwap'], 10.0)
        self.assertAlmostEqual(rows[0]['stdev'], 0.0)
        self.assertAlmostEqual(rows[0]['upper_1'], 10.0)
        self.assertAlmostEqual(rows[0]['lower_2'], 10.0)
        self.assertAlmostEqual(rows[1]['vwap'], 11.5)
        self.assertAlmostEqual(rows[1]['stdev'], 0.75 ** 0.5)
        self.assertAlmostEqual(rows[1]['upper_1'], 11.5 + 0.75 ** 0.5)
        self.assertAlmostEqual(rows[1]['lower_1'], 11.5 - 0.75 ** 0.5)
        self.assertAlmostEqual(rows[1]['upper_2'], 11.5 + 2 * (0.75 ** 0.5))
        self.assertIs(bars[0].get('upper_1', None), None)

    def test_session_close_only_after_four(self):
        from v11_indicators import session_close_price
        day = '2026-11-24'
        close_ts = at(15, 59, day=day)
        bars = [{'ts': close_ts, 'open': 716, 'high': 717, 'low': 715, 'close': 716.5, 'volume': 10}]
        self.assertIsNone(session_close_price(bars, at(15, 59, day=day)))
        self.assertEqual(session_close_price(bars, at(16, 0, day=day)), 716.5)


class StorageRetry(unittest.TestCase):
    def test_atomic_json_retries_replace_with_backoff(self):
        from unittest.mock import patch
        import v11_storage
        sleeps = []
        calls = {'n': 0}
        real_replace = v11_storage.os.replace
        def flaky(src, dst):
            calls['n'] += 1
            if calls['n'] < 12:
                raise PermissionError(5, 'Access is denied')
            return real_replace(src, dst)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'desk.json'
            path.write_text('{"old":1}', encoding='utf-8')
            with patch.object(v11_storage.os, 'replace', side_effect=flaky), patch.object(v11_storage.time, 'sleep', side_effect=lambda s: sleeps.append(s)):
                v11_storage.atomic_json(path, {'ok': True})
            self.assertEqual(calls['n'], 12)
            self.assertEqual(len(sleeps), 11)
            self.assertGreater(sleeps[-1], 0.2)
            self.assertLessEqual(max(sleeps), v11_storage.REPLACE_SLEEP_CAP)
            self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {'ok': True})


class EmergencyStopCancelPoll(unittest.TestCase):
    def test_cancelling_polls_detail_every_half_second_then_falls_back(self):
        from v12_estop import CANCEL_DETAIL_INTERVAL, CANCEL_FAST_POLL_MAX, DETAIL_INTERVAL
        e, w, t, s, q, c, ev, p = EmergencyStop()._working()
        p['exit_reason'] = 'AI exit: test'
        mid = (s['bid'] + s['ask']) / 2
        e.manage_positions(t + 1.1, s, q, c, True, mid, True, session(t)['day'], 630)
        self.assertEqual(p['estop']['state'], 'cancelling')
        cancel = [x for x in w.sent if x['op'] == 'stop_cancel'][-1]
        w.result(cancel, t + 1.2, {'acknowledged': True}); e.consume(t + 1.2)
        n = len(w.sent)
        e.estop_maintain(t + 1.25)
        self.assertEqual(w.sent[-1]['op'], 'stop_detail')
        first = w.sent[-1]
        w.result(first, t + 1.3, {'id': p['estop']['id'], 'status': 'WORKING', 'qty': 0, 'price': 0, 'fees': 0, 'filled_time': 0, 'stop_price': 1.0})
        e.consume(t + 1.3)
        self.assertEqual(p['estop']['state'], 'cancelling')
        e.estop_maintain(t + 1.25 + CANCEL_DETAIL_INTERVAL - 0.05)
        self.assertEqual(len([x for x in w.sent[n:] if x['op'] == 'stop_detail']), 1)
        e.estop_maintain(t + 1.25 + CANCEL_DETAIL_INTERVAL)
        self.assertEqual(len([x for x in w.sent[n:] if x['op'] == 'stop_detail']), 2)
        # After the 10s fast window, cadence returns to 5s.
        start = p['estop']['cancel_requested_at']
        later = start + CANCEL_FAST_POLL_MAX + 0.1
        p['estop']['last_detail'] = later
        sent = len(w.sent)
        e.estop_maintain(later + CANCEL_DETAIL_INTERVAL + 0.1)
        self.assertEqual(len(w.sent), sent)
        e.estop_maintain(later + DETAIL_INTERVAL)
        self.assertEqual(w.sent[-1]['op'], 'stop_detail')
        self.assertFalse(any(x.get('kind') == 'sell' for x in w.sent))
