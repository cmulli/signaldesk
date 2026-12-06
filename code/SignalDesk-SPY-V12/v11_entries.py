"""Bounded PAPER buy management. No network calls; all writes use the worker.

One signal may have at most two placements per lane, two amendments per
placement, and 20 seconds total. Cash reserves cover the maximum limit even
while an amendment is queued or its outcome is unknown.
"""
from v11_rules import trusted_spy
import copy
from datetime import datetime
from decimal import Decimal, ROUND_FLOOR
from v11_rules import ET, fresh
from v11_account import summary, cents

ENTRY_LIFETIME = 20
BUY_REPRICE_INTERVAL = 3
BUY_WAIT_LIMIT = 8
MAX_BUY_REPLACES = 2
MAX_BUY_PLACEMENTS = 2


def price_ceiling(price):
    ceiling = min(Decimal('3.01'), Decimal(str(price)) + Decimal('.10'),
                  Decimal(str(price)) * Decimal('1.05'))
    return float(ceiling.quantize(Decimal('.01'), rounding=ROUND_FLOOR))


class EntryManagement:
    def entry_note(self, name, pending, now, state, reason):
        row = {'time': now, 'lane': name, 'state': state, 'reason': reason,
               'signal_id': pending.get('pullback_id', pending.get('signal_id')),
               'order_id': pending.get('id'), 'attempt': pending.get('attempt', 1),
               'symbol': pending['contract']['symbol']}
        self.s.setdefault('entry_history', []).append(row)
        self.s['entry_history'] = self.s['entry_history'][-40:]
        self.event('entry_lifecycle', now, **{k: v for k, v in row.items() if k != 'time'})

    def initialize_entry(self, pending, now):
        pending.setdefault('attempt', 1)
        pending.setdefault('entry_deadline', now + ENTRY_LIFETIME)
        pending.setdefault('signal_id', pending.get('pullback_id', 'ORB:' + str(now)))
        pending.setdefault('buy_replace_count', 0)
        # ORB historically has no upper distance bound. Limit any additional
        # movement after the confirmed signal to 15 cents; structure paths
        # retain their existing absolute 5–20 cent band.
        if pending['entry_type'] == 'ORB':
            pending.setdefault('entry_max_distance', max(.20, self.s.get('last_signal_distance', .10) + .15))
        else:
            pending.setdefault('entry_max_distance', .20)

    def working_entry_reason(self, pending, now, good, mid, session, minute):
        if pending.get('cancel_reason'):
            return pending['cancel_reason']
        if now >= pending.get('setup_expires_at', float('inf')):
            return 'Original setup expired'
        if now >= pending.get('entry_deadline', float('inf')):
            return 'Entry lifetime expired (20 seconds from signal)'
        if not session or minute >= 900:
            return 'Entry session ended'
        if not good or mid is None:
            return 'SPY quote source / age / spread invalid'
        if self.s.get('stop_when_flat'):
            return 'Stop requested; no further buys'
        problem = self.broker_problem(now, working_buy=True)
        if problem:
            return problem
        vwap = self.s.get('vwap', {})
        if not vwap.get('ready'):
            return 'VWAP not ready'
        side = pending['contract']['option_type']; sign = 1 if side == 'CALL' else -1
        if sign * (mid-vwap['value']) <= 0:
            return 'SPY crossed the required VWAP side'
        for lane in self.s['lanes'].values():
            if lane.get('position') and lane['position']['side'] != side:
                return 'Opposite position exists'
            if lane.get('pending') and lane['pending']['contract']['option_type'] != side:
                return 'Opposite order exists'
        if pending.get('trend_boundary') is not None and sign*(mid-pending['trend_boundary']) <= 0:
            return 'Original trend boundary broken'
        distance = sign*(mid-pending['level'])
        if distance < .05-1e-9:
            return 'SPY fell back below entry confirmation band'
        if distance > pending.get('entry_max_distance', .20 if pending.get('entry_type') != 'ORB' else float('inf'))+1e-9:
            return 'SPY passed the entry chase limit'
        if sign*(mid-pending.get('stop_spy', pending['level']-sign*.10)) < 0:
            return 'Original setup stop broken'
        return ''

    def buy_quote_reason(self, pending, q, now, limit=5):
        if not fresh(q, now, limit):
            return f'Option quote older than {limit} seconds or invalid'
        if q.get('delay') != 0 or q.get('ask_size', 0) < 1 or q.get('bid_size', 0) < 1:
            return 'Option delay / displayed size invalid'
        if not .50 <= q['ask'] <= 3:
            return 'Option ask outside premium bounds'
        if q['ask']-q['bid'] > min(.10, .05*q['ask'])+1e-9:
            return 'Option spread too wide'
        if round(q['ask']+.01, 2) > pending.get('entry_price_cap', 3.01)+1e-9:
            return 'Option ask passed the reserved entry price cap'
        return ''

    def entry_cash_details(self, pending, price, now):
        # Do not release the old reservation to test a replacement; subtract
        # this order only in the calculation, never in persisted state.
        budget = summary(self.s, now)
        others = sum(cents(Decimal(str(max(p.get('reserve_limit', 0), p.get('limit', 3.01),
                               p.get('desired_limit', 0), p.get('acknowledged_limit') or 0)))*100)+100
                     for lane in self.s['lanes'].values()
                     if (p := lane.get('pending')) and p is not pending and p['kind']=='buy' and p.get('id'))
        balance = self.s['broker'].get('balance', {})
        funds = budget['funds_before_reservations']
        required=cents(Decimal(str(price))*100)+100
        available=cents(funds, credit=True)-others
        return {'required':required/100,'available':available/100,'other_reservations':others/100,
                'ok':required<=available}

    def entry_cash_ok(self, pending, price, now):
        return self.entry_cash_details(pending,price,now)['ok']

    def validate_buy_command(self, command, now, spy, quotes):
        """Run under the trader lock immediately before worker transmission.

        Raises ValueError only when the worker must NOT send. Reprices within
        an already reserved cap; records actual price before any network call.
        """
        if command.get('kind') != 'buy' or command['op'] not in ('place','replace'):
            return
        lane = self.s['lanes'].get(command.get('lane'), {})
        p = lane.get('pending')
        if not p or p.get('id') != command.get('id') or lane.get('position') or p.get('terminal_at'):
            raise ValueError('Buy is no longer the active pending order')
        dt = datetime.fromtimestamp(now, ET); minute=dt.hour*60+dt.minute
        good = bool(fresh(spy, now, 3) and trusted_spy(spy) and spy['ask']-spy['bid'] <= .10+1e-9
                    and datetime.fromtimestamp(spy['ts'], ET).date() == dt.date())
        mid = (spy['bid']+spy['ask'])/2 if good else None
        reason = self.working_entry_reason(p, now, good, mid, dt.weekday()<5 and 570<=minute<960, minute)
        if not reason and (not self.s.get('healthy_since') or now-self.s['healthy_since'] < 60):
            reason = 'SPY health warmup not complete'
        q = quotes.get(p['contract']['symbol'])
        reason = reason or self.buy_quote_reason(p, q, now, limit=3)
        if reason:
            raise ValueError(reason)
        price = round(q['ask']+.01, 2)
        if command['op']=='replace':
            if not p.get('leg_id') or p['leg_id'] != command.get('leg_id'):
                raise ValueError('Broker leg identity unavailable or changed')
            if price <= (p.get('confirmed_limit') or 0)+1e-9:
                raise ValueError('Buy amendment no longer needs a higher limit')
        if not self.entry_cash_ok(p, p['entry_price_cap'], now):
            raise ValueError('Settled funds changed before transmission')
        command['price'] = price
        p['desired_limit'] = price
        if command['op']=='replace':
            p['last_replace_price'] = price
        self.event('buy_transmission_checked', now, lane=command['lane'], id=p['id'],
                   op=command['op'], actual_limit=price, ceiling=p['entry_price_cap'],
                   spy_mid=mid, option_quote=q, attempt=p['attempt'])

    def manage_working_buy(self, name, lane, now, q, good, mid, session, minute):
        p=lane['pending']; identifier=p['id']
        reason=self.working_entry_reason(p, now, good, mid, session, minute)
        # Persisted pre-update orders get their original cancel-only policy.
        if 'entry_deadline' not in p:
            if now-p.get('ack_at', p['sent_at']+3) >= 5:
                reason=reason or 'Legacy entry timed out; reconcile without repricing'
        elif not reason:
            reason=self.buy_quote_reason(p, q, now)
            if not reason and not self.entry_cash_ok(p, p['entry_price_cap'], now):
                reason='Settled funds no longer cover entry reservation'
            if not reason and now-p.get('ack_at', p['sent_at']+3) >= BUY_WAIT_LIMIT:
                reason='Entry unfilled for 8 seconds after acknowledgement'
        if reason:
            # Do not let repeated detail requests starve a needed cancel.
            self.request_cancel(name, p, now, reason, q)
            return
        if 'entry_deadline' not in p:
            return
        desired=round(q['ask']+.01, 2)
        p['desired_limit']=desired
        if (p.get('entry_deadline') and p.get('ack_at') and p.get('leg_id')
                and p.get('broker_status') in ('PENDING','SUBMITTED')
                and p.get('confirmed_limit') is not None and desired > p['confirmed_limit']+1e-9
                and p.get('buy_replace_count',0)<MAX_BUY_REPLACES
                and now>=p.get('next_replace_at',p['sent_at']+BUY_REPRICE_INTERVAL)
                and p.get('detail_started_at',0)>=p.get('replace_finished_at',p['sent_at'])
                and not any((op,identifier) in self.inflight for op in ('place','replace','cancel'))):
            p.update(last_replace_at=now,last_replace_price=desired,
                     next_replace_at=now+BUY_REPRICE_INTERVAL,
                     buy_replace_count=p.get('buy_replace_count',0)+1)
            self.event('replace_intent',now,lane=name,id=identifier,kind='buy',limit=desired,
                       confirmed_limit=p['confirmed_limit'],option_quote=q,ceiling=p['entry_price_cap'])
            self.dispatch('replace',now,p,name,price=desired,leg_id=p['leg_id'],expires=min(now+3,p['entry_deadline']))

    def recover_terminal_buy(self, name, lane, now, q, good, mid, session, minute):
        p=lane['pending']; b=self.s['broker']; terminal=p['terminal_at']
        for op in ('positions','open_orders'):
            if b.get(op+'_started_at',0)<terminal or now-b.get(op+'_at',0)>10 or b.get(op+'_error'):
                self.dispatch(op,now)
                return
        allowed={l['pending']['id'] for l in self.s['lanes'].values()
                 if l.get('pending') and l['pending'] is not p and l['pending'].get('id')}
        if p['id'] in b['open_orders']:
            return
        if any(i not in allowed for i in b['open_orders']):
            self.s['review']='Unexpected order during entry reconciliation; no retry sent'; return
        # A late/manual fill must not be mistaken for a canceled empty position.
        if b['positions'].get(p['contract']['symbol'],0) != 0:
            self.s['review']='Position exists after canceled buy; reconcile fill before any retry'; return
        # Re-read detail AFTER the post-terminal account reads, catching a
        # cancel/fill race before granting a second client order ID.
        if p.get('detail_started_at',0)<max(b['positions_at'],b['open_orders_at']):
            self.dispatch('detail',now,p,name)
            return
        probe=copy.deepcopy(p); probe.pop('cancel_reason',None)
        reason=self.working_entry_reason(probe,now,good,mid,session,minute)
        reason=reason or self.buy_quote_reason(probe,q,now)
        if p.get('terminal_status') != 'CANCELLED':
            reason=reason or 'Only confirmed canceled, unfilled buys may retry'
        if not p.get('entry_deadline') or p.get('attempt',1)>=MAX_BUY_PLACEMENTS:
            reason=reason or 'Entry placement limit reached'
        if not reason and not self.entry_cash_ok(p,p['entry_price_cap'],now):
            reason='Settled funds do not cover retry'
        # Only timeout permits reissue. A failed setup is not resurrected.
        if not str(p.get('cancel_reason','')).startswith('Entry unfilled for 8 seconds'):
            reason=reason or 'Canceled setup is not eligible for retry'
        if reason:
            self.entry_note(name,p,now,'abandoned',reason)
            lane['pending']=None; lane['cooldown']=now+60
            return
        # New signal confirmation requires a later observed SPY source tick.
        if not p.get('retry_confirm'):
            p['retry_confirm']=now;p['retry_source']=getattr(self,'entry_source_ts',self.last_spy_ts);return
        if now-p['retry_confirm']<3 or getattr(self,'entry_source_ts',self.last_spy_ts)<=p['retry_source']:
            return
        # A fresh placement uses the same contract, level, stop, cap and deadline.
        keys=('contract','level','stop_spy','entry_type','vwap_entry','pullback_id','signal_id',
              'entry_deadline','entry_max_distance','entry_price_cap','reserve_limit','setup_expires_at','trend_boundary')
        replacement={k:copy.deepcopy(p[k]) for k in keys if k in p}
        replacement.update(kind='buy',time=now,source_ts=q['ts'],attempt=p.get('attempt',1)+1,
                           buy_replace_count=0,replaces_id=p['id'])
        lane['pending']=replacement
        self.entry_note(name,replacement,now,'retry','Old order terminal; fresh account and order detail confirm no fill')
        self.send_order(name,replacement,round(q['ask']+.01,2),now)
