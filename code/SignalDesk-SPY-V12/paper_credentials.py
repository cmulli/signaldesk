"""Local paper credentials only; no shell expansion or external dependencies."""
import getpass
import json
import os
from pathlib import Path

NAMES = ('WEBULL_PAPER_APP_KEY', 'WEBULL_PAPER_APP_SECRET')

def read_keys(path):
    values = {}
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        name, sep, value = line.partition('=')
        if name.strip() not in NAMES or not sep:
            continue
        value = value.strip()
        if value.startswith('"'):
            value = json.loads(value)
        elif len(value) >= 2 and value[0] == value[-1] == "'":
            value = value[1:-1]
        if not isinstance(value, str) or not value.strip() or any(c in value for c in '\r\n\x00'):
            raise ValueError('Invalid paper credentials')
        values[name.strip()] = value.strip()
    if any(not values.get(name) for name in NAMES):
        raise ValueError('Missing paper credentials')
    return tuple(values[name] for name in NAMES)

def ensure_local_keys(root):
    """One-time local migration; never print values or import strategy state."""
    root = Path(root)
    target = root / '.env'
    if target.exists():
        read_keys(target)
        return True
    # Known prior installation, then separately named V2 installations.
    sources = [root.parent / name / '.env' for name in
               ('SignalDesk-SPY-V11.2','SignalDesk-SPY-V11.1','SignalDesk-SPY-V11', 'SignalDesk-SPY-V10', 'SignalDesk-SPY-V9', 'SignalDesk-SPY-V8', 'SignalDesk-SPY-V7', 'SignalDesk-SPY-V6', 'SignalDesk-SPY-V5', 'SignalDesk-SPY-V4', 'SignalDesk-SPY-V3', 'SignalDesk-SPY-V2', 'SPY-V2', 'SPY-V1')]
    for source in sources:
        if not source.is_file():
            continue
        keys = read_keys(source)
        body = '# SignalDesk SPY PAPER credentials - keep private\n'
        body += ''.join(name+'='+json.dumps(value)+'\n' for name,value in zip(NAMES,keys))
        # Exclusive creation preserves any V11 credentials already saved.
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.write(body); f.flush(); os.fsync(f.fileno())
        except Exception:
            target.unlink(missing_ok=True)
            raise
        print('Copied saved PAPER credentials from ' + source.parent.name + ' into V11.')
        return True
    return False

def load_keys(root):
    ensure_local_keys(root)
    path = root / '.env'
    if path.exists():
        try:
            keys = read_keys(path)
        except Exception:
            print('Could not read .env. Run Save-Paper-Keys.cmd to replace it.')
            raise ValueError('Invalid local credential file') from None
        print('Loaded paper credentials from local .env.')
        return keys
    print('Paste PAPER keys. Hidden input is normal.')
    return (getpass.getpass('Paper App Key: ').strip(),
            getpass.getpass('Paper App Secret: ').strip())

def save_keys(root):
    print('Save PAPER credentials locally. Input stays hidden.')
    print('The .env file contains readable secrets. Do not upload or share it.')
    keys = (getpass.getpass('Paper App Key: ').strip(),
            getpass.getpass('Paper App Secret: ').strip())
    if any(not v or any(c in v for c in '\r\n\x00') for v in keys):
        raise ValueError('Empty or invalid input; existing .env was not changed')
    target = root / '.env'
    temporary = root / '.env.tmp'
    body = '# SignalDesk SPY paper credentials - keep private\n'
    body += ''.join(name + '=' + json.dumps(value) + '\n' for name, value in zip(NAMES, keys))
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(body)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    print('Saved .env. Start-SPY-V11.cmd will now load these keys automatically.')

if __name__ == '__main__':
    try:
        save_keys(Path(__file__).resolve().parent)
    except KeyboardInterrupt:
        print('\nCancelled.')
    except Exception:
        print('Could not save credentials. Check input and folder write permissions.')
        raise SystemExit(1)
