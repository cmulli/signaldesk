"""Bounded feed reconnect policy; never relaxes quote health gates."""
from datetime import datetime
from v11_rules import ET
class StreamWatch:
    def __init__(self):self.started=0;self.last_attempt=0;self.attempts=0;self.last_seen=0
    def should_reconnect(self,now,last_receipt):
        if not self.started:self.started=now
        if last_receipt>self.last_seen:self.last_seen=last_receipt;self.attempts=0
        dt=datetime.fromtimestamp(now,ET);minute=dt.hour*60+dt.minute
        if dt.weekday()>=5 or not 420<=minute<960:return False
        if now-max(self.started,last_receipt)<45 or now-self.last_attempt<60 or self.attempts>=3:return False
        self.last_attempt=now;self.attempts+=1;return True
