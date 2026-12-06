"""Responses API transport. No broker imports, model tools, or execution access."""
import json
import copy
import time
import urllib.request
import urllib.error
import urllib.parse
from v11_ai_policy import PROMPT,SCHEMA,validate
from v11_ai_chart import data_url
from v11_ai_diagnostics import error_detail, summarize

ENDPOINT='https://api.openai.com/v1/responses'
WIRE_VERSION='numeric-evidence-v113-cost-3'
from v11_ai_limits import RESPONSE_SECONDS

# Only known codes/parameters and our own text may reach logs. Never copy the
# server's message, which can include an API key or echoed request content.
HTTP_CODES={
 'invalid_api_key':'API key rejected. Check the OpenAI key entered locally.',
 'insufficient_quota':'API credits or quota unavailable. Check API billing and limits before retrying.',
 'credit_balance_exhausted':'API credit balance exhausted. Check API billing before retrying.',
 'organization_spend_limit_exceeded':'Organization API spending limit reached. Review billing limits before retrying.',
 'project_spend_limit_exceeded':'Project API spending limit reached. Review project limits before retrying.',
 'organization_usage_limit_exceeded':'Organization API usage allowance reached.',
 'rate_limit_exceeded':'API request/token rate limit reached. Wait before retrying.',
 'slow_down':'API request rate increased too quickly. Wait before retrying.',
 'model_not_found':'Requested model is unavailable or this API project lacks access.',
 'permission_denied':'API project/key permission denied.',
 'unsupported_parameter':'The API rejected an unsupported request parameter.',
 'unsupported_value':'The API rejected a request parameter value.',
 'invalid_request_error':'The API rejected the request format or settings.',
 'invalid_json_schema':'The API rejected the decision JSON schema.',
 'server_is_overloaded':'The requested model is temporarily overloaded.',
}
SAFE_PARAMS={'model','reasoning','reasoning.effort','max_output_tokens','text.format',
             'text.format.schema','response_format','input','store','service_tier','prompt_cache_options',
             'prompt_cache_options.mode','prompt_cache_options.ttl','prompt_cache_breakpoint',
             'prompt_cache_breakpoint.mode','prompt_cache_breakpoint.ttl'}

def http_diagnostic(error):
    code=None;param=None
    try:
        raw=error.read(16385)
        if len(raw)<=16384:
            detail=json.loads(raw).get('error',{})
            if isinstance(detail,dict):
                value=detail.get('code')
                if isinstance(value,str) and value in HTTP_CODES:code=value
                value=detail.get('param')
                if isinstance(value,str) and value in SAFE_PARAMS:param=value
    except Exception:pass
    message=HTTP_CODES.get(code) or {
        400:'Request rejected. The request format or model settings need inspection.',
        401:'Authentication rejected. Check the OpenAI API key and project.',
        403:'Access denied. Check API project/key permissions and availability.',
        404:'Requested resource/model unavailable or inaccessible to this API project.',
        429:'API limit reached; the response did not identify a recognized quota/rate code.',
        500:'OpenAI server error.',503:'OpenAI service temporarily unavailable.'
    }.get(error.code,'API request rejected.')
    result={'http_status':error.code,'error_code':code,'error_param':param,
            'error':'HTTP '+str(error.code)+((' / '+code) if code else '')+': '+message}
    if param:result['error']+=' Parameter: '+param+'.'
    return result

def model_packet(packet):
    """Compact chart presentation only; executable levels/quotes/identities stay exact."""
    value=copy.deepcopy(packet)
    def compact(x):
        if type(x) is float:
            x=round(x,6)
            return int(x) if x.is_integer() else x
        return x
    columns=['ts','open','high','low','close','volume','ema9','ema21','vwap']
    for frame in value['context']['frames'].values():
        frame['bars_columns']=columns
        frame['bars']=[[compact(b.get(k)) for k in columns] for b in frame['bars']]
        frame['indicators']={k:compact(v) for k,v in frame['indicators'].items()}
    value['context']['numeric_precision']='Historical chart rows and indicator display values rounded to 6 decimals; all bars retained. Executable levels, current quotes, stops and identities are exact.'
    value['context']['bar_status']='All supplied frame bars are completed and received at or before captured_at. Intrabar price is spy bid/ask, not a completed candle.'
    return value

def body(packet,model):
    from v11_ai_wire import FORMAT,messages
    from v113_compact_response import FORMAT as RESPONSE_FORMAT, WIRE_SCHEMA
    return {'model':model,'store':False,'service_tier':'default','reasoning':{'effort':'low'},'max_output_tokens':1600,
            'instructions':PROMPT+'\n'+FORMAT+'\n'+RESPONSE_FORMAT,
            'prompt_cache_options':{'mode':'explicit','ttl':'30m'},
            'input':messages(model_packet(packet),None),
            'text':{'format':{'type':'json_schema','name':'signaldesk_decision','strict':True,'schema':WIRE_SCHEMA}}}

def parse_response(response,packet,diagnostics=None):
    if not isinstance(response,dict) or response.get('status')!='completed':raise ValueError('Incomplete model response')
    texts=[]
    for item in response.get('output',[]):
        if item.get('type')=='reasoning':continue
        if item.get('type')!='message':raise ValueError('Unexpected model output type')
        for c in item.get('content',[]):
            if c.get('type')!='output_text':raise ValueError('Model refusal or unsupported content')
            texts.append(c['text'])
    if len(texts)!=1:raise ValueError('Exactly one decision response required')
    def unique_pairs(pairs):
        result={}
        for key,value in pairs:
            if key in result:raise ValueError('Duplicate JSON key')
            result[key]=value
        return result
    decision=json.loads(texts[0],object_pairs_hook=unique_pairs,
                        parse_constant=lambda v: (_ for _ in ()).throw(ValueError('Nonfinite JSON')))
    from v113_compact_response import expand
    decision=expand(decision)
    if diagnostics is not None:diagnostics.update(summarize(decision,packet))
    validate(decision,packet)
    if any(len(row['reason'])>80 for row in decision['decisions']):raise ValueError('Invalid text field')
    return decision

def _usage(response):
    source=response.get('usage')
    if not isinstance(source,dict):return None
    result={k:source[k] for k in ('input_tokens','output_tokens','total_tokens')
            if type(source.get(k)) is int and source[k]>=0}
    for outer,inner in (('input_tokens_details','cached_tokens'),('input_tokens_details','cache_write_tokens'),
                        ('output_tokens_details','reasoning_tokens')):
        detail=source.get(outer)
        if isinstance(detail,dict) and inner in detail:
            if type(detail[inner]) is int and detail[inner]>=0:result[inner]=detail[inner]
            elif outer=='input_tokens_details':result['cache_details_invalid']=True
    return result or None

def infer(packet,key,model,opener=urllib.request.urlopen,*,timeout=RESPONSE_SECONDS,progress=lambda stage:None,
          budget_root=None,max_requests=5000,budget_purpose=None):
    from v12_ai_provider import cloud_allowed,DISABLED_NOTE
    if not cloud_allowed():
        return {'ok':False,'snapshot_id':(packet or {}).get('snapshot_id'),'error':DISABLED_NOTE,'cloud_disabled':True,
                'retryable_transport':False,'backoff':60,'latency_seconds':0.0,'usage':None,'usage_known':False}
    started=time.monotonic();stage='prepare_chart';timings={};usage=None;request_bytes=None
    ledger=None;ticket=None;budget=None;service_tier=None;validation_summary={}
    def mark(name):
        nonlocal stage
        timings[stage]=round(time.monotonic()-started,6);stage=name;progress(name)
    def metadata():
        return {'latency_seconds':time.monotonic()-started,'stage':stage,'timings_seconds':timings,
                'request_bytes':request_bytes,'network_timeout_seconds':timeout,'usage':usage,
                'validation_summary':validation_summary,
                'usage_known':usage is not None,'api_budget':budget,'service_tier':service_tier,'billing_note':'Missing usage does not establish zero cost.'}
    try:
        progress(stage)
        request_body=body(packet,model)
        payload=json.dumps(request_body,allow_nan=False).encode()
        if budget_root is not None:
            from v11_ai_budget import Ledger
            ledger=Ledger(budget_root)
            purpose=budget_purpose or ('management' if any(l.get('position') for l in packet['lanes'].values()) else 'entry')
            ticket=ledger.reserve(request_body,purpose,max_requests)
            budget=ledger.snapshot()
        request_bytes=len(payload);mark('await_response_headers')
        req=urllib.request.Request(ENDPOINT,data=payload,headers={'Authorization':'Bearer '+key,'Content-Type':'application/json'},method='POST')
        with opener(req,timeout=timeout) as response:
            mark('read_response')
            raw=response.read(2_000_001)
        mark('validate_response')
        if len(raw)>2_000_000:raise ValueError('Response too large')
        response=json.loads(raw)
        if not isinstance(response,dict):raise ValueError('Model response must be an object')
        usage=_usage(response);service_tier=response.get('service_tier')
        if ledger is not None:
            budget=ledger.settle(ticket,usage,service_tier)
            ticket=None
            if not budget.get('available'):raise ValueError('Budget pricing mismatch')
        decision=parse_response(response,packet,validation_summary)
        mark('complete')
        if time.monotonic()-started>timeout:
            return {'ok':False,'snapshot_id':packet['snapshot_id'],
                    'error':'Response completed after its deadline; decision discarded.',
                    **metadata(),'retryable_transport':True,'deadline_expired':True,'backoff':10}
        return {'ok':True,'snapshot_id':packet['snapshot_id'],'decision':decision,
                **metadata()}
    except urllib.error.HTTPError as e:
        if ticket is not None:
            try:budget=ledger.settle(ticket,None)
            except Exception:pass
        return {'ok':False,'snapshot_id':packet['snapshot_id'],**http_diagnostic(e),
                **metadata(),'backoff':60.1 if e.code==429 else 10}
    except Exception as e:
        # Never include exception text, headers, key, or server body in logs.
        if ticket is not None:
            try:budget=ledger.settle(ticket,usage,service_tier)
            except Exception:pass
        from v11_ai_budget import BudgetError
        cause=getattr(e,'reason',e)
        timeout_error=isinstance(cause,TimeoutError)
        message=('API budget request blocked ['+e.code+']; inspect the local budget report.' if isinstance(e,BudgetError) else
                 'Request timed out during '+stage+'. Network and server processing are not separable at this stage.'
                 if timeout_error else 'Model request failed: '+type(e).__name__)
        detail=error_detail(e,stage)
        if detail:message='Model output rejected ['+detail['validation_code']+']: '+detail['validation_message']
        return {'ok':False,'snapshot_id':packet['snapshot_id'],'error':message,
                **metadata(),**detail,'retryable_transport':timeout_error,'budget_error_code':e.code if isinstance(e,BudgetError) else None,'backoff':10}

def probe_access(key,model,opener=urllib.request.urlopen):
    """Metadata GET only: no Responses request, chart, generation, or activation."""
    from v12_ai_provider import cloud_allowed,DISABLED_NOTE
    if not cloud_allowed():return {'ok':False,'error':DISABLED_NOTE,'cloud_disabled':True,'stage':'disabled','latency_seconds':0.0}
    started=time.monotonic();stage='await_response_headers'
    try:
        req=urllib.request.Request('https://api.openai.com/v1/models/'+urllib.parse.quote(model,safe=''),
                                  headers={'Authorization':'Bearer '+key},method='GET')
        with opener(req,timeout=10) as response:
            stage='read_response';raw=response.read(65537)
        if len(raw)>65536:raise ValueError('Metadata too large')
        value=json.loads(raw)
        if not isinstance(value,dict) or value.get('id')!=model:raise ValueError('Model metadata mismatch')
        return {'ok':True,'stage':'complete','latency_seconds':time.monotonic()-started,
                'note':'Model metadata access works. Generation, credits, chart schema and trading speed are not yet verified.'}
    except urllib.error.HTTPError as e:
        return {'ok':False,**http_diagnostic(e),'stage':stage,'latency_seconds':time.monotonic()-started}
    except Exception as e:
        return {'ok':False,'error':'API access check failed: '+type(e).__name__,
                'stage':stage,'latency_seconds':time.monotonic()-started}
