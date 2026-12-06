"""Representative synthetic model-connection test. Never imports a broker client."""
import copy
import math
import time
from datetime import datetime,timedelta
from v11_rules import ET
from v11_ai_features import context,digest
from v11_ai_policy import POLICY
from v11_ai_client import infer
from v11_ai_limits import BENCHMARK_SECONDS, HELD_REQUEST_SECONDS, FLAT_REQUEST_SECONDS

ATTEMPT_FIELDS=('scenario_index','attempt_number','retryable_transport','deadline_expired','scheduled_backoff','ok','latency_seconds','error','http_status','error_code','error_param','usage',
                'validation_code','validation_message','validation_summary','api_budget','service_tier','usage_known','stage','timings_seconds','request_bytes','network_timeout_seconds','billing_note')

def usage_summary(results):
    unknown=sum(not isinstance(r.get('usage'),dict) or not all(type(r['usage'].get(k)) is int
                for k in ('input_tokens','output_tokens')) for r in results)
    known={k:sum((r.get('usage') or {}).get(k,0) for r in results) for k in ('input_tokens','output_tokens')}
    return {**{k:(None if unknown else n) for k,n in known.items()},
            'known_usage_subtotal':known,'usage_unknown_attempts':unknown,
            'billing_note':'Unknown usage is not zero cost; verify provider usage/billing.'}

def diagnose(key,model,progress=lambda msg:None,client=infer,*,scenario_index=1,cache_case=False):
    # A diagnostic can wait for a slow response, but can NEVER grant consent.
    if type(scenario_index) is not int or not 0<=scenario_index<10:raise ValueError('Invalid diagnostic scenario')
    packet=cache_examples()[scenario_index] if cache_case else example(scenario_index)
    result=client(packet,key,model,timeout=30,progress=progress)
    return {'mode':'diagnostic_only','passed':False,'activation_allowed':False,'model':model,
            'scenario_index':scenario_index,'response_valid':result['ok'],'samples':1,'valid':int(result['ok']),
            'failure_reason':result.get('error'),
            'attempts':[{k:result[k] for k in ATTEMPT_FIELDS if k in result}],
            **usage_summary([result]),
            'note':'One synthetic chart request. Never enables trading, even if fast and valid. The model may respond differently on repetition.'}

def enrich(packet):
    from v113_evidence import describe,lane_evidence
    packet['market_evidence']=describe(packet['context'])
    packet['review_trigger']='Synthetic periodic/event acceptance test'
    for lane in packet['lanes'].values():
        lane['management_evidence']=lane_evidence(lane,lane.get('quote'),packet['spy'],packet['captured_at'])

def example(index=0,now=None):
    now=now or datetime(2026,11,2,10,30,tzinfo=ET).timestamp()
    dt=datetime.fromtimestamp(now,ET);opening=dt.replace(hour=9,minute=30,second=0,microsecond=0).timestamp()
    history={}
    for frame,size in [('M1',1),('M5',5),('M15',15)]:
        bars=[]
        for day in range(18,0,-1):
            origin=(dt-timedelta(days=day)).replace(hour=9,minute=30,second=0,microsecond=0).timestamp()
            if datetime.fromtimestamp(origin,ET).weekday()>=5:continue
            for i in range(390//size):
                ts=origin+i*size*60;price=770+math.sin(i/7+day)*.5
                bars.append({'ts':ts,'end':ts+size*60,'received':now-1,'complete':True,'period':'RTH',
                             'open':price,'close':price+.03,'high':price+.10,'low':price-.10,'volume':100000+1000*i})
        history[frame]=bars[-500:]
    current=[]
    count=max(20,min(390,int((now-opening)//60)))
    for i in range(count):
        price=770+(.015*i if index%3==0 else -.015*i if index%3==1 else .3*math.sin(i/2))
        current.append({'ts':opening+i*60,'open':price,'close':price+.02,'high':price+.1,'low':price-.1,'volume':100000,'vwap':770.2})
    captured=max(now,opening+count*60+.1);ctx=context(history,current,captured,captured)
    mid=current[-1]['close'];spy={'bid':mid-.01,'ask':mid+.01,'ts':captured-.1,'received':captured-.05,'source':'stream'}
    candidates={};lanes={}
    for lane,expiry in [('0DTE',dt.date().isoformat()),('NEXT',(dt.date()+timedelta(days=1)).isoformat())]:
        for side in ('CALL','PUT'):
            symbol=f'SYNTHETIC-{lane}-{side}'
            c={'symbol':symbol,'root_symbol':'SPY','multiplier':100,'def_type':'STANDARD','option_type':side,
               'expiration_date':expiry,'strike_price':'770'}
            q={'symbol':symbol,'bid':1.98,'ask':2.0,'ts':captured-.1,'received':captured-.05,'delay':0,'bid_size':10,'ask_size':10}
            candidates[symbol]={'lane':lane,'contract':c,'quote':q}
        p=None
        if index%2:
            item=candidates[f'SYNTHETIC-{lane}-CALL']
            p={'symbol':item['contract']['symbol'],'buy_id':'synthetic-'+lane,'side':'CALL','stop_spy':mid-1,
               'entry':1.8,'time':captured-60,'qty':1,'contract':item['contract'],'peak_bid':2.4,'ai_reason':'Synthetic connection test position'}
        lanes[lane]={'position':p,'pending':False,'recent_trades':[],'last_exit':0,'quote':candidates[f'SYNTHETIC-{lane}-CALL']['quote'] if p else None}
    packet={'policy':POLICY,'snapshot_id':'synthetic-benchmark-'+str(index),'seq':index+1,'epoch':'benchmark',
            'captured_at':captured,'spy':spy,'candidates':candidates,'context':ctx,'lanes':lanes,
            'vwap':{'ready':True,'value':770.2},'account':{'available':3000,'equity':3000},
            'session':{'entry':True,'open':True},'benchmark_only':True}
    enrich(packet)
    packet['evidence_hash']=digest(packet);return packet

def cache_examples():
    # Repeats deliberately vary live IDs, times, quotes and positions while preserving
    # completed candles; later cases advance M1/M5/M15 or change directional structure.
    start=datetime(2026,11,2,10,30,tzinfo=ET).timestamp()
    cases=[(0,0),(3,5),(6,10),(9,60),(3,65),(0,300),(3,305),(0,900),(3,905),(4,910)]
    result=[]
    for i,(pattern,seconds) in enumerate(cases):
        packet=example(pattern,start+seconds+.1)
        packet['snapshot_id']='cache-benchmark-'+str(i)
        packet['seq']=i+1
        # Include both real-shaped held metadata and the maximum six recent trades per lane.
        # Stable trade history is cached, not discarded to make the test cheaper.
        for name,lane in packet['lanes'].items():
            lane['recent_trades']=[{'side':'CALL' if j%2 else 'PUT','symbol':'SYNTHETIC-'+name+'-HISTORY-'+str(j),
                'entry':1.8,'exit':1.75 if j%2 else 2.05,'exit_time':start-600-j*120,
                'gross':-5 if j%2 else 25,'reason':'Synthetic prior trade; structure exit; no performance evidence.'} for j in range(6)]
            held=lane.get('position')
            if held:
                held.update(expiry=held['contract']['expiration_date'],entry_fee=.12,observed_at=held['time'],
                    level=held['stop_spy']+.05,entry_type='AI',vwap_entry=None,confirmation_time=held['time'],
                    confirmation_reason='AI ENTER accepted; execution guards only',trail_active=False,exit_attempts=0,
                    strategy_owner=POLICY,policy_version=POLICY,ai_snapshot_id='synthetic-prior-entry',
                    ai_decision_received_at=held['time'],ai_review_at=packet['captured_at']-5)
        # Last two warm samples use a fresh, slightly changed live quote only.
        if i in (2,4,6,8):
            packet['spy']['bid']+=.005;packet['spy']['ask']+=.005
            # A warm management check represents the SAME filled position, not a
            # synthetic new fill on every sample. Fresh quotes/review times remain live.
            for name,lane in packet['lanes'].items():
                lane['position']=copy.deepcopy(result[-1]['lanes'][name]['position'])
                if lane['position']:
                    lane['position']['ai_review_at']=packet['captured_at']-5
                    lane['quote']=copy.deepcopy(packet['candidates'][lane['position']['symbol']]['quote'])
                else:lane['quote']=None
        enrich(packet)
        packet.pop('evidence_hash',None);packet['evidence_hash']=digest(packet)
        result.append(packet)
    return result

def cost_projection(results):
    """Synthetic sensitivity model, not a provider bill or trading-day guarantee."""
    from v11_ai_budget import estimate,PRICING
    report={'passed':False,'limit_dollars':18.0,'buffer_percent':10,
            'assumptions':'330 entry-window minutes; 25s flat / 10s held; event sensitivity at 8s; 45 extra held minutes until session exit. '
                          'Test-sized payloads, observed cache reuse and refresh costs; 20 extra requests at the highest measured cost; 10% buffer. '
                          'Unknown calls, larger real positions, revisions and cache misses can increase cost; $20 enforcement remains.',
            'required_held_minutes_during_entry_window':330,
            'flat_interval_seconds':FLAT_REQUEST_SECONDS,'held_interval_seconds':HELD_REQUEST_SECONDS}
    if len(results)!=10 or not all(r.get('ok') for r in results):
        report['reason']='Ten valid speed-test responses are required before cost projection.';return report
    costs=[estimate(r.get('usage'),PRICING) for r in results]
    # Case 1 changes flat -> held and writes entry metadata into the cache.
    # Its cost is included in the extra-request allowance, not labeled steady-state.
    warm=(2,4,6,8)
    if any(c is None for c in costs) or any((results[i].get('usage') or {}).get('cached_tokens',0)<=0 for i in warm):
        report['reason']='Cache reuse or valid usage breakdown was not established. Do not repeat paid tests; send the report.';return report
    dollars=[c['charged_micro']/1e6 for c in costs]
    base=max(dollars[i] for i in warm)
    increments={name:max(0,dollars[i]-base) for name,i in [('M1',3),('M5',5),('M15',7)]}
    # 09:30 to 15:45: 375 minute boundaries aligned to the session open.
    # 300 M1-only, 50 M5-only, and 25 M15 refreshes.
    refresh=300*increments['M1']+50*increments['M5']+25*increments['M15']
    start=max(dollars[0],dollars[9])
    extra=20*max(dollars)
    scenarios=[]
    for held in (0,60,120,330):
        calls=math.ceil((330-held)*60/FLAT_REQUEST_SECONDS)+math.ceil((held+45)*60/HELD_REQUEST_SECONDS)
        scenarios.append({'held_minutes_during_entry_window':held,'extra_held_minutes_after_entry_cutoff':45,
                          'scheduled_requests':calls,'extra_requests':20,'requests':calls+20,
                          'projected_dollars_with_buffer':round((calls*base+refresh+start+extra)*1.1,4)})
    from v11_ai_limits import EVENT_REQUEST_SECONDS
    event_calls=math.ceil(375*60/EVENT_REQUEST_SECONDS)
    scenarios.append({'mode':'continuous_event_sensitivity','held_minutes_during_entry_window':330,
                      'scheduled_requests':event_calls,'extra_requests':20,'requests':event_calls+20,
                      'projected_dollars_with_buffer':round((event_calls*base+refresh+start+extra)*1.1,4)})
    target=max(scenarios,key=lambda x:x['projected_dollars_with_buffer'])
    report.update(passed=target['projected_dollars_with_buffer']<=18.0,
                  extra_request_allowance_dollars=extra,
                  max_warm_request_dollars=base,refresh_increment_dollars=increments,scenarios=scenarios,
                  cache_read_tokens=sum(r['usage'].get('cached_tokens',0) for r in results),
                  usage_estimate_upper_bound=any(not c.get('cache_breakdown_complete') for c in costs),
                  test_budget_dollars=sum(dollars))
    report['reason']=('Measured synthetic cache/cost target passed; this is not a full-session cost guarantee.' if report['passed'] else
                      ('Projected scenario $%.2f exceeds the $18 test target (with $2 retained). Full-session coverage target not met; do not repeat paid tests.' % target['projected_dollars_with_buffer']))
    return report

def legacy_run(key,model,progress=lambda x:None,count=10,client=infer,*,check_cost=True):
    results=[];packets=cache_examples() if check_cost else [example(i) for i in range(count)]
    if check_cost and count!=10:raise ValueError('Cost acceptance requires ten scenarios')
    for i in range(count):
        packet=packets[i];result=client(packet,key,model);results.append(result)
        progress(f"Connection / cost test {i+1}/{count}: "+(f"{result['latency_seconds']:.2f}s" if result['ok'] else result['error']))
        if not result['ok']:break
        if count<=20 and result['latency_seconds']>BENCHMARK_SECONDS:break
    times=sorted(r['latency_seconds'] for r in results if r['ok'])
    p95=times[math.ceil(len(times)*.95)-1] if times else None
    speed_passed=len(results)==count and len(times)==count and p95<=BENCHMARK_SECONDS
    cost=cost_projection(results) if check_cost else {'passed':False,'reason':'Cost acceptance not requested; offline speed tests only.'}
    passed=speed_passed and (cost['passed'] if check_cost else True)
    attempts=[{k:r[k] for k in ATTEMPT_FIELDS if k in r} for r in results]
    failed=next((r for r in results if not r['ok']),None)
    failure=failed.get('error','Model request failed') if failed else (
        ('Valid response took %.2fs; this exceeds the %.2fs direct-entry activation limit. Test stopped early to avoid extra charges.'%(max(times),BENCHMARK_SECONDS))
        if times and max(times)>BENCHMARK_SECONDS else (cost['reason'] if speed_passed and not passed else ('Not enough valid responses.' if not passed else None)))
    return {'mode':'activation_benchmark','model':model,'passed':passed,'speed_passed':speed_passed,
            'budget_enforcement_verified':bool(check_cost and cost.get('passed')),
            'cost_acceptance':cost,'samples':len(results),'valid':len(times),'p95_seconds':p95,
            'required_samples':count,'required_p95_seconds':BENCHMARK_SECONDS,'failure_reason':failure,'attempts':attempts,
            **usage_summary(results),
            'note':'Synthetic transport/schema/latency/cache/cost only; no profitability or market-hours execution validation.'}


def fresh_retry_packet(packet, elapsed):
    """Fresh synthetic identity/quote receipts; no reuse of a rejected decision."""
    packet=copy.deepcopy(packet)
    packet['snapshot_id']+='-recovery'
    packet['captured_at']+=elapsed
    packet['seq']+=100
    packet['context']['asof']+=elapsed
    for level in packet['context']['levels'].values():level['known_at']+=elapsed
    for q in [packet['spy'],*[v['quote'] for v in packet['candidates'].values()],
              *[l['quote'] for l in packet['lanes'].values() if l.get('quote')]]:
        for key in ('ts','received'):
            if key in q:q[key]+=elapsed
    enrich(packet)
    packet.pop('evidence_hash',None);packet['evidence_hash']=digest(packet)
    return packet


def run(key,model,progress=lambda x:None,count=10,client=infer,*,check_cost=True,sleeper=time.sleep):
    # Non-activation fixtures retain their original strict behavior.
    if not check_cost:return legacy_run(key,model,progress,count,client,check_cost=False)
    if count!=10:raise ValueError('Cost acceptance requires ten scenarios')
    attempts=[];completed=[];recoveries=0;failure=None
    for i,packet in enumerate(cache_examples()):
        started=time.monotonic()
        result=client(packet,key,model)
        result={**result,'scenario_index':i,'attempt_number':1}
        # Defensive against alternate clients that return a late decision as ok.
        if result.get('ok') and result.get('latency_seconds',float('inf'))>BENCHMARK_SECONDS:
            result.update(ok=False,retryable_transport=True,deadline_expired=True,
                          error='Response took %.2fs; exceeded the 8-second deadline and was discarded.'%result['latency_seconds'])
            result.pop('decision',None)
        attempts.append(result)
        if not result.get('ok'):
            elapsed=result.get('latency_seconds',float('inf'))
            retryable=(result.get('retryable_transport') is True and result.get('http_status')!=429
                       and not result.get('budget_error_code') and 0<=elapsed<=9.0)
            if not retryable or recoveries:
                failure=result.get('error','Model request failed');break
            recoveries+=1
            held=any(l.get('position') for l in packet['lanes'].values())
            delay=.25 if held else 10.0
            result['scheduled_backoff']=delay
            progress('One delayed request discarded. Bounded recovery on a fresh snapshot; '+str(delay)+'s backoff.')
            sleeper(delay)
            packet=fresh_retry_packet(packet,max(time.monotonic()-started,elapsed+delay))
            retry=client(packet,key,model)
            retry={**retry,'scenario_index':i,'attempt_number':2}
            if retry.get('ok') and retry.get('latency_seconds',float('inf'))>BENCHMARK_SECONDS:
                retry.update(ok=False,error='Recovery response exceeded the 8-second deadline.',deadline_expired=True)
                retry.pop('decision',None)
            attempts.append(retry);result=retry
            # One failure is tolerated only when the immediate recovery meets both
            # its own deadline and the held-position watchdog recovery window.
            recovery_elapsed=max(time.monotonic()-started,elapsed+delay+retry.get('latency_seconds',float('inf')))
            if not retry.get('ok') or (held and recovery_elapsed>=20.0):
                failure=retry.get('error','Recovery did not meet the management window');break
        completed.append(result)
        progress(f"Scenario {i+1}/10 passed: {result['latency_seconds']:.2f}s; paid requests {len(attempts)}/11")
    times=[r['latency_seconds'] for r in completed]
    speed=len(completed)==10 and all(0<=t<=BENCHMARK_SECONDS for t in times)
    cost=cost_projection(completed)
    # Coverage is a sensitivity estimate. It is not the enforcement mechanism.
    # The durable shared ledger enforces the cap, even if modeled coverage is short.
    budget_ok=bool(speed and 'scenarios' in cost and all(
        isinstance(r.get('api_budget'),dict) and r['api_budget'].get('available') is True
        and r['api_budget'].get('limit_dollars')==20
        and r['api_budget'].get('management_reserve_dollars')==2 for r in attempts))
    passed=bool(speed and budget_ok)
    if speed and not budget_ok:failure='Budget enforcement or cache/usage evidence missing; activation blocked.'
    if not speed and not failure:failure='Not all ten scenarios passed within the response deadline.'
    raw_attempts=[{k:r[k] for k in ATTEMPT_FIELDS if k in r} for r in attempts]
    unknown=sum(r.get('usage') is None for r in attempts)
    return {'mode':'activation_benchmark','model':model,'passed':passed,'activation_allowed':passed,
            'speed_passed':speed,'budget_enforcement_verified':budget_ok,
            'coverage_target_passed':bool(cost.get('passed')),'cost_acceptance':cost,
            'samples':len(attempts),'valid':len(completed),'required_samples':10,
            'required_p95_seconds':BENCHMARK_SECONDS,'p95_seconds':max(times) if times else None,
            'failure_reason':None if passed else failure,'attempts':raw_attempts,
            'recovery_attempts':recoveries,'maximum_paid_requests':11,
            'acceptance_policy':'Ten scenarios each <=8s; at most one discarded timeout/late response and one fresh recovery. No late decision accepted.',
            'budget_policy':'Enforced $20 cap / $2 management reserve. Coverage projection is informational; entries may stop early.',
            'coverage_warning':('Full-day coverage is not guaranteed; timeout frequency and unknown charges are not forecast by ten scenarios.' if passed else None),
            **usage_summary(attempts),
            'note':'Synthetic connection/recovery test only. No market-hour reliability or profitability proof. All attempts including unknown charges remain in the budget ledger.'}
