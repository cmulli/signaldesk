"""Bounded retries for local Windows sharing conflicts; no credential logging."""
import json
import os
from pathlib import Path
import threading
import time
import uuid

_APPEND_LOCK = threading.Lock()

# OneDrive or a reader can lock desk.json for several seconds (WinError 5).
# Keep a short default for appends; atomic replace uses a longer budget.
REPLACE_ATTEMPTS = 30
REPLACE_SLEEP_CAP = 0.75

def retry_permission(action, attempts=9, cap=0.2):
    for attempt in range(attempts):
        try:
            return action()
        except PermissionError:
            if attempt + 1 == attempts:
                raise
            time.sleep(min(.02 * 2 ** attempt, cap))

def read_bytes_shared(path):
    """A Windows reader must allow replacement of the file it has open."""
    path = Path(path)
    if os.name != 'nt':
        return path.read_bytes()
    import ctypes
    from ctypes import wintypes
    import msvcrt
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                       wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    # GENERIC_READ; SHARE_READ | SHARE_WRITE | SHARE_DELETE; OPEN_EXISTING.
    handle = create(str(path), 0x80000000, 7, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        error = ctypes.WinError(ctypes.get_last_error())
        error.filename = str(path)
        raise error
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        close(handle)
        raise
    with os.fdopen(fd, 'rb') as f:
        return f.read()

def atomic_json(path, value, attempts=None, cap=None):
    path = Path(path)
    body = json.dumps(value, allow_nan=False).encode('utf-8')
    tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    if attempts is None:
        attempts = REPLACE_ATTEMPTS
    if cap is None:
        cap = REPLACE_SLEEP_CAP
    try:
        def write_durable():
            with tmp.open('wb') as handle:
                handle.write(body); handle.flush(); os.fsync(handle.fileno())
        retry_permission(write_durable, attempts, cap=cap)
        # Keep the old complete file until replacement succeeds.
        retry_permission(lambda: os.replace(tmp, path), attempts, cap=cap)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass  # Never mask the original failure with a cleanup error.

def append_json(path, value):
    body = json.dumps(value, allow_nan=False) + '\n'
    with _APPEND_LOCK:
        # Retry opening, not appending: a partial write must not be duplicated.
        f = retry_permission(lambda: Path(path).open('a', encoding='utf-8'))
        with f:
            f.write(body)

def diagnostic(exc):
    """Only type, error codes, known local filenames and code locations."""
    known = {'state.json', 'desk.json', '.env', '.env.tmp'}
    fields = [type(exc).__name__]
    for label in ('errno', 'winerror'):
        value = getattr(exc, label, None)
        if isinstance(value, int):
            fields.append(label + '=' + str(value))
    for label in ('filename', 'filename2'):
        value = getattr(exc, label, None)
        if not isinstance(value, (str, bytes)):
            continue
        name = os.fsdecode(value).replace('\\', '/').rsplit('/', 1)[-1]
        if name in known or name.startswith(('desk.json.', 'state.json.')) or (
                name.startswith('events-') and name.endswith('.jsonl')):
            fields.append(label + '=' + name)
    tb = exc.__traceback__
    while tb:
        name = Path(tb.tb_frame.f_code.co_filename).name
        if name in {'SPY_TRADER.py', 'SPY_DESK.py', 'storage.py', 'engine.py', 'paper_credentials.py','SPY_V11_TRADER.py','SPY_V11_DESK.py','v11_storage.py','v11_engine.py','v11_broker.py','v11_indicators.py','v11_rules.py','v112_checkpoints.py','v112_diagnostics.py'}:
            fields.append(name + ':' + str(tb.tb_lineno))
        tb = tb.tb_next
    return ' | '.join(fields)
