"""Local-only staged setup. API key is masked and never exported."""
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import messagebox
from v11_ai_config import DEFAULT_MODEL, protect
from v11_ai_setup import execute
from v11_ai_limits import BENCHMARK_SECONDS
from v11_ai_budget import Ledger

ROOT=Path(__file__).resolve().parent

def main():
    w=tk.Tk();w.title('SignalDesk V11.3 · AI setup · recovery-2 protected management');w.geometry('780x740')
    tk.Label(w,text='AI connection checks and PAPER activation',font=('Segoe UI',17,'bold')).pack(pady=14)
    tk.Label(w,text='Stop the trader when flat before setup. Each check disables previous activation.\n1 checks API access. 3 tests the NEW V11.3 numeric evidence and timing.\nSteps 2 and 3 are paid. Step 3 runs up to 11 responses and enables only after passing.',justify='left').pack(padx=20)
    fields={}
    try:saved_key=protect((ROOT/'ai-key.dpapi').read_bytes(),True).decode()
    except Exception:saved_key=''
    for name,default,masked in [('OpenAI API key',saved_key,True),('Model',DEFAULT_MODEL,False),('Maximum API requests per day','5000',False)]:
        tk.Label(w,text=name).pack(anchor='w',padx=24,pady=(10,0));entry=tk.Entry(w,width=75,show='*' if masked else '')
        entry.insert(0,default);entry.pack(padx=24);fields[name]=entry
    tk.Label(w,text='$20 per New York day · $2 reserved for existing-position reviews',font=('Segoe UI',10,'bold')).pack(pady=6)
    tk.Label(w,text='The model shown above is the model tested; there is no automatic model switch.\nReviews: 25s flat / 10s held; event requests at most every 8s; responses older than 8s are rejected.\nFull-day cost coverage is NOT established; entries may pause at the budget cap.\nCache reads/writes are counted; unknown requests keep their reservation.\nAI ENTER submits directly after execution checks. Local stops stay active.',justify='left').pack(pady=12)
    status=tk.StringVar(value='Start with 1. Check API access. No model generation or broker connection.')
    tk.Label(w,textvariable=status,wraplength=700,justify='left').pack(pady=8)
    output=queue.Queue();buttons=[];busy=False;access_identity=None;fast_identity=None
    def identity():return (fields['OpenAI API key'].get().strip(),fields['Model'].get().strip())
    def refresh(*args):
        if busy:return
        current=identity()
        buttons[0].config(state='normal')
        buttons[1].config(state='normal' if access_identity==current else 'disabled')
        buttons[2].config(state='normal' if access_identity==current else 'disabled')
    def start(kind):
        nonlocal busy
        key,model=identity()
        try:
            cap=int(fields['Maximum API requests per day'].get())
            if not key or model!=DEFAULT_MODEL or not 100<=cap<=10000:raise ValueError()
        except Exception:messagebox.showerror('Setup','Enter your OpenAI key, gpt-6.1-sol, and request cap from 100 to 10000.');return
        if kind=='diagnostic' and access_identity!=(key,model):return
        if kind in ('activation','reuse') and access_identity!=(key,model):return
        busy=True
        for button in buttons:button.config(state='disabled')
        for entry in fields.values():entry.config(state='disabled')
        status.set({'access':'Checking model metadata access. No response generation.',
                    'diagnostic':'Measuring ONE paid chart response; up to 40 seconds. Trading stays disabled.',
                    'reuse':'Checking saved responses against the 8s limit and showing the full-session cost model. No API generation.',
                    'activation':'Ten scenarios with at most one bounded retry (11 paid requests maximum). Late decisions are discarded.'}[kind])
        def task():
            try:
                result,filename=execute(ROOT,kind,key,model,cap,lambda msg:output.put(('status',msg)))
                output.put(('done',(kind,(key,model),result,filename)))
            except Exception as exc:output.put(('error','Setup failed: '+type(exc).__name__+'. Do not activate.'))
        threading.Thread(target=task,daemon=True).start()
    for label,kind in [('1. Check API access (no generation)','access'),
                       ('2. Diagnose ONE chart (paid; stays disabled)','diagnostic'),
                       ('3. Test V11.3 and enable PAPER (up to 11 paid requests)','activation')]:
        button=tk.Button(w,text=label,command=lambda k=kind:start(k),padx=10,pady=7);button.pack(pady=4);buttons.append(button)
    def poll():
        nonlocal busy,access_identity,fast_identity
        try:
            while True:
                tag,value=output.get_nowait()
                if tag=='status':status.set(value);continue
                busy=False
                for entry in fields.values():entry.config(state='normal')
                if tag=='error':status.set(value);access_identity=None;fast_identity=None
                else:
                    kind,ident,r,filename=value;fast_identity=None
                    if kind=='access':
                        access_identity=ident if r.get('ok') else None
                        msg=('API model access works. Trading is disabled. Step 2 is optional. Go directly to step 3. It tests the new V11.3 inputs with up to 11 paid requests.'
                             if r.get('ok') else r.get('error') or r.get('failure_reason') or 'Access check failed.')
                    elif kind=='diagnostic':
                        attempt=(r.get('attempts') or [{}])[0];elapsed=attempt.get('latency_seconds')
                        if r.get('response_valid') and elapsed is not None:
                            if elapsed<=BENCHMARK_SECONDS:fast_identity=ident
                            msg=('Valid chart response in %.2fs. Trading stays disabled. '%elapsed)+(
                                'One response passed; this does not resolve an earlier intermittent failure. Send the report before further paid tests.' if fast_identity else
                                'Too slow for the AI response deadline. Do not repeat tests; send this report.')
                        else:msg=r.get('failure_reason') or 'Chart response failed. Trading stays disabled.'
                    else:
                        msg=('Ten timing/schema scenarios passed, including any bounded recovery. AI PAPER enabled under the $20 cap. Full-day coverage is NOT guaranteed; check chart/account readiness.'
                             if r.get('passed') else r.get('failure_reason') or 'Activation failed. AI is disabled.')
                    scenarios=r.get('cost_acceptance',{}).get('scenarios',[])
                    target=max(scenarios,key=lambda x:x['projected_dollars_with_buffer']) if scenarios else None
                    if target:msg+=' Worst modeled scenario: $%.2f; entries can stop before session end.'%target['projected_dollars_with_buffer']
                    budget=Ledger(ROOT).snapshot()
                    budget_text=(' Budget used/reserved: $%.2f / $20.'%budget['budget_used_dollars']) if budget.get('available') else ' Budget unavailable; requests blocked.'
                    status.set(msg+' Report: '+filename+budget_text)
                refresh()
        except queue.Empty:pass
        w.after(100,poll)
    for entry in fields.values():entry.bind('<KeyRelease>',refresh)
    def close():
        if busy:messagebox.showinfo('Check running','Wait for this bounded check to finish before closing. It permits at most one bounded recovery retry.');return
        fields['OpenAI API key'].delete(0,'end');w.destroy()
    w.protocol('WM_DELETE_WINDOW',close);refresh();w.after(100,poll);w.mainloop()

if __name__=='__main__':main()
