"""Offline preparation for broker-held stops. NOT connected to order dispatch.

V11 uses software-triggered closing LIMIT orders. These helpers do not enable a
broker-held stop or native option trail. Broker acceptance, amendment, fill and
cancel-race validation is required before a future execution integration.
"""
from decimal import Decimal, ROUND_FLOOR
from v11_broker import order_payload

BROKER_STOPS_ENABLED = False


def proposed_stop(entry, peak_bid, trail_active, accepted_stop=0):
    initial = Decimal(str(entry)) * Decimal('.80')
    trailing = Decimal(str(peak_bid)) * Decimal('.90') if trail_active else Decimal('0')
    desired = max(initial, trailing, Decimal(str(accepted_stop)))
    return float(desired.quantize(Decimal('.01'), rounding=ROUND_FLOOR))


def protective_stop_payload(contract, stop_price, client_id):
    payload = order_payload(contract, 'sell', stop_price, client_id)
    payload.pop('limit_price')
    payload.update(order_type='STOP_LOSS', stop_price=f'{stop_price:.2f}')
    return payload

import sys
from v12_fixed_flags import lock
lock(sys.modules[__name__], {
    'BROKER_STOPS_ENABLED': False,
})
