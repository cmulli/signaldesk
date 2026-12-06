"""Observed snapshot freshness; no signal detector or entry confirmation."""
from v11_ai_features import digest

def chart_key(context):
    def clean(value):
        if isinstance(value, dict):
            return {k:clean(v) for k,v in value.items() if k not in ('received','known_at','asof')}
        if isinstance(value,list): return [clean(x) for x in value]
        return value
    return digest(clean(context))

class Observation:
    """Observed feed path only. Missing ticks are not invented or backfilled."""
    def __init__(self, now, spy):
        self.last_source=spy['ts']; self.last_seen=now
        self.low=self.high=(spy['bid']+spy['ask'])/2
        self.invalid=''

    def update(self, now, spy, good):
        if not good or now-self.last_seen>3:
            self.invalid='SPY health/gap interrupted AI inference';return False
        ts=spy['ts']
        if ts<self.last_source:
            self.invalid='SPY source time moved backwards';return False
        if ts==self.last_source:return False
        if ts-self.last_source>3:
            self.invalid='SPY source gap interrupted AI inference';return False
        self.last_source=ts;self.last_seen=now
        mid=(spy['bid']+spy['ask'])/2
        self.low=min(self.low,mid);self.high=max(self.high,mid)
        return True
