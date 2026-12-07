"""Completed-bar observations, not hindsight labels or an executable strategy.
Thresholds are provisional PAPER descriptors. A score is not a win probability.
"""
import math

def describe(context):
    result={}
    for label,frame in context.get('frames',{}).items():
        bars=frame.get('bars',[])[-16:];rows=bars[-11:]
        if len(rows)<11:
            result[label]={'state':'insufficient_complete_bars'};continue
        closes=[float(b['close']) for b in rows]
        travel=sum(abs(b-a) for a,b in zip(closes,closes[1:]))
        signed=(closes[-1]-closes[0])/travel if travel else 0.
        overlaps=[]
        for a,b in zip(rows,rows[1:]):
            width=max(a['high'],b['high'])-min(a['low'],b['low'])
            overlaps.append(max(0,min(a['high'],b['high'])-max(a['low'],b['low']))/width if width else 1.)
        failed=0
        for i in range(5,len(bars)):
            b=bars[i];prior=bars[i-5:i];hi=max(x['high'] for x in prior);lo=min(x['low'] for x in prior)
            failed+=int(b['high']>hi and b['close']<=hi)+int(b['low']<lo and b['close']>=lo)
        overlap=sum(overlaps)/len(overlaps)
        state='range_evidence' if abs(signed)<.35 and overlap>=.45 else 'directional_evidence' if abs(signed)>=.65 and overlap<.45 else 'mixed_evidence'
        result[label]={'state':state,'signed_efficiency_10':round(signed,4),'mean_range_overlap_10':round(overlap,4),
                       'failed_breaks_last_11_vs_prior_5':failed,'net_change_10':round(closes[-1]-closes[0],4),
                       'last_completed_start':rows[-1]['ts']}
    signs=[1 if x.get('signed_efficiency_10',0)>.2 else -1 if x.get('signed_efficiency_10',0)<-.2 else 0 for x in result.values()]
    return {'frames':result,'timeframes_disagree':1 in signs and -1 in signs,
            'meaning':'Local observations from completed bars; candidate chop evidence, not a trading veto or model decision.'}

def lane_evidence(lane,quote,spy,now):
    p=lane.get('position')
    if not p:return {'position_state':'flat','meaning':'Assess fresh entry or WAIT; no open position to manage.'}
    sign=1 if p['side']=='CALL' else -1
    bid=quote.get('bid') if quote else None
    valid=bid is not None and 0<=now-quote.get('ts',0)<=3 and 0<=now-quote.get('received',0)<=3 and quote.get('delay')==0
    mid=(spy['bid']+spy['ask'])/2 if spy else None
    entry=p.get('entry',0);peak=p.get('peak_bid',entry)
    return {'position_state':'held','position_id':p['buy_id'],'side':p['side'],
            'current_bid_gain_percent':round((bid/entry-1)*100,3) if valid and entry else None,
            'observed_peak_gain_percent':round((peak/entry-1)*100,3) if entry else None,
            'giveback_from_observed_peak_percent_of_entry':round((peak-bid)/entry*100,3) if valid and entry else None,
            'spy_distance_to_stop':round(sign*(mid-p['stop_spy']),4) if mid is not None else None,
            'previous_review_reason':p.get('ai_reason',''),'review_capture':p.get('ai_review_at'),
            'held_seconds':max(0,now-p.get('time',now)),'option_evidence_fresh':valid}

def event_key(spy,context):
    if not spy:return None
    mid=(spy['bid']+spy['ask'])/2
    return {'mid':mid,'bar':context.get('frames',{}).get('M1',{}).get('bars',[{}])[-1].get('ts') if context.get('frames',{}).get('M1',{}).get('bars') else None}

def event_reason(previous,current):
    if not previous or not current:return None
    if current['bar']!=previous['bar']:return 'New completed M1 bar'
    if abs(current['mid']-previous['mid'])>=.15:return 'SPY moved at least $0.15 since prior snapshot'
    return None
