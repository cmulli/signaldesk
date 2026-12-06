"""As-of numerical chart context. No network, orders, or inferred future bars."""
import hashlib
import json
import math
from datetime import datetime
from v11_rules import ET
from v11_indicators import finite, timestamp

HOLIDAYS = set(('2026-01-01 2026-01-19 2026-02-16 2026-04-03 2026-05-25 '
                '2026-06-19 2026-07-03 2026-09-07 2026-11-26 2026-12-25 '
                '2027-01-01 2027-01-18 2027-02-15 2027-03-26 2027-05-31 '
                '2027-06-18 2027-07-05 2027-09-06 2027-11-25 2027-12-24').split())
EARLY = {'2026-11-27','2026-12-24','2027-11-26'}

def session(now):
    d = datetime.fromtimestamp(now, ET); day = d.date().isoformat()
    known = d.year in (2026, 2027)
    trading = known and d.weekday() < 5 and day not in HOLIDAYS
    close = 780 if day in EARLY else 960
    minute = d.hour*60+d.minute
    return {'day':day, 'known_calendar':known, 'trading_day':trading,
            'open':trading and 570 <= minute < close,
            'entry':trading and 570 <= minute < close-60,
            'exit_due':minute >= close-15, 'close_minute':close, 'minute':minute}

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def parse_history(payload, received, seconds=60, period='RTH'):
    groups = payload.get('result') if isinstance(payload,dict) else None
    if not isinstance(groups,list): raise ValueError('History response unavailable')
    matches=[g for g in groups if isinstance(g,dict) and g.get('symbol')=='SPY']
    if len(matches)!=1 or not isinstance(matches[0].get('result'),list): raise ValueError('SPY history missing')
    result={}
    for r in matches[0]['result']:
        ts=timestamp(r['time']); dt=datetime.fromtimestamp(ts,ET); minute=dt.hour*60+dt.minute
        start=570 if period=='RTH' else 240
        end=session(ts)['close_minute'] if period=='RTH' else 570
        if not start<=minute<end or ts+seconds>received: continue
        if ts%60 or (minute-start)*60%seconds: raise ValueError('History interval misaligned')
        b={'ts':ts,'end':ts+seconds,'received':received,'complete':True,'period':period,
           **{k:finite(r[k]) for k in ('open','high','low','close','volume')}}
        if not 0<b['low']<=min(b['open'],b['close'])<=max(b['open'],b['close'])<=b['high'] or b['volume']<0:
            raise ValueError('Invalid historical OHLCV')
        result[ts]=b
    return sorted(result.values(),key=lambda b:b['ts'])

def asof(bars, now):
    # A partial observation never turns complete merely as the wall clock advances.
    return [dict(b) for b in bars if b.get('complete') is True and
            b['end']<=b['received']<=now and b['end']<=now]

def aggregate(bars, minutes):
    buckets={}
    for b in bars:
        d=datetime.fromtimestamp(b['ts'],ET)
        origin=d.replace(hour=9,minute=30,second=0,microsecond=0).timestamp()
        if b.get('period')!='RTH' or b['ts']<origin: continue
        start=origin+int((b['ts']-origin)//(minutes*60))*minutes*60
        buckets.setdefault(start,[]).append(b)
    out=[]
    for start,group in sorted(buckets.items()):
        group=sorted(group,key=lambda b:b['ts'])
        if [b['ts'] for b in group]!=[start+60*i for i in range(minutes)]: continue
        out.append({'ts':start,'end':start+minutes*60,'received':max(b['received'] for b in group),
                    'complete':True,'period':'RTH','open':group[0]['open'],'close':group[-1]['close'],
                    'high':max(b['high'] for b in group),'low':min(b['low'] for b in group),
                    'volume':sum(b['volume'] for b in group),'vwap':group[-1].get('vwap')})
    return out

def ema(values, n):
    out=[None]*len(values)
    if len(values)<n:return out
    x=sum(values[:n])/n;out[n-1]=x; alpha=2/(n+1)
    for i in range(n,len(values)):
        x+=alpha*(values[i]-x);out[i]=x
    return out

def wilder(values, n):
    out=[None]*len(values)
    if len(values)<n:return out
    x=sum(values[:n])/n;out[n-1]=x
    for i in range(n,len(values)):
        x=(x*(n-1)+values[i])/n;out[i]=x
    return out

def indicators(bars):
    if not bars:return {'ready':False,'bars':0},[]
    c=[b['close'] for b in bars]; e9=ema(c,9);e21=ema(c,21);e12=ema(c,12);e26=ema(c,26)
    m=[a-b if a is not None and b is not None else None for a,b in zip(e12,e26)]
    mvalid=[x for x in m if x is not None];ms=ema(mvalid,9)
    changes=[c[i]-c[i-1] for i in range(1,len(c))]
    gains=wilder([max(0,x) for x in changes],14);losses=wilder([max(0,-x) for x in changes],14)
    rsi=None
    if gains and gains[-1] is not None:
        g,l=gains[-1],losses[-1];rsi=50 if g==l==0 else 100 if l==0 else 100-100/(1+g/l)
    tr=[];plus=[];minus=[]
    for a,b in zip(bars,bars[1:]):
        tr.append(max(b['high']-b['low'],abs(b['high']-a['close']),abs(b['low']-a['close'])))
        up=b['high']-a['high'];down=a['low']-b['low']
        plus.append(up if up>down and up>0 else 0);minus.append(down if down>up and down>0 else 0)
    atr=wilder(tr,14);p=wilder(plus,14);n=wilder(minus,14);dx=[];pdi=mdi=None
    for t,a,b in zip(atr,p,n):
        if t is not None:
            pdi=100*a/t if t else 0;mdi=100*b/t if t else 0
            dx.append(100*abs(pdi-mdi)/(pdi+mdi) if pdi+mdi else 0)
    adx=wilder(dx,14)
    rows=[]
    for i,b in enumerate(bars):rows.append({**b,'ema9':e9[i],'ema21':e21[i]})
    result={'ready':len(bars)>=200,'bars':len(bars),'ema9':e9[-1],'ema21':e21[-1],
            'sma50':sum(c[-50:])/50 if len(c)>=50 else None,'rsi14':rsi,
            'macd12_26':m[-1],'macd_signal9':ms[-1] if ms else None,
            'macd_histogram':mvalid[-1]-ms[-1] if ms and ms[-1] is not None else None,
            'atr14':atr[-1] if atr else None,'adx14':adx[-1] if adx else None,'plus_di14':pdi,'minus_di14':mdi,
            'volume_ratio20':bars[-1]['volume']/(sum(b['volume'] for b in bars[-21:-1])/20)
                if len(bars)>=21 and sum(b['volume'] for b in bars[-21:-1])>0 else None}
    return result,rows

def context(history, current, received, now):
    day=datetime.fromtimestamp(now,ET).date().isoformat()
    live=[{**b,'end':b['ts']+60,'received':received,'complete':b['ts']+60<=received,'period':'RTH'} for b in current]
    live=asof(live,now); frames={};levels={}
    for label,size in [('M1',1),('M5',5),('M15',15)]:
        old=asof(history.get(label,[]),now)
        # Current-day higher frames come exclusively from received complete M1 observations.
        old=[b for b in old if datetime.fromtimestamp(b['ts'],ET).date().isoformat()!=day]
        merged={b['ts']:b for b in old}
        merged.update({b['ts']:b for b in (live if size==1 else aggregate(live,size))})
        series=sorted(merged.values(),key=lambda b:b['ts'])[-500:]
        stats,decorated=indicators(series)
        gaps=[]
        for a,b in zip(series,series[1:]):
            if datetime.fromtimestamp(a['ts'],ET).date()==datetime.fromtimestamp(b['ts'],ET).date() and b['ts']-a['ts']!=size*60:
                gaps.append([a['end'],b['ts']])
        frames[label]={'indicators':stats,'bars':decorated[-90:],'gaps':gaps[-20:]}
    for b in live[-20:]:
        for kind in ('low','high'):
            levels[f"M1:{int(b['ts'])}:{kind}"]={'price':b[kind],'known_at':b['received'],'bar_start':b['ts'],'kind':kind}
    if live:
        for kind in ('low','high'):
            levels['session:'+kind]={'price':(min if kind=='low' else max)(b[kind] for b in live),
                                    'known_at':received,'bar_start':live[-1]['ts'],'kind':kind}
    pre=asof(history.get('PRE',[]),now)
    pre=[b for b in pre if datetime.fromtimestamp(b['ts'],ET).date().isoformat()==day]
    prior=asof(history.get('M1',[]),now)
    prior=[b for b in prior if datetime.fromtimestamp(b['ts'],ET).date().isoformat()<day]
    prior_day=datetime.fromtimestamp(prior[-1]['ts'],ET).date() if prior else None
    prior=[b for b in prior if datetime.fromtimestamp(b['ts'],ET).date()==prior_day]
    return {'frames':frames,'levels':levels,'premarket':{'available':bool(pre),'bars':pre[-60:],
            'high':max((b['high'] for b in pre),default=None),'low':min((b['low'] for b in pre),default=None)},
            'prior_session':{'available':bool(prior),'high':max((b['high'] for b in prior),default=None),
            'low':min((b['low'] for b in prior),default=None),'close':prior[-1]['close'] if prior else None},
            'ready':all(f['indicators']['ready'] and not f['gaps'] for f in frames.values()),
            'asof':now,'last_completed':live[-1]['ts'] if live else None,
            'history_note':'RTH indicators across sessions; VWAP separately resets each session. Missing features remain null.'}
