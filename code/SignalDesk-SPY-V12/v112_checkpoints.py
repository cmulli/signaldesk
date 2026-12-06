"""Immutable, checksummed trading checkpoints. state.json is a compatibility mirror.

Each durable commit uses a NEW destination; a reader locking the old state.json
cannot prevent it. Never roll back to an older generation when the newest is
corrupt/unreadable. This is not a cure for a full or unwritable storage device.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid
from v11_storage import atomic_json, read_bytes_shared, retry_permission, diagnostic

NAME=re.compile(r'^checkpoint-(\d{20})\.json$')
def encoded(value):return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf-8')

class CheckpointStore:
    def __init__(self,data):
        self.data=Path(data);self.directory=self.data/'checkpoints'
        self.generation=0;self.loaded=False;self.lock=threading.RLock()
        self.mirror_due=0.;self.mirror_error='';self.last_commit=0.;self.retained=[]

    def load(self):
        with self.lock:
            files=sorted((p for p in self.directory.glob('checkpoint-*.json') if NAME.fullmatch(p.name)),key=lambda p:p.name)
            self.retained=files
            mirror=self.data/'state.json'
            if not files and (self.directory/'checkpoint-mode.json').exists():
                raise ValueError('Authoritative checkpoints missing; refusing stale mirror fallback.')
            if files:
                newest=files[-1]
                packet=json.loads(retry_permission(lambda:read_bytes_shared(newest)))
                seq=int(NAME.fullmatch(newest.name).group(1))
                if packet.get('format')!=1 or packet.get('generation')!=seq or type(packet.get('state')) is not dict:
                    raise ValueError('Newest trading checkpoint has invalid identity; restore/reconcile before starting.')
                if hashlib.sha256(encoded(packet['state'])).hexdigest()!=packet.get('sha256'):
                    raise ValueError('Newest trading checkpoint checksum failed; no stale fallback is allowed.')
                state=packet['state'];self.generation=seq
                # A known newer mirror must never be silently replaced by older state.
                if mirror.exists():
                    try:mirrored=json.loads(read_bytes_shared(mirror))
                    except (OSError,ValueError):mirrored={}
                    if mirrored.get('_checkpoint_generation',0)>seq:
                        raise ValueError('Newer recovery checkpoint missing; reconcile before starting.')
            elif mirror.exists():
                state=json.loads(retry_permission(lambda:read_bytes_shared(mirror)))
                if state.get('_checkpoint_generation',0):
                    raise ValueError('Recovery checkpoints missing; refusing legacy-state rollback.')
            else:state=None
            self.loaded=True
            return state

    def commit(self,state):
        with self.lock:
            if not self.loaded:raise RuntimeError('Load trading checkpoints before writing.')
            self.directory.mkdir(parents=True,exist_ok=True)
            marker=self.directory/'checkpoint-mode.json'
            if not marker.exists():
                with marker.open('xb') as f:
                    f.write(b'{"format":1,"authoritative":"versioned-checkpoints"}');f.flush();os.fsync(f.fileno())
            seq=self.generation+1
            payload=json.loads(encoded(state)) # detach caller's mutable object
            payload.pop('_checkpoint_generation',None)
            body=encoded({'format':1,'generation':seq,'sha256':hashlib.sha256(encoded(payload)).hexdigest(),'state':payload})
            final=self.directory/f'checkpoint-{seq:020d}.json'
            tmp=self.directory/('pending-'+uuid.uuid4().hex+'.tmp')
            if final.exists():raise ValueError('Checkpoint generation collision; no overwrite permitted.')
            try:
                with tmp.open('xb') as f:
                    f.write(body);f.flush();os.fsync(f.fileno())
                retry_permission(lambda:os.rename(tmp,final))
            finally:
                try:tmp.unlink(missing_ok=True)
                except OSError:pass
            # No mutation can be dispatched before this commit returns.
            self.generation=seq;self.last_commit=time.time();self.retained.append(final)
            if len(self.retained)>24:
                keep=self.retained[-8:];older=self.retained[:-8];failed=[]
                for path in older:
                    try:path.unlink(missing_ok=True)
                    except OSError:failed.append(path)
                self.retained=failed+keep
            # Mirror I/O is never the source of trading durability. Throttle it,
            # especially when Windows is denying replacement of this old file.
            now=time.monotonic()
            if now>=self.mirror_due:
                self.mirror_due=now+30
                try:
                    atomic_json(self.data/'state.json',{**payload,'_checkpoint_generation':seq},attempts=1)
                    self.mirror_error=''
                except OSError as exc:self.mirror_error=diagnostic(exc)
            return seq

    def status(self):
        return {'generation':self.generation,'last_commit':self.last_commit,
                'mode':'durable versioned checkpoints','mirror_warning':self.mirror_error}
