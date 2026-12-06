"""Spawn-isolated inference with a bounded queue and a parent-enforced timeout."""
import multiprocessing as mp
import queue
import time
from functools import partial
from v11_ai_limits import PROCESS_SECONDS

def _run(inbox,outbox,key,model,root=None,max_requests=5000):
    from v11_ai_client import infer
    while True:
        packet=inbox.get()
        if packet is None:return
        if root is None:raise RuntimeError('API budget root required')
        outbox.put(infer(packet,key,model,budget_root=root,max_requests=max_requests))

class Worker:
    def __init__(self,key,model,target=_run,root=None,max_requests=5000):
        self.key=key;self.model=model;self.ctx=mp.get_context('spawn');self.process=None
        self.target=partial(target,root=root,max_requests=max_requests) if target is _run else target
        self.active=None;self.started=0;self.blocked_until=0;self.held=False;self.transport_failures=0;self._start()
    def _start(self):
        self.inbox=self.ctx.Queue(maxsize=1);self.outbox=self.ctx.Queue(maxsize=1)
        self.process=self.ctx.Process(target=self.target,args=(self.inbox,self.outbox,self.key,self.model),daemon=True)
        self.process.start()
    def submit(self,packet):
        if self.active or time.monotonic()<self.blocked_until:return False
        if not self.process.is_alive():self.close();self._start()
        self.inbox.put_nowait(packet);self.active=packet['snapshot_id'];self.held=any(l.get('position') for l in packet.get('lanes',{}).values());self.started=time.monotonic();return True
    def poll(self):
        if not self.active:return None
        try:result=self.outbox.get_nowait()
        except queue.Empty:
            if self.process.is_alive() and time.monotonic()-self.started<PROCESS_SECONDS:return None
            result={'ok':False,'snapshot_id':self.active,'error':'Model process timeout or crash','backoff':10,'retryable_transport':True}
            self.close();self._start()
        self.active=None
        if result['ok']:self.transport_failures=0
        else:
            retryable=bool(result.get('retryable_transport')) and result.get('http_status')!=429
            self.transport_failures=self.transport_failures+1 if retryable else 0
            delay=(.25 if self.transport_failures<=2 else 2.0 if self.transport_failures<=4 else 10.0) if self.held and retryable else max(60.1 if result.get('http_status')==429 else 0, result.get('backoff',10))
            self.blocked_until=time.monotonic()+delay
            result['scheduled_backoff']=delay
        result['transport_failure_streak']=self.transport_failures
        return result
    def close(self):
        if self.process:
            if self.process.is_alive():self.process.terminate()
            self.process.join(timeout=.1)
        for q in (getattr(self,'inbox',None),getattr(self,'outbox',None)):
            if q:
                q.cancel_join_thread();q.close()
        self.process=None
