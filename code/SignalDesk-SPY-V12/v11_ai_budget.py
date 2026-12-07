"""Durable local API budget, shared by setup and trader. No credentials.

Dollar amounts are conservative estimates, not a provider invoice or account-wide
hard cap. Unknown calls keep their entire reservation, including after a crash.
Only standard gpt-6.1-sol is priced. Rates verified 2026-10-30:
https://developers.openai.com/api/docs/pricing
"""
import copy
import json
import math
import os
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from v11_rules import ET
from v11_storage import atomic_json, read_bytes_shared
from v11_ai_limits import DAILY_DOLLARS, MANAGEMENT_RESERVE_DOLLARS

MICRO = 1_000_000
CAP = int(DAILY_DOLLARS * MICRO)
RESERVE = int(MANAGEMENT_RESERVE_DOLLARS * MICRO)
MODEL = 'gpt-6.1-sol'
VERSION = 1
PRICING = 'sol-standard-explicit-30m-1'

class BudgetError(ValueError):
    def __init__(self,message,code='invalid_budget'):
        super().__init__(message);self.code=code


def day_at(now): return datetime.fromtimestamp(now, ET).date().isoformat()

def estimate(usage, pricing='legacy'):
    if not isinstance(usage, dict) or any(type(usage.get(k)) is not int or usage[k] < 0
                                        for k in ('input_tokens', 'output_tokens')):
        return None
    i, o = usage['input_tokens'], usage['output_tokens']
    standard = i * 2 + o * 10
    if pricing == 'legacy':
        return {'charged_micro':i*5+o*10,'standard_estimate_micro':standard}
    if pricing != PRICING or usage.get('cache_details_invalid'): return None
    # New requests explicitly choose standard Sol and 30-minute cache writes.
    # Rates per million: ordinary $2, read $0.10, write $2.50, output $10.
    # Missing breakdown is NOT zero: price all unclassified input at $2.50.
    for k in ('cached_tokens','cache_write_tokens'):
        if k in usage and (type(usage[k]) is not int or not 0<=usage[k]<=i): return None
    reads=usage.get('cached_tokens',0)
    writes=usage.get('cache_write_tokens')
    if writes is not None and reads+writes>i:return None
    complete='cached_tokens' in usage and writes is not None
    if complete:
        tenths=reads+(writes*25)+(i-reads-writes)*20+o*100
    else:
        tenths=reads+(i-reads)*25+o*100
    charged=(tenths+9)//10  # Round up to a microdollar, never down.
    return {'charged_micro':charged,'standard_estimate_micro':standard,
            'provider_estimate_micro':charged if complete else None,
            'pricing':PRICING,'cache_breakdown_complete':complete,
            'cached_tokens':reads,'cache_write_tokens':writes}

def reservation(payload):
    value = copy.deepcopy(payload)
    if value.get('model') != MODEL or value.get('service_tier') != 'default':
        raise BudgetError('Budget pricing supports standard gpt-6.1-sol only')
    if value.get('prompt_cache_options') != {'mode':'explicit','ttl':'30m'}:
        raise BudgetError('Unpriced cache settings')
    images = 0
    breakpoints = 0
    for message in value.get('input', []):
        for content in message.get('content', []):
            if 'prompt_cache_breakpoint' in content:
                if content['prompt_cache_breakpoint'] != {'mode':'explicit','ttl':'30m'}:raise BudgetError('Unpriced cache breakpoint')
                breakpoints += 1
            if content.get('type') == 'input_image':
                images += 1
                content['image_url'] = ''
    if images != 0 or breakpoints != 4 or value.get('max_output_tokens') != 1600 or value.get('tools'):
        raise BudgetError('Unpriced API payload')
    # Retain the prior conservative reservation: one token per UTF-8 byte plus
    # 20,000 framing/headroom tokens, even though V11.3 omits the image.
    # This is not a tokenizer guarantee; unknown calls keep their reservation.
    upper = len(json.dumps(value, ensure_ascii=False).encode()) + 20_000
    return max(250_000, (upper * 5 + 1)//2 + 1600 * 10)

class Ledger:
    def __init__(self, root):
        self.root = Path(root)
        location=self.root/'api-budget-location.json'
        self.require_existing=location.exists()
        if location.exists():
            value=json.loads(read_bytes_shared(location))
            if value!={'sibling':'SignalDesk-SPY-V11'}:raise BudgetError('Invalid shared budget location','invalid_location')
            self.root=self.root.resolve().parent/'SignalDesk-SPY-V11'
            if not (self.root/'ai-api-budget.json').is_file():raise BudgetError('Shared API budget missing','missing_ledger')
        self.path = self.root / 'ai-api-budget.json'
        self.lockpath = self.root / 'ai-api-budget.lock'

    @contextmanager
    def locked(self):
        # Nonblocking OS lock: fail closed rather than stall the trading loop.
        with self.lockpath.open('a+b') as f:
            if f.tell() == 0: f.write(b'0'); f.flush()
            f.seek(0)
            acquired = False
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                yield
            except (OSError, json.JSONDecodeError) as exc:
                raise BudgetError('API budget lock busy or I/O unavailable; paid requests blocked', 'lock_busy' if not acquired else 'budget_io') from exc
            finally:
                if acquired:
                    f.seek(0)
                    if os.name == 'nt':
                        import msvcrt
                        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(f, fcntl.LOCK_UN)

    def read(self):
        if not self.path.exists():
            if self.require_existing:raise BudgetError('Shared API budget missing','missing_ledger')
            return {'version': VERSION, 'days': {}}
        value = json.loads(read_bytes_shared(self.path))
        if value.get('version') != VERSION or not isinstance(value.get('days'), dict):
            raise BudgetError('API budget format invalid; paid requests blocked')
        for day in value['days'].values():
            if not isinstance(day, dict) or not isinstance(day.get('calls'), dict):
                raise BudgetError('API budget data invalid')
            for r in day['calls'].values():
                if any(type(r.get(k)) is not int or r[k] < 0 for k in ('reserved_micro','charged_micro')):
                    raise BudgetError('API budget amounts invalid')
                if r.get('status') not in ('reserved','settled','unknown'):
                    raise BudgetError('API budget status invalid')
        return value

    @staticmethod
    def view(data, day):
        calls = data['days'].get(day, {}).get('calls', {})
        used = sum(r['charged_micro'] for r in calls.values())
        unknown = sum(r['status'] != 'settled' for r in calls.values())
        standard = sum(r.get('standard_estimate_micro', 0) for r in calls.values())
        priced=[r for r in calls.values() if type(r.get('provider_estimate_micro')) is int]
        measured=sum(r['provider_estimate_micro'] for r in priced)
        return {'day': day, 'limit_dollars': DAILY_DOLLARS, 'budget_used_dollars': used/MICRO,
                'remaining_dollars': max(0, CAP-used)/MICRO, 'requests': len(calls),
                'unknown_or_inflight': unknown, 'known_standard_estimate_dollars': standard/MICRO,
                'management_reserve_dollars': MANAGEMENT_RESERVE_DOLLARS,
                'provider_estimate_known_dollars':measured/MICRO,'provider_estimate_known_requests':len(priced),
                'cached_tokens':sum(r.get('cached_tokens',0) for r in calls.values()),
                'pricing_revision':PRICING,
                'entry_allowed': not data.get('blocked') and used < CAP-RESERVE-250_000,
                'available': not bool(data.get('blocked')), 'error': data.get('blocked',''),
                'note': 'Usage-based estimate or conservative reserve; not the provider bill. Unknown calls retain reserves.'}

    def snapshot(self, now=None):
        now = time.time() if now is None else now
        try:
            # Atomic replace yields an entire old or new ledger. Only mutations need a lock.
            # reserve() rechecks the authoritative ledger under its exclusive lock.
            return self.view(self.read(), day_at(now))
        except (ValueError, OSError, TypeError, KeyError) as exc:
            return {'available':False, 'entry_allowed':False, 'error':'API budget unavailable; requests blocked',
                    'error_code':getattr(exc,'code','budget_io' if isinstance(exc,OSError) else 'invalid_budget')}

    def reserve(self, payload, purpose, max_requests=5000, now=None):
        now = time.time() if now is None else now
        if purpose not in ('entry','management','setup'): raise BudgetError('Invalid request purpose')
        amount = reservation(payload); day = day_at(now)
        if type(max_requests) is not int or not 100 <= max_requests <= 10000: raise BudgetError('Request limit invalid')
        with self.locked():
            data = self.read()
            if data.get('blocked'): raise BudgetError(data['blocked'])
            rows = data['days'].setdefault(day, {'calls':{}})['calls']
            limit = CAP if purpose == 'management' else CAP-RESERVE
            if len(rows)>=max_requests:raise BudgetError('Daily API request ceiling reached','request_ceiling')
            if sum(r['charged_micro'] for r in rows.values())+amount>limit:
                raise BudgetError('Daily API budget reached; remaining reserve is for existing positions','dollar_limit')
            token = uuid.uuid4().hex
            rows[token] = {'purpose':purpose,'started_at':now,'reserved_micro':amount,
                           'charged_micro':amount,'status':'reserved','pricing':PRICING}
            atomic_json(self.path, data)  # fsync + atomic replace BEFORE any POST.
            return {'day':day, 'id':token}

    def settle(self, ticket, usage, service_tier='default'):
        with self.locked():
            data = self.read(); row = data['days'][ticket['day']]['calls'][ticket['id']]
            if row['status'] == 'settled': return self.view(data, ticket['day'])
            cost = estimate(usage,row.get('pricing','legacy'))
            if cost is None or service_tier not in ('default', None):
                row['status'] = 'unknown'  # Never release a timeout/refusal's unknown charge.
                if service_tier not in ('default', None): data['blocked']='Unexpected API service tier; inspect billing before further calls'
            else:
                row.update(cost, status='settled', usage={k:usage[k] for k in ('input_tokens','output_tokens','cached_tokens','cache_write_tokens') if k in usage})
                if row['charged_micro'] > row['reserved_micro']:
                    data['blocked']='API usage exceeded conservative reservation; inspect pricing before further calls'
            atomic_json(self.path, data)
            return self.view(data, ticket['day'])
