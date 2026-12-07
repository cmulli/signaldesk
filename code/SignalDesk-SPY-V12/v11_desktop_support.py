"""Local desktop coordination; contains no broker credentials or trading calls."""
import hashlib
import json
import socket
import time
from pathlib import Path
from v11_storage import read_bytes_shared


def identity(root):
    return hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()[:24]


def port_busy(port):
    with socket.socket() as sock:
        try:
            sock.bind(('127.0.0.1', port))
            return False
        except OSError:
            return True


def read_snapshot(root):
    try:
        return json.loads(read_bytes_shared(Path(root)/'webull_v12_data'/'desk.json'))
    except (OSError, ValueError):
        return {}


def safe_to_stop(state, now, inflight=()):
    if state.get('review') or state.get('execution_alert') or inflight:
        return False
    if any(l.get('position') or l.get('pending') for l in state.get('lanes', {}).values()):
        return False
    b = state.get('broker', {})
    for op in ('positions', 'open_orders'):
        if not b.get(op+'_at') or not 0 <= now-b[op+'_at'] <= 10 or b.get(op+'_error'):
            return False
    return b.get('positions') == {} and b.get('open_orders') == []
