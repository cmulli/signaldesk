"""Safe local validation evidence. Never retain model text, credentials or headers."""
import json
import math

REVISION='validation-details-1'
MESSAGES={
 'Model response must be an object':'RESPONSE_OBJECT',
 'Response too large':'RESPONSE_SIZE',
 'Budget pricing mismatch':'BUDGET_PRICING',
 'Incomplete model response':'RESPONSE_INCOMPLETE',
 'Unexpected model output type':'OUTPUT_TYPE',
 'Model refusal or unsupported content':'OUTPUT_CONTENT',
 'Exactly one decision response required':'OUTPUT_COUNT',
 'Duplicate JSON key':'DUPLICATE_JSON_KEY',
 'Nonfinite JSON':'NONFINITE_JSON',
 'Decision fields invalid':'DECISION_FIELDS',
 'Snapshot mismatch':'SNAPSHOT_ID',
 'Regime invalid':'REGIME',
 'Exactly two ordered lanes required':'LANE_ORDER',
 'Action fields invalid':'ACTION_FIELDS',
 'Action invalid':'ACTION',
 'Invalid text field':'TEXT_FIELD',
 'Invalid numeric field':'NUMERIC_FIELD',
 'Reason required':'REASON_REQUIRED',
 'Entry lane unavailable':'ENTRY_LANE',
 'Contract not offered':'CONTRACT',
 'Unknown structure':'STRUCTURE',
 'Entry zone invalid':'ENTRY_ZONE',
 'Position identity mismatch':'POSITION_ID',
 'Inactive entry fields must be empty':'INACTIVE_ENTRY_FIELDS',
 'Open position requires explicit management':'MANAGEMENT_REQUIRED',
 'WAIT fields not empty':'WAIT_FIELDS',
 'Stop evidence invalid':'STOP_LEVEL',
 'Stop not grounded in supplied level':'STOP_VALUE',
 'Stop must be loss-side':'STOP_SIDE',
 'Cannot loosen stop':'STOP_LOOSENING',
 'Inactive stop fields must be empty':'INACTIVE_STOP_FIELDS',
 'Opposite exposure across lanes':'OPPOSITE_EXPOSURE',
}

def error_detail(error,stage):
    if stage!='validate_response':return {}
    if isinstance(error,json.JSONDecodeError):
        return {'validation_code':'INVALID_JSON','validation_message':'Response contained invalid JSON'}
    # Exact allowlist only. Never echo arbitrary exception or provider text.
    if type(error) is ValueError and str(error) in MESSAGES:
        return {'validation_code':MESSAGES[str(error)],'validation_message':str(error)}
    return {}

def number(value):
    return value if type(value) in (int,float) and abs(value)<=1_000_000 and math.isfinite(value) else None

def summarize(value,packet):
    """Bounded numerical/boolean facts for offline validation; no model strings."""
    if not isinstance(value,dict):return {'decision_object':False}
    rows=value.get('decisions')
    result={'decision_object':True,'snapshot_matches':value.get('snapshot_id')==packet.get('snapshot_id'),
            'decision_count':len(rows) if isinstance(rows,list) else None,'lanes':[]}
    if not isinstance(rows,list):return result
    spy=packet.get('spy',{});mid=(spy.get('bid',0)+spy.get('ask',0))/2
    result['captured_spy_mid']=number(mid)
    levels=packet.get('context',{}).get('levels',{});candidates=packet.get('candidates',{})
    for i,d in enumerate(rows[:3]):
        if not isinstance(d,dict):result['lanes'].append({'index':i,'action_object':False});continue
        name=d.get('lane');action=d.get('action');symbol=d.get('symbol');structure=d.get('structure_id');stop_id=d.get('stop_level_id')
        candidate=candidates.get(symbol) if isinstance(symbol,str) else None
        level=levels.get(stop_id) if isinstance(stop_id,str) else None
        lane=packet.get('lanes',{}).get(name,{}) if isinstance(name,str) else {}
        pos=lane.get('position') or {};side=(candidate or {}).get('contract',{}).get('option_type') if action=='ENTER' else pos.get('side')
        r={'index':i,'lane':name if name in ('0DTE','NEXT') else 'INVALID',
           'action':action if action in ('WAIT','ENTER','HOLD','EXIT','TIGHTEN') else 'INVALID',
           'field_count':len(d),'reason_length':len(d['reason']) if isinstance(d.get('reason'),str) else None,
           'symbol_offered':bool(candidate),'structure_known':isinstance(structure,str) and structure in levels,
           'stop_level_known':bool(level),'lane_held':bool(pos),'lane_pending':bool(lane.get('pending')),
           'position_matches':bool(pos) and d.get('position_id')==pos.get('buy_id') and symbol==pos.get('symbol')}
        for k in ('entry_low','entry_high','stop_spy'):r[k]=number(d.get(k))
        if r['entry_low'] is not None and r['entry_high'] is not None:
            r['zone_width']=r['entry_high']-r['entry_low']
            r['zone_contains_capture']=r['entry_low']<=mid<=r['entry_high']
        r['expected_stop']=number(level.get('price',0)+(-.05 if side=='CALL' else .05)) if level and side in ('CALL','PUT') else None
        result['lanes'].append(r)
    return result
