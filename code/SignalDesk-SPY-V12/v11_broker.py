"""Official Webull SDK adapter. Fixed PAPER sandbox and verified cash account only (V12: live locked)."""
import itertools
import math
import queue
import re
import threading
import time
from decimal import Decimal, InvalidOperation

HOST = 'api.sandbox.webull.com'
if HOST != 'api.sandbox.webull.com':  # V12 live lock: paper sandbox only
    raise SystemExit('Live trading is locked in SignalDesk V12')
ACCOUNT_SUFFIX = '<WEBULL_ACCOUNT_LAST4>'


class BrokerError(Exception):
    def __init__(self, message, rejected=False, diagnostics=None):
        super().__init__(message)
        self.rejected = rejected
        self.diagnostics = diagnostics or {}


def safe_error_fields(source, secrets=()):
    """Allowlisted SDK fields only. Never log request bodies, headers or repr(exc)."""
    def get(name):
        return source.get(name) if isinstance(source, dict) else getattr(source, name, None)
    def clean(value):
        if not isinstance(value, (str, int, float)):
            return None
        value = str(value)
        for secret in secrets:
            if secret:
                value = value.replace(str(secret), '[redacted]')
        value = re.sub(r'(?i)(authorization|app[_ -]?key|app[_ -]?secret|access[_ -]?token|signature|account[_ -]?(?:id|number))\s*[=:]\s*[\"\']?[^\s,;}\"\']+', r'\1=[redacted]', value)
        value = re.sub(r'https?://\S+', '[url omitted]', value)
        value = re.sub(r'\b[A-Za-z0-9_+/=-]{28,}\b', '[token omitted]', value)
        return ' '.join(value.split())[:400]
    fields = {'http_status': get('http_status'), 'error_code': get('error_code'),
              'message': get('error_msg') or get('message'), 'request_id': get('request_id')}
    return {k: clean(v) for k, v in fields.items() if v is not None}


def numeric(value):
    try:
        n = Decimal(str(value))
        if not n.is_finite() or not math.isfinite(float(n)):
            raise ValueError
        return float(n)
    except (ValueError, InvalidOperation):
        raise BrokerError('Unrecognized numeric broker field') from None


def symbol_for_leg(leg, position=False):
    if leg.get('symbol') != 'SPY' or leg.get('option_type') not in ('CALL', 'PUT'):
        raise BrokerError('Unexpected option leg')
    expiry = str(leg.get('option_expire_date', ''))
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', expiry):
        raise BrokerError('Unrecognized option expiration')
    strike = numeric(leg.get('option_exercise_price' if position else 'strike_price'))
    multiplier = numeric(leg.get('option_contract_multiplier', 100))
    if strike <= 0 or multiplier != 100:
        raise BrokerError('Nonstandard option contract')
    return 'SPY' + expiry[2:].replace('-', '') + leg['option_type'][0] + f'{round(strike*1000):08d}'


def order_payload(contract, kind, price, client_id):
    if kind not in ('buy', 'sell') or not re.fullmatch(r'sd113[a-f0-9]{27}', client_id):
        raise BrokerError('Invalid local order intent')
    if contract.get('root_symbol', 'SPY') != 'SPY' or contract['option_type'] not in ('CALL', 'PUT'):
        raise BrokerError('Only standard SPY options are supported')
    if numeric(contract.get('multiplier', 100)) != 100:
        raise BrokerError('Nonstandard multiplier')
    price = round(numeric(price), 2)
    if price < .01 or (kind == 'buy' and price > 3.01):
        raise BrokerError('Order price outside configured bounds')
    side = 'BUY' if kind == 'buy' else 'SELL'
    leg = {'side': side, 'quantity': '1', 'symbol': 'SPY', 'market': 'US',
           'instrument_type': 'OPTION', 'strike_price': f"{numeric(contract['strike_price']):.3f}",
           'option_expire_date': contract['expiration_date'], 'option_type': contract['option_type']}
    if symbol_for_leg(leg) != contract['symbol']:
        raise BrokerError('Option symbol and leg disagree')
    return {'client_order_id': client_id, 'combo_type': 'NORMAL', 'option_strategy': 'SINGLE',
            'order_type': 'LIMIT', 'limit_price': f'{price:.2f}', 'quantity': '1',
            'side': side, 'position_intent': 'BUY_TO_OPEN' if kind == 'buy' else 'SELL_TO_CLOSE',
            'time_in_force': 'DAY', 'entrust_type': 'QTY', 'instrument_type': 'OPTION',
            'market': 'US', 'symbol': 'SPY', 'legs': [leg]}


def parse_detail(payload, client_id):
    if not isinstance(payload, dict) or not isinstance(payload.get('orders'), list):
        raise BrokerError('Unrecognized order detail schema')
    rows = [r for r in payload['orders'] if r.get('client_order_id') == client_id]
    if len(rows) != 1:
        raise BrokerError('Order detail did not identify the requested order')
    row = rows[0]
    legs = row.get('legs')
    if (row.get('instrument_type') != 'OPTION' or row.get('option_strategy') != 'SINGLE'
            or row.get('symbol') != 'SPY' or not isinstance(legs, list) or len(legs) != 1):
        raise BrokerError('Unexpected order instrument or strategy')
    quantity = numeric(row.get('total_quantity'))
    filled = numeric(row.get('filled_quantity', 0))
    status = row.get('status')
    if quantity != 1 or filled not in (0, 1) or status not in (
            'PENDING', 'SUBMITTED', 'CANCELLED', 'FILLED', 'FAILED', 'PARTIAL_FILLED'):
        raise BrokerError('Unexpected quantity or order status; review in Webull')
    price = numeric(row.get('filled_price') or 0)
    if filled and price <= 0:
        raise BrokerError('Fill price not yet available')
    if status == 'FILLED' and filled != 1:
        raise BrokerError('Filled status lacks confirmed quantity')
    fees = None
    commission = row.get('commission')
    fee_rows = row.get('fees')
    if isinstance(commission, dict) and commission.get('actual_commission') is not None and isinstance(fee_rows, list):
        if all(f.get('actual_value') is not None for f in fee_rows):
            fees = numeric(commission['actual_commission']) + sum(numeric(f['actual_value']) for f in fee_rows)
    filled_time = numeric(row.get('filled_time') or 0) / 1000
    leg_id = legs[0].get('id')
    if leg_id is not None and (legs[0].get('side') != row.get('side') or
                               numeric(legs[0].get('quantity')) != 1):
        raise BrokerError('Option leg side/quantity mismatch; cannot safely amend')
    def optional_price(key):
        value = row.get(key)
        return numeric(value) if value not in (None, '') else None
    return {'id': client_id, 'status': status, 'qty': filled, 'price': price,
            'symbol': symbol_for_leg(legs[0]), 'side': row.get('side'),
            'fees': fees, 'filled_time': filled_time,
            'limit_price': optional_price('limit_price'), 'stop_price': optional_price('stop_price'),
            'order_type': row.get('order_type'), 'broker_order_id': row.get('order_id'),
            'leg_id': leg_id}


def replacement_payload(command):
    """Unified options replace requires the broker's leg ID, not OCC symbol.

    Official /trading/orders/replace: legs required for options, each has id
    and quantity. Never fabricate a leg ID or send a blind replacement.
    """
    identifier, leg_id = command.get('id'), command.get('leg_id')
    if (command.get('kind') not in ('buy', 'sell') or not isinstance(identifier, str) or
            not re.fullmatch(r'sd113[a-f0-9]{27}', identifier) or
            not isinstance(leg_id, str) or not leg_id.strip() or len(leg_id) > 128):
        raise BrokerError('Option replacement requires a confirmed broker leg ID')
    price = round(numeric(command['price']), 2)
    if price < .01:
        raise BrokerError('Invalid order replacement price')
    return {'client_order_id': identifier, 'quantity': '1', 'order_type': 'LIMIT',
            'time_in_force': 'DAY', 'limit_price': f'{price:.2f}',
            'legs': [{'id': leg_id, 'quantity': '1'}]}


class Gateway:
    def __init__(self, api_client, secrets=()):
        from webull.trade.trade_client import TradeClient
        self.call = lambda action: Gateway.call(action, tuple(secrets) + (getattr(self, 'account_id', ''),))
        api_client.add_endpoint('us', HOST)
        self.trade = TradeClient(api_client)
        accounts = self.call(self.trade.account_v2.get_account_list)
        if isinstance(accounts, dict):
            accounts = accounts.get('data')
        if not isinstance(accounts, list):
            raise BrokerError('Unrecognized account list')
        matches = [a for a in accounts if a.get('account_class') == 'INDIVIDUAL_CASH'
                   and a.get('account_type') == 'CASH'
                   and str(a.get('account_number', '')).endswith(ACCOUNT_SUFFIX)]
        if len(matches) != 1 or not matches[0].get('account_id'):
            raise BrokerError('Verified cash account ending ' + ACCOUNT_SUFFIX + ' not uniquely found; no orders enabled')
        self.account_id = matches[0]['account_id']

    @staticmethod
    def call(action, secrets=()):
        try:
            response = action()
        except Exception as exc:
            info = safe_error_fields(exc, secrets)
            label = ' | '.join(k+'='+v for k, v in info.items())
            raise BrokerError('Request failed: ' + type(exc).__name__ +
                              (' | '+label if label else '') + '; outcome requires reconciliation',
                              diagnostics=info) from None
        try:
            payload = response.json()
        except Exception:
            payload = None
        status = response.status_code
        app_error = isinstance(payload, dict) and bool(payload.get('error_code'))
        if status != 200 or app_error:
            code = payload.get('error_code', '') if isinstance(payload, dict) else ''
            if not isinstance(code, str) or not re.fullmatch(r'[A-Z0-9_]{1,80}', code):
                code = 'DETAILS_OMITTED'
            info = safe_error_fields({**(payload if isinstance(payload, dict) else {}), 'http_status': status}, secrets)
            raise BrokerError(f'HTTP {status} {code}', rejected=status in (400, 401, 403, 404, 417, 422, 429), diagnostics=info)
        if not isinstance(payload, (list, dict)):
            raise BrokerError('Unrecognized broker response')
        return payload

    dry_run = False

    def execute(self, command):
        op, account = command['op'], self.account_id
        if self.dry_run and op in ('place', 'cancel', 'replace', 'stop_place', 'stop_cancel'):
            raise BrokerError('DRY RUN: order command not transmitted', rejected=True)
        # Webull's API version is independent of the SignalDesk release number.
        orders = self.trade.order_v3
        if op == 'place':
            payload = order_payload(command['contract'], command['kind'], command['price'], command['id'])
            self.call(lambda: orders.place_order(account, [payload]))
            return {'acknowledged': True}  # Acceptance is never treated as a fill.
        if op == 'cancel':
            self.call(lambda: orders.cancel_order(account, command['id']))
            return {'acknowledged': True}
        if op == 'replace':
            payload = replacement_payload(command)
            self.call(lambda: orders.replace_order(account, [payload]))
            return {'acknowledged': True}
        if op == 'stop_place':
            from v12_estop import stop_payload
            payload = stop_payload(command['contract'], command['price'], command['id'])
            self.call(lambda: orders.place_order(account, [payload]))
            return {'acknowledged': True}
        if op == 'stop_cancel':
            self.call(lambda: orders.cancel_order(account, command['id']))
            return {'acknowledged': True}
        if op == 'stop_detail':
            from v12_estop import parse_stop_detail
            return parse_stop_detail(self.call(lambda: orders.get_order_detail(account, command['id'])), command['id'])
        if op == 'detail':
            return parse_detail(self.call(lambda: orders.get_order_detail(account, command['id'])), command['id'])
        if op == 'balance':
            payload = self.call(lambda: self.trade.account_v2.get_account_balance(account))
            if not isinstance(payload, dict) or payload.get('total_asset_currency') != 'USD':
                raise BrokerError('Unrecognized USD account balance')
            assets = [a for a in payload.get('account_currency_assets', []) if a.get('currency') == 'USD']
            if len(assets) != 1:
                raise BrokerError('Missing USD buying power')
            return {'cash': numeric(payload['total_cash_balance']),
                    'equity': numeric(payload['total_net_liquidation_value']),
                    'option_buying_power': numeric(assets[0]['option_buying_power']),
                    'settled_cash': numeric(assets[0]['settled_cash'])}
        if op == 'positions':
            payload = self.call(lambda: self.trade.account_v2.get_account_position(account))
            if not isinstance(payload, list):
                raise BrokerError('Unrecognized positions response')
            found = {}
            for row in payload:
                if numeric(row.get('quantity', 0)) == 0:
                    continue
                if row.get('symbol') != 'SPY':
                    raise BrokerError('Other account positions detected; account-wide profit lock requires reconciliation')
                legs = row.get('legs')
                if row.get('instrument_type') != 'OPTION' or row.get('option_strategy') != 'SINGLE' or not isinstance(legs, list) or len(legs) != 1:
                    raise BrokerError('Unmanaged SPY position; review in Webull')
                symbol = symbol_for_leg(legs[0], position=True)
                found[symbol] = found.get(symbol, 0) + numeric(row['quantity'])
            return found
        if op == 'open_orders':
            payload = self.call(lambda: orders.list_order_open(account))
            if not isinstance(payload, dict) or not isinstance(payload.get('data'), list) or payload.get('pagination_key'):
                raise BrokerError('Open-order response incomplete; review in Webull')
            found = []
            for group in payload['data']:
                if not isinstance(group.get('orders'), list):
                    raise BrokerError('Unrecognized open-order group')
                for row in group['orders']:
                    found.append(row.get('client_order_id', 'unidentified'))
            return found
        raise BrokerError('Unknown operation')


from v11_timing import RequestBudget


class Worker:
    """All broker I/O is off the strategy/quote threads and endpoint-throttled."""
    def __init__(self, gateway, stop, before_send=None, wake=None):
        self.gateway, self.stop = gateway, stop
        self.before_send = before_send
        self.commands, self.results = queue.PriorityQueue(), queue.Queue()
        self.sequence = itertools.count()
        self.budget = RequestBudget()
        self.wake = wake
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def send(self, command, priority=1):
        self.commands.put((priority, next(self.sequence), dict(command)))

    def run(self):
        waiting = []
        while not self.stop.is_set():
            if not waiting:
                try:
                    waiting.append(self.commands.get(timeout=.2))
                except queue.Empty:
                    continue
            while True:
                try:
                    waiting.append(self.commands.get_nowait())
                except queue.Empty:
                    break
            ready = [item for item in waiting if
                     self.budget.delay(item[2].get('budget_op', item[2]['op']), time.monotonic()) <= 0 or
                     item[2].get('expires', float('inf')) < time.time()]
            if not ready:
                delay = min(min(self.budget.delay(i[2].get('budget_op', i[2]['op']), time.monotonic()),
                                max(0, i[2].get('expires', float('inf'))-time.time())) for i in waiting)
                try:
                    waiting.append(self.commands.get(timeout=max(.001, min(.2, delay))))
                except queue.Empty:
                    pass
                continue
            selected = min(ready, key=lambda item: item[:2])
            waiting.remove(selected)
            _, _, command = selected
            op = command.get('budget_op', command['op'])
            result = {'command': command, 'at': time.time()}
            if command.get('expires', float('inf')) < time.time():
                result.update(ok=False, skipped=True, error='Quote/entry intent expired before transmission')
            else:
                result['started_at'] = time.time()
                try:
                    if self.before_send:
                        try:
                            self.before_send(command, result['started_at'])
                        except ValueError as exc:
                            result.update(ok=False, skipped=True, error='Command not transmitted: '+str(exc))
                    if not result.get('skipped') and time.time() >= min(command.get('expires',float('inf')),command.get('valid_until',float('inf'))):
                        result.update(ok=False,skipped=True,error='Command expired during final validation; not transmitted')
                    if not result.get('skipped'):
                        self.budget.record(op, time.monotonic())
                        result['transmitted_at'] = time.time()
                        result['queue_wait_seconds'] = result['transmitted_at']-command.get('queued_at', result['transmitted_at'])
                        result.update(ok=True, data=self.gateway.execute(command))
                except BrokerError as exc:
                    result.update(ok=False, error=str(exc), rejected=exc.rejected, diagnostics=exc.diagnostics)
                    if 'HTTP 429' in str(exc) or str(exc.diagnostics.get('http_status'))=='429':
                        self.budget.backoff(op, time.monotonic())
                except Exception as exc:
                    result.update(ok=False, error='Broker adapter: ' + type(exc).__name__)
            result['at'] = time.time()
            self.results.put(result)
            if self.wake: self.wake.set()
