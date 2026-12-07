"""Cacheable presentation of an entire current snapshot. No remembered decisions.
All values are sent on every request; a cache miss is informationally identical.
"""
import copy
import json
from decimal import Decimal

REVISION = 'chart-cache-3'
FORMAT = """The as-of packet is split into reusable chart data and a final live snapshot.
Merge chart_frame messages into context.frames using their frame labels.
The catalog message supplies context.levels (except known_at) and candidate contract metadata.
The final live snapshot supplies context.level_known_at: default applies to every level,
with per-ID overrides; reattach known_at to each catalog level. candidate_quotes attach to
same-ID candidates. catalog.lane_history restores recent_trades on each named lane. Everything else in the final snapshot retains its original meaning.
Only the final snapshot supplies current snapshot_id, captured_at, quotes, positions and account.
No image is supplied in V11.3. Read the complete numeric OHLCV chart rows and indicators.
For a chart frame with time_origin/time_unit_seconds, its ts column is an offset:
absolute bar start = time_origin + ts * time_unit_seconds. Offsets preserve gaps
and overnight intervals; never assume adjacent rows are consecutive minutes.
If bar_price_offsets is present, those named price columns contain signed dollar
changes from the SAME row's open: absolute price = open + offset. EMA/VWAP and
all other columns remain absolute. No prices or candles are discarded or rounded again.
All chart information is present in this request, even on a cache miss. No prior decision is consent.
catalog.context_static restores named context fields. catalog.market_evidence supplies
the current completed-bar observations. catalog.position_static supplies named position
fields for each lane; merge with that lane's live position, only when the lane is held.
The complete request includes every field; refreshes update cached content immediately.
"""

def encode(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False)

def pack_frame(frame):
    """Lossless minute offsets; absolute times retained if a row is not aligned."""
    frame=copy.deepcopy(frame)
    rows=frame['bars']
    if rows and all(type(row[0]) in (int,float) for row in rows):
        origin=rows[0][0]
        offsets=[(Decimal(str(row[0]))-Decimal(str(origin)))/60 for row in rows]
        if all(offset==offset.to_integral_value() for offset in offsets):
            frame.update(time_origin=origin,time_unit_seconds=60)
            for row,offset in zip(rows,offsets):row[0]=int(offset)
    columns=frame.get('bars_columns',[])
    price_names=('high','low','close')
    if 'open' in columns and all(name in columns for name in price_names):
        oi=columns.index('open'); indexes=[columns.index(n) for n in price_names]
        if all(type(row[oi]) in (int,float) and all(type(row[i]) in (int,float) for i in indexes) for row in rows):
            frame['bar_price_offsets']=list(price_names)
            for row in rows:
                origin=Decimal(str(row[oi]))
                for i in indexes:
                    delta=Decimal(str(row[i]))-origin
                    row[i]=int(delta) if delta==delta.to_integral_value() else float(delta)
    return frame

def unpack_frame(frame):
    frame=copy.deepcopy(frame)
    if 'bar_price_offsets' in frame:
        columns=frame['bars_columns'];oi=columns.index('open')
        for name in frame.pop('bar_price_offsets'):
            i=columns.index(name)
            for row in frame['bars']:
                row[i]=float(Decimal(str(row[oi]))+Decimal(str(row[i])))
    if 'time_origin' in frame:
        origin=Decimal(str(frame.pop('time_origin')));unit=frame.pop('time_unit_seconds')
        for row in frame['bars']:row[0]=float(origin+Decimal(row[0])*unit)
    return frame

def split(value):
    value=copy.deepcopy(value)
    frames=value['context'].pop('frames')
    levels=value['context'].pop('levels')
    receipts={k:v['known_at'] for k,v in levels.items()}
    # Receipt times are current provenance, never a reason to invalidate a historical prefix.
    default=next(iter(receipts.values()),None)
    value['context']['level_known_at']={'default':default,'overrides':{k:v for k,v in receipts.items() if v!=default}}
    catalog={'levels':{k:{field:v for field,v in row.items() if field!='known_at'} for k,row in levels.items()},
             'candidates':{k:{field:v for field,v in row.items() if field!='quote'} for k,row in value['candidates'].items()}}
    catalog['lane_history']={k:row.pop('recent_trades') for k,row in value['lanes'].items() if 'recent_trades' in row}
    catalog['context_static']={k:value['context'].pop(k) for k in
        ('premarket','prior_session','history_note','numeric_precision','bar_status') if k in value['context']}
    if 'market_evidence' in value:catalog['market_evidence']=value.pop('market_evidence')
    # Cache only explicitly selected entry metadata. Current stop, peak, review,
    # reason, quantities and unknown future position fields remain in the live tail.
    fields=('contract','entry','time','expiry','entry_fee','observed_at','level','entry_type',
            'vwap_entry','confirmation_time','confirmation_reason','strategy_owner','policy_version',
            'ai_snapshot_id','ai_decision_received_at')
    catalog['position_static']={}
    for name,lane in value['lanes'].items():
        position=lane.get('position')
        if position:
            catalog['position_static'][name]={k:position.pop(k) for k in fields if k in position}
    value['candidate_quotes']={k:row['quote'] for k,row in value.pop('candidates').items()}
    return frames,catalog,value

def join(frames,catalog,live):
    # Used for round-trip verification; trading continues to validate the original snapshot.
    value=copy.deepcopy(live);value['context']['frames']=copy.deepcopy(frames)
    value['context'].update(copy.deepcopy(catalog['context_static']))
    if 'market_evidence' in catalog:value['market_evidence']=copy.deepcopy(catalog['market_evidence'])
    for name,metadata in catalog['position_static'].items():
        value['lanes'][name]['position'].update(copy.deepcopy(metadata))
    receipts=value['context'].pop('level_known_at')
    value['context']['levels']={k:{**copy.deepcopy(v),'known_at':receipts['overrides'].get(k,receipts['default'])}
                                for k,v in catalog['levels'].items()}
    for name,history in catalog['lane_history'].items():value['lanes'][name]['recent_trades']=copy.deepcopy(history)
    quotes=value.pop('candidate_quotes')
    value['candidates']={k:{**copy.deepcopy(v),'quote':quotes[k]} for k,v in catalog['candidates'].items()}
    return value

def messages(value,image_url):
    frames,catalog,live=split(value)
    breakpoint={'mode':'explicit','ttl':'30m'}
    result=[]
    # Slowly changing frames first: M1 updates must not invalidate M15 or M5.
    for label in ('M15','M5','M1'):
        result.append({'role':'user','content':[{'type':'input_text',
            'text':encode({'chart_frame':label,'frame':pack_frame(frames[label])}),
            'prompt_cache_breakpoint':dict(breakpoint)}]})
    content=[{'type':'input_text','text':encode({'catalog':catalog})}]
    if image_url:content.append({'type':'input_image','image_url':image_url,'detail':'high'})
    content.append({'type':'input_text','text':'End of completed chart and catalog. Current snapshot follows.',
                    'prompt_cache_breakpoint':dict(breakpoint)})
    result.append({'role':'user','content':content})
    result.append({'role':'user','content':[{'type':'input_text','text':encode({'live_snapshot':live})}]})
    return result
