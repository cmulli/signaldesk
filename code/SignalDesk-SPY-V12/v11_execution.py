"""Broker-confirmed order lifecycle and conservative cancel/reissue recovery.

No network is called here. Every mutation is dispatched through the throttled
worker; persisted intents precede dispatch. A cancelled exit is kept in state
until post-terminal broker position AND open-order snapshots confirm recovery.
"""
from v11_rules import fresh
from v11_entries import BUY_REPRICE_INTERVAL

REPRICE_INTERVAL = 3
CANCEL_AFTER_FAILURES = 2
EXIT_WAIT_LIMIT = 20
MAX_EXIT_ORDERS = 6


class ExecutionSafety:
    def execution_problem(self, now, working_buy=False):
        for name, lane in self.s['lanes'].items():
            p = lane.get('pending')
            if p and p.get('execution_error'):
                routine_buy_cancel = p['kind']=='buy' and p.get('cancel_reason') and not p.get('broker_error')
                if not (working_buy and routine_buy_cancel):
                    return name + ': ' + p['execution_error']
            if p and p['kind'] == 'sell':
                return name + ': closing position; waiting for confirmed fill/reconciliation'
            pos = lane.get('position')
            if pos and pos.get('exit_reason'):
                return name + ': exit triggered; managing closure before new entries'
        return ''

    def consume_order(self, command, result, now):
        op, identifier = command['op'], command.get('id', '')
        name = command.get('lane'); lane = self.s['lanes'].get(name)
        pending = lane.get('pending') if lane else None
        if not pending or pending.get('id') != identifier:
            return
        if not result['ok']:
            if result.get('skipped') and op in ('detail','cancel'):
                return
            if op=='replace' and result.get('skipped'):
                pending['next_replace_at']=now+(BUY_REPRICE_INTERVAL if pending['kind']=='buy' else REPRICE_INTERVAL)
                self.record_outcome(f'{name} amendment not transmitted; reconcile existing order',now)
                return
            pending['broker_error'] = not result.get('skipped',False)
            pending['status'] = result['error']
            pending['execution_error'] = result['error']
            pending['error_at'] = result['at']
            pending['error_details'] = result.get('diagnostics', {})
            if op == 'replace':
                pending['replace_finished_at'] = result['at']
                pending['replace_failures'] = pending.get('replace_failures', 0) + (not result.get('skipped'))
                pending['next_replace_at'] = now + REPRICE_INTERVAL
            if op == 'place' and result.get('skipped'):
                # Worker explicitly guarantees it did not send an expired intent.
                if pending['kind'] == 'buy':
                    lane['pending'] = None; lane['cooldown'] = now+60
                else:
                    pending.update(terminal_status='NOT_SENT', terminal_at=result['at'])
            # A request error/rejection is not a terminal broker order record.
            # In particular never clear an ambiguous placement and send a new ID.
            if op != 'detail' or now-pending.get('error_logged_at', 0) >= 30:
                pending['error_logged_at'] = now
                self.record_outcome(f"{name} {op}: {result['error']}; reconciling", now)
            return
        if op == 'detail':
            detail = result['data']
            expected_side = 'BUY' if pending['kind'] == 'buy' else 'SELL'
            if detail['symbol'] != pending['contract']['symbol'] or detail['side'] != expected_side:
                self.s['review'] = 'Order identity mismatch. Review Webull and export V11 logs.'
                self.event('review_required', now, reason=self.s['review']); return
            pending.update(status=detail['status'], detail_at=result['at'],
                           detail_started_at=result.get('started_at', result['at']),
                           broker_status=detail['status'])
            # A prior detail must identify this exact order, contract and side
            # before its leg ID can be used in an options amendment.
            leg_id = detail.get('leg_id')
            if isinstance(leg_id, str) and leg_id.strip():
                if pending.get('leg_id') and pending['leg_id'] != leg_id:
                    self.s['review'] = 'Broker option leg identity changed; reconcile before replacing.'
                    self.event('review_required', now, reason=self.s['review'])
                    return
                pending['leg_id'] = leg_id
            confirmed = detail.get('limit_price')
            if confirmed is not None and confirmed > 0:
                if confirmed != pending.get('confirmed_limit'):
                    pending['last_confirmed_update'] = result['at']
                pending.update(confirmed_limit=confirmed, confirmed_at=result['at'], limit=confirmed)
                # Never use an old in-flight snapshot to confirm a newer replace.
                resolved = (pending.get('replace_finished_at') and
                            pending['detail_started_at'] >= pending['replace_finished_at'] and
                            abs(confirmed-pending.get('last_replace_price', -1)) <= 1e-9)
                if resolved and not pending.get('cancel_reason'):
                    pending['replace_failures'] = 0
                    pending['execution_error'] = ''
                    pending['broker_error'] = False
                    pending['replace_verified_at'] = result['at']
                elif not pending.get('last_replace_at') and not pending.get('cancel_reason'):
                    pending['execution_error'] = ''
                    pending['broker_error'] = False
            if detail['qty'] == 1:
                self.apply_fill(name, pending, detail, now)
            elif detail['status'] in ('CANCELLED', 'FAILED'):
                if pending['kind'] == 'buy':
                    if not pending.get('terminal_at'):
                        pending.update(terminal_status=detail['status'],terminal_at=result['at'])
                        self.entry_note(name,pending,now,'canceled','Broker terminal with zero fill; reconciling account')
                        self.record_outcome(f'{name} buy {detail["status"]}; reconciling before retry or release', now)
                    pending['execution_error']='Canceled buy; confirming position and open orders'
                    pending['cancel_reason']=pending.get('cancel_reason') or 'Broker canceled / rejected entry'
                    pending['broker_error']=False
                else:
                    if not pending.get('terminal_at'):
                        pending.update(terminal_status=detail['status'], terminal_at=result['at'])
                        self.record_outcome(f'{name} exit {detail["status"]}; checking remaining position before reissue', now)
                    pending['execution_error'] = 'Exit terminal; reconciling remaining quantity and open orders'
            elif pending.get('terminal_at'):
                self.s['review'] = 'Broker terminal status changed; manual order review required.'
            return
        if op == 'place':
            pending['ack_at'] = result['at']
            pending['transmit_at'] = result.get('started_at')
            pending['acknowledged_limit'] = command['price']
        elif op == 'replace':
            pending['replace_ack_at'] = result['at']
            pending['replace_finished_at'] = result['at']
            pending['acknowledged_limit'] = command['price']
            pending['next_replace_at'] = now+(BUY_REPRICE_INTERVAL if pending['kind']=='buy' else REPRICE_INTERVAL)
        elif op == 'cancel':
            pending['cancel_ack_at'] = result['at']
        pending['status'] = op + ' acknowledged; awaiting broker detail'
        self.record_outcome(f'{name} {op} acknowledged by Webull', now)

    def request_cancel(self, name, pending, now, reason, quote=None):
        identifier = pending['id']
        if any((op, identifier) in self.inflight for op in ('place', 'replace', 'cancel')):
            return
        if now-pending.get('cancel_at', 0) < 10:
            return
        if not pending.get('cancel_reason') and pending['kind']=='buy':
            self.entry_note(name,pending,now,'canceling',reason)
        pending.update(cancel_at=now, cancel_reason=reason,
                       execution_error='Cancelling order; awaiting terminal broker confirmation')
        self.event('cancel_intent', now, lane=name, id=identifier, reason=reason,
                   confirmed_limit=pending.get('confirmed_limit'), desired_limit=pending.get('desired_limit'),
                   option_quote=quote)
        self.dispatch('cancel', now, pending, name)

    def recover_terminal_exit(self, name, lane, pending, now, q, session):
        p = lane['position']; b = self.s['broker']; terminal = pending['terminal_at']
        if not p:
            self.s['review'] = 'Terminal exit has no local position; check Webull.'; return
        for op in ('positions', 'open_orders'):
            if b.get(op+'_started_at', 0) < terminal or now-b.get(op+'_at', 0) > 10 or b.get(op+'_error'):
                self.dispatch(op, now)
                return
        # Other known pending orders may belong to the other expiration lane.
        allowed = {l['pending']['id'] for l in self.s['lanes'].values()
                   if l.get('pending') and l['pending'].get('id') and l['pending'] is not pending}
        if pending['id'] in b['open_orders']:
            return
        if any(i not in allowed for i in b['open_orders']):
            self.s['review'] = 'Unexpected open SPY order during exit recovery. Check Webull.'; return
        actual = b['positions'].get(p['symbol'], 0)
        if actual != 1:
            # Could be a manual close or a late fill missing from order detail.
            # Never invent a fill or submit a duplicate close.
            self.s['review'] = 'Exit recovery: broker position is not one contract. Reconcile in Webull; no new sell sent.'
            self.event('review_required', now, reason=self.s['review']); return
        if self.s['review'] or not (session and fresh(q, now) and q['delay'] == 0 and q['bid_size'] >= 1):
            return
        if p.get('exit_attempts', 0) >= MAX_EXIT_ORDERS:
            self.s['review'] = 'Exit recovery limit reached. Close/reconcile this paper position in Webull.'; return
        old_id = pending['id']
        p['exit_attempts'] = p.get('exit_attempts', 0)+1
        replacement = {'kind':'sell', 'time':now, 'contract':p['contract'], 'reason':p['exit_reason'],
                       'replaces_id':old_id, 'exit_started_at':pending.get('exit_started_at', pending['time'])}
        if p.get('strategy_owner'):
            replacement.update(strategy_owner=p['strategy_owner'],position_id=p['buy_id'])
        lane['pending'] = replacement
        self.event('exit_reissue_verified', now, lane=name, old_id=old_id,
                   terminal_status=pending['terminal_status'], remaining_quantity=actual,
                   positions_at=b['positions_at'], open_orders_at=b['open_orders_at'])
        self.send_order(name, replacement, max(.01, round(q['bid']-.01, 2)), now)

    def manage_pending(self, name, lane, now, q, good, mid, session, minute):
        pending = lane['pending']; identifier = pending['id']
        if pending.get('terminal_at'):
            if not self.s['review']:
                if pending['kind']=='buy':
                    self.recover_terminal_buy(name,lane,now,q,good,mid,session,minute)
                else:
                    self.recover_terminal_exit(name, lane, pending, now, q, session)
        elif pending['kind'] == 'buy':
            self.manage_working_buy(name,lane,now,q,good,mid,session,minute)
        else:
            valid_quote = bool(session and fresh(q, now) and q['delay'] == 0 and q['bid_size'] >= 1)
            if valid_quote:
                pending['desired_limit'] = max(.01, round(q['bid']-.01, 2))
            if not self.s['review'] and valid_quote:
                desired, confirmed = pending['desired_limit'], pending.get('confirmed_limit')
                elapsed = now-pending.get('ack_at', pending['sent_at'])
                failed = pending.get('replace_failures', 0) >= CANCEL_AFTER_FAILURES
                unconfirmed = (pending.get('replace_ack_at') and
                    pending.get('replace_verified_at', 0) < pending['replace_ack_at'] and
                    now-pending['replace_ack_at'] >= 10)
                overdue = elapsed >= EXIT_WAIT_LIMIT
                missing_leg = (elapsed >= REPRICE_INTERVAL and pending.get('detail_at') and
                               not pending.get('leg_id'))
                if pending.get('cancel_reason') or failed or unconfirmed or overdue or missing_leg:
                    self.request_cancel(name, pending, now, pending.get('cancel_reason') or
                        ('Broker leg ID absent; reconcile cancel/reissue' if missing_leg else
                         'Exit updates failed/unconfirmed' if failed or unconfirmed else 'Exit unfilled for 20 seconds'), q)
                elif (now >= pending.get('next_replace_at', pending['sent_at']+REPRICE_INTERVAL)
                      and pending.get('detail_at', 0) >= pending.get('replace_finished_at', pending['sent_at'])
                      and pending.get('broker_status') in ('PENDING', 'SUBMITTED')
                      and (confirmed is None or desired < confirmed-1e-9 or pending.get('replace_failures', 0))
                      and not any((op, identifier) in self.inflight for op in ('place','replace','cancel','detail'))):
                    # Keep confirmed/limit untouched until broker detail reports a change.
                    pending.update(last_replace_at=now, last_replace_price=desired,
                                   next_replace_at=now+REPRICE_INTERVAL)
                    self.event('replace_intent', now, lane=name, id=identifier, limit=desired,
                               confirmed_limit=confirmed, option_quote=q)
                    self.dispatch('replace', now, pending, name, price=desired,
                                  leg_id=pending['leg_id'], expires=now+3)
        # Retain the old ID through cancellation/recovery so a racing fill wins.
        if (lane.get('pending') is pending and pending.get('terminal_status') != 'NOT_SENT'
                and now-self.last_checks.get(('detail', identifier), 0) >= 2.5):
            self.dispatch('detail', now, pending, name)
