"""V11: VWAP-filtered ORB, continuation, chart reversal, broker paper fills."""
from v11_rules import trusted_spy
import copy
import queue
import uuid
from datetime import datetime
from v11_execution import ExecutionSafety, MAX_EXIT_ORDERS, REPRICE_INTERVAL
from v11_entries import EntryManagement, BUY_REPRICE_INTERVAL, price_ceiling
from v11_continuation import advance_setup
from v11_trend_research import TrendResearch, wider_pullback
from v11_account import DAILY_PROFIT_LOCK_ENABLED, DAILY_PROFIT_LOCK_PERCENT, initial_guard, validate_guard, record_fill, refresh as account_refresh, problem as account_problem, summary as account_summary, can_buy
from v11_rules import Engine as OpeningRangeRules, ET, fresh, new_state
from v11_direction import directional_hold, reentry_ready
from v11_indicators import (session_metrics, opening_range_from_bars, continuation_pattern,
                           chart_reversal, current_structure_bars, range_complete, reversal_pattern, early_reversal_candidate)

TRAIL_PERCENT = .10
TRAIL_ACTIVATION = 1.20
PROFIT_TARGET = 1.10
TARGETS = {"0DTE":1.10, "NEXT":1.10}
INITIAL_STOP = .80


class Engine(EntryManagement, ExecutionSafety, OpeningRangeRules):
    def __init__(self, state=None, emit=lambda row: None, worker=None):
        if state is not None and state.get('version') != 'SPY V12':
            raise ValueError('V12 requires its own broker state; previous-version state cannot be imported')
        if state is not None:
            validate_guard(state)
        super().__init__(state, emit)
        if state is None:
            self.s['account_guard'] = initial_guard()
        self.worker = worker
        self.s.update(version='SPY V12', mode='WEBULL PAPER', account='Individual Cash / ****<WEBULL_ACCOUNT_LAST4>')
        self.s.setdefault('broker', {})
        self.s['broker'].update(balance_at=0, positions_at=0, open_orders_at=0)
        self.s.setdefault('applied_ids', [])
        self.s.setdefault('order_ids', [])
        self.s.setdefault('outcomes', [])
        self.s.setdefault('entry_history', [])
        self.s.setdefault('setup_history', [])
        self.s.setdefault('used_pullbacks', [])
        self.s.setdefault('continuation_after', 0)
        self.s.setdefault('review', '')
        self.s['continuation'] = None
        self.s['reversal'] = None
        self.s.setdefault('used_reversals', [])
        self.s['strategy_status'] = {}
        self.s['feed_health'] = {}
        self.s['config'] = {'target_percent':10, 'target_percent_by_lane':{'0DTE':10,'NEXT':10},
                            'orb_setup_max_seconds':300, 'entry_quote_max_age_seconds':3,
                            'daily_loss_lock_enabled':False, 'daily_giveback_lock_enabled':False, 'initial_stop_percent':20, 'trail_activation_percent':20,
                            'trail_percent':10, 'broker_held_stop':False, 'continuation_range_gate':False,
                            'continuation_pullback_max_bars':5, 'continuation_pullback_high_allowance':.10, 'continuation_max_age_seconds':480,
                            'buy_lifetime_seconds':20, 'buy_max_placements':2, 'buy_max_replaces':2, 'buy_cap_cents':10, 'buy_cap_percent':5,
                            'broker_balances_only':True, 'daily_profit_lock_percent':(DAILY_PROFIT_LOCK_PERCENT if DAILY_PROFIT_LOCK_ENABLED else None), 'daily_profit_lock_enabled':DAILY_PROFIT_LOCK_ENABLED, 'same_day_proceeds_reuse':False}
        self.s['execution_alert'] = ''
        self.s.setdefault('research_ids', [])
        self.s.setdefault('research', [])
        self.s.setdefault('watch_quotes', {})
        self.research_bar = 0
        self.trend_detectors={v:TrendResearch(v) for v in ('baseline','wider_pullback','momentum')}
        self.s['trend_research']=[]
        self.bars, self.bar_received = [], 0
        self.inflight, self.last_checks = set(), {}
        self.now = 0
        # Every persisted transmitted order is queried after restart, never resent.
        for lane in self.s['lanes'].values():
            pending = lane.get('pending')
            if pending and pending.get('id'):
                pending['status'] = 'Recovering order status from Webull'
                pending['detail_at'] = 0
                pending['broker_status'] = 'RECOVERING'

    def refresh_account(self, now):
        previous=bool(self.s['account_guard'].get('locked'))
        self.s['account_summary']=account_refresh(self.s,now)
        if self.s['account_guard'].get('locked') and not previous:
            # Durably checkpoint the latch immediately, before any new command.
            self.event('daily_profit_lock',now,day=self.s['account_guard']['day'],
                       equity=self.s['account_summary']['equity'],
                       day_percent=self.s['account_summary']['day_percent'])
        return self.s['account_summary']

    def event(self, event_name, now, **data):
        if event_name == 'entry_blocked':
            self.entry_diagnostic(data['lane'],now,data['reason'])
        if event_name == 'signal':
            self.s['last_signal_distance'] = abs(data['spy']-data['level'])
        if event_name == 'continuation_state':
            self.s['setup_history'].append({'time':now, **copy.deepcopy(data)})
            self.s['setup_history'] = self.s['setup_history'][-20:]
        if event_name == 'entry_requested':
            pending = self.s['lanes'][data['lane']]['pending']
            pending.setdefault('entry_type', 'ORB')
            pending.setdefault('stop_spy', pending['level'] - .10 if pending['contract']['option_type'] == 'CALL' else pending['level'] + .10)
            pending['vwap_entry'] = self.s.get('vwap', {}).get('value')
            data.update(entry_type=pending['entry_type'], vwap=pending['vwap_entry'])
            self.initialize_entry(pending, now)
            self.entry_note(data['lane'], pending, now, 'attempted', 'Signal confirmed; preparing eligible quote')
        if 'time' in data:
            data['entry_time'] = data.pop('time')
        self.emit({**data, 'event': event_name, 'time': now, 'recorded_at': now})

    def record_outcome(self, text, now):
        self.s['outcomes'].append({'time': now, 'text': text})
        self.s['outcomes'] = self.s['outcomes'][-30:]
        self.event('broker_status', now, message=text)

    def dispatch(self, op, now, pending=None, lane=None, **extra):
        key = (op, pending.get('id') if pending else '')
        if key in self.inflight:
            return False
        command = {'op': op, 'queued_at': now, **extra}
        if pending:
            command.update(id=pending['id'], lane=lane, kind=pending['kind'])
        self.inflight.add(key)
        self.last_checks[key] = now
        self.worker.send(command, priority=(0 if pending and pending['kind']=='sell' and op in ('place','cancel','replace') else 1 if op in ('place','cancel','replace') else 2 if op=='detail' else 3))
        return True

    def consume(self, now):
        while True:
            try:
                result = self.worker.results.get_nowait()
            except queue.Empty:
                return
            command = result['command']; op = command['op']; identifier = command.get('id', '')
            self.inflight.discard((op, identifier))
            broker = self.s['broker']
            if command.get('estop'):
                if op != 'stop_detail' or not result['ok']:
                    self.event('broker_result', now, op=op, id=identifier, ok=result['ok'],
                               error=result.get('error'), skipped=result.get('skipped', False))
                self.estop_result(command, result, now)
                continue
            if op in ('balance', 'positions', 'open_orders'):
                if result['ok']:
                    broker[op] = result['data']; broker[op + '_at'] = result['at']
                    broker[op + '_started_at'] = result.get('started_at', result['at'])
                    broker.pop(op + '_error', None)
                else:
                    broker[op + '_error'] = result['error']
                continue
            self.event('broker_result', now, op=op, id=identifier,
                       queued_at=command.get('queued_at'), started_at=result.get('started_at'),
                       completed_at=result['at'], ok=result['ok'], transmitted_at=result.get('transmitted_at'),
                       queue_wait_seconds=result.get('queue_wait_seconds'),
                       detail=result.get('data') if op == 'detail' else None,
                       error=result.get('error'), diagnostics=result.get('diagnostics', {}), skipped=result.get('skipped', False))
            self.consume_order(command, result, now)

    def apply_fill(self, name, pending, fill, now):
        identifier = pending['id']; lane = self.s['lanes'][name]
        if identifier in self.s['applied_ids']:
            return
        filled_at = fill['filled_time'] if 0 < fill['filled_time'] <= now + 5 else now
        if pending['kind'] == 'buy' or lane['position']:
            record_fill(self.s, identifier, pending['kind'], fill['price'], fill['fees'], now)
        self.s['broker']['last_fill_at'] = now
        for op in ('balance','positions','open_orders'):
            self.last_checks[(op,'')] = 0
        if pending['kind'] == 'buy':
            c = pending['contract']
            lane['position'] = {'symbol': c['symbol'], 'side': c['option_type'], 'expiry': c['expiration_date'],
                'entry': fill['price'], 'entry_fee': fill['fees'], 'time': filled_at, 'observed_at': now,
                'qty': 1, 'contract': c, 'level': pending['level'], 'stop_spy': pending['stop_spy'],
                'entry_type': pending['entry_type'], 'vwap_entry': pending['vwap_entry'],
                'confirmation_time':pending.get('confirmation_time'), 'confirmation_reason':pending.get('confirmation_reason'),
                'buy_id': identifier, 'peak_bid': 0, 'trail_active': False, 'exit_attempts': 0,
                **({k: pending.get(k) for k in ('strategy_owner','policy_version','ai_snapshot_id','ai_reason','ai_decision_received_at')}
                   if pending.get('strategy_owner') else {}),
                **({'ai_review_at':pending.get('ai_captured_at',now)} if pending.get('strategy_owner') else {})}
            lane['pending'] = None
            self.s['applied_ids'].append(identifier)
            self.entry_note(name, pending, now, 'filled', 'Broker confirmed one contract')
            self.event('buy', now, lane=name, **lane['position'])
        else:
            p = lane['position']
            if not p:
                self.s['review'] = 'Confirmed close has no recorded entry; review V11 logs.'
                self.event('review_required', now, reason=self.s['review']); return
            gross = round((fill['price'] - p['entry']) * 100, 4)
            fees = p['entry_fee'] + fill['fees'] if p['entry_fee'] is not None and fill['fees'] is not None else None
            trade = {**p, 'lane': name, 'exit': fill['price'], 'exit_time': filled_at, 'sell_id': identifier,
                     'gross': gross, 'fees': fees, 'net': round(gross-fees, 4) if fees is not None else None,
                     'reason': pending['reason']}
            lane.update(position=None, pending=None, cooldown=now+60)
            self.s['trades'].append(trade); self.s['applied_ids'].append(identifier)
            self.event('sell', now, **trade)
        self.s['watch_quotes'][pending['contract']['symbol']] = now+1800
        self.record_outcome(f"{name} {pending['kind']} confirmed: 1 contract at ${fill['price']:.2f}", now)

    def broker_problem(self, now, working_buy=False):
        b = self.s['broker']
        execution = self.execution_problem(now, working_buy=working_buy)
        if execution:
            return execution
        if self.s['review']:
            return self.s['review']
        for op in ('balance', 'positions', 'open_orders'):
            if not b.get(op + '_at') or now - b[op + '_at'] > 30:
                return 'Waiting for current Webull ' + op.replace('_', ' ')
            if b.get(op + '_error'):
                return b[op + '_error']
        guard = account_problem(self.s, now, working_buy=working_buy)
        if guard:
            return guard
        known = set(self.s['order_ids'])
        if any(identifier not in known for identifier in b['open_orders']):
            return 'Unmanaged SPY order in Webull; new entries paused'
        expected = {}
        pending_symbols = set()
        for lane in self.s['lanes'].values():
            if lane['position']:
                expected[lane['position']['symbol']] = expected.get(lane['position']['symbol'], 0) + 1
            if lane['pending']:
                pending_symbols.add(lane['pending']['contract']['symbol'])
        actual = b['positions']
        grace = now - b.get('last_fill_at', 0) < 30
        for symbol in set(expected) | set(actual):
            if symbol in pending_symbols or grace:
                continue
            if actual.get(symbol, 0) != expected.get(symbol, 0):
                return 'Webull position differs from V11 records; review before new entries'
        return ''

    def entry_gate(self, side, spy, now):
        vwap = self.s.get('vwap', {})
        if self.s.get('stop_when_flat') or self.broker_problem(now) or not vwap.get('ready'):
            return False
        for lane in self.s['lanes'].values():
            if lane['position'] and lane['position']['side'] != side:
                return False
            if lane['pending'] and lane['pending']['contract']['option_type'] != side:
                return False
        return spy > vwap['value'] if side == 'CALL' else spy < vwap['value']

    def entry_diagnostic(self, lane, now, reason, q=None, **details):
        row={'time':now,'reason':reason,**details}
        if q:
            row.update(source_age=now-q['ts'],receipt_age=now-q['received'],bid=q['bid'],ask=q['ask'],
                       spread=q['ask']-q['bid'],bid_size=q.get('bid_size'),ask_size=q.get('ask_size'))
        previous=self.s.setdefault('entry_diagnostics',{}).get(lane,{})
        self.s['entry_diagnostics'][lane]=row
        if reason!=previous.get('reason') or now-previous.get('logged_at',0)>=5:
            row['logged_at']=now
            self.event('entry_check',now,lane=lane,**{k:v for k,v in row.items() if k not in ('time','logged_at')})
        else:
            row['logged_at']=previous.get('logged_at',0)

    def candidate(self, side, lane, contracts, quotes, spy, now):
        if not self.entry_gate(side, spy, now):
            self.entry_diagnostic(lane,now,self.broker_problem(now) or
                                  'Required VWAP side / opposite position / stop request blocks entry',side=side)
            return None
        c,report=self.candidate_report(side,lane,contracts,quotes,spy,now)
        self.entry_diagnostic(lane,now,report.pop('reason'),quotes.get(c['symbol']) if c else None,
                              side=side,**report)
        return c

    def prepare_buy(self, name, lane, now, spy, quotes, contracts, good, mid, session, minute):
        pending=lane['pending'];c=pending['contract'];q=quotes.get(c['symbol'])
        reason=self.working_entry_reason(pending,now,good,mid,session,minute) or self.broker_problem(now)
        if now-pending['time']>5:
            reason=reason or 'No eligible option quote within five seconds'
        if not reason and not fresh(q,now,3):
            self.entry_diagnostic(name,now,'Waiting for valid option quote up to 3 seconds old',q,symbol=c['symbol'])
            return
        if not reason:
            reason=self.buy_quote_reason(pending,q,now,limit=3)
        if not reason and not self.candidate(c['option_type'],name,[c],quotes,mid,now):
            reason=self.s.get('entry_diagnostics',{}).get(name,{}).get('reason','Contract revalidation failed')
        if not reason:
            cash=self.entry_cash_details(pending,price_ceiling(round(q['ask']+.01,2)),now)
            if not cash['ok']:
                reason=f"Settled cash available ${cash['available']:.2f}; required reservation ${cash['required']:.2f}"
            self.entry_diagnostic(name,now,reason or 'Eligible quote accepted immediately',q,symbol=c['symbol'],cash=cash)
        if reason:
            self.entry_diagnostic(name,now,reason,q,symbol=c['symbol'])
            self.entry_note(name,pending,now,'abandoned',reason)
            lane['pending']=None
            self.event('entry_cancelled',now,lane=name,reason=reason)
            return
        self.send_order(name,pending,round(q['ask']+.01,2),now)

    def send_order(self, name, pending, price, now):
        if pending['kind'] == 'buy':
            if 'entry_deadline' in pending:
                pending.setdefault('entry_price_cap', price_ceiling(price))
                pending.setdefault('reserve_limit', pending['entry_price_cap'])
            if price > pending.get('entry_price_cap', price)+1e-9:
                return False
        if pending['kind'] == 'buy' and not self.entry_cash_ok(pending, pending.get('reserve_limit', price), now):
            self.s['lanes'][name]['pending'] = None
            self.entry_note(name, pending, now, 'abandoned', 'Webull settled funds exhausted')
            self.event('entry_cancelled', now, lane=name, reason='Webull settled funds exhausted')
            return False
        identifier = 'sd113' + uuid.uuid4().hex[:27]
        pending.update(id=identifier, sent_at=now, limit=price, desired_limit=price, confirmed_limit=None,
                       acknowledged_limit=None, next_replace_at=now+(BUY_REPRICE_INTERVAL if pending['kind']=='buy' else REPRICE_INTERVAL), replace_failures=0,
                       last_action=now, execution_error='', status='Submitting to Webull')
        self.s['order_ids'].append(identifier)
        # This event persists the full intent BEFORE it can reach Webull.
        self.event('order_intent', now, lane=name, id=identifier, kind=pending['kind'],
                   symbol=pending['contract']['symbol'], limit=price, quantity=1)
        self.dispatch('place', now, pending, name, contract=pending['contract'], price=price, expires=min(now+3,pending.get('entry_deadline',now+3)))
        return True

    def manage_positions(self, now, spy, quotes, contracts, good, mid, session, day, minute):
        self.entry_source_ts=spy['ts'] if good and spy else 0
        for name, lane in self.s['lanes'].items():
            pending, p = lane['pending'], lane['position']
            if pending and pending.get('id'):
                q = quotes.get(pending['contract']['symbol'])
                self.manage_pending(name, lane, now, q, good, mid, session, minute)
                continue
            if pending and pending['kind'] == 'buy':
                self.prepare_buy(name,lane,now,spy,quotes,contracts,good,mid,session,minute)
                continue
            if not p:
                continue
            if p['expiry'] < day:
                self.s['review'] = 'Expired paper position needs Webull reconciliation; export V11 logs'
                continue
            q = quotes.get(p['symbol'])
            valid_exit = session and fresh(q, now) and q['delay'] == 0 and q['bid_size'] >= 1
            if valid_exit:
                p['peak_bid'] = max(p.get('peak_bid', 0), q['bid'])
                if p['peak_bid'] >= p['entry'] * TRAIL_ACTIVATION and not p['trail_active']:
                    p['trail_active'] = True
                    self.event('trail_activated', now, lane=name, peak_bid=p['peak_bid'])
            reason = p.get('exit_reason')
            if not reason:
                if minute >= 945 or day != datetime.fromtimestamp(p['time'], ET).date().isoformat():
                    reason = 'Session exit'
                elif good and ((p['side'] == 'CALL' and mid < p['stop_spy']) or (p['side'] == 'PUT' and mid > p['stop_spy'])):
                    reason = 'SPY setup invalidated'
                elif valid_exit and q['bid'] <= p['entry'] * INITIAL_STOP:
                    reason = '20% premium stop'
                elif current_structure_bars(self.bars, self.bar_received, now) and chart_reversal(p, self.bars):
                    reason = 'SPY chart reversal (1m swing break)'
                elif valid_exit and p['trail_active'] and q['bid'] <= p['peak_bid'] * (1-TRAIL_PERCENT):
                    reason = '10% trailing stop after +20%'
                elif valid_exit and q['bid'] >= p['entry'] * TARGETS[name]-1e-9:
                    reason = f'{round((TARGETS[name]-1)*100)}% premium target'
            if reason:
                if not p.get('exit_reason'):
                    self.event('exit_trigger', now, lane=name, symbol=p['symbol'], reason=reason,
                               entry=p['entry'], entry_type=p['entry_type'], spy_mid=mid,
                               spy_fresh=good, initial_stop_spy=p['stop_spy'],
                               reversal_level=p.get('reversal_level'),
                               last_completed_bar=self.bars[-1] if self.bars else None,
                               option_quote=q, option_quote_eligible=valid_exit,
                               peak_bid=p['peak_bid'], trail_active=p['trail_active'])
                p['exit_reason'] = reason
                if not valid_exit or now < p.get('next_exit', 0):
                    continue
                broker = self.s['broker']
                if self.s['review']:
                    continue
                if (now-broker.get('last_fill_at', 0) >= 30 and
                        now-broker.get('positions_at', 0) <= 30 and
                        broker.get('positions', {}).get(p['symbol'], 0) != 1):
                    self.s['review'] = 'Paper position changed outside V11. Check Webull before further orders.'
                    self.event('review_required', now, reason=self.s['review'])
                    continue
                if p['exit_attempts'] >= MAX_EXIT_ORDERS:
                    self.s['review'] = 'Close order rejected repeatedly. Check this paper position in Webull.'
                    continue
                p['exit_attempts'] += 1
                pending = {'kind': 'sell', 'time': now, 'contract': p['contract'], 'reason': reason}
                lane['pending'] = pending
                self.send_order(name, pending, max(.01, round(q['bid']-.01, 2)), now)

    def step(self, now, spy, quotes, contracts, bars=None, bars_received=0):
        self.now = now; self.consume(now)
        self.refresh_account(now)
        self.bars, self.bar_received = bars or [], bars_received
        self.s['vwap'] = session_metrics(self.bars, bars_received, now)
        day = datetime.fromtimestamp(now, ET).date().isoformat()
        if day != self.s['day']:
            self.s.update(day=day, range={}, setup=None, armed=True, reset_since=0, healthy_since=0, orb_reset_reason="")
            self.s['range'] = {'high': None, 'low': None, 'first': None, 'last': None, 'max_gap': 0, 'minutes': []}
            self.s['used_pullbacks'] = []; self.s['continuation'] = None
            self.s['continuation_after'] = 0
            self.s['used_reversals'] = []; self.s['reversal'] = None
            self.s['feed_health'] = {}
            self.s['research_ids'] = []; self.s['research'] = []; self.s['watch_quotes'] = {}
            self.s['entry_diagnostics']={}; self.s['entry_history']=[]; self.s['setup_history']=[]; self.s['trend_research']=[]
        if not range_complete(self.s['range']):
            backfill = opening_range_from_bars(self.bars, now)
            if backfill:
                self.s['range'] = backfill
                self.event('opening_range_backfilled', now, source=backfill['source'], high=backfill['high'], low=backfill['low'])
        for op, interval in (('balance', 10), ('positions', 5), ('open_orders', 10)):
            if now-self.last_checks.get((op, ''), 0) >= interval:
                self.dispatch(op, now)
        self.record_health(now, spy)
        super().step(now, spy, quotes, contracts)
        self.s['strategy_status']['ORB'] = self.s['status']
        self.continuation_step(now, spy, quotes, contracts)
        self.reversal_step(now, spy, quotes, contracts)
        dt=datetime.fromtimestamp(now,ET);minute=dt.hour*60+dt.minute
        good=bool(fresh(spy,now,3) and trusted_spy(spy) and spy['ask']-spy['bid']<=.10+1e-9
                  and datetime.fromtimestamp(spy['ts'],ET).date()==dt.date())
        for name,lane in self.s['lanes'].items():
            if lane.get('pending') and lane['pending']['kind']=='buy' and not lane['pending'].get('id'):
                self.prepare_buy(name,lane,now,spy,quotes,contracts,good,
                                 (spy['bid']+spy['ask'])/2 if good else None,
                                 dt.weekday()<5 and 570<=minute<960,minute)
        self.research_step(now, spy, quotes, contracts)
        self.trend_research_step(now, spy, quotes, contracts)
        self.s['execution_alert'] = self.s['review'] or self.execution_problem(now)
        self.refresh_account(now)
        problem = self.broker_problem(now)
        if not problem and self.s.get('stop_when_flat'):
            problem = 'Stop requested: no new entries; managing positions until broker confirms flat'
        if not problem and self.s['account_summary']['available'] < 52:
            problem = 'Webull settled funds below minimum entry cost; exits remain managed'
        if problem:
            self.s['status'] = 'Entries paused: ' + problem
        elif not self.s['vwap']['ready'] and 570 <= datetime.fromtimestamp(now, ET).hour*60+datetime.fromtimestamp(now, ET).minute < 900:
            self.s['status'] = 'Entries paused: complete, current VWAP bars required'
        elif self.s['status'] == 'Waiting for SPY to reset inside opening range':
            self.s['status'] = 'Watching for a fresh trend pullback; opening-range reset is optional'

    def record_health(self, now, spy):
        """Log transitions at engine cadence; sampled telemetry missed short gaps."""
        dt = datetime.fromtimestamp(now, ET)
        minute = dt.hour*60+dt.minute
        if not 570 <= minute < 960:
            return
        if not spy:
            reason = 'No SPY quote'
        elif not trusted_spy(spy):
            reason = 'SPY source is not a verified Webull bid/ask feed'
        elif not fresh(spy, now, 3):
            reason = (f'SPY source timestamp ahead of PC by {spy["ts"]-now:.2f}s — check Windows clock'
                      if spy['ts']-now > 1 else f'SPY source age {now-spy["ts"]:.2f}s / receipt age {now-spy["received"]:.2f}s or invalid bid/ask')
        elif spy['ask']-spy['bid'] > .10+1e-9:
            reason = 'SPY spread over $0.10'
        else:
            source = datetime.fromtimestamp(spy['ts'], ET)
            reason = ('Healthy' if source.date() == dt.date() and
                      570 <= source.hour*60+source.minute < 960 else 'SPY timestamp outside session')
        # Numeric age changes are updates, not independent health transitions.
        category = ('clock_ahead' if reason.startswith('SPY source timestamp ahead') else
                    'quote_invalid_or_stale' if reason.startswith('SPY source age') else reason)
        previous = self.s.get('feed_health', {})
        changed = previous.get('category', previous.get('reason')) != category
        self.s['feed_health'] = {'reason':reason,'category':category,
            'since':now if changed else previous.get('since',now),
            'previous_reason':previous.get('reason') if changed else previous.get('previous_reason'),
            'previous_duration':now-previous.get('since',now) if changed else previous.get('previous_duration',0)}
        if changed:
            self.event('feed_health_transition', now, **self.s['feed_health'],
                       source_age=now-spy['ts'] if spy else None,
                       receipt_age=now-spy['received'] if spy else None,
                       spread=spy['ask']-spy['bid'] if spy else None)

    def continuation_step(self, now, spy, quotes, contracts):
        self.structure_step('CONTINUATION', now, spy, quotes, contracts)

    def reversal_step(self, now, spy, quotes, contracts):
        self.structure_step('REVERSAL', now, spy, quotes, contracts)

    def structure_step(self, kind, now, spy, quotes, contracts):
        key = kind.lower()
        used = self.s['used_pullbacks' if kind == 'CONTINUATION' else 'used_reversals']
        reasons = self.s['strategy_status']
        dt = datetime.fromtimestamp(now, ET); minute = dt.hour*60+dt.minute
        if not (590 <= minute < 900 and dt.weekday() < 5):
            reasons[kind] = 'Entries eligible 09:50–15:00 ET'; self.s[key] = None; return
        if not (fresh(spy, now, 3) and trusted_spy(spy) and
                spy['ask']-spy['bid'] <= .10+1e-9 and self.s['healthy_since'] and
                now-self.s['healthy_since'] >= 60):
            reasons[kind] = 'Fresh SPY stream and 60-second health warmup required'
            self.s[key] = None; return
        if not self.s.get('vwap', {}).get('ready') or not current_structure_bars(self.bars, self.bar_received, now):
            reasons[kind] = 'Waiting for complete, current VWAP / structure bars'
            self.s[key] = None; return
        if kind == 'CONTINUATION':
            pattern, wait_reason, transition = advance_setup(self.s[key], self.bars, now, used, seed_detector=wider_pullback)
            self.s[key] = pattern
            if transition:
                self.event('continuation_state', now, **transition)
        else:
            pattern = reversal_pattern(self.bars)
            wait_reason = 'Waiting for VWAP side change, 2 closes and confirmed local structure break'
        if not pattern:
            reasons[kind] = wait_reason
            self.s[key] = None; return
        if kind == 'CONTINUATION' and pattern['pullback_start'] <= self.s['continuation_after']:
            if pattern['id'] not in used:
                used.append(pattern['id'])
            reasons[kind] = 'Waiting for a pullback that starts after the previous continuation signal'
            self.s[key] = None; return
        if pattern['id'] in used:
            reasons[kind] = 'Signal already used; waiting for fresh structure'
            self.s[key] = None; return
        mid = (spy['bid']+spy['ask'])/2
        if not self.entry_gate(pattern['side'], mid, now):
            reasons[kind] = self.broker_problem(now) or 'VWAP direction / opposite position or pending order blocks entry'
            if kind == 'CONTINUATION':
                self.s[key]['confirm'] = 0
                self.s[key].pop('direction_previous',None)
            else:
                self.s[key] = None
            return
        setup = self.s[key]
        # Refresh the entire pattern. A changing stop or bar invalidates the old hold.
        if not setup or any(setup.get(k) != pattern.get(k) for k in ('id','level','stop_spy','last_bar')):
            setup = {**pattern, 'confirm': 0, 'confirm_source': 0}; self.s[key] = setup
        distance = mid-setup['level'] if setup['side'] == 'CALL' else setup['level']-mid
        if kind == 'CONTINUATION':
            sign = 1 if setup['side'] == 'CALL' else -1
            if sign*(mid-setup['trend_boundary']) <= 0 or distance > .20+1e-9:
                used.append(setup['id']); self.s[key] = None
                reasons[kind] = ('Continuation invalidated: trend boundary broken' if distance <= .20
                                 else 'Continuation passed chase limit; waiting for a new pullback')
                self.event('continuation_state', now, action='retired', id=setup['id'], reason=reasons[kind])
                return
        confirmed, note = directional_hold(setup, distance, spy['ts'], now)
        reasons[kind] = setup['side'] + ': ' + note
        self.s.setdefault('direction_checks', {})[kind] = {
            'time':now, 'side':setup['side'], 'level':setup['level'],
            'distance':distance, 'confirmed':confirmed, 'reason':note,
            'cross_time':setup.get('direction_cross_time'),
            'signal_id':setup['id']}
        if not confirmed:
            return
        requested = False; lane_reasons = []
        for name, lane in self.s['lanes'].items():
            if lane['position'] or lane['pending'] or now < lane['cooldown']:
                lane_reasons.append(name + ': position / pending / cooldown'); continue
            if not reentry_ready(self.s['trades'], name, setup):
                lane_reasons.append(name + ': waiting for completed structure formed after target exit'); continue
            contract = self.candidate(setup['side'], name, contracts, quotes, mid, now)
            if contract:
                lane['pending'] = {'kind': 'buy', 'time': now, 'contract': contract, 'level': setup['level'],
                    'source_ts': quotes[contract['symbol']]['ts'], 'entry_type': kind,
                    'confirmation_time':now, 'confirmation_reason':'Fresh directional crossing and 3-second hold',
                    'stop_spy': setup['stop_spy'], 'pullback_id': setup['id'],
                    'setup_expires_at': setup.get('expires_at',now+20), 'trend_boundary':setup.get('trend_boundary')}
                requested = True
                self.event('entry_requested', now, lane=name, symbol=contract['symbol'],
                           signal_id=setup['id'], level=setup['level'], stop_spy=setup['stop_spy'],
                           confirmation_time=now, directional_cross_time=setup.get('direction_cross_time'),
                           confirmation_reason='Fresh directional crossing of 0.05 band; 3-second hold')
            else:
                lane_reasons.append(name + ': no fresh contract within price / spread / size limits')
        reasons[kind] = '; '.join(lane_reasons) or 'Entry requested; validating fresh option quote'
        if requested:
            used.append(setup['id']); self.s[key] = None
            if kind == 'CONTINUATION':
                self.s['continuation_after'] = now
            self.event(key + '_attempted', now, pullback_id=setup['id'], note='Locked against duplicate signals; per-lane guarded retry remains possible')

    def research_step(self, now, spy, quotes, contracts):
        """Log pre-VWAP structures and quotes, with no access to order dispatch."""
        minute = datetime.fromtimestamp(now, ET).hour*60+datetime.fromtimestamp(now, ET).minute
        if not 590 <= minute < 900 or not current_structure_bars(self.bars, self.bar_received, now):
            return
        if self.research_bar == self.bars[-1]['ts']:
            return
        self.research_bar = self.bars[-1]['ts']
        pattern = early_reversal_candidate(self.bars)
        if not pattern or pattern['id'] in self.s['research_ids']:
            return
        self.s['research_ids'].append(pattern['id'])
        spot = self.bars[-1]['close']
        observed = {}
        for name in self.s['lanes']:
            c = OpeningRangeRules.candidate(self, pattern['side'], name, contracts, quotes, spot, now)
            observed[name] = {'symbol':c['symbol'], 'quote':quotes[c['symbol']]} if c else None
            if c:
                self.s['watch_quotes'][c['symbol']] = now+1800
        row = {'time':now, 'pattern':pattern, 'option_quotes':observed,
               'note':'Research only; no order, no assumed fill or profit'}
        self.s['research'].append(row); self.s['research'] = self.s['research'][-30:]
        self.event('research_signal', now, **{k:v for k,v in row.items() if k!='time'})

    def trend_research_step(self, now, spy, quotes, contracts):
        for detector in self.trend_detectors.values():
            row=detector.step(now,spy,self.bars,self.bar_received,self.s['healthy_since'])
            if not row:
                continue
            observed={}
            for name in self.s['lanes']:
                c=OpeningRangeRules.candidate(self,row['pattern']['side'],name,contracts,quotes,row['spy_mid'],now)
                observed[name]={'symbol':c['symbol'],'quote':quotes[c['symbol']]} if c else None
                if c:
                    self.s['watch_quotes'][c['symbol']]=now+1800
            row.update(time=now,option_quotes=observed)
            self.s['trend_research'].append(row)
            self.s['trend_research']=self.s['trend_research'][-20:]
            self.event('trend_research_signal',now,**{k:v for k,v in row.items() if k!='time'})
