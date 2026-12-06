"""Pure research detector: no broker, account, engine or order-dispatch access.

Parameters are predefined for comparison, not selected by maximizing P/L.
Confirmations are structural observations, never hypothetical fills.
"""
from v11_rules import trusted_spy
from datetime import datetime
from v11_rules import ET, fresh
from v11_indicators import continuation_pattern, current_structure_bars
from v11_continuation import advance_setup


def wider_pullback(bars):
    return continuation_pattern(bars,high_allowance=.10)


def momentum_pattern(bars):
    if len(bars)<5:
        return None
    b=bars[-5:]
    if any(y['ts']-x['ts']!=60 for x,y in zip(b,b[1:])):
        return None
    if datetime.fromtimestamp(b[0]['ts'],ET).hour*60+datetime.fromtimestamp(b[0]['ts'],ET).minute < 585:
        return None
    net=b[-1]['close']-b[0]['open'];sign=1 if net>0 else -1
    travel=abs(b[0]['close']-b[0]['open'])+sum(abs(y['close']-x['close']) for x,y in zip(b,b[1:]))
    if abs(net)<.60 or not travel or abs(net)/travel<.80:
        return None
    if sum(sign*(x['close']-x['open'])>0 for x in b)<4:
        return None
    if any(x.get('vwap') is None or sign*(x['close']-x['vwap'])<=0 for x in b):
        return None
    high=max(x['high'] for x in b);low=min(x['low'] for x in b)
    if high<=low or (high-b[-1]['close'] if sign==1 else b[-1]['close']-low)>.25*(high-low):
        return None
    level=high if sign==1 else low
    stop=(min(x['low'] for x in b[-3:])-.05 if sign==1 else max(x['high'] for x in b[-3:])+.05)
    if not .10 <= sign*(level-stop) <= .80:
        return None
    side='CALL' if sign==1 else 'PUT'
    return {'id':side+':momentum:'+str(int(b[-1]['ts'])),'side':side,'level':level,'stop_spy':stop,
            'pullback_start':b[0]['ts'],'last_bar':b[-1]['ts'],'expires_at':b[-1]['ts']+180,
            'confirm':0,'confirm_source':0,'trend_boundary':stop}


class TrendResearch:
    def __init__(self, variant):
        if variant not in ('baseline','wider_pullback','momentum'):
            raise ValueError('Unknown research variant')
        self.variant=variant;self.setup=None;self.retired=[];self.after=0;self.day=None

    def step(self,now,spy,bars,received,healthy_since):
        dt=datetime.fromtimestamp(now,ET);minute=dt.hour*60+dt.minute
        if self.day!=dt.date():
            self.setup=None;self.retired=[];self.after=0;self.day=dt.date()
        if not (dt.weekday()<5 and 590<=minute<900 and fresh(spy,now,3)
                and trusted_spy(spy) and spy['ask']-spy['bid']<=.10+1e-9
                and healthy_since and now-healthy_since>=60
                and current_structure_bars(bars,received,now)):
            self.setup=None;return None
        if self.variant=='momentum':
            seed=momentum_pattern(bars)
            if not seed or seed['id'] in self.retired:
                self.setup=None;return None
            if not self.setup or self.setup['id']!=seed['id']:
                self.setup=seed
        else:
            detector=continuation_pattern if self.variant=='baseline' else wider_pullback
            self.setup,_,_=advance_setup(self.setup,bars,now,self.retired,seed_detector=detector)
        p=self.setup
        if not p:return None
        if p['pullback_start']<=self.after:
            self.retired.append(p['id']);self.setup=None;return None
        sign=1 if p['side']=='CALL' else -1;mid=(spy['bid']+spy['ask'])/2
        distance=sign*(mid-p['level'])
        if (now>=p['expires_at'] or sign*(mid-p['trend_boundary'])<=0
                or distance>.20+1e-9 or sign*(mid-bars[-1]['vwap'])<=0):
            self.retired.append(p['id']);self.setup=None;return None
        if distance<.05-1e-9:
            p['confirm']=0;return None
        if not p['confirm']:
            p['confirm']=now;p['confirm_source']=spy['ts']
        if now-p['confirm']<3 or spy['ts']<=p['confirm_source']:
            return None
        result={'variant':self.variant,'pattern':dict(p),'spy_mid':mid,
                'note':'Research only; ignores occupancy/cash; no order or assumed fill'}
        self.retired.append(p['id']);self.after=now;self.setup=None
        return result
