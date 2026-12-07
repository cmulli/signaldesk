"""Windows desktop launcher for V11 bounded entries and shared paper cash.
Child trader/desk processes outlive this UI. No automatic crash restart.
"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import tkinter as tk
from tkinter import messagebox,simpledialog
from datetime import datetime
from v11_rules import ET
from v11_monitor import health
import webbrowser
import uuid
from urllib.request import urlopen
from v11_desktop_support import identity, port_busy, read_snapshot
from v11_storage import atomic_json
from v113_storage_health import startup_check

ROOT = Path(__file__).resolve().parent
DATA = ROOT/'webull_v113_data'
DATA.mkdir(exist_ok=True)
URL = 'http://127.0.0.1:8780'


from v112_diagnostics import child_state

def python_exe():
    p = Path(sys.executable)
    return str(p.with_name('python.exe')) if p.name.lower() == 'pythonw.exe' else str(p)


def spawn(script, *args):
    log = (DATA/('desktop-'+script.replace('.py','')+'.log')).open('a', encoding='utf-8')
    try:
        return subprocess.Popen([python_exe(), str(ROOT/script), *args], cwd=ROOT,
            stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
            start_new_session=os.name != 'nt')
    finally:
        log.close()


def own_desk():
    try:
        with urlopen(URL+'/identity', timeout=1) as response:
            data = json.load(response)
        return data.get('version') == 'SPY V11.3' and data.get('installation') == identity(ROOT)
    except Exception:
        return False


def check_prerequisites():
    startup_check(DATA)
    from paper_credentials import ensure_local_keys
    from webull.core.client import ApiClient
    from webull.trade.trade_client import TradeClient
    from webull.data.data_client import DataClient
    from webull.data.data_streaming_client import DataStreamingClient
    if not ensure_local_keys(ROOT):
        raise RuntimeError('Run Save-Paper-Keys.cmd once to save your PAPER credentials.')


class App:
    def __init__(self, window):
        self.window = window
        window.title('SignalDesk SPY V11.3 · PAPER')
        window.geometry('760x560');window.minsize(650,500);window.configure(bg='#07110e')
        try: window.iconbitmap(str(ROOT/'app-icon.ico'))
        except tk.TclError: pass
        tk.Label(window,text='SignalDesk SPY',font=('Segoe UI',24,'bold'),fg='#8defb8',bg='#07110e').pack(pady=(24,4))
        tk.Label(window,text='AI PAPER · dynamic exits · 5% flat entry lock · local protection',fg='#b8cec1',bg='#07110e').pack()
        self.label=tk.Label(window,text='Checking local trader…',font=('Segoe UI',11),wraplength=590,justify='left',fg='#e2f1e9',bg='#102018',padx=15,pady=15)
        self.label.pack(fill='x',padx=24,pady=20)
        frame=tk.Frame(window,bg='#07110e');frame.pack()
        for title,command in [('Start trader + desk',self.start),('Open dashboard',lambda:webbrowser.open(URL)),('Export logs',self.export),('Stop when flat',self.stop_flat)]:
            tk.Button(frame,text=title,command=command,padx=12,pady=9).pack(side='left',padx=3)
        extras=tk.Frame(window,bg='#07110e');extras.pack(pady=8)
        for title,cmd in [('Configure AI',lambda:spawn('Configure-AI.pyw')),('Confirm day start',self.baseline),('Record cash adjustment',self.cash_adjustment),('Health report',lambda:webbrowser.open(URL+'/health'))]:
            tk.Button(extras,text=title,command=cmd,padx=9,pady=7).pack(side='left',padx=3)
        self.auto=tk.BooleanVar(value=self.startup_path().exists())
        tk.Checkbutton(window,text='Start trader and desk when I sign into Windows',variable=self.auto,command=self.set_autostart,fg='#e2f1e9',bg='#07110e',selectcolor='#102018',activebackground='#07110e',activeforeground='#e2f1e9').pack(pady=17)
        tk.Label(window,text='Closing this window or the dashboard keeps the trader running.\nConfigure AI using the new V11.3 paid connection test. Keep the PC awake while trading.\nStop when flat blocks new entries and waits for broker-confirmed closure.',fg='#b8cec1',bg='#07110e',justify='center').pack()
        self.children=[];self.message='';self.last_start=0;self.trader_child=None;self.trader_started=0
        if '--autostart' in sys.argv:window.after(200,lambda:self.start(automatic=True))
        window.after(1000,self.poll)

    def startup_path(self):
        return Path(os.environ.get('APPDATA',str(ROOT)))/'Microsoft/Windows/Start Menu/Programs/Startup/SignalDesk SPY V11.3.lnk'

    def start(self, automatic=False):
        if time.time()-self.last_start < 5:
            return
        self.last_start=time.time()
        try:
            if port_busy(18781):
                if own_desk():
                    snap=read_snapshot(ROOT)
                    if snap.get('installation')==identity(ROOT) and 0<=time.time()-snap.get('now',0)<6:
                        self.message='V11.3 is already running. No second trader was started.'
                        if not automatic: webbrowser.open(URL)
                        return
                raise RuntimeError('An SPY trader is already running or recovering. Check its existing window/dashboard; V11.3 will not start a second trader.')
            if port_busy(8780) and not own_desk():
                raise RuntimeError('Port 8780 belongs to another desk. Close the old desk after its trader is safely stopped.')
            check_prerequisites()
            if not automatic:
                (DATA/'stop-when-flat.request').unlink(missing_ok=True)
            if not own_desk():
                self.children.append(spawn('SPY_V11_DESK.py'))
            self.trader_started=time.time()
            self.trader_child=spawn('SPY_V11_TRADER.py')
            self.children.append(self.trader_child)
            self.message='Starting V11.3. Waiting for fresh account and market data.'
            if '--autostart' not in sys.argv:
                self.window.after(1800,lambda:webbrowser.open(URL))
        except Exception as exc:
            self.message=str(exc) if isinstance(exc,RuntimeError) else ('Startup failed: '+type(exc).__name__+'. See desktop logs in webull_v113_data. Check Python/Webull installation and saved PAPER keys.')
            if not automatic: messagebox.showerror('SignalDesk startup',self.message)

    def stop_flat(self):
        atomic_json(DATA/'stop-when-flat.request', {'requested_at':time.time()})
        self.message='Stop requested. New entries will pause; exits and reconciliation continue until flat.'

    def export(self):
        child=spawn('Export-SPY-V11-Logs.py','--no-prompt')
        def finish():
            if child.poll() is None:
                self.window.after(250,finish);return
            if child.returncode:
                messagebox.showerror('Export','Export failed. See the desktop export log.');return
            files=sorted(ROOT.glob('SPY-V11.3-Logs-*.zip'),key=lambda p:p.stat().st_mtime)
            messagebox.showinfo('Export complete','Upload this ZIP in chat:\n'+str(files[-1]) if files else 'No export file found.')
            if os.name=='nt': os.startfile(str(ROOT))
        self.window.after(250,finish)

    def set_autostart(self):
        try:
            if os.name != 'nt':raise RuntimeError('Windows sign-in startup is available on Windows only.')
            action='EnableStartup' if self.auto.get() else 'DisableStartup'
            subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(ROOT/'Install-V11.ps1'),'-Action',action],check=True,creationflags=subprocess.CREATE_NO_WINDOW)
        except Exception:
            self.auto.set(self.startup_path().exists());messagebox.showerror('Windows startup','Could not update the sign-in shortcut. Existing setting was preserved.')

    def account_action(self,kind):
        title='Day-start Webull equity' if kind=='baseline' else 'External cash movement'
        prompt=('Enter the actual Webull equity at the start of this New York trading day. This is used only when no baseline was captured.' if kind=='baseline' else 'Enter a deposit as positive or withdrawal as negative. Do not enter trading profits/losses. This records an adjustment; it never changes Webull or clears a profit lock.')
        amount=simpledialog.askfloat(title,prompt,parent=self.window)
        if amount is None:return
        atomic_json(DATA/'account-action.request',{'id':uuid.uuid4().hex,'type':kind,'amount':amount,'day':datetime.now(ET).date().isoformat(),'requested_at':time.time()})
        self.message='Account instruction queued; trader requires a fresh flat account before accepting it.'
    def baseline(self):self.account_action('baseline')
    def cash_adjustment(self):self.account_action('cash_adjustment')
    def poll(self):
        s=read_snapshot(ROOT);now=time.time();a=s.get('account_summary',{});h=health(s,now)
        child_note=child_state(self.trader_child,self.trader_started,now,s,identity(ROOT))
        if child_note:self.message=child_note
        child_exited=self.trader_child is not None and self.trader_child.poll() is not None
        if s and not child_exited and 0<=now-s.get('now',0)<6:
            pl=a.get('day_pl');pct=a.get('day_percent');equity=s.get('broker',{}).get('balance',{}).get('equity')
            val=lambda n:'—' if n is None else f'${n:,.2f}'
            text=f"Trader connected · {s.get('status','')}\nWebull equity {val(equity)} · Today {val(pl)} ({'—' if pct is None else f'{pct:.2f}%'})\n"+(s.get('account_action_result') or h['note'])
        else:text='Trader heartbeat missing or stale. Check Webull if positions/orders remain.\n'+self.message
        self.label.config(text=text,fg='#ffa3a3' if h['alerts'] else '#e2f1e9')
        # Independent UI heartbeat alarm survives a trader crash. No order control.
        signature=' | '.join(h['alerts'])
        if signature and signature!=getattr(self,'last_alarm',''):
            self.window.bell()
        self.last_alarm=signature
        self.window.after(1000,self.poll)


if __name__=='__main__':
    guard=socket.socket()
    try:
        guard.bind(('127.0.0.1',18782));guard.listen(1)
    except OSError:
        webbrowser.open(URL);raise SystemExit(0)
    root=tk.Tk();App(root);root.mainloop()
