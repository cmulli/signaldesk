"""SignalDesk V12 process control: start / stop / restart / status / supervise.

Non-interactive (no admin, no UAC). `start` launches a detached supervisor that
survives the calling shell closing. The supervisor runs the desk and the trader,
restarts the trader after a crash (at most 3 times in 30 minutes), and exits
when the trader exits cleanly (stop request, stop-when-flat, dry run finished).

2026-11-25: the supervisor also runs the Ollama guard (v12_ollama_guard.Guard) that proves the
local model replies, restarts/re-warms Ollama if it stops, and writes ollama-health.json.

Single instance: lock port 18782 (supervisor), 18781 (trader), 8780 (desk).
Stopping never closes positions; Webull keeps the broker emergency stops.
On (re)start the trader reconciles positions/open orders from Webull and
verifies each saved emergency stop before managing again.
"""
import json, os, socket, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'webull_v12_data'
LOCK_PORT, TRADER_PORT, DESK_PORT = 18782, 18781, 8780
PIDFILE = DATA / 'supervisor.json'
CONSOLE = DATA / 'console.log'             # supervisor's own one-line status messages (single writer)
CHILD_LOG = DATA / 'trader-console.log'    # trader + desk printed output (V12.1: separate file, no overwrites)
SUPERVISOR_LOG = DATA / 'supervisor-stderr.log'  # supervisor crash tracebacks, if any
STOP_FILE = DATA / 'stop-now.request'
MAX_RESTARTS, RESTART_WINDOW = 3, 1800
WIN = os.name == 'nt'


def port_busy(port):
    with socket.socket() as s:
        try:
            s.bind(('127.0.0.1', port)); return False
        except OSError:
            return True


def python_exe():
    exe = Path(sys.executable)
    if WIN and exe.name.lower() == 'python.exe' and (exe.parent / 'pythonw.exe').exists():
        return str(exe)  # keep python.exe; DETACHED_PROCESS gives it no console
    return str(exe)


def read_pidfile():
    try:
        return json.loads(PIDFILE.read_text())
    except (OSError, ValueError):
        return {}


def console(msg):
    DATA.mkdir(exist_ok=True)
    line = time.strftime('%Y-%m-%d %H:%M:%S ') + msg
    try:
        if CONSOLE.exists() and CONSOLE.stat().st_size > 2_000_000:
            os.replace(CONSOLE, CONSOLE.with_suffix('.log.1'))
        with open(CONSOLE, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except OSError:
        pass


def kill_tree(pid):
    if not pid:
        return
    if WIN:
        subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'], capture_output=True)
    else:
        try:
            os.killpg(os.getpgid(pid), 15)
        except (OSError, ProcessLookupError):
            pass


def spawn(args, log_handle, detached=False, env=None):
    kw = dict(cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=log_handle, stderr=subprocess.STDOUT)
    if env is not None:
        kw['env'] = env
    if WIN:
        # V12.1 watchdog fix: never DETACHED_PROCESS. A detached venv python.exe makes the
        # real interpreter allocate a NEW, VISIBLE console (opened in Windows Terminal);
        # closing that window (or Windows Terminal closing) killed the supervisor while the
        # trader/desk, which have hidden consoles, kept running. CREATE_NO_WINDOW gives a
        # hidden console that no one can close.
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        if detached:
            try:
                return subprocess.Popen(args, creationflags=flags | 0x01000000, close_fds=True, **kw)  # BREAKAWAY_FROM_JOB
            except OSError:
                pass
        return subprocess.Popen(args, creationflags=flags, close_fds=True, **kw)
    return subprocess.Popen(args, start_new_session=True, **kw)


def supervisor_python():
    """(exe, env) for the supervisor. On Windows a venv python.exe is only a small
    redirector that starts the real interpreter inside a kill-on-close job, so the
    supervisor died whenever that redirector process was ended. Start the real
    interpreter directly with the same venv (what the redirector itself does)."""
    exe = Path(sys.executable)
    base = getattr(sys, '_base_executable', None)
    if WIN and base and Path(base).exists() and Path(base).resolve() != exe.resolve() and (exe.parent.parent / 'pyvenv.cfg').exists():
        env = dict(os.environ); env['__PYVENV_LAUNCHER__'] = str(exe)
        return str(base), env
    return str(exe), None


# ---------------------------------------------------------------- commands
def status(verbose=True):
    sup, trader, desk = port_busy(LOCK_PORT), port_busy(TRADER_PORT), port_busy(DESK_PORT)
    info = {'supervisor_running': sup, 'trader_running': trader, 'desk_running': desk, **read_pidfile()}
    try:
        h = json.loads((DATA / 'health.json').read_text())
        info['health_age_seconds'] = round(time.time() - h.get('time', 0), 1)
        info['health'] = h
    except (OSError, ValueError):
        info['health'] = None
    if verbose:
        h = info['health'] or {}
        st = h.get('stream') or {}
        ai = h.get('ai') or {}
        print('Supervisor: %s   Trader: %s   Desk(127.0.0.1:8780): %s' % (
            'RUNNING' if sup else 'stopped', 'RUNNING' if trader else 'stopped', 'RUNNING' if desk else 'stopped'))
        if h:
            print('health.json: %s (age %ss)  dry_run=%s' % (h.get('time_et'), info.get('health_age_seconds'), h.get('dry_run')))
            print('Stream: %s  feed=%s  last data age=%s  restarts=%s' % (
                st.get('status'), st.get('feed'), st.get('last_data_age'), st.get('restarts')))
            print('SPY: %s' % h.get('spy'))
            print('AI: %s | calls today %s | spend today $%s' % (ai.get('status'), ai.get('calls_today'), ai.get('spend_today_dollars')))
            print('Local AI live: ollama_up=%s | last checked %s | last real reply %s (%s)' % (
                ai.get('ollama_up'), ai.get('ollama_checked_et'), ai.get('last_real_reply_et'), ai.get('ollama_error') or 'ok'))
            print('Positions: %s' % (h.get('positions') or 'none'))
            print('Daily lock: %s' % ((h.get('day_lock') or {}).get('text') or 'n/a'))
            print('Emergency stops: %s' % (h.get('emergency_stops') or 'none'))
            print('Last error: %s' % h.get('last_error'))
    return info


def start(extra):
    DATA.mkdir(exist_ok=True)
    if port_busy(LOCK_PORT) or port_busy(TRADER_PORT):
        print('V12 is already running (use Restart-SPY-V12.cmd to restart).'); return 0
    if port_busy(DESK_PORT):
        print('Port 8780 is busy: another SignalDesk desk (V11.3?) is running. Close it first.'); return 1
    check = subprocess.run([python_exe(), 'SPY_V12_TRADER.py', '--check'], cwd=str(ROOT), capture_output=True, text=True)
    if check.returncode:
        print(check.stdout.strip() or 'Startup check failed.'); return 1
    STOP_FILE.unlink(missing_ok=True)
    log = open(SUPERVISOR_LOG, 'a', encoding='utf-8')
    sup_exe, sup_env = supervisor_python()
    p = spawn([sup_exe, str(ROOT / 'v12_control.py'), 'supervise', *extra], log, detached=True, env=sup_env)
    for _ in range(100):
        time.sleep(.2)
        if port_busy(LOCK_PORT) and port_busy(TRADER_PORT):
            print('V12 started (supervisor pid %s). Desk: http://127.0.0.1:8780' % p.pid); return 0
        if p.poll() is not None:
            break
    print('V12 did not confirm startup; see webull_v12_data\\console.log, trader-console.log and errors.log'); return 1


def stop(timeout=40):
    if not (port_busy(LOCK_PORT) or port_busy(TRADER_PORT) or port_busy(DESK_PORT)):
        print('V12 is not running.'); STOP_FILE.unlink(missing_ok=True); return 0
    DATA.mkdir(exist_ok=True)
    STOP_FILE.write_text(str(time.time()))
    end = time.time() + timeout
    while time.time() < end:
        if not (port_busy(LOCK_PORT) or port_busy(TRADER_PORT) or port_busy(DESK_PORT)):
            print('V12 stopped. Open positions (if any) remain at Webull with their emergency stops.')
            return 0
        time.sleep(.5)
    info = read_pidfile()
    for k in ('trader_pid', 'desk_pid', 'supervisor_pid'):
        kill_tree(info.get(k))
    time.sleep(2)
    busy = [p for p in (LOCK_PORT, TRADER_PORT, DESK_PORT) if port_busy(p)]
    print('V12 force-stopped.' if not busy else 'WARNING: ports still busy: %s' % busy)
    return 0 if not busy else 1


def supervise(extra):
    lock = socket.socket(); lock.bind(('127.0.0.1', LOCK_PORT)); lock.listen(1)
    py = python_exe()
    if WIN:
        try:   # ignore Ctrl+C / Ctrl+Break sent to this hidden console's process group
            import ctypes, signal
            ctypes.windll.kernel32.SetConsoleCtrlHandler(None, True)
            signal.signal(signal.SIGBREAK, signal.SIG_IGN)
        except Exception:
            pass
    try:
        if CHILD_LOG.exists() and CHILD_LOG.stat().st_size > 5_000_000:
            os.replace(CHILD_LOG, CHILD_LOG.with_suffix('.log.1'))
    except OSError:
        pass
    log = open(CHILD_LOG, 'a', encoding='utf-8', buffering=1)
    console('supervisor start pid=%d exe=%s args=%s' % (os.getpid(), Path(sys.executable).name, extra))
    desk = trader = None; crashes = []; info = {'supervisor_pid': os.getpid(), 'started_at': time.time(), 'args': extra}
    guard = None
    try:   # 2026-11-25 HNI-17: prove local AI answers; restart + re-warm Ollama if it goes down
        from v12_ollama_guard import Guard
        guard = Guard(say=console); guard.start()
    except Exception as exc:
        console('ollama guard not started: %s' % type(exc).__name__)

    def save():
        info.update(trader_pid=trader.pid if trader else None, desk_pid=desk.pid if desk else None,
                    restarts_last_30min=len(crashes), updated_at=time.time())
        tmp = PIDFILE.with_suffix('.tmp'); tmp.write_text(json.dumps(info)); os.replace(tmp, PIDFILE)
    try:
        while True:
            if STOP_FILE.exists() and trader is None:
                break
            if desk is None or desk.poll() is not None:
                if desk is not None:
                    console('desk exited code=%s; restarting' % desk.returncode)
                desk = spawn([py, 'SPY_V12_DESK.py'], log); save()
            if trader is None:
                trader = spawn([py, 'SPY_V12_TRADER.py', *extra], log); save()
                console('trader start pid=%d' % trader.pid)
            code = trader.poll()
            if code is not None:
                console('trader exited code=%s' % code)
                trader = None; save()
                if code == 0 or STOP_FILE.exists():
                    break
                now = time.time()
                crashes = [t for t in crashes if now - t < RESTART_WINDOW] + [now]
                if len(crashes) > MAX_RESTARTS:
                    console('watchdog: %d crashes in 30 min; giving up (check errors.log)' % len(crashes))
                    break
                time.sleep(min(60, 10 * len(crashes)))
                continue
            if STOP_FILE.exists():
                # trader sees stop-now.request and exits cleanly; wait up to 25 s then kill
                deadline = time.time() + 25
                while trader.poll() is None and time.time() < deadline:
                    time.sleep(.5)
                if trader.poll() is None:
                    console('trader did not stop in 25 s; killing'); kill_tree(trader.pid)
                trader = None; save()
                break
            time.sleep(1)
    finally:
        if guard is not None:
            guard.stop.set()
        for p in (trader, desk):
            if p is not None and p.poll() is None:
                kill_tree(p.pid)
        console('supervisor exit')
        STOP_FILE.unlink(missing_ok=True)
        info.update(stopped_at=time.time(), trader_pid=None, desk_pid=None)
        try:
            PIDFILE.write_text(json.dumps(info))
        except OSError:
            pass


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'status'
    extra = sys.argv[2:]
    if cmd == 'start':
        raise SystemExit(start(extra))
    if cmd == 'stop':
        raise SystemExit(stop())
    if cmd == 'restart':
        stop(); time.sleep(2); raise SystemExit(start(extra))
    if cmd == 'supervise':
        supervise(extra); raise SystemExit(0)
    if cmd == 'status':
        status(); raise SystemExit(0)
    print('usage: v12_control.py start|stop|restart|status [--dry-run --seconds N]'); raise SystemExit(2)
