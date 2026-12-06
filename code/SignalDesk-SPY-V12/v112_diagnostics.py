"""Sanitized startup/fatal diagnostics and export selection; never raw SDK text."""
import json
import re
import time
from pathlib import Path
from v11_storage import atomic_json, diagnostic, read_bytes_shared

def write_failure(data,exc,phase):
    row={'time':time.time(),'phase':phase,'error_type':type(exc).__name__,'diagnostic':diagnostic(exc)}
    try:atomic_json(Path(data)/'runtime-diagnostic.json',row,attempts=1)
    except OSError:pass
    return row

def desktop_diagnostics(data):
    path=Path(data)/'desktop-SPY_V11_TRADER.log'
    if not path.exists():return ''
    text=read_bytes_shared(path).decode('utf-8',errors='replace')
    result=[]
    for line in text.splitlines()[-1000:]:
        prefix=next((p for p in ('Trader stopped:','Final state save failed:','Stream cleanup:') if line.startswith(p)),None)
        if prefix:
            # Extract only typed errors/codes and app source locations. Do not
            # export arbitrary exception messages, paths, tokens or SDK headers.
            parts=re.findall(r'\b(?:[A-Za-z]+Error|errno=\d+|winerror=\d+|(?:SPY_V11_TRADER|v11_storage|v112_checkpoints)\.py:\d+)\b',line)
            result.append(prefix+' '+' | '.join(parts))
    return '\n'.join(result[-30:])+'\n' if result else 'No sanitized trader failure lines found.\n'

def child_state(child,started,now,snapshot,installation):
    if child is None:return ''
    code=child.poll()
    if code is not None:
        return ('Trader process stopped normally. Check broker state before starting.' if code==0 else
                f'Trader process exited with code {code}. Export logs for the failure details; it is not starting.')
    stamp=snapshot.get('now',0)
    if snapshot.get('installation')==installation and started<=stamp<=now and now-stamp<6:return ''
    if now-started>=20:return 'Trader process is alive but no fresh heartbeat arrived. Export logs; do not start a second trader.'
    return 'Starting V11.3. Waiting for fresh account and market data.'
