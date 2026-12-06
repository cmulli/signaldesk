"""Windows user-bound API credential storage; never copied into exports."""
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
import time
from datetime import datetime
from pathlib import Path
from v11_storage import atomic_json
from v11_ai_policy import POLICY,PROMPT,SCHEMA
from v11_ai_limits import REVISION,DAILY_DOLLARS

DEFAULT_MODEL='gpt-6.1-sol'
class Blob(ctypes.Structure):_fields_=[('cbData',wintypes.DWORD),('pbData',ctypes.POINTER(ctypes.c_ubyte))]

def protect(data,decrypt=False):
    if os.name!='nt':raise RuntimeError('AI key setup requires Windows user-bound encryption')
    buf=ctypes.create_string_buffer(data);source=Blob(len(data),ctypes.cast(buf,ctypes.POINTER(ctypes.c_ubyte)));out=Blob()
    crypt=ctypes.WinDLL('crypt32',use_last_error=True);kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    fn=crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    fn.argtypes=[ctypes.POINTER(Blob),ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(Blob)]
    fn.restype=wintypes.BOOL
    if not fn(ctypes.byref(source),None,None,None,None,1,ctypes.byref(out)):raise RuntimeError('Windows credential protection failed')
    kernel.LocalFree.argtypes=[ctypes.c_void_p];kernel.LocalFree.restype=ctypes.c_void_p
    try:return ctypes.string_at(out.pbData,out.cbData)
    finally:kernel.LocalFree(out.pbData)

def fingerprint(model):
    from v11_ai_features import digest
    from v11_ai_client import WIRE_VERSION
    from v113_compact_response import WIRE_SCHEMA, FORMAT as RESPONSE_FORMAT
    from v11_ai_wire import FORMAT as INPUT_FORMAT
    return digest({'model':model,'policy':POLICY,'prompt':PROMPT,'schema':SCHEMA,
                   'response_schema':WIRE_SCHEMA,'response_format':RESPONSE_FORMAT,'input_format':INPUT_FORMAT,
                   'effort':'low','transport':'responses-v1','images':False,'wire':WIRE_VERSION,'limits':REVISION,'budget':DAILY_DOLLARS,'service_tier':'default'})

def load(root):
    """V12: AI is ready when the saved DPAPI key decrypts and the configured model
    and budget match. V11.3's prompt fingerprint and 7-day paid re-activation are
    not required (the free /v1/models access probe runs at startup instead)."""
    try:
        config=json.loads((Path(root)/'ai-config.json').read_text())
        if not config.get('enabled'):return None,'AI disabled in ai-config.json'
        if config.get('model')!=DEFAULT_MODEL:return None,'AI model requires setup'
        config['daily_budget_dollars']=DAILY_DOLLARS
        try:requests=int(config.get('max_daily_requests',2000))
        except (TypeError,ValueError):requests=2000
        config['max_daily_requests']=min(max(requests,100),10000)
        key=protect((Path(root)/'ai-key.dpapi').read_bytes(),True).decode()
        if not key:return None,'AI credential unavailable'
        return {**config,'key':key},'AI configured (event-driven: live chart watcher, position triggers, 15s held heartbeat); waiting for current chart and account'
    except Exception:return None,'Configure AI: local credential unavailable (ai-key.dpapi / ai-config.json)'

def save(root,key,model,benchmark,max_requests):
    if benchmark.get('passed') is not True or not benchmark.get('budget_enforcement_verified'):raise ValueError('V11.3 saved evidence / bounded-budget check did not pass')
    tested_at=time.time()
    if benchmark.get('mode')=='saved_benchmark_recheck':
        from v11_ai_saved_test import recheck
        verified=recheck(root,model)
        if not verified.get('passed') or verified.get('source_report_sha256')!=benchmark.get('source_report_sha256'):
            raise ValueError('Saved evidence changed before activation')
        benchmark=verified
        tested_at=datetime.fromisoformat(verified['tested_at']).timestamp()
    path=Path(root)/'ai-key.dpapi';path.write_bytes(protect(key.encode()))
    atomic_json(Path(root)/'ai-config.json',{'model':model,'enabled':True,'tested_at':tested_at,
                'fingerprint':fingerprint(model),'benchmark':benchmark,'max_daily_requests':max_requests,'daily_budget_dollars':DAILY_DOLLARS})
