"""V1 opening-range signal rules, with execution delegated to V11. No local fills."""
import math

ORB_SETUP_LIFETIME = 300
from datetime import datetime
from zoneinfo import ZoneInfo
from zoneinfo import ZoneInfoNotFoundError
from pathlib import Path

try:
    ET = ZoneInfo('America/New_York')
except ZoneInfoNotFoundError:
    with (Path(__file__).resolve().parent/'New_York.tzif').open('rb') as f:
        ET = ZoneInfo.from_file(f,key='America/New_York')
def number(x, default=0.0):
    try:
        v = float(x)
        return v if math.isfinite(v) else default
    except (ValueError, TypeError):
        return default

def fresh(q, now, limit=5):
    return bool(q and 0 < q['bid'] <= q['ask'] and
                -1 <= now-q['ts'] <= limit and 0 <= now-q['received'] <= limit)

def trusted_spy(q):
    return bool(q and (q.get('source') == 'stream' or
                (q.get('source') == 'webull_rest_depth' and q.get('symbol') == 'SPY')))

def quote(row, now):
    return dict(symbol=row.get('symbol',''), bid=number(row.get('bid')),
                ask=number(row.get('ask')), ts=number(row.get('quote_time'))/1000,
                received=now, bid_size=number(row.get('bid_size')),
                ask_size=number(row.get('ask_size')), delay=number(row.get('delay_minutes'),999))

def new_state():
    return {'version':'SPY V1.0', 'mode':'LOCAL PAPER — no broker orders',
            'day':'', 'range':{}, 'setup':None, 'reset_since':0, 'armed':True,
            'healthy_since':0, 'status':'Waiting for data', 'trades':[],
            'lanes':{k:{'position':None,'pending':None,'cooldown':0}
                     for k in ('0DTE','NEXT')}}

class Engine:
    def __init__(self, state=None, emit=lambda *args,**kwargs:None):
        self.s = state or new_state()
        self.emit = emit
        self.last_spy_ts = 0
        # Connection health must always be re-established after restart.
        self.s['healthy_since'] = 0
        if self.s.get('setup'):
            self.s['armed'] = False
            self.s['orb_reset_reason'] = 'Restart retired the previous ORB setup'
        self.s['reset_since'] = 0
        self.s['setup'] = None

    def event(self, kind, now, **data):
        self.emit({'event':kind,'time':now, **data})

    def candidate_report(self, side, lane, contracts, quotes, spy, now):
        today = datetime.fromtimestamp(now,ET).date().isoformat()
        dates = sorted({c['expiration_date'] for c in contracts if c['expiration_date'] > today})
        expiry = today if lane=='0DTE' else (dates[0] if dates else '')
        usable, rejected, matched = [], {}, 0
        for c in contracts:
            if c['expiration_date']!=expiry or c['option_type']!=side: continue
            matched += 1
            q=quotes.get(c['symbol'])
            reason = ('Missing / stale / invalid option quote' if not fresh(q,now) else
                      'Option delay / displayed size invalid' if q.get('delay')!=0 or q.get('ask_size',0)<1 or q.get('bid_size',0)<1 else
                      'Option ask outside $0.50–$3.00' if not .50<=q['ask']<=3.00 else
                      'Option spread too wide' if q['ask']-q['bid']>min(.10,.05*q['ask'])+1e-9 else '')
            if reason:
                rejected[reason]=rejected.get(reason,0)+1
                continue
            usable.append((abs(number(c['strike_price'])-spy),q['ask']-q['bid'],c['symbol'],c))
        selected=min(usable,key=lambda x:x[:3])[-1] if usable else None
        return selected, {'expiry':expiry,'matching_contracts':matched,'eligible_contracts':len(usable),
                          'rejections':rejected,'reason':'Eligible contract selected' if selected else
                          ('No matching contracts' if not matched else '; '.join(f'{k}: {v}' for k,v in rejected.items()))}

    def candidate(self, side, lane, contracts, quotes, spy, now):
        return self.candidate_report(side,lane,contracts,quotes,spy,now)[0]

    def step(self, now, spy, quotes, contracts):
        dt=datetime.fromtimestamp(now,ET); day=dt.date().isoformat(); minute=dt.hour*60+dt.minute
        s=self.s
        if day!=s['day']:
            s.update(day=day, range={'high':None,'low':None,'first':None,'last':None,'max_gap':0,'minutes':[]},
                     setup=None, armed=True, reset_since=0, healthy_since=0)
        # SPY stream is mandatory for new entries; quote spread <=10 cents.
        good=fresh(spy,now,3) and trusted_spy(spy) and spy['ask']-spy['bid']<=.10+1e-9
        if good:
            source_dt=datetime.fromtimestamp(spy['ts'],ET)
            good=source_dt.date()==dt.date() and 570<=source_dt.hour*60+source_dt.minute<960
        if good:
            if not s['healthy_since']: s['healthy_since']=now
        else:
            s['healthy_since']=0
            s['reset_since']=0
            if s.get('setup'):
                s['armed']=False; s['orb_reset_reason']='SPY health interruption retired ORB setup'
            s['setup']=None
        mid=(spy['bid']+spy['ask'])/2 if good else None
        session=dt.weekday()<5 and 570<=minute<960

        self.manage_positions(now, spy, quotes, contracts, good, mid, session, day, minute)

        r=s['range']
        if not session:
            s['status']='Market closed — waiting for regular session'; return
        if not good:
            s['status']='Entries blocked: fresh Webull SPY bid/ask / spread required'; return
        new_tick=spy['ts']>self.last_spy_ts
        if new_tick: self.last_spy_ts=spy['ts']
        if minute<585:
            if new_tick:
                r['first']=r['first'] or now
                if r['last']: r['max_gap']=max(r['max_gap'],now-r['last'])
                r['last']=now; r['high']=max(r['high'] or mid,mid); r['low']=min(r['low'] or mid,mid)
                if minute not in r['minutes']: r['minutes'].append(minute)
            s['status']='Recording 9:30–9:45 opening range'; return
        complete=(r['first'] and datetime.fromtimestamp(r['first'],ET).hour==9 and
                  datetime.fromtimestamp(r['first'],ET).minute==30 and
                  datetime.fromtimestamp(r['first'],ET).second<=15 and
                  len(r['minutes'])==15 and r['max_gap']<=15 and
                  datetime.fromtimestamp(r['last'],ET).minute==44 and
                  datetime.fromtimestamp(r['last'],ET).second>=45)
        if not complete:
            s['status']='Entries blocked: incomplete opening range; start before 9:30 ET'; return
        if minute>=900:
            s['status']='No new entries after 15:00 ET; managing positions'; return
        if now-s['healthy_since']<60:
            s['status']='Warming up: 60 seconds of fresh Webull SPY bid/ask required'; return
        if s.get('setup') and now-s['setup']['time'] >= ORB_SETUP_LIFETIME:
            self.event('orb_expired',now,setup=dict(s['setup']),age=now-s['setup']['time'])
            s.update(setup=None,armed=False,reset_since=0,orb_reset_reason='ORB setup expired after 5 minutes')
        if not s['armed']:
            if r['low']<=mid<=r['high']:
                s['reset_since']=s['reset_since'] or now
                if now-s['reset_since']>=5: s.update(armed=True,setup=None,reset_since=0,orb_reset_reason="")
            else: s['reset_since']=0
            s['status']='Waiting for SPY to reset inside opening range'; return
        if not new_tick: return
        setup=s['setup']
        if not setup:
            side='CALL' if mid>=r['high']+.05 else ('PUT' if mid<=r['low']-.05 else None)
            if side:
                s['setup']={'side':side,'level':r['high'] if side=='CALL' else r['low'],
                            'time':now,'stage':'break','confirm':0}
            s['status']='Waiting for opening-range breakout'; return
        sign=1 if setup['side']=='CALL' else -1
        distance=sign*(mid-setup['level'])
        if distance<-.10:
            s['setup']=None; s['status']='Setup expired or invalidated'; return
        if setup['stage']=='break':
            if distance<.05: s['setup']=None
            elif now-setup['time']>=5: setup['stage']='retest'
        elif setup['stage']=='retest' and abs(distance)<=.05:
            setup['stage']='reclaim'
        elif setup['stage']=='reclaim':
            if distance>=.10:
                setup['confirm']=setup['confirm'] or now
                if now-setup['confirm']>=3:
                    self.event('signal',now,side=setup['side'],level=setup['level'],spy=mid)
                    for lane,l in s['lanes'].items():
                        if l['position'] or l['pending'] or now<l['cooldown']:
                            reason=('Position already open' if l['position'] else 'Order pending / reconciling' if l['pending'] else f'Cooldown: {max(0,l["cooldown"]-now):.1f}s remaining')
                            self.event('entry_blocked',now,lane=lane,reason=reason); continue
                        c=self.candidate(setup['side'],lane,contracts,quotes,mid,now)
                        if c:
                            l['pending']={'kind':'buy','time':now,'contract':c,'level':setup['level'],
                                          'source_ts':quotes[c['symbol']]['ts'],
                                          'setup_expires_at':setup['time']+ORB_SETUP_LIFETIME}
                            self.event('entry_requested',now,lane=lane,symbol=c['symbol'])
                        else: self.event('entry_blocked',now,lane=lane,reason='No eligible fresh contract within price/spread bounds')
                    s.update(armed=False,setup=None,reset_since=0)
            else: setup['confirm']=0
        s['status']='Setup: '+setup['side']+' / '+setup['stage']

    def manage_positions(self, *args):
        raise NotImplementedError('V11 broker execution is required')
