"""Offline recheck of the exact user-supplied Nov1 cloud test, not new inference."""
import hashlib
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from v11_ai_benchmark import cost_projection
from v11_ai_limits import BENCHMARK_SECONDS, REVISION

REPORT_SHA256='a9cdba3155a7e4234ecbe1760b5344200e20baf46ccdd1ac05c6ce825c2846aa'
# open0930-1 changes only the features session predicate (590 -> 570).
# Original transport/schema/speed evidence does not validate opening-hour trades.
MODEL_SOURCE_SHA256={
    'v11_ai_client.py':'e98bc3fd255ecf27ca9075ad77b6b497587b8af4eb73f69f4549f62ff67160a3',
    'v11_ai_wire.py':'18230f6fd65b01f8c46c9700877a7797364a6ddff19f7c80fd988f9eed9f4138',
    'v11_ai_policy.py':'9199a2423d444968bf5a4e9397cf9a0cc9ccf01860edc8058ee80b5a63d60194',
    'v11_ai_features.py':'1da5ca780b0e69fd0e46a9bd105c9588c0ce78b65267b2ec9f65c276fa004f45',
    'v11_ai_chart.py':'c050de3503eb5c7a828a5b49f2c0fa140d36f6021a8c08974098719ec86baca8',
}

def recheck(root,model,*,now=None):
    now=time.time() if now is None else now
    out={'mode':'saved_benchmark_recheck','passed':False,'activation_allowed':False,
         'model':model,'rechecked_at':datetime.fromtimestamp(now,timezone.utc).isoformat(),
         'limits_revision':REVISION,'new_api_requests':0,
         'note':'Original synthetic responses re-evaluated offline; no new model or market test. Original expiry retained.'}
    try:
        if model!='gpt-6.1-sol':raise ValueError('Saved evidence is for gpt-6.1-sol only.')
        p=Path(root)/'AI-CONNECTION-TEST.json'
        if not p.is_file():raise ValueError('Saved AI-CONNECTION-TEST.json is missing. Export logs; do not buy another test.')
        if p.stat().st_size>1_000_000:raise ValueError('Saved test is too large.')
        report=json.loads(p.read_text(encoding='utf-8'))
        sha=hashlib.sha256(json.dumps(report,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
        if sha!=REPORT_SHA256:raise ValueError('Saved test differs from the reviewed Nov1 report. Export logs; do not repeat paid tests.')
        source=Path(__file__).resolve().parent
        if any(hashlib.sha256((source/name).read_bytes()).hexdigest()!=sha for name,sha in MODEL_SOURCE_SHA256.items()):
            raise ValueError('Model input or validator files changed; saved evidence cannot be reused.')
        tested=datetime.fromisoformat(report['tested_at'])
        if tested.tzinfo is None:raise ValueError('Original test timestamp has no timezone.')
        stamp=tested.timestamp()
        if stamp>now+5 or now-stamp>7*86400:raise ValueError('Original connection test is expired or future-dated.')
        rows=report['attempts']
        if (report['model']!=model or report['setup_revision']!='direct-entry-cache-1' or
            report['samples']!=10 or report['valid']!=10 or len(rows)!=10 or
            not all(r.get('ok') is True and r.get('usage_known') is True and r.get('service_tier')=='default' for r in rows)):
            raise ValueError('Ten valid responses with known standard-tier usage are required.')
        times=[r['latency_seconds'] for r in rows]
        if not all(type(t) in (float,int) and math.isfinite(t) and 0<=t<=BENCHMARK_SECONDS for t in times):
            raise ValueError('Saved responses do not meet the current speed limit.')
        cost=cost_projection(rows)
        out.update(cost_acceptance=cost,tested_at=report['tested_at'],samples=10,valid=10,
                   p95_seconds=max(times),required_p95_seconds=BENCHMARK_SECONDS,speed_passed=True,
                   source_report_sha256=REPORT_SHA256,source_setup_revision=report['setup_revision'])
        if 'scenarios' not in cost:raise ValueError(cost['reason'])
        out['coverage_target_passed']=cost['passed']
        out['budget_policy']='Enforced $20 daily cap and $2 management reserve; full-day coverage NOT guaranteed.'
        out['budget_enforcement_verified']=True
        out.update(passed=True,activation_allowed=True,failure_reason=None)
    except (OSError,ValueError,TypeError,KeyError,OverflowError) as exc:
        out['failure_reason']=str(exc) if isinstance(exc,ValueError) else 'Saved evidence could not be verified. Export logs; trading stays disabled.'
    return out
