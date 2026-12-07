"""Final order identity/price checks, under the engine lock before network I/O."""
from v11_rules import fresh
from v11_account import refresh

def validate(engine,command,now,spy,quotes):
    # Consume already-returned broker fills before transmitting queued mutations.
    engine.consume(now)
    engine.refresh_account(now)
    if command['op'] not in ('place','replace','cancel','detail'): return
    lane=engine.s['lanes'].get(command.get('lane'),{})
    p=lane.get('pending')
    if not p or p.get('id')!=command.get('id'):
        raise ValueError('Order is no longer pending; queued command retired')
    if p.get('terminal_status')=='NOT_SENT':
        raise ValueError('Original placement was never transmitted')
    if command['op'] in ('cancel','replace','place') and p.get('terminal_at'):
        raise ValueError('Order already terminal; reconciliation owns recovery')
    if command.get('kind')=='buy':
        engine.validate_buy_command(command,now,spy,quotes)
        if command['op'] in ('place','replace'):
            q=quotes[p['contract']['symbol']]
            command['valid_until']=min(q['ts']+3,q['received']+3,spy['ts']+3,spy['received']+3,
                                       p.get('setup_expires_at',float('inf')),p.get('entry_deadline',float('inf')))
        return
    if command['op'] not in ('place','replace'): return
    pos=lane.get('position')
    if not pos or pos['symbol']!=p['contract']['symbol'] or pos.get('qty')!=1:
        raise ValueError('Closing position identity/quantity changed')
    if p.get('strategy_owner') and p.get('position_id')!=pos.get('buy_id'):
        raise ValueError('AI closing position identity changed')
    if p.get('strategy_owner'):
        broker=engine.s['broker']
        if any(not 0<=now-broker.get(op+'_at',0)<=30 or broker.get(op+'_error') for op in ('positions','open_orders')):
            raise ValueError('Fresh broker positions/orders required for AI close')
        if any(i not in engine.s['order_ids'] for i in broker.get('open_orders',[])):
            raise ValueError('Unmanaged broker order during AI close')
        if now-broker.get('last_fill_at',0)>=30 and broker.get('positions',{}).get(pos['symbol'],0)!=1:
            raise ValueError('Broker close quantity changed')
    q=quotes.get(pos['symbol'])
    if not fresh(q,now,5) or q.get('delay')!=0 or q.get('bid_size',0)<1:
        raise ValueError('Exit quote unavailable or stale at transmission')
    if command['op']=='replace' and (not p.get('leg_id') or p['leg_id']!=command.get('leg_id')):
        raise ValueError('Exit leg identity unavailable or changed')
    command['valid_until']=min(q['ts']+5,q['received']+5)
    before=command['price'];price=min(before,max(.01,round(q['bid']-.01,2)))
    command['price']=price;p['desired_limit']=price
    if command['op']=='replace':p['last_replace_price']=price
    engine.event('sell_transmission_checked',now,lane=command['lane'],id=p['id'],op=command['op'],
                 queued_limit=before,actual_limit=price,option_quote=q,queue_seconds=now-command.get('queued_at',now))
