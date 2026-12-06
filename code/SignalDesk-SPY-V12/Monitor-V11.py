"""Independent read-only observer; optionally run on a second Tailscale computer.
It cannot start/stop the trader or submit orders. No credentials are required.
"""
import json,queue,threading,time,tkinter as tk
from urllib.request import urlopen
from urllib.parse import urlsplit
from tkinter import simpledialog

def main():
 root=tk.Tk();root.title('SignalDesk V11.3 · read-only monitor');root.geometry('620x270')
 url=simpledialog.askstring('Private desk address','Enter your private desk URL (for example http://<PC_TAILSCALE_NAME>:8780). Connect this computer to your Tailscale network first.',initialvalue='http://127.0.0.1:8780',parent=root)
 if not url:root.destroy();return
 u=urlsplit(url.strip())
 if u.scheme not in ('http','https') or not u.hostname or u.username or u.password or u.query or u.fragment:raise ValueError('Use a private HTTP(S) desk URL without credentials')
 target=url.rstrip('/')+'/health';results=queue.Queue();stop=threading.Event()
 label=tk.Label(root,text='Connecting…',justify='left',wraplength=570,font=('Segoe UI',12));label.pack(padx=20,pady=24)
 tk.Label(root,text='Keep this observer running on a separate computer to detect loss of the trader PC.\nNo ChatGPT connection or phone push notifications are enabled.',wraplength=570).pack()
 def worker():
  while not stop.is_set():
   try:
    with urlopen(target,timeout=8) as res:data=json.load(res)
    if data.get('version')!='SPY V11.3':raise ValueError('Unexpected desk version')
    results.put(data)
   except Exception:results.put({'healthy':False,'alerts':['Desk unreachable — check trader PC, power and private network']})
   stop.wait(10)
 threading.Thread(target=worker,daemon=True).start();last=['']
 def poll():
  try:
   while True:
    h=results.get_nowait();alert='\n'.join(h.get('alerts',[]));text=alert or h.get('note','Healthy')
    label.config(text=('ATTENTION\n' if alert else 'CONNECTED\n')+text,fg='#b00020' if alert else '#17623d')
    if alert and alert!=last[0]:root.bell()
    last[0]=alert
  except queue.Empty:pass
  root.after(500,poll)
 root.protocol('WM_DELETE_WINDOW',lambda:(stop.set(),root.destroy()));poll();root.mainloop()
if __name__=='__main__':main()
