"""Setup diagnostics in killable processes. No broker imports or order access."""
import multiprocessing as mp
import json
import queue
import time
from datetime import datetime,timezone
from pathlib import Path
from v11_storage import atomic_json

LIMITS={'access':15,'diagnostic':40,'activation':150}

def diagnostic_scenario(root,model):
    # Reproduce the synthetic input case, never replay an old decision or infer a pass.
    try:
        p=Path(root)/'AI-CONNECTION-TEST.json'
        if p.stat().st_size>1_000_000:return 1
        report=json.loads(p.read_text())
        rows=report.get('attempts',[]);count=report.get('samples')
        if (report.get('mode')=='activation_benchmark' and report.get('model')==model and
            report.get('setup_revision') in ('direct-entry-cache-1','bounded-recovery-1') and report.get('passed') is False and
            type(count) is int and 1<=count<=11 and len(rows)==count and rows[-1].get('ok') is False and
            rows[-1].get('stage')=='validate_response'):
            return rows[-1].get('scenario_index',min(count-1,9))
    except (OSError,ValueError,TypeError,AttributeError):pass
    return 1


def _job(outbox,kind,key,model,root=None,cap=5000):
    def progress(stage):outbox.put(('stage',stage))
    try:
        from functools import partial
        from v11_ai_client import infer
        if kind!='access' and root is None:raise ValueError('API budget root required')
        client=partial(infer,budget_root=root,max_requests=cap,budget_purpose='setup')
        if kind=='access':
            from v11_ai_client import probe_access
            result=probe_access(key,model)
            result.update(mode='access_only',passed=False,activation_allowed=False,model=model)
        elif kind=='diagnostic':
            from v11_ai_benchmark import diagnose
            scenario=diagnostic_scenario(root,model)
            progress('One chart diagnostic: synthetic scenario '+str(scenario+1))
            result=diagnose(key,model,progress,client=client,scenario_index=scenario,cache_case=True)
        elif kind=='activation':
            from v11_ai_benchmark import run
            result=run(key,model,progress,client=client)
        else:raise ValueError('Unknown setup mode')
        outbox.put(('result',result))
    except Exception as exc:
        outbox.put(('result',{'passed':False,'mode':kind,'failure_reason':'Setup worker failed: '+type(exc).__name__,
                             'usage_unknown_attempts':1 if kind!='access' else 0}))

def isolated(kind,key,model,progress=lambda stage:None,*,target=_job,deadline=None,root=None,cap=5000):
    if kind not in LIMITS:raise ValueError('Unknown setup mode')
    limit=LIMITS[kind] if deadline is None else deadline
    from functools import partial
    child=partial(target,root=root,cap=cap) if target is _job else target
    ctx=mp.get_context('spawn');outbox=ctx.Queue();proc=ctx.Process(target=child,args=(outbox,kind,key,model),daemon=True)
    started=time.monotonic();last_stage='worker_start'
    try:
        proc.start()
        while time.monotonic()-started<limit:
            try:tag,value=outbox.get(timeout=.1)
            except queue.Empty:
                if not proc.is_alive():break
                continue
            if tag=='result':return value
            if tag=='stage':last_stage=value;progress(value)
        return {'passed':False,'mode':kind,'activation_allowed':False,
                'failure_reason':'Setup worker exceeded its time limit or stopped. No automatic retry.',
                'stage':last_stage,'latency_seconds':time.monotonic()-started,
                'input_tokens':None,'output_tokens':None,'usage_unknown_attempts':int(kind!='access'),
                'billing_note':'The provider may still process a sent request after local cancellation. Usage is unknown.'}
    finally:
        if proc.pid is not None:
            if proc.is_alive():proc.terminate()
            proc.join(timeout=.5)
        outbox.cancel_join_thread();outbox.close()

def execute(root,kind,key,model,cap,progress=lambda msg:None,runner=isolated,saver=None):
    if kind not in (*LIMITS,'reuse'):raise ValueError('Unknown setup mode')
    root=Path(root)
    # Reconfiguration invalidates prior consent before ANY test, including metadata.
    atomic_json(root/'ai-config.json',{'enabled':False})
    if kind=='reuse':
        from v11_ai_saved_test import recheck
        result=recheck(root,model)
        filename='AI-SAVED-TEST-RECHECK.json'
        atomic_json(root/filename,result)
        if result.get('passed') is True:
            if saver is None:
                from v11_ai_config import save
                saver=save
            saver(root,key,model,result,cap)
        return result,filename
    result=runner(kind,key,model,progress,root=str(root),cap=cap) if runner is isolated else runner(kind,key,model,progress)
    from v11_ai_client import WIRE_VERSION
    from v11_ai_limits import REVISION
    result.update(wire_revision=WIRE_VERSION,build_revision=REVISION)
    result.update(model=model,tested_at=datetime.now(timezone.utc).isoformat(),setup_revision='bounded-recovery-1',diagnostics_revision='validation-details-1')
    filename='AI-ACCESS-TEST.json' if kind=='access' else 'AI-DIAGNOSTIC-TEST.json' if kind=='diagnostic' else 'AI-CONNECTION-TEST.json'
    atomic_json(root/filename,result)
    if kind=='activation' and result.get('passed') is True:
        if saver is None:
            from v11_ai_config import save
            saver=save
        saver(root,key,model,result,cap)
    return result,filename
