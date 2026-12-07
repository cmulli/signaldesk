"""Short wire keys and omitted inactive fields; original validator stays authoritative."""
import copy
from v11_ai_policy import FIELDS, SCHEMA

KEYS = {'lane':'l','action':'a','symbol':'s','position_id':'p','structure_id':'u',
        'stop_level_id':'k','stop_spy':'z','entry_low':'lo','entry_high':'hi','reason':'r'}
ACTIVE = {
    'WAIT': ('lane','action','reason'),
    'ENTER': ('lane','action','symbol','structure_id','stop_level_id','stop_spy','entry_low','entry_high','reason'),
    'HOLD': ('lane','action','symbol','position_id','reason'),
    'EXIT': ('lane','action','symbol','position_id','reason'),
    'TIGHTEN': ('lane','action','symbol','position_id','stop_level_id','stop_spy','reason'),
}
WIRE_SCHEMA = copy.deepcopy(SCHEMA)
variants = []
for action, names in ACTIVE.items():
    props = {KEYS[name]:copy.deepcopy(FIELDS[name]) for name in names}
    props['a']['enum'] = [action]
    props['r']['maxLength'] = 80
    variants.append({'type':'object','properties':props,'required':list(props),'additionalProperties':False})
WIRE_SCHEMA['properties']['decisions']['items'] = {'anyOf':variants}
FORMAT = '''Response uses short keys: l=lane, a=action, s=symbol, p=position_id,
u=structure_id, k=stop_level_id, z=stop_spy, lo=entry_low, hi=entry_high, r=reason.
Return only fields required by the selected action's schema. Omit inactive fields;
the host fills only their fixed empty-string/zero defaults, never a missing active value.
Use exact supplied symbol, position ID and level IDs. Reasons: 80 characters maximum;
state specific evidence concisely. Top-level snapshot_id/regime/decisions are unchanged.
'''

def expand(value):
    if not isinstance(value,dict) or set(value)!=set(SCHEMA['required']):
        raise ValueError('Decision fields invalid')
    rows=value['decisions']
    if not isinstance(rows,list):raise ValueError('Action fields invalid')
    result=copy.deepcopy(value)
    for index,row in enumerate(rows):
        if not isinstance(row,dict):raise ValueError('Action fields invalid')
        action=row.get('a')
        if not isinstance(action,str) or action not in ACTIVE:
            raise ValueError('Action invalid')
        names=ACTIVE[action]
        if set(row)!={KEYS[n] for n in names}:raise ValueError('Action fields invalid')
        out={name:('' if spec['type']=='string' else 0) for name,spec in FIELDS.items()}
        out.update({name:row[KEYS[name]] for name in names})
        result['decisions'][index]=out
    return result

def compact(value):
    """Test helper for the transport contract, never used to bypass validation."""
    out=copy.deepcopy(value)
    out['decisions']=[{KEYS[n]:row[n] for n in ACTIVE[row['action']]} for row in value['decisions']]
    return out
