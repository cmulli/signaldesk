"""Read-only health summary. HTTP 200 from an SDK endpoint is not stream health."""
from datetime import datetime
from v11_rules import ET, trusted_spy
from v113_storage_health import entry_problem
from v11_ai_features import session

def health(s,now):
    dt=datetime.fromtimestamp(now,ET);minute=dt.hour*60+dt.minute
    active=session(now)['open']
    age=now-s.get('now',0);problems=[]
    if not s or not 0<=age<=10:problems.append('Trader heartbeat missing or stale')
    b=s.get('broker',{})
    for op in ('balance','positions','open_orders'):
        if b.get(op+'_error') or not b.get(op+'_at') or not 0<=now-b.get(op+'_at',0)<=30:problems.append('Webull '+op.replace('_',' ')+' not current')
    q=s.get('spy');source_age=now-q['ts'] if q and q.get('ts') else None
    if active and (not trusted_spy(q) or source_age is None or not -1<=source_age<=3 or now-q.get('received',0)>3):problems.append('Webull SPY bid/ask quote unavailable or stale')
    if active and minute>=572 and not s.get('vwap',{}).get('ready'):problems.append('Completed session bars / VWAP unavailable')
    if active and s.get('ai') and not s['ai'].get('configured'):problems.append('AI connection not configured')
    if active and s.get('ai',{}).get('error'):problems.append(s['ai']['error'])
    if any(age>10 for age in s.get('ai',{}).get('review_ages',{}).values()):problems.append('AI position review overdue')
    if entry_problem(s,now):problems.append(entry_problem(s,now))
    if s.get('review'):problems.append(s['review'])
    if s.get('execution_alert'):problems.append(s['execution_alert'])
    if not active and s and not q:note='Premarket: live quote receipt has not yet been demonstrated'
    else:note=s.get('status','No trader snapshot')
    return {'version':'SPY V12','mode':'WEBULL PAPER','time':now,'trader_at':s.get('now'),
            'healthy':not problems,'alerts':list(dict.fromkeys(problems)),'note':note,
            'rest_depth':s.get('rest_health',{}),'quote_source':q.get('source') if q else None,'storage':s.get('storage_health',{}),'stream':s.get('stream_health',{}),'heartbeat_age':age if s else None,'spy_source_age':source_age,
            'open_positions':sum(bool(l.get('position')) for l in s.get('lanes',{}).values()),
            'pending_orders':sum(bool(l.get('pending')) for l in s.get('lanes',{}).values()),
            'profit_locked':s.get('account_guard',{}).get('locked',False),
            'account':s.get('account_summary',{}),'remote_notifications':'Not connected; this is a read-only health endpoint'}
