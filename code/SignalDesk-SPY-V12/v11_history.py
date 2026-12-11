"""Append-only account observations. Every plotted/hovered value was observed."""
import calendar,json,math
from datetime import date,datetime,timedelta
from pathlib import Path
from v11_rules import ET
from v11_storage import append_json,read_bytes_shared

_PAPER_ACCOUNT='<WEBULL_ACCOUNT_LAST4>'
_PAPER_ACCOUNTS=(_PAPER_ACCOUNT,'<PRE_RESET_ACCOUNT_LAST4>')  # 2026-11-29: account reset; keep pre-reset history visible

def observation(s,now,installation):
    b=s.get('broker',{});a=b.get('balance',{});g=s.get('account_guard',{})
    t=b.get('balance_at',0)
    if not t or not 0<=now-t<=30 or b.get('balance_error') or not math.isfinite(a.get('equity',float('nan'))):return None
    start=g.get('start_equity');flow=sum(r['amount'] for r in g.get('cash_adjustments',[]) if r['time']<=t)
    pl=a['equity']-start-g.get('adjustments',0) if start else None
    return {'time':t,'day':datetime.fromtimestamp(t,ET).date().isoformat(),'equity':a['equity'],
            'day_pl':pl,'day_percent':100*pl/start if pl is not None else None,'start_equity':start,
            'flows':flow,'mode':'WEBULL PAPER','account':_PAPER_ACCOUNT,'installation':installation,
            'source':'Webull equity; daily return adjusted for recorded cash movements'}

class Recorder:
    def __init__(self,root):self.root=Path(root);self.last=0
    def record(self,s,now,installation):
        p=observation(s,now,installation)
        if not p or p['time']<=self.last:return
        self.root.mkdir(parents=True,exist_ok=True)
        append_json(self.root/('equity-'+p['day']+'.jsonl'),p);self.last=p['time']

def start_date(period,now):
    d=datetime.fromtimestamp(now,ET).date()
    if period=='1D':return d
    if period=='1W':return d-timedelta(days=6)
    if period=='YTD':return d.replace(month=1,day=1)
    months={'1M':1,'6M':6,'1Y':12}.get(period)
    if months is None:raise ValueError('Unknown history range')
    m=d.year*12+d.month-1-months;y,m=divmod(m,12);m+=1
    return d.replace(year=y,month=m,day=min(d.day,calendar.monthrange(y,m)[1]))

def reduce_points(points,limit=1800):
    if len(points)<=limit:return points
    # Keep endpoints and every bucket's actual low/high; never average returns.
    width=max(1,math.ceil(len(points)/(limit//4)))
    kept={0,len(points)-1}
    for i in range(0,len(points),width):
        ids=range(i,min(len(points),i+width))
        kept.update((i,min(len(points)-1,i+width-1),min(ids,key=lambda j:points[j]['equity']),max(ids,key=lambda j:points[j]['equity'])))
    return [points[i] for i in sorted(kept)]

def daily_closes(points):
    last={}
    for p in points:last[p['day']]=p
    return [last[d] for d in sorted(last)]

def last_value_reduce(points,limit=480):
    if len(points)<=limit:return points
    t0,t1=points[0]['time'],points[-1]['time'];span=max(1e-6,t1-t0);buckets={}
    for p in points:
        i=min(limit-1,int((p['time']-t0)/span*limit));buckets[i]=p
    kept=[points[0]]
    for i in sorted(buckets):
        p=buckets[i]
        if p is not kept[-1]:kept.append(p)
    if kept[-1] is not points[-1]:kept.append(points[-1])
    return kept

def _minutes(ts):
    d=datetime.fromtimestamp(ts,ET);return d.hour*60+d.minute

def trim_intraday(points):
    if len(points)<=2:return points
    first_change,last_change=0,len(points)-1
    for i in range(1,len(points)):
        if points[i]['equity']!=points[0]['equity']:first_change=i-1;break
    for i in range(len(points)-2,-1,-1):
        if points[i]['equity']!=points[-1]['equity']:last_change=i+1;break
    rth_start=next((i for i,p in enumerate(points) if _minutes(p['time'])>=9*60+30),None)
    rth_end=next((i for i in range(len(points)-1,-1,-1) if _minutes(points[i]['time'])<=16*60),None)
    flat=points[0]['equity']==points[-1]['equity'] and first_change==0 and last_change==len(points)-1
    if flat:
        if rth_start is not None and rth_end is not None and rth_end>rth_start:return points[rth_start:rth_end+1]
        return points
    start=min(i for i in (rth_start,first_change) if i is not None)
    end=max(i for i in (rth_end,last_change) if i is not None)
    if end<=start:return points
    return points[start:end+1]

def chart_points(points,period):
    days=daily_closes(points)
    if period!='1D' and len(days)>1:return days,'day'
    return last_value_reduce(trim_intraday(points)),'intraday'

def _accepted(r,now,installation):
    return (r.get('installation')==installation and r.get('mode')=='WEBULL PAPER' and r.get('account') in _PAPER_ACCOUNTS
            and r.get('time',0)<=now and math.isfinite(r.get('equity',float('nan'))))

def _iter_points(root,start,end,now,installation):
    for p in sorted(Path(root).glob('equity-*.jsonl')):
        if not start<=p.stem[7:]<=end:continue
        for line in read_bytes_shared(p).splitlines():
            try:r=json.loads(line)
            except (ValueError,UnicodeDecodeError):continue # concurrent final partial line
            if _accepted(r,now,installation):yield r

def load(root,period,now,installation):
    start=start_date(period,now).isoformat();end=datetime.fromtimestamp(now,ET).date().isoformat();points=list(_iter_points(root,start,end,now,installation))
    points.sort(key=lambda p:p['time'])
    if not points:return {'period':period,'points':[],'observations':0,'source':'No account history recorded in this range'}
    first,last=points[0],points[-1]
    base=first['start_equity'] if period=='1D' and first.get('start_equity') else first['equity']
    pl=last['equity']-base-(last.get('flows',0)-first.get('flows',0))
    if period=='1D' and last.get('day_pl') is not None:
        pl=last['day_pl'];base=last.get('start_equity') or base
    plotted,grain=chart_points(points,period)
    return {'period':period,'points':plotted,'observations':len(points),'start':first['time'],'end':last['time'],
            'start_equity':base,'end_equity':last['equity'],'change':pl,'percent':100*pl/base if base else None,
            'grain':grain,'source':'Recorded Webull equity; external cash adjustments excluded.'}

def _day_pl(rec):
    if rec is None:return None
    pl=rec.get('day_pl')
    if pl is not None and math.isfinite(pl):return pl
    start=rec.get('start_equity')
    equity=rec.get('equity')
    if start is not None and equity is not None and math.isfinite(start) and math.isfinite(equity):
        return equity-start-(rec.get('flows') or 0)
    return 0.0

def month_calendar(root,year,month,now,installation):
    """Sunday-Saturday month grid of observed Webull day P/L. Does not invent amounts."""
    if not (1<=month<=12) or not (2000<=year<=2100):raise ValueError('Invalid month')
    today=datetime.fromtimestamp(now,ET).date()
    first=date(year,month,1);last_n=calendar.monthrange(year,month)[1]
    closes={}
    for rec in _iter_points(root,first.isoformat(),date(year,month,last_n).isoformat(),now,installation):
        closes[rec['day']]=rec
    leading=(first.weekday()+1)%7
    cells=[{'kind':'pad','day':None,'date':None,'weekday':i,'pl':None,'is_today':False} for i in range(leading)]
    for d in range(1,last_n+1):
        dt=date(year,month,d);iso=dt.isoformat();weekend=dt.weekday()>=5
        is_today=dt==today;is_future=dt>today;rec=closes.get(iso);pl=None
        if is_future:
            kind='future'
        elif weekend:
            kind='weekend'
        elif is_today:
            kind='today';pl=_day_pl(rec)
        else:
            pl=_day_pl(rec) if rec is not None else 0.0
            kind='up' if pl>0 else 'down' if pl<0 else 'flat'
        cells.append({'kind':kind,'day':d,'date':iso,'weekday':(dt.weekday()+1)%7,'pl':pl,'is_today':is_today})
    while len(cells)%7:
        cells.append({'kind':'pad','day':None,'date':None,'weekday':len(cells)%7,'pl':None,'is_today':False})
    weeks=[cells[i:i+7] for i in range(0,len(cells),7)]
    total=sum(c['pl'] for c in cells if c.get('pl') is not None and c['kind'] not in ('pad','weekend','future'))
    return {'year':year,'month':month,'label':f'{year:04d}-{month:02d}','today':today.isoformat(),'total':total,
            'weeks':weeks,'source':'Recorded Webull day P/L from the desk equity history; today uses the live account summary.'}
