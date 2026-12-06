"""Disk readiness before launch and at final BUY transmission; no file deletion."""
import shutil
import time
from pathlib import Path
from v11_storage import atomic_json

class StorageError(RuntimeError):pass

MIN_FREE = 512*1024*1024

def inspect(directory, now=None):
    now=time.time() if now is None else now
    try:
        free=shutil.disk_usage(directory).free
        ok=free>=MIN_FREE
        return {'checked_at':now,'free_bytes':free,'minimum_bytes':MIN_FREE,'entry_allowed':ok,
                'reason':'' if ok else 'Low disk space: free at least 512 MiB on the SignalDesk drive'}
    except OSError:
        return {'checked_at':now,'free_bytes':None,'minimum_bytes':MIN_FREE,'entry_allowed':False,
                'reason':'Cannot check free disk space on the SignalDesk drive'}

def startup_check(directory):
    path=Path(directory)
    status=inspect(path)
    if not status['entry_allowed']:raise StorageError(status['reason'])
    probe=path/'storage-write-check.json'
    try:atomic_json(probe,{'checked_at':status['checked_at']})
    except OSError as exc:raise StorageError('SignalDesk cannot durably write to its data folder; check disk space and permissions') from exc
    finally:probe.unlink(missing_ok=True)
    return status

def entry_problem(state,now):
    status=state.get('storage_health')
    # Legacy/offline engine fixtures have no filesystem. The runtime always sets it.
    if status is None:return ''
    if not status.get('entry_allowed'):return status.get('reason') or 'Storage unavailable'
    if not 0<=now-status.get('checked_at',0)<=5:return 'Storage health check expired'
    return ''
