"""Local AI liveness guard (2026-11-25, HNI-17).

Why: on 2026-11-25 Ollama was down from 07:44 to 10:18 ET (its auto-updater closed it at
07:44:50 and never relaunched it; a competing `ollama serve` also held port 11434), so every
gate-passed entry failed "Local AI unavailable (URLError): no entry" while health still said
"AI ready" (config only).

This module proves the local model actually answers:
  * tags_ok()     - /api/tags answers and lists qwen3:4b-instruct
  * live_reply()  - a real tiny /api/chat call that must return non-empty text
  * ensure()      - start Ollama if needed, wait until it answers, warm the model (keep_alive 8h)
  * Guard         - supervisor thread: checks every 30 s, live reply every 5 min, restarts and
                    re-warms Ollama if it goes down, writes webull_v12_data/ollama-health.json
Never touches trading rules, orders, keys or the AI provider settings. Only network target is
the local Ollama URL from v12_ai_provider.
"""
import json, os, subprocess, threading, time, urllib.request
from datetime import datetime
from pathlib import Path
from v12_ai_provider import OLLAMA_URL, LOCAL_MODEL

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'webull_v12_data'
STATUS_FILE = DATA / 'ollama-health.json'
KEEP_ALIVE = '8h'
NUM_CTX = 3072            # same context as the desk's decision calls -> no model reload on first decision
CHECK_SECONDS = 30
LIVE_SECONDS = 300
STALE_SECONDS = 150       # status older than this is reported as unknown (guard not running)
RESTART_GAP = 120
WIN = os.name == 'nt'


def _et(ts):
    try:
        from v11_rules import ET
        return datetime.fromtimestamp(ts, ET).strftime('%Y-%m-%d %H:%M:%S ET')
    except Exception:
        return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts))


def tags_ok(timeout=3.0, url=None):
    """(answers, model_listed, error_name)."""
    try:
        with urllib.request.urlopen((url or OLLAMA_URL) + '/api/tags', timeout=timeout) as r:
            body = json.loads(r.read().decode('utf-8', 'replace') or '{}')
        names = [m.get('name') or m.get('model') or '' for m in body.get('models') or []]
        return True, any(n == LOCAL_MODEL or n.split(':latest')[0] == LOCAL_MODEL for n in names), ''
    except Exception as ex:
        return False, False, type(ex).__name__


def live_reply(timeout=60.0, url=None, prompt='Reply with exactly one word: READY'):
    """A real model call. Returns (text, latency_seconds). Raises if no reply text."""
    body = {'model': LOCAL_MODEL, 'stream': False, 'think': False, 'keep_alive': KEEP_ALIVE,
            'options': {'temperature': 0, 'num_ctx': NUM_CTX, 'num_predict': 8},
            'messages': [{'role': 'user', 'content': prompt}]}
    req = urllib.request.Request((url or OLLAMA_URL) + '/api/chat', data=json.dumps(body).encode(),
                                 headers={'Content-Type': 'application/json'})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        res = json.loads(r.read().decode('utf-8', 'replace') or '{}')
    text = ((res.get('message') or {}).get('content') or '').strip()
    if not text:
        raise ValueError('empty model reply')
    return text[:80], round(time.time() - t0, 2)


def _proc_running(image):
    if not WIN:
        return False
    try:
        out = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq ' + image, '/NH'], capture_output=True,
                             text=True, timeout=10, creationflags=0x08000000).stdout
        return image.lower() in out.lower()
    except Exception:
        return False


def installer_running():
    return _proc_running('OllamaSetup.exe')


def _exe_paths():
    base = Path(os.environ.get('LOCALAPPDATA', '')) / 'Programs' / 'Ollama'
    return base / 'ollama app.exe', base / 'ollama.exe'


APP_GRACE = 90            # seconds to let a running Ollama tray app bring its own server back before we start one
_APP_WAIT = {'since': None}
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000


def hidden_spawn_args():
    """(creationflags_list, startupinfo) for a fully hidden, detached child on Windows (no console, no window)."""
    base = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    si = None
    if WIN:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0            # SW_HIDE
    return [base | CREATE_BREAKAWAY_FROM_JOB, base], si


def launch():
    """Start the Ollama server HIDDEN (2026-11-26: the owner does not want an Ollama window): `ollama.exe serve`
    with CREATE_NO_WINDOW + SW_HIDE, detached so it outlives the caller. The tray app owns port 11434 when it
    is running, so while it runs we first wait APP_GRACE seconds for it to bring its server back instead of
    competing for the port; only then (or when the app is not running) do we start `ollama serve`. We never
    start the visible tray app. Returns a label."""
    app, exe = _exe_paths()
    now = time.time()
    if _proc_running('ollama app.exe'):
        if _APP_WAIT['since'] is None or now - _APP_WAIT['since'] > 600:
            _APP_WAIT['since'] = now
        if now - _APP_WAIT['since'] < APP_GRACE:
            return 'waiting for tray app'
    _APP_WAIT['since'] = None
    if not exe.exists():
        return 'not installed'
    args = [str(exe), 'serve']
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
              cwd=str(exe.parent))
    if WIN:
        flags_list, si = hidden_spawn_args()
        for flags in flags_list:   # try BREAKAWAY_FROM_JOB first
            try:
                subprocess.Popen(args, creationflags=flags, startupinfo=si, **kw)
                return Path(args[0]).name + ' serve (hidden)'
            except OSError:
                continue
        return 'launch failed'
    try:
        subprocess.Popen(args, start_new_session=True, **kw)
        return Path(args[0]).name + ' serve'
    except OSError:
        return 'launch failed'

def ensure(wait=120, warm_timeout=240, say=print, url=None, _launch=None, _sleep=time.sleep):
    """Make Ollama answer and the model reply. Never raises. Returns a status dict."""
    start = time.time()
    up, listed, err = tags_ok(url=url)
    started = ''
    if not up:
        if installer_running():
            say('Local AI: Ollama is installing an update; waiting for it...')
        else:
            started = (_launch or launch)()
            say('Local AI: Ollama was not answering; started %s.' % started)
        deadline = time.time() + wait
        while time.time() < deadline:
            _sleep(2)
            up, listed, err = tags_ok(url=url)
            if up:
                break
    if not up and str(started).startswith('waiting for tray app'):   # tray app did not bring the server back: start it hidden ourselves
        _APP_WAIT['since'] = time.time() - APP_GRACE - 1
        started = (_launch or launch)()
        say('Local AI: tray app did not recover Ollama; started %s.' % started)
        deadline = time.time() + 60
        while time.time() < deadline:
            _sleep(2)
            up, listed, err = tags_ok(url=url)
            if up:
                break
    st = {'ollama_up': False, 'answers': up, 'model_listed': listed, 'model': LOCAL_MODEL, 'started': started,
          'checked_at': time.time(), 'last_reply_at': None, 'reply': '', 'latency': None, 'error': err}
    if not up:
        st['error'] = st['error'] or 'no answer'
        say('Local AI: Ollama NOT answering after %ds (%s). Entries stay blocked until it answers.'
            % (int(time.time() - start), st['error']))
        return st
    if not listed:
        st['error'] = 'model %s not listed by /api/tags' % LOCAL_MODEL
        say('Local AI: Ollama answers but %s is NOT installed (run: ollama pull %s).' % (LOCAL_MODEL, LOCAL_MODEL))
        return st
    try:
        text, lat = live_reply(timeout=warm_timeout, url=url)
        st.update(ollama_up=True, last_reply_at=time.time(), reply=text, latency=lat, error='')
        say('Local AI: %s answered "%s" in %.1fs (warm, keep_alive %s).' % (LOCAL_MODEL, text, lat, KEEP_ALIVE))
    except Exception as ex:
        st['error'] = 'live call failed: ' + type(ex).__name__
        say('Local AI: Ollama answers but the live model call FAILED (%s).' % type(ex).__name__)
    st['checked_at'] = time.time()
    return st


def write_status(st, path=None):
    path = Path(path or STATUS_FILE)
    try:
        path.parent.mkdir(exist_ok=True)
        st = dict(st)
        st['checked_et'] = _et(st['checked_at']) if st.get('checked_at') else None
        st['last_reply_et'] = _et(st['last_reply_at']) if st.get('last_reply_at') else None
        st['down_since_et'] = _et(st['down_since']) if st.get('down_since') else None
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(st))
        os.replace(tmp, path)
    except OSError:
        pass


_CACHE = {'at': 0.0, 'value': None}


def read_status(now=None, path=None, cache_seconds=3.0):
    """Status for health.json / dashboard. ollama_up is True only if the guard recently proved a reply;
    None means unknown (guard not running or status stale)."""
    now = time.time() if now is None else now
    if path is None and _CACHE['value'] is not None and now - _CACHE['at'] < cache_seconds:
        return dict(_CACHE['value'])
    try:
        st = json.loads(Path(path or STATUS_FILE).read_text())
    except (OSError, ValueError):
        st = {}
    checked = st.get('checked_at')
    fresh = bool(checked) and now - checked <= STALE_SECONDS
    out = {'ollama_up': (bool(st.get('ollama_up')) if fresh else None),
           'last_checked_at': checked, 'last_checked_et': st.get('checked_et'),
           'last_reply_at': st.get('last_reply_at'), 'last_reply_et': st.get('last_reply_et'),
           'last_reply': st.get('reply') or '', 'last_latency': st.get('latency'),
           'model_listed': st.get('model_listed'), 'down_since': st.get('down_since'),
           'down_since_et': st.get('down_since_et'), 'restarts': st.get('restarts', 0),
           'error': st.get('error') or ('' if fresh else ('guard status stale' if checked else 'guard not running')),
           'status_fresh': fresh}
    if path is None:
        _CACHE.update(at=now, value=out)
    return out


class Guard:
    """Supervisor-side watchdog thread."""

    def __init__(self, say=None, path=None, url=None, _launch=None, clock=time.time):
        self.say = say or (lambda m: None)
        self.path, self.url, self._launch, self.clock = path, url, _launch, clock
        self.stop = threading.Event()
        self.st = {'ollama_up': False, 'checked_at': None, 'last_reply_at': None, 'restarts': 0,
                   'down_since': None, 'model_listed': False, 'error': 'starting'}
        self.last_live = 0.0
        self.last_restart = 0.0
        self.misses = 0

    def check_once(self):
        now = self.clock()
        up, listed, err = tags_ok(url=self.url)
        self.st.update(checked_at=now, answers=up, model_listed=listed)
        if up and listed:
            self.misses = 0
            if not self.st.get('ollama_up') or now - self.last_live >= LIVE_SECONDS:
                self.last_live = now
                try:
                    text, lat = live_reply(timeout=240 if not self.st.get('ollama_up') else 60, url=self.url)
                    if not self.st.get('ollama_up'):
                        self.say('ollama guard: live reply OK ("%s", %.1fs)' % (text, lat))
                    self.st.update(ollama_up=True, last_reply_at=self.clock(), reply=text, latency=lat,
                                   error='', down_since=None)
                except Exception as ex:
                    self._down(now, 'live call failed: ' + type(ex).__name__)
        else:
            self._down(now, err or ('model %s not listed' % LOCAL_MODEL if up else 'no answer'))
            self.misses += 1
            if (not up and self.misses >= 2 and now - self.last_restart >= RESTART_GAP):
                self.last_restart = now
                if installer_running():
                    self.say('ollama guard: Ollama down while an Ollama update installs; waiting')
                else:
                    how = (self._launch or launch)()
                    self.st['restarts'] = self.st.get('restarts', 0) + 1
                    self.say('ollama guard: Ollama down (%s); restarted %s' % (self.st['error'], how))
        self.st['checked_at'] = self.clock()
        write_status(self.st, self.path)
        return dict(self.st)

    def _down(self, now, why):
        if self.st.get('ollama_up') or self.st.get('down_since') is None:
            self.say('ollama guard: local AI DOWN (%s)' % why)
            self.st['down_since'] = self.st.get('down_since') or now
        self.st.update(ollama_up=False, error=why)

    def run(self):
        while not self.stop.is_set():
            try:
                self.check_once()
            except Exception as ex:   # never kill the supervisor
                self.say('ollama guard error: %s' % type(ex).__name__)
            self.stop.wait(CHECK_SECONDS)

    def start(self):
        t = threading.Thread(target=self.run, name='ollama-guard', daemon=True)
        t.start()
        return t


if __name__ == '__main__':
    import sys
    st = ensure()
    write_status({**st, 'restarts': 0, 'down_since': None if st['ollama_up'] else time.time()})
    sys.exit(0 if st['ollama_up'] else 1)
