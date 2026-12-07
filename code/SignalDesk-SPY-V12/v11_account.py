"""Webull-only cash authority and a persisted flat-account daily profit lock.
No simulated capital, estimated settlement credits or synthetic broker P/L.
"""
from datetime import datetime
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import math

# V12 PAPER: the +5% flat-account daily profit lock (and its day-start equity
# baseline requirement) is hard-coded off and cannot be turned on.
DAILY_PROFIT_LOCK_ENABLED = False
DAILY_PROFIT_LOCK_PERCENT = 5
from v11_rules import ET

def day_at(t): return datetime.fromtimestamp(t, ET).date().isoformat()
def cents(v, credit=False):
    return int((Decimal(str(v))*100).to_integral_value(rounding=ROUND_FLOOR if credit else ROUND_CEILING))
def initial_guard():
    return {'schema':1, 'day':None, 'start_equity':None, 'adjustments':0.0,
            'locked':False, 'locked_at':None, 'baseline_source':'Awaiting Webull',
            'manual_baselines':{}, 'cash_adjustments':[], 'session_id':None}
def validate_guard(s):
    g=s.get('account_guard')
    if not isinstance(g,dict) or g.get('schema')!=1: raise ValueError('V11 account guard missing or invalid; preserve state and reconcile')
    for k in ('start_equity','adjustments'):
        if g.get(k) is not None and not math.isfinite(float(g[k])): raise ValueError('Invalid account baseline')
    if not isinstance(g.get('locked'),bool): raise ValueError('Invalid persisted profit lock')
def pending_reserve(s, exclude=None):
    return sum(cents(Decimal(str(max(p.get('reserve_limit',0),p.get('limit',3.01),p.get('desired_limit',0),p.get('acknowledged_limit') or 0)))*100)+100
        for l in s['lanes'].values() if (p:=l.get('pending')) and p is not exclude and p['kind']=='buy' and p.get('id'))/100

def summary(s,now):
    b=s.get('broker',{}); a=b.get('balance',{}); g=s.get('account_guard',{})
    reserved=pending_reserve(s)
    unreflected=sum(r['cost'] for r in s.get('cash_debits',[]) if r['observed_at'] >= b.get('balance_started_at',b.get('balance_at',0)))
    funds=max(0,min(a.get('settled_cash',0),a.get('option_buying_power',0),a.get('cash',0))-unreflected)
    start=g.get('start_equity');equity=a.get('equity')
    pl=round(equity-start-g.get('adjustments',0),4) if start and equity is not None else None
    return {'day':day_at(now),'equity':equity,'cash':a.get('cash'),'settled_cash':a.get('settled_cash'),
            'option_buying_power':a.get('option_buying_power'),'reserved':reserved,'unreflected_buys':unreflected,
            'available':max(0,round(funds-reserved,4)),'funds_before_reservations':funds,
            'start_equity':start,'day_pl':pl,'day_percent':100*pl/start if pl is not None else None,
            'pnl_source':'Webull equity change, adjusted for recorded external cash movements',
            'baseline_source':g.get('baseline_source'),'adjustments':g.get('adjustments',0),
            'locked':g.get('locked',False),'locked_at':g.get('locked_at'),'reason':g.get('reason','Awaiting account check')}

def fresh_account(s,now):
    b=s.get('broker',{})
    return all(b.get(op+'_at') and 0<=now-b[op+'_at']<=30 and not b.get(op+'_error') for op in ('balance','positions','open_orders'))

def refresh(s,now):
    g=s['account_guard'];b=s['broker'];day=day_at(now)
    if g['day']!=day:
        g.update(day=day,start_equity=None,adjustments=0.0,locked=False,locked_at=None,
                 baseline_source='Awaiting day-start Webull equity',opening_pl=0.0,reason='Waiting for day-start account baseline',
                 baseline_fill_count=len(s.get('applied_ids',[])),baseline_trade_count=len(s.get('trades',[])))
    if not fresh_account(s,now):
        g['reason']='Waiting for fresh Webull account snapshots';return summary(s,now)
    a=b.get('balance',{});equity=a.get('equity')
    if equity is None or not math.isfinite(equity) or equity<=0:
        g['reason']='Webull equity is missing or nonpositive';return summary(s,now)
    local_flat=not any(l.get('position') for l in s['lanes'].values())
    flat=local_flat and not b.get('positions')
    last=b.get('last_fill_at',0)
    postfill=all(b.get(op+'_started_at',b.get(op+'_at',0))>last for op in ('balance','positions','open_orders'))
    if g['start_equity'] is None:
        manual=g.get('manual_baselines',{}).get(day)
        dt=datetime.fromtimestamp(now,ET)
        # A midday startup cannot reconstruct the day's starting equity.
        if flat and not b.get('open_orders') and not any(l.get('pending') for l in s['lanes'].values()) and postfill:
            if manual is not None:
                g.update(start_equity=manual,baseline_source='User-confirmed Webull day-start equity',opening_pl=equity-manual)
            elif dt.hour*60+dt.minute<570:
                g.update(start_equity=equity,baseline_source='First fresh premarket Webull equity')
            if g['start_equity'] is not None:
                g['baseline_at']=now;g['baseline_trade_count']=len(s.get('trades',[]));g['baseline_fill_count']=len(s.get('applied_ids',[]))
        if g['start_equity'] is None and DAILY_PROFIT_LOCK_ENABLED:
            g['reason']='Day-start equity baseline unavailable: use Confirm day start in the desktop launcher';return summary(s,now)
    if not DAILY_PROFIT_LOCK_ENABLED:
        # Lock disabled: never block entries; day P/L is display-only (start equity may be unknown).
        g['locked']=False;g['locked_at']=None
        g['reason']='' if postfill else 'Waiting for fresh account reconciliation after fill'
        return summary(s,now)
    if g.get('locked'):
        g['reason']='5% daily profit reached while flat — new entries locked until next session';return summary(s,now)
    result=summary(s,now)
    # Changes unrelated to this engine must not be silently counted as profit.
    # Flat-account comparison allows documented fees; uncertain discrepancies pause entries.
    if flat and postfill:
        trades=s.get('trades',[])[g.get('baseline_trade_count',0):]
        expected=g.get('opening_pl',0)+sum(t['net'] if t.get('net') is not None else t['gross'] for t in trades)
        tolerance=max(2.0, .5*(len(s.get('applied_ids',[]))-g.get('baseline_fill_count',0)))
        if abs(result['day_pl']-expected)>tolerance:
            g['reason']='Account change needs reconciliation: record external cash adjustment or review fees/fills';return summary(s,now)
        if result['day_percent']>=DAILY_PROFIT_LOCK_PERCENT-1e-9:
            g.update(locked=True,locked_at=now,reason='5% daily profit reached while flat — new entries locked until next session')
            return summary(s,now)
    g['reason']='' if postfill else 'Waiting for fresh account reconciliation after fill'
    return summary(s,now)

def problem(s,now,working_buy=False):
    g=s.get('account_guard',{})
    if g.get('day')!=day_at(now): return 'Waiting for current session account check'
    reason=g.get('reason','Waiting for account baseline')
    if working_buy and reason=='Waiting for fresh account reconciliation after fill': return ''
    return reason

def can_buy(s,price,now): return cents(Decimal(str(price))*100)+100<=cents(summary(s,now)['available'],credit=True)

def record_fill(s,identifier,kind,price,fees,now):
    if kind=='buy' and not any(r['id']==identifier for r in s.setdefault('cash_debits',[])):
        s['cash_debits'].append({'id':identifier,'observed_at':now,'cost':price*100+(fees or 0)})
    s['cash_debits']=s['cash_debits'][-500:]

def manual_action(s,action,now):
    """Desktop-file action only, never a remote HTTP mutation; cannot clear a lock."""
    g=s['account_guard'];day=day_at(now)
    if action.get('day')!=day: raise ValueError('Request is not for this New York session')
    if any(l.get('position') or l.get('pending') for l in s['lanes'].values()) or not fresh_account(s,now) or s['broker'].get('positions') or s['broker'].get('open_orders'):
        raise ValueError('Fresh broker-confirmed flat account and no orders required')
    action_id=action.get('id')
    if action_id and action_id in g.setdefault('processed_actions',[]):return summary(s,now)
    value=float(action['amount'])
    if not math.isfinite(value):raise ValueError('Amount must be finite')
    if action['type']=='baseline':
        if value<=0 or g.get('start_equity') is not None: raise ValueError('A captured baseline cannot be overwritten')
        g.setdefault('manual_baselines',{})[day]=value
    elif action['type']=='cash_adjustment':
        g['adjustments']+=value;g.setdefault('cash_adjustments',[]).append({'time':now,'amount':value,'day':day})
    else:raise ValueError('Unsupported account action')
    if action_id:
        g['processed_actions'].append(action_id)
        g['processed_actions']=g['processed_actions'][-1000:]
    return refresh(s,now)

import sys
from v12_fixed_flags import lock
lock(sys.modules[__name__], {
    'DAILY_PROFIT_LOCK_ENABLED': False,
})
