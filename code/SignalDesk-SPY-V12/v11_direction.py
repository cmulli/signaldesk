"""Directional confirmation uses only observed stream ticks; no candle hindsight."""
import math

def directional_hold(setup, distance, source, now):
    if not all(math.isfinite(x) for x in (distance,source,now)):
        setup.pop('direction_previous',None);setup['confirm']=0
        return False,'Invalid direction sample'
    previous=setup.get('direction_previous')
    if previous and (now-previous['time']>3 or source<previous['source']):
        previous=None;setup['confirm']=0
    if previous and source==previous['source']:
        return False,'Waiting for a new SPY tick'
    setup['direction_previous']={'distance':distance,'source':source,'time':now}
    if not .05-1e-9<=distance<=.20+1e-9:
        setup['confirm']=0
        return False,'Waiting for fresh directional crossing into 0.05–0.20 band'
    if not setup.get('confirm'):
        if not previous or previous['distance']>=.05-1e-9:
            return False,'Return toward level required before a new directional crossing'
        setup['confirm']=now;setup['confirm_source']=source;setup['direction_cross_time']=now
        return False,'Fresh directional crossing; holding for 3 seconds'
    if now-setup['confirm']<3 or source<=setup['confirm_source']:
        return False,'Fresh directional crossing; holding for 3 seconds'
    return True,'Fresh directional crossing and 3-second hold confirmed'

def reentry_ready(trades, lane, pattern):
    closed=[t for t in trades if t.get('lane')==lane and t.get('exit_time')]
    if not closed:return True
    latest=max(closed,key=lambda t:t['exit_time'])
    if 'premium target' not in latest.get('reason',''):return True
    # A bar that began before closure is not fresh post-exit structure.
    return pattern.get('last_bar',0)>latest['exit_time']
