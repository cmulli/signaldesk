"""Offline lossless wire, identity and budget regressions; no model/broker calls."""
import copy
import json
import unittest
from unittest.mock import patch
from v11_ai_benchmark import cache_examples, example, cost_projection
from v11_ai_client import body, model_packet, parse_response
from v11_ai_policy import validate
from v11_ai_wire import split, join, pack_frame, unpack_frame
from v113_compact_response import compact, expand, WIRE_SCHEMA, ACTIVE
from test_v11_ai import decision, wait

def response(value):
    return {'status':'completed','output':[{'type':'message','content':[
        {'type':'output_text','text':json.dumps(value)}]}]}

class CostFixTests(unittest.TestCase):
    def test_wire_recovers_all_bars_gaps_indicators_and_live_fields(self):
        for packet in cache_examples():
            original=copy.deepcopy(packet);wire=body(packet,'gpt-6.1-sol')
            frames={}
            for message in wire['input'][:3]:
                data=json.loads(message['content'][0]['text'])
                frames[data['chart_frame']]=unpack_frame(data['frame'])
            catalog=json.loads(wire['input'][3]['content'][0]['text'])['catalog']
            live=json.loads(wire['input'][4]['content'][0]['text'])['live_snapshot']
            self.assertEqual(join(frames,catalog,live),model_packet(packet))
            self.assertEqual(packet,original)
            self.assertTrue(all(len(f['bars'])==90 for f in frames.values()))

    def test_nonminute_timestamp_falls_back_without_rounding(self):
        frame=model_packet(example())['context']['frames']['M1']
        frame['bars'][5][0]+=.125
        packed=pack_frame(frame)
        self.assertNotIn('time_origin',packed)
        self.assertEqual(unpack_frame(packed),frame)

    def test_cache_changes_on_entry_metadata_and_old_chart_revision(self):
        packet=cache_examples()[1];a=body(packet,'gpt-6.1-sol')['input']
        changed=copy.deepcopy(packet);changed['lanes']['0DTE']['position']['entry']+=.01
        b=body(changed,'gpt-6.1-sol')['input']
        self.assertEqual(a[:3],b[:3]);self.assertNotEqual(a[3],b[3])
        changed['context']['frames']['M15']['bars'][0]['close']+=.01
        self.assertNotEqual(a[0],body(changed,'gpt-6.1-sol')['input'][0])

    def test_current_stop_peak_quantity_reason_and_identity_remain_live(self):
        packet=cache_examples()[1];a=body(packet,'gpt-6.1-sol')['input']
        for key,value in [('stop_spy',770),('peak_bid',2.8),('qty',2),('ai_reason','changed'),('buy_id','new-id')]:
            changed=copy.deepcopy(packet);changed['lanes']['0DTE']['position'][key]=value
            b=body(changed,'gpt-6.1-sol')['input']
            self.assertEqual(a[:-1],b[:-1]);self.assertNotEqual(a[-1],b[-1])
            self.assertEqual(join(*split(model_packet(changed))),model_packet(changed))

    def test_wait_enter_and_each_management_action_roundtrip_validate(self):
        flat=example();values=[(flat,decision(flat)),(flat,decision(flat,()))]
        held=example(1)
        for action in ('HOLD','EXIT','TIGHTEN'):
            rows=[]
            for name,lane in held['lanes'].items():
                p=lane['position'];row=wait(name)
                row.update(action=action,symbol=p['symbol'],position_id=p['buy_id'],reason='Observed thesis remains valid')
                if action=='TIGHTEN':
                    mid=sum(held['spy'][k] for k in ('bid','ask'))/2
                    key,level=next((k,v) for k,v in held['context']['levels'].items()
                        if v['kind']=='low' and p['stop_spy']<=v['price']-.05<mid)
                    row.update(stop_level_id=key,stop_spy=level['price']-.05)
                rows.append(row)
            values.append((held,{'snapshot_id':held['snapshot_id'],'regime':'TRANSITION','decisions':rows}))
        for packet,value in values:
            wire=compact(value)
            self.assertEqual(expand(wire),value)
            self.assertEqual(parse_response(response(wire),packet),value)
            validate(value,packet)

    def test_missing_active_identity_and_extra_fields_rejected(self):
        value=compact(decision(example()))
        for key in ('s','u','k','z','lo','hi'):
            bad=copy.deepcopy(value);del bad['decisions'][0][key]
            with self.assertRaises(ValueError):expand(bad)
        for key in ('p','quantity','stop_spy'):
            bad=copy.deepcopy(value);bad['decisions'][0][key]='bad'
            with self.assertRaises(ValueError):expand(bad)

    def test_wrong_snapshot_zone_stop_and_position_never_execute(self):
        packet=example();value=compact(decision(packet))
        for key,new in [('snapshot_id','old'),('hi',999),('z',999)]:
            bad=copy.deepcopy(value)
            if key=='snapshot_id':bad[key]=new
            else:bad['decisions'][0][key]=new
            with self.assertRaises(ValueError):parse_response(response(bad),packet)
        packet=example(1)
        value={'snapshot_id':packet['snapshot_id'],'regime':'TRANSITION','decisions':[
            {'l':name,'a':'HOLD','s':lane['position']['symbol'],'p':'wrong','r':'Hold thesis'}
            for name,lane in packet['lanes'].items()]}
        with self.assertRaises(ValueError):parse_response(response(value),packet)

    def test_short_reason_cap_and_nonfinite_number_rejected(self):
        packet=example();value=compact(decision(packet))
        value['decisions'][0]['r']='x'*81
        with self.assertRaises(ValueError):parse_response(response(value),packet)
        value['decisions'][0]['r']='valid';value['decisions'][0]['z']=float('nan')
        with self.assertRaises(ValueError):parse_response(response(value),packet)

    def test_schema_has_no_optional_or_extra_fields_in_any_action(self):
        variants=WIRE_SCHEMA['properties']['decisions']['items']['anyOf']
        self.assertEqual(len(variants),len(ACTIVE))
        for variant in variants:
            self.assertEqual(set(variant['required']),set(variant['properties']))
            self.assertFalse(variant['additionalProperties'])
            self.assertEqual(variant['properties']['r']['maxLength'],80)

    def test_warm_cases_keep_same_fill_metadata_with_new_snapshot_and_quotes(self):
        cases=cache_examples()
        for index in (2,4,6,8):
            a,b=cases[index-1:index+1]
            self.assertEqual(body(a,'gpt-6.1-sol')['input'][:-1],body(b,'gpt-6.1-sol')['input'][:-1])
            self.assertNotEqual(a['snapshot_id'],b['snapshot_id'])
            self.assertNotEqual(a['spy'],b['spy'])

    def test_no_budget_cadence_or_deadline_relaxation(self):
        from v11_ai_limits import DAILY_DOLLARS, MANAGEMENT_RESERVE_DOLLARS, RESPONSE_SECONDS, EVENT_REQUEST_SECONDS, HELD_REQUEST_SECONDS, FLAT_REQUEST_SECONDS
        self.assertEqual((DAILY_DOLLARS,MANAGEMENT_RESERVE_DOLLARS,RESPONSE_SECONDS,EVENT_REQUEST_SECONDS,HELD_REQUEST_SECONDS,FLAT_REQUEST_SECONDS),(20,2,8,8,10,25))
        self.assertFalse(cost_projection([])['passed'])

if __name__=='__main__':unittest.main()
