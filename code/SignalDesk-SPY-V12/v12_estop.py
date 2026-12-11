"""Broker-held emergency stop for each paper position (V12).

After a buy fill, a SELL STOP_LOSS (market on trigger) DAY order for the same
contract is placed at Webull at ~50% of the fill premium. It protects the
position even if the PC, the trader or the network dies. Normal exits remain
AI/structure/session driven: before any V12 sell is sent, the emergency stop is
cancelled and its cancellation confirmed (a working stop plus a separate sell
could otherwise double-sell). If the stop fills at Webull, the fill is recorded
as the position's close. On restart the persisted stop is re-checked at Webull;
a held position without a confirmed stop gets a new one.
"""
import math
import re
import uuid

ESTOP_FRACTION = 0.50
DETAIL_INTERVAL = 5.0
CANCEL_DETAIL_INTERVAL = 0.5
CANCEL_FAST_POLL_MAX = 10.0
RETRY_INTERVAL = 15.0
MAX_PLACE_ATTEMPTS = 5
ID_RE = r'sd12x[a-f0-9]{27}'
TERMINAL_OK = ('CANCELLED', 'FAILED', 'EXPIRED', 'REJECTED')


def new_id():
    return 'sd12x' + uuid.uuid4().hex[:27]


def estop_price(entry):
    raw = float(entry) * ESTOP_FRACTION
    return max(0.01, math.floor(raw * 100 + 1e-9) / 100)


def stop_payload(contract, stop_price, client_id):
    from v11_broker import order_payload, BrokerError
    if not re.fullmatch(ID_RE, client_id):
        raise BrokerError('Invalid emergency-stop id')
    # Reuse the validated SPY sell leg, then convert to a broker-held stop.
    base = order_payload(contract, 'sell', max(.01, stop_price), 'sd113' + client_id[5:])
    base['client_order_id'] = client_id
    base.pop('limit_price', None)
    base.update(order_type='STOP_LOSS', stop_price=f'{stop_price:.2f}', time_in_force='DAY',
                position_intent='SELL_TO_CLOSE')
    return base


def parse_stop_detail(payload, client_id):
    """Tolerant status reader for the stop order (any broker status string)."""
    from v11_broker import numeric, BrokerError
    if not isinstance(payload, dict) or not isinstance(payload.get('orders'), list):
        raise BrokerError('Unrecognized stop detail schema')
    rows = [r for r in payload['orders'] if r.get('client_order_id') == client_id]
    if len(rows) != 1:
        raise BrokerError('Stop order not found')
    row = rows[0]
    filled = numeric(row.get('filled_quantity', 0) or 0)
    price = numeric(row.get('filled_price') or 0)
    fees = None
    commission = row.get('commission')
    fee_rows = row.get('fees')
    if isinstance(commission, dict) and commission.get('actual_commission') is not None and isinstance(fee_rows, list):
        if all(f.get('actual_value') is not None for f in fee_rows):
            fees = numeric(commission['actual_commission']) + sum(numeric(f['actual_value']) for f in fee_rows)
    return {'id': client_id, 'status': str(row.get('status', ''))[:30], 'qty': filled, 'price': price,
            'fees': fees, 'filled_time': numeric(row.get('filled_time') or 0) / 1000,
            'stop_price': numeric(row['stop_price']) if row.get('stop_price') not in (None, '') else None}


def detail_poll_interval(estop, now):
    """Faster detail polls while a cancel is in flight, then the usual 5s cadence."""
    if estop.get('state') == 'cancelling':
        started = estop.get('cancel_requested_at', now)
        if now - started <= CANCEL_FAST_POLL_MAX:
            return CANCEL_DETAIL_INTERVAL
    return DETAIL_INTERVAL


class EStopMixin:
    """Mixed into the V12 AI engine. All network goes through the broker worker."""

    def estop_dispatch(self, op, name, e, now, **extra):
        key = (op, e['id'])
        if key in self.inflight:
            return False
        self.inflight.add(key)
        self.last_checks[key] = now
        budget = {'stop_place': 'place', 'stop_cancel': 'cancel', 'stop_detail': 'detail'}[op]
        cmd = {'op': op, 'id': e['id'], 'lane': name, 'estop': True, 'budget_op': budget, 'queued_at': now, **extra}
        self.worker.send(cmd, priority=0 if op in ('stop_place', 'stop_cancel') else 2)
        return True

    def estop_create(self, name, p, now, reason):
        e = {'id': new_id(), 'price': estop_price(p['entry']), 'state': 'placing', 'attempts': p.get('estop', {}).get('attempts', 0) + 1,
             'placed_at': now, 'last_detail': 0, 'status': '', 'error': ''}
        p['estop'] = e
        self.s['order_ids'].append(e['id'])
        self.event('estop', now, lane=name, action='place', id=e['id'], symbol=p['symbol'], stop_price=e['price'],
                   entry=p['entry'], reason=reason)
        self.estop_dispatch('stop_place', name, e, now, contract=p['contract'], price=e['price'])

    def estop_on_fill(self, name, now):
        p = self.s['lanes'][name].get('position')
        if p and not p.get('estop'):
            self.estop_create(name, p, now, 'New position')

    def estop_maintain(self, now):
        for name, lane in self.s['lanes'].items():
            p = lane.get('position')
            if not p:
                continue
            e = p.get('estop')
            if not e:
                if not p.get('exit_reason') and not lane.get('pending'):
                    self.estop_create(name, p, now, 'Held position had no emergency stop (restart or recovery)')
                continue
            st = e['state']
            if st in ('working', 'verify', 'cancelling') and now - e.get('last_detail', 0) >= detail_poll_interval(e, now):
                if self.estop_dispatch('stop_detail', name, e, now):
                    e['last_detail'] = now
            elif st == 'place_failed' and not p.get('exit_reason') and now - e.get('failed_at', 0) >= RETRY_INTERVAL:
                if e['attempts'] < MAX_PLACE_ATTEMPTS:
                    self.estop_create(name, p, now, 'Retry after rejected placement')
                else:
                    e['state'] = 'unavailable'
                    self.s['estop_alert'] = name + ': emergency stop could not be placed at Webull (' + e.get('error', '') + ')'
                    self.event('estop', now, lane=name, action='give_up', id=e['id'], error=e.get('error'))

    def estop_blocks_exit(self, name, p, now):
        """True while the emergency stop must be cancelled before a V12 sell."""
        e = p.get('estop')
        if not e or e['state'] in ('cancelled', 'unavailable'):
            return False
        if e['state'] == 'place_failed':
            # Not at Webull (confirmed rejected); safe to sell.
            e['state'] = 'cancelled'
            return False
        if e['state'] in ('working', 'verify'):
            e['state'] = 'cancelling'
            e['cancel_requested_at'] = now
            self.event('estop', now, lane=name, action='cancel', id=e['id'], reason=p.get('exit_reason'))
            self.estop_dispatch('stop_cancel', name, e, now)
        return True

    def estop_result(self, command, result, now):
        name, op = command.get('lane'), command['op']
        lane = self.s['lanes'].get(name) or {}
        p = lane.get('position')
        e = p.get('estop') if p else None
        if not e or e['id'] != command['id']:
            return
        if op == 'stop_place':
            if result['ok']:
                e.update(state='working', error='', acknowledged_at=now)
                self.s.pop('estop_alert', None)
            elif result.get('skipped'):
                e.update(state='place_failed', error=result.get('error', ''), failed_at=now)
            elif result.get('rejected'):
                e.update(state='place_failed', error=result.get('error', ''), failed_at=now)
            else:
                # Ambiguous transport failure: it may exist at Webull. Verify first.
                e.update(state='verify', error=result.get('error', ''), last_detail=0)
            self.event('estop', now, lane=name, action='place_result', id=e['id'], ok=result['ok'],
                       error=result.get('error'), state=e['state'])
        elif op == 'stop_cancel':
            e['last_detail'] = 0
            self.event('estop', now, lane=name, action='cancel_result', id=e['id'], ok=result['ok'], error=result.get('error'))
        elif op == 'stop_detail':
            if not result['ok']:
                e['error'] = result.get('error', '')
                if e['state'] == 'verify' and 'not found' in e['error']:
                    e.update(state='place_failed', failed_at=now)
                return
            d = result['data']
            e['status'] = d['status']
            if d['status'] == 'FILLED' or d['qty'] >= 1:
                if d['status'] != 'FILLED' or d['price'] <= 0:
                    return  # wait for a final fill price
                pending = {'kind': 'sell', 'id': e['id'], 'contract': p['contract'],
                           'reason': 'Broker emergency stop (-50% premium)', 'strategy_owner': p.get('strategy_owner'),
                           'position_id': p.get('buy_id')}
                e['state'] = 'filled'
                self.event('estop', now, lane=name, action='filled', id=e['id'], price=d['price'])
                self.apply_fill(name, pending, d, now)
                return
            if d['status'] in TERMINAL_OK:
                if e['state'] == 'cancelling':
                    e['state'] = 'cancelled'
                    self.event('estop', now, lane=name, action='cancel_confirmed', id=e['id'])
                elif not p.get('exit_reason'):
                    e['state'] = 'place_failed'
                    e['failed_at'] = now - RETRY_INTERVAL
                    e['error'] = 'Stop ended at Webull: ' + d['status']
                    self.event('estop', now, lane=name, action='ended_unexpectedly', id=e['id'], status=d['status'])
                else:
                    e['state'] = 'cancelled'
            elif e['state'] == 'verify':
                e['state'] = 'working'
            elif e['state'] == 'cancelling' and now - e.get('cancel_requested_at', now) > 20:
                # Cancel not confirmed yet; ask again.
                e['cancel_requested_at'] = now
                self.estop_dispatch('stop_cancel', name, e, now)

    def estop_summary(self):
        out = {}
        for name, lane in self.s['lanes'].items():
            p = lane.get('position')
            if p:
                e = p.get('estop') or {}
                out[name] = {'symbol': p['symbol'], 'entry': p['entry'], 'stop_price': e.get('price'),
                             'state': e.get('state', 'none'), 'broker_status': e.get('status'), 'error': e.get('error')}
        return out
