"""AI is the only entry owner. Local protections never wait for inference."""
from v113_storage_health import entry_problem as storage_problem
from v11_rules import trusted_spy
import copy
import math
import uuid
from datetime import datetime
from v11_engine import Engine as BrokerEngine
from v11_execution import MAX_EXIT_ORDERS
from v11_entries import price_ceiling
from v11_rules import ET, fresh
from v11_indicators import session_metrics, opening_range_from_bars
from v11_ai_features import session, digest
from v11_ai_policy import POLICY, validate
from v11_ai_limits import RESPONSE_SECONDS, ENTRY_SEND_SECONDS, HELD_REQUEST_SECONDS, FLAT_REQUEST_SECONDS
from v11_ai_plans import Observation, chart_key
from v11_ai_limits import MANAGEMENT_APPLY_SECONDS, EVENT_REQUEST_SECONDS, DEGRADED_REVIEW_SECONDS, RECOVERY_REVIEWS
from v113_evidence import describe, lane_evidence, event_key, event_reason
from v12_estop import EStopMixin
from v12_triggers import Scheduler
from v11_ai_limits import HELD_REVIEW_STALE_SECONDS
import v12_local_rules as local_rules  # V12.1 chop guard / profit lock (non-AI, see file)
import v12_exit_evidence  # V12.2 AI exit evidence (OFF unless AI_EXIT_EVIDENCE_ENABLED / AI_FAST_REVIEWS_ENABLED)

class Engine(EStopMixin, BrokerEngine):
    def __init__(self,state=None,emit=lambda r:None,worker=None):
        super().__init__(state,emit,worker)
        self.s['strategy_owner']=POLICY
        self.s['config'].update(target_percent=None,target_percent_by_lane={'0DTE':None,'NEXT':None},
            trail_activation_percent=None,trail_percent=None,ai_dynamic_exits=True,
            ai_entry_response_seconds=RESPONSE_SECONDS,ai_management_response_seconds=RESPONSE_SECONDS,ai_entry_send_seconds=ENTRY_SEND_SECONDS,ai_entry_mode="DIRECT",ai_outage_exit_seconds=None,ai_degraded_review_seconds=DEGRADED_REVIEW_SECONDS,
            ai_degraded_policy='local_structure_premium_session_until_recovery_or_session_exit',
            ai_flat_request_seconds=FLAT_REQUEST_SECONDS,ai_held_request_seconds=HELD_REQUEST_SECONDS)
        self.s['config'].pop('ai_plan_seconds',None)
        self.s['config'].update(ai_entry_start_minute=570,build_revision='v12.0',initial_stop_percent=None,
            broker_held_stop=True,broker_emergency_stop_percent=50,ai_scheduling='event-driven',daily_loss_lock_enabled=False)
        self.s.setdefault('ai_last_exit',{'0DTE':0,'NEXT':0})
        self.s['ai']={'mode':'AI PAPER','configured':False,'status':'Configure AI and pass the local connection test',
                      'policy':POLICY,'entry_mode':'DIRECT','last_response':0,'regime':'UNCERTAIN','accepted':0,'rejected':0,'error':''}
        self.context={};self.ai_ready=False;self.epoch=uuid.uuid4().hex;self.pending_packet=None
        self.seq=0;self.last_applied=0;self.next_request=0;self.last_capture=0;self.last_event_key=None
        self.local_evidence_key=None;self.local_evidence={}
        self.observation=None;self.packet_chart_key=None
        self.deferred_reviews={}
        self.api_budget=None;self.api_budget_at=0
        self.scheduler=Scheduler()
        self.local_rules_active=False  # V12.1: SPY_V12_TRADER turns the v12_local_rules on; bare engines (tests) keep V12.0 behavior
        self.s.setdefault('ai_recovery',{'required':False,'successes':0,'last_capture':0})
        if self.s['ai_recovery']['required'] or any(l.get('position') for l in self.s['lanes'].values()):
            self.s['ai_recovery'].update(required=True,successes=0,last_capture=0)
        for l in self.s['lanes'].values():
            l['cooldown']=0  # AI owns re-entry timing; broker reconciliation still applies.
            if l.get('pending') and l['pending']['kind']=='buy':l['pending']['cancel_reason']='Restart retires AI entry consent'
            if l.get('position') and l['position'].get('strategy_owner')!=POLICY:
                self.s['review']='Unknown strategy owner in V11 state; reconcile in Webull'

    def event(self,event_type,now,**fields):
        if event_type in ('ai_action_rejected','entry_lifecycle') and getattr(self,'local_rules_active',False) and fields.get('state',event_type)!='filled':
            try:self.scheduler.entry_missed(now,fields.get('reason'))  # V12.3: re-ask after a missed AI entry (flag-gated)
            except Exception:pass
        if event_type in ('ai_action','ai_action_rejected','ai_review_wait','ai_review_retired','entry_requested','exit_trigger') and fields.get('lane') and 'ai' in self.s:
            self.s['ai'].setdefault('lane_outcomes',{})[fields['lane']]={'time':now,'event':event_type,**fields}
        return super().event(event_type,now,**fields)

    def configure(self,ready,note):
        if self.s['ai_recovery']['required']:self.s['ai_recovery'].update(successes=0,last_capture=0)
        self.pending_packet=None;self.observation=None;self.deferred_reviews.clear()
        for lane in self.s['lanes'].values():
            if lane.get('pending') and lane['pending']['kind']=='buy':lane['pending']['cancel_reason']='AI configuration changed; entry consent retired'
        self.ai_ready=bool(ready);self.s['ai'].update(configured=bool(ready),status=note)

    def position_signature(self):
        return {n:(l['position']['buy_id'] if l.get('position') else '',
                   l['pending'].get('id','unsent') if l.get('pending') else '') for n,l in self.s['lanes'].items()}

    def reentry_problem(self,name,now):
        last=self.s['ai_last_exit'].get(name,0)
        if not last:return ''
        b=self.s['broker']
        if any(b.get(op+'_started_at',b.get(op+'_at',0))<=last or
               not 0<=now-b.get(op+'_at',0)<=30 or b.get(op+'_error')
               for op in ('balance','positions','open_orders')):
            return 'Re-entry waiting for broker snapshots requested after confirmed close'
        previous=next((x for x in reversed(self.s['trades']) if x.get('lane')==name),None)
        if not previous:return 'Re-entry close record unavailable'
        if b.get('positions',{}).get(previous['symbol'],0) or previous['sell_id'] in b.get('open_orders',[]):
            return 'Re-entry waiting for broker-confirmed closure and no closing order'
        return ''

    def eligible_gate(self,now,spy,recovery_probe=False):
        cal=session(now)
        if not cal['entry']:return 'AI entries eligible 09:30 to one hour before session close ET'
        if storage_problem(self.s,now):return storage_problem(self.s,now)
        if not self.ai_ready:return 'AI setup / connection test required'
        if self.s['ai_recovery']['required'] and not recovery_probe:return 'AI recovery: two fresh successful reviews required before new entries'
        if self.api_budget is not None and (not self.api_budget.get('entry_allowed') or not 0<=now-self.api_budget_at<=3):return 'API budget unavailable or reserved for existing positions'
        if self.s['account_guard'].get('locked'):return '5% flat-account profit lock active'
        if self.s.get('stop_when_flat'):return 'Stop when flat requested'
        if not self.context.get('ready'):return 'Warming complete M1/M5/M15 history (200 bars each)'
        if not self.s.get('vwap',{}).get('ready'):return 'Current complete session bars required'
        if not fresh(spy,now,3) or not trusted_spy(spy) or spy['ask']-spy['bid']>.100000001:return 'SPY quote unhealthy'
        if not self.s.get('healthy_since') or now-self.s['healthy_since']<60:return 'SPY 60-second health warmup'
        for l in self.s['lanes'].values():
            p=l.get('position')
            if p and p.get('exit_reason'):return 'Position exit active: '+p['exit_reason']
            if p and now-p.get('ai_review_at',0)>HELD_REVIEW_STALE_SECONDS:return 'Existing-position review older than %ds; new entries paused'%HELD_REVIEW_STALE_SECONDS
        return self.broker_problem(now)

    def entry_gate(self,side,spy,now):
        # Numerical midpoint argument retained for the broker interface. No VWAP-side strategy gate.
        if storage_problem(self.s,now) or self.s.get('stop_when_flat') or self.broker_problem(now):return False
        return all(not (l.get('position') and l['position']['side']!=side) and
                   not (l.get('pending') and l['pending']['contract']['option_type']!=side) for l in self.s['lanes'].values())

    def working_entry_reason(self,pending,now,good,mid,in_session,minute):
        if storage_problem(self.s,now):return storage_problem(self.s,now)
        if pending.get('strategy_owner')!=POLICY:return 'Unknown AI entry owner'
        if pending.get('cancel_reason'):return pending['cancel_reason']
        if self.s['ai_recovery']['required']:return 'AI recovery blocks new buys'
        name=next((n for n,l in self.s['lanes'].items() if l.get('pending') is pending),None)
        if name and self.reentry_problem(name,now):return self.reentry_problem(name,now)
        # HNI-45 fill fix (live): a TRANSMITTED entry rests up to FILL_FIX_SHADOW_WINDOW_SECONDS after send before 'chart changed' /
        # 'decision expired' may cancel it (the 3 s deadline used to cancel marketable orders that then filled anyway).
        _rest=bool(getattr(self,'local_rules_active',False) and getattr(local_rules,'FILL_FIX_LIVE_ENABLED',False) and pending.get('id')
                   and isinstance(pending.get('sent_at'),(int,float)) and now-pending['sent_at']<getattr(local_rules,'FILL_FIX_SHADOW_WINDOW_SECONDS',8.0))
        if pending.get('ai_chart_key')!=chart_key(self.context) and not _rest:return 'Completed chart changed after AI decision'
        if self.api_budget is not None and (not self.api_budget.get('entry_allowed') or not 0<=now-self.api_budget_at<=3):return 'API entry budget unavailable'
        if now>=pending.get('entry_deadline',0) and not _rest:return 'AI entry decision expired'
        if not session(now)['entry'] or not in_session:return 'AI entry session ended'
        if not self.ai_ready or self.s.get('stop_when_flat'):return 'AI unavailable or stop requested'
        if self.s['account_guard'].get('locked'):return '5% flat-account profit lock active'
        if not good or mid is None:return 'SPY quote unhealthy'
        if not self.s.get('vwap',{}).get('ready') or not self.context.get('ready'):return 'Chart context unavailable'
        _zr=local_rules.entry_zone_reason(pending['contract']['option_type'],mid,pending['entry_low'],pending['entry_high'],pending['stop_spy'],getattr(self,'local_rules_active',False),'SPY left AI approved entry zone')  # V12.4 zone tolerance (strict when off)
        if _zr:return _zr
        side=pending['contract']['option_type'];sign=1 if side=='CALL' else -1
        if sign*(mid-pending['stop_spy'])<=0:return 'AI setup invalidated'
        for l in self.s['lanes'].values():
            if l.get('position') and (l['position']['side']!=side or l['position'].get('exit_reason') or now-l['position'].get('ai_review_at',0)>HELD_REVIEW_STALE_SECONDS):return 'Opposite exposure or management overdue'
            if l.get('pending') and l['pending']['contract']['option_type']!=side:return 'Opposite order exists'
        return self.broker_problem(now,working_buy=True)

    def send_order(self,name,pending,price,now):
        ok=super().send_order(name,pending,price,now)
        # HNI-45 fill fix (live): once transmitted, the entry may rest/reprice (within its cap) for the fill-fix window.
        if (ok and pending.get('kind')=='buy' and 'entry_deadline' in pending and getattr(self,'local_rules_active',False)
                and getattr(local_rules,'FILL_FIX_LIVE_ENABLED',False)):
            window=now+getattr(local_rules,'FILL_FIX_SHADOW_WINDOW_SECONDS',8.0)
            pending['entry_deadline']=max(pending['entry_deadline'],window)
            pending['setup_expires_at']=max(pending.get('setup_expires_at',0),window)
        return ok

    def make_packet(self,now,spy,quotes,contracts):
        held=any(l.get('position') for l in self.s['lanes'].values())
        key=event_key(spy,self.context)
        if not self.ai_ready or self.pending_packet or self.deferred_reviews:return None
        if not held and any(l.get('pending') for l in self.s['lanes'].values()):return None
        if not session(now)['open']:return None
        if not held and self.eligible_gate(now,spy,recovery_probe=True):return None
        if not fresh(spy,now,3):return None
        if not self.s.get('vwap',{}).get('ready') or not self.context.get('ready') or not 0<=now-self.context.get('asof',0)<=30:return None
        # Fresh option evidence is mandatory for a management review heartbeat.
        for l in self.s['lanes'].values():
            if l.get('position') and self.buy_quote_reason({'entry_price_cap':float('inf')},quotes.get(l['position']['symbol']),now,limit=3):
                # Held premium is allowed outside entry bounds, but not stale/delayed quotes.
                q=quotes.get(l['position']['symbol'])
                if not fresh(q,now,3) or q.get('delay')!=0 or q.get('bid_size',0)<1:return None
        positions=[l['position'] for l in self.s['lanes'].values() if l.get('position')]
        trigger=(self.scheduler.held_reason(now,spy,positions,quotes,self.context) if held else
                 self.scheduler.flat_reason(now,spy,self.context,self.s.get('vwap',{}).get('value'),self.s.get('range')))
        self.s['ai']['next_trigger_note']=trigger or ('Waiting for a held-position trigger or %ds heartbeat'%self.scheduler_held_heartbeat() if held else 'Live watcher: waiting for a momentum burst, M1/M5 break, VWAP cross or major level (safety check every %ds)'%self.scheduler_flat_gap())
        if not trigger:return None
        event_due=True
        offered={};day=session(now)['day'];future=sorted({c['expiration_date'] for c in contracts if c['expiration_date']>day})
        for c in contracts:
            q=quotes.get(c['symbol']);lane='0DTE' if c['expiration_date']==day else 'NEXT' if future and c['expiration_date']==future[0] else None
            if lane and c.get('root_symbol')=='SPY' and float(c.get('multiplier',0))==100 and c.get('def_type')=='STANDARD' and not self.buy_quote_reason({},q,now,limit=5):  # offer up to 5 s old; execution still requires 3 s
                offered[c['symbol']]={'lane':lane,'contract':copy.deepcopy(c),'quote':copy.deepcopy(q)}
        self.seq+=1;sid=self.epoch+':'+str(self.seq)
        packet={'policy':POLICY,'snapshot_id':sid,'seq':self.seq,'captured_at':now,'epoch':self.epoch,
                'signature':self.position_signature(),'spy':copy.deepcopy(spy),'candidates':offered,
                'context':copy.deepcopy(self.context),'session':session(now),'vwap':copy.deepcopy(self.s['vwap']),
                'account':copy.deepcopy(self.s.get('account_summary',{})),
                'lanes':{n:{'position':copy.deepcopy(l.get('position')),'pending':bool(l.get('pending')),
                            'last_exit':self.s['ai_last_exit'][n],
                            'recent_trades':[{k:x.get(k) for k in ('side','symbol','entry','exit','exit_time','gross','reason')}
                                             for x in self.s['trades'] if x.get('lane')==n][-6:],
                            'quote':copy.deepcopy(quotes.get(l['position']['symbol'])) if l.get('position') else None}
                          for n,l in self.s['lanes'].items()}}
        packet['market_evidence']=describe(self.context)
        packet['review_trigger']=trigger if event_due else 'Periodic review'
        for name,lane in packet['lanes'].items():lane['management_evidence']=lane_evidence(self.s['lanes'][name],lane.get('quote'),spy,now)
        if self.local_rules_active and local_rules.AI_EXIT_EVIDENCE_ENABLED:  # V12.2: let the AI see the move fading (it still decides)
            for name,lane in packet['lanes'].items():
                if lane.get('position'):lane['management_evidence']['exit_evidence']=v12_exit_evidence.exit_evidence(lane['position'],self.context,spy,lane.get('quote'),now)
        packet['evidence_hash']=digest(packet)
        self.last_capture=now;self.last_event_key=key
        self.s['ai']['last_snapshot_at']=now
        self.s['ai']['last_review_trigger']=packet['review_trigger']
        self.pending_packet=packet;self.next_request=now+(HELD_REQUEST_SECONDS if held else FLAT_REQUEST_SECONDS)
        self.scheduler.mark_call(now,spy,positions,quotes,packet['review_trigger'])
        self.observation=Observation(now,spy);self.packet_chart_key=chart_key(self.context)
        self.event('ai_snapshot',now,packet=packet)
        return copy.deepcopy(packet)

    def scheduler_held_heartbeat(self):
        import v12_triggers;return int(v12_triggers.HELD_HEARTBEAT)

    def scheduler_flat_gap(self):
        import v12_triggers;return int(v12_triggers.FLAT_MIN_GAP)

    def require_recovery(self,now,reason):
        state=self.s['ai_recovery']
        if not state['required']:self.event('ai_recovery_required',now,reason=reason)
        state.update(required=True,successes=0,last_capture=0,reason=reason)

    def recovery_success(self,packet,now):
        state=self.s['ai_recovery']
        if not state['required'] or self.deferred_reviews:return
        # Every held lane must have actually applied this exact fresh review.
        if any(l.get('position') and (l['position'].get('exit_reason') or l['position'].get('ai_review_at')!=packet['captured_at']) for l in self.s['lanes'].values()):return
        if state['last_capture'] and packet['captured_at']-state['last_capture']<EVENT_REQUEST_SECONDS:return
        state['successes']+=1;state['last_capture']=packet['captured_at']
        if state['successes']>=RECOVERY_REVIEWS:
            state.update(required=False,reason='Fresh review recovery completed')
            self.event('ai_recovered',now,snapshot_id=packet['snapshot_id'],reviews=state['successes'])

    def model_failure(self,now,reason):
        # V12: a slow, failed or rejected reply is treated as HOLD. Positions keep
        # their current AI stop and the broker emergency stop; nothing is forced closed.
        self.pending_packet=None
        held=any(l.get('position') for l in self.s['lanes'].values())
        self.s['ai']['status']=reason+(' - treated as HOLD' if held else '')
        self.s['ai']['error']=reason
        self.s['ai']['failures']=self.s['ai'].get('failures',0)+1
        self.s['ai']['rejected']+=1;self.event('ai_unavailable',now,reason=reason)

    def apply_decision(self,result,now,spy,quotes,contracts):
        packet=self.pending_packet;self.pending_packet=None
        try:
            if not packet:raise ValueError('No outstanding snapshot')
            if result.get('snapshot_id')!=packet['snapshot_id']:raise ValueError('Response snapshot mismatch')
            if packet['epoch']!=self.epoch or packet['seq']<=self.last_applied:raise ValueError('Replayed response')
            if packet['signature']!=self.position_signature():raise ValueError('Account position/order state changed')
            if not 0<=now-packet['captured_at']<=RESPONSE_SECONDS:raise ValueError('AI management response expired')
            if not fresh(spy,now,3) or not trusted_spy(spy) or spy['ask']-spy['bid']>.100000001:raise ValueError('Current SPY quote unhealthy')
            if not self.ai_ready:raise ValueError('AI configuration disabled')
            if not self.s.get('vwap',{}).get('ready') or not 0<=now-packet['context'].get('asof',0)<=30:raise ValueError('Chart context expired')
            decisions=validate(result['decision'],packet)
            self.last_applied=packet['seq']
            self.s['ai'].update(last_response=now,regime=result['decision']['regime'],status='AI response validated',error='')
            self.s['ai']['accepted']+=1
            self.s['ai']['last_model_requests']=[{**{k:d[k] for k in ('lane','action','reason')},'captured_at':packet['captured_at'],'received_at':now,'snapshot_id':packet['snapshot_id']} for d in decisions]
            for d in decisions:
                name=d['lane'];lane=self.s['lanes'][name];p=lane.get('position');action=d['action']
                if p:
                    review={'decision':copy.deepcopy(d),'captured_at':packet['captured_at'],
                            'snapshot_id':packet['snapshot_id'],'epoch':packet['epoch'],
                            'signature':copy.deepcopy(packet['signature']),
                            'context_asof':packet['context'].get('asof',0)}
                    if self.apply_management(review,now,spy,quotes)=='wait':
                        self.deferred_reviews[name]=review
                        self.event('ai_review_wait',now,lane=name,position_id=p['buy_id'],
                                   snapshot_id=packet['snapshot_id'],deadline=packet['captured_at']+MANAGEMENT_APPLY_SECONDS,
                                   reason='Awaiting fresh held-option quote',quote=quotes.get(p['symbol']))
                elif action=='ENTER':
                    reason=self.eligible_gate(now,spy) or self.reentry_problem(name,now)
                    if self.local_rules_active:reason=reason or local_rules.chop_block(self.context)
                    if self.local_rules_active:reason=reason or local_rules.day_lock_block(self.s,now)  # V12.1 daily lock: blocks only when DAY_LOCK_ENFORCE
                    if self.local_rules_active:reason=reason or local_rules.daily_safety_cap_block(self.s,now)  # HNI-36 daily safety cap (entries only)
                    if self.local_rules_active and local_rules.CHOP_DAY_BREAK_ENABLED:  # HNI-36 chop-day break-and-hold filter (entries only)
                        _cd=local_rules.chop_day_break_eval(packet['candidates'].get(d.get('symbol'),{}).get('contract',{}).get('option_type'),self.bars,spy,now)
                        self.event('chop_day_break',now,lane=name,snapshot_id=packet['snapshot_id'],symbol=d.get('symbol'),decisive=bool(_cd.get('block') and not reason),stop_spy=d.get('stop_spy'),**_cd)
                        reason=reason or local_rules.chop_day_break_reason(_cd)
                    if self.local_rules_active:  # HNI-43 chase filter (entries only): SPY already moved >= CHASE15_POINTS its way over 15 M1 bars
                        _c15_cand=packet['candidates'].get(d.get('symbol'),{})
                        _c15=local_rules.chase15_eval(_c15_cand.get('contract',{}).get('option_type'),self.bars,now,(spy['bid']+spy['ask'])/2)
                        self.event('chase15_filter',now,lane=name,snapshot_id=packet['snapshot_id'],symbol=d.get('symbol'),decisive=bool(_c15.get('block') and not reason),
                                   stop_spy=d.get('stop_spy'),spy=round((spy['bid']+spy['ask'])/2,3),ask=(_c15_cand.get('quote') or {}).get('ask'),**_c15)
                        reason=reason or local_rules.chase15_reason(_c15)
                    if self.packet_chart_key!=chart_key(self.context):reason=reason or 'Completed chart changed during inference'
                    if not self.observation:reason=reason or 'Missing observed price path'
                    else:
                        self.observation.update(now,spy,True)
                        sign=1 if packet['candidates'][d['symbol']]['contract']['option_type']=='CALL' else -1
                        worst=self.observation.low if sign==1 else self.observation.high
                        if self.observation.invalid or sign*(worst-d['stop_spy'])<=0:reason=reason or self.observation.invalid or 'Structure stop breached during inference'
                    if lane.get('pending'):reason=reason or 'Pending order'
                    level=packet['context']['levels'][d['structure_id']]
                    if reason:
                        self.event('ai_action_rejected',now,lane=name,reason=reason);continue
                    offered=packet['candidates'][d['symbol']];c=offered['contract']
                    if not any(c==x for x in contracts):
                        self.event('ai_action_rejected',now,lane=name,reason='Offered contract changed');continue
                    mid=(spy['bid']+spy['ask'])/2
                    _side=c['option_type'];_zr=local_rules.entry_zone_reason(_side,mid,d['entry_low'],d['entry_high'],d['stop_spy'],self.local_rules_active)  # V12.4 zone tolerance
                    if _zr:
                        self.event('ai_action_rejected',now,lane=name,reason=_zr,spy_mid=round(mid,3),entry_low=d['entry_low'],entry_high=d['entry_high'],stop_spy=d['stop_spy']);continue
                    _over=local_rules.zone_overshoot(_side,mid,d['entry_low'],d['entry_high'])
                    # ENTER means enter now, not arm a price-pattern detector.
                    # This response is consumed once. If guards fail, a new model
                    # decision is required; no old decision waits for a later trigger.
                    deadline=now+ENTRY_SEND_SECONDS
                    pending={'kind':'buy','time':now,'contract':copy.deepcopy(c),'level':level['price'],
                             'entry_type':'AI','stop_spy':d['stop_spy'],'entry_low':d['entry_low'],'entry_high':d['entry_high'],
                             'strategy_owner':POLICY,'policy_version':POLICY,'signal_id':name+':'+packet['snapshot_id'],
                             'entry_deadline':deadline,'setup_expires_at':deadline,'ai_chart_key':self.packet_chart_key,
                             'ai_snapshot_id':packet['snapshot_id'],'ai_captured_at':packet['captured_at'],
                             'ai_reason':d['reason'],'ai_decision_received_at':now,
                             'confirmation_time':now,'confirmation_reason':'AI ENTER accepted; execution guards only'}
                    _cm=(packet['spy']['bid']+packet['spy']['ask'])/2 if packet.get('spy') else None
                    _extra=local_rules.entry_cap_extra(_side,mid,_cm,self.local_rules_active)  # V12.4: snapshot ask cap follows the favorable SPY move (0 when off)
                    pending['entry_price_cap']=price_ceiling(round(offered['quote']['ask']+.01+_extra,2))
                    if self.local_rules_active and (_over>0 or not d['entry_low']<=mid<=d['entry_high']):
                        self.event('ai_zone_tolerance_used',now,lane=name,snapshot_id=packet['snapshot_id'],side=_side,spy_mid=round(mid,3),captured_mid=_cm,
                                   entry_low=d['entry_low'],entry_high=d['entry_high'],stop_spy=d['stop_spy'],overshoot=round(_over,3),cap_extra=round(_extra,2),entry_price_cap=pending['entry_price_cap'])
                    pending['reserve_limit']=pending['entry_price_cap'];lane['pending']=pending
                    self.event('entry_requested',now,lane=name,symbol=c['symbol'],snapshot_id=packet['snapshot_id'],
                               decision_age=now-packet['captured_at'],entry_mode='DIRECT',decision_received_at=now)
                    self.prepare_buy(name,lane,now,spy,quotes,contracts,True,mid,True,session(now)['minute'])
            self.recovery_success(packet,now)
            self.event('ai_decision',now,snapshot_id=packet['snapshot_id'],decision=result['decision'],
                       response_seconds=now-packet['captured_at'],usage=result.get('usage',{}))
            return True
        except (ValueError,KeyError,TypeError) as exc:
            self.model_failure(now,'Rejected AI response: '+str(exc));return False

    def apply_management(self,review,now,spy,quotes):
        """Apply only to the original position, within the original capture deadline."""
        d=review['decision'];name=d['lane'];p=self.s['lanes'][name].get('position')
        reason=''
        if not self.ai_ready or review['epoch']!=self.epoch:reason='Configuration or runtime changed'
        elif not p or p['buy_id']!=d['position_id']:reason='Position identity changed'
        elif review['signature']!=self.position_signature():reason='Position/order state changed'
        elif p.get('exit_reason'):reason='Exit already latched'
        elif not 0<=now-review['captured_at']<=MANAGEMENT_APPLY_SECONDS:reason='Management response expired'
        elif not fresh(spy,now,3) or not trusted_spy(spy) or spy['ask']-spy['bid']>.100000001:reason='Current SPY quote unhealthy'
        elif not self.s.get('vwap',{}).get('ready') or not 0<=now-review['context_asof']<=30:reason='Chart context expired'
        if reason:
            self.event('ai_review_retired',now,lane=name,snapshot_id=review['snapshot_id'],reason=reason)
            return 'retired'
        q=quotes.get(p['symbol'])
        if not fresh(q,now,3) or q.get('delay')!=0 or q.get('bid_size',0)<1:return 'wait'
        mid=(spy['bid']+spy['ask'])/2;sign=1 if p['side']=='CALL' else -1
        # Independent protections have priority even if a HOLD arrives this cycle.
        cal=session(now)
        protective=('Session exit' if cal['exit_due'] or cal['day']!=datetime.fromtimestamp(p['time'],ET).date().isoformat() else
                    'AI structure stop invalidated' if sign*(mid-p['stop_spy'])<=0 else '')
        if protective:
            p['exit_reason']=protective
            self.event('ai_review_retired',now,lane=name,snapshot_id=review['snapshot_id'],reason=protective)
            return 'retired'
        if d['action']=='TIGHTEN':
            if sign*(d['stop_spy']-p['stop_spy'])<0 or sign*(mid-d['stop_spy'])<=0:
                self.event('ai_review_retired',now,lane=name,snapshot_id=review['snapshot_id'],reason='Tighten no longer loss-side')
                return 'retired'
            p['stop_spy']=d['stop_spy']
        p.update(ai_review_at=review['captured_at'],ai_reason=d['reason'])
        if d['action']=='EXIT' and self.local_rules_active and local_rules.defer_ai_exit(p,now):
            # V12.1 optional minimum hold (OFF by default): structure stop, profit lock and broker stop still protect.
            self.event('ai_exit_deferred',now,lane=name,position_id=p['buy_id'],reason=d['reason'],
                       held_seconds=now-p.get('time',now),min_hold_seconds=local_rules.AI_EXIT_MIN_HOLD_SECONDS)
        elif d['action']=='EXIT':p['exit_reason']='AI exit: '+d['reason']
        self.s['ai']['last_position_review_applied_at']=now
        self.s['ai']['status']='Position review applied: '+name+' '+d['action']
        self.event('ai_action',now,lane=name,action=d['action'],position_id=p['buy_id'],reason=d['reason'],
                   snapshot_id=review['snapshot_id'],review_capture=review['captured_at'],applied_age=now-review['captured_at'])
        return 'applied'

    def retry_management(self,now,spy,quotes):
        for name,review in list(self.deferred_reviews.items()):
            if self.apply_management(review,now,spy,quotes)!='wait':self.deferred_reviews.pop(name,None)

    def accept_result(self,result,now,spy,quotes,contracts):
        self.event('ai_api_result',now,snapshot_id=result.get('snapshot_id'),ok=result.get('ok'),
                   validation_code=result.get('validation_code'),validation_summary=result.get('validation_summary'),
                   usage=result.get('usage'),budget=result.get('api_budget'),latency_seconds=result.get('latency_seconds'),
                   error=result.get('error'),budget_error_code=result.get('budget_error_code'),
                   stage=result.get('stage'),timings_seconds=result.get('timings_seconds'),
                   http_status=result.get('http_status'),scheduled_backoff=result.get('scheduled_backoff'),
                   transport_failure_streak=result.get('transport_failure_streak'),deadline_expired=result.get('deadline_expired'))
        if self.pending_packet and result.get('snapshot_id')==self.pending_packet['snapshot_id']:
            if result['ok']:self.apply_decision(result,now,spy,quotes,contracts)
            else:self.model_failure(now,result['error'])
        else:self.event('ai_response_retired',now,snapshot_id=result.get('snapshot_id'),reason='Position state changed while inference ran')

    def apply_fill(self,name,pending,fill,now):
        if pending['id'] in self.s['applied_ids']:return
        if pending['kind']=='sell':self.s['ai_last_exit'][name]=now
        super().apply_fill(name,pending,fill,now)
        self.pending_packet=None;self.next_request=0;self.deferred_reviews.clear()
        self.s['lanes'][name]['cooldown']=0
        self.scheduler.reset_after_fill()
        if pending['kind']=='buy':self.estop_on_fill(name,now)

    def protection_problem(self,p,now,spy,q):
        if not fresh(spy,now,3) or not trusted_spy(spy) or spy['ask']-spy['bid']>.100000001:return 'SPY quote unavailable'
        if not fresh(q,now,5) or q.get('delay')!=0 or q.get('bid_size',0)<1:return 'held-option quote unavailable'
        if not isinstance(p.get('stop_spy'),(float,int)) or not math.isfinite(p['stop_spy']) or p['stop_spy']<=0:return 'structure stop unavailable'
        if self.s.get('review'):return 'broker reconciliation requires review'
        b=self.s['broker']
        if any(not 0<=now-b.get(op+'_at',0)<=30 or b.get(op+'_error') for op in ('positions','open_orders')):return 'broker snapshots unavailable'
        if any(i not in self.s['order_ids'] for i in b.get('open_orders',[])):return 'unknown broker order'
        if now-b.get('last_fill_at',0)>=30 and b.get('positions',{}).get(p['symbol'],0)!=1:return 'broker position not confirmed'
        return ''

    def manage_positions(self,now,spy,quotes,contracts,good,mid,in_session,day,minute):
        self.entry_source_ts=spy['ts'] if good and spy else 0
        cal=session(now)
        for name,lane in self.s['lanes'].items():
            pending,p=lane['pending'],lane['position']
            if pending and pending.get('id'):
                self.manage_pending(name,lane,now,quotes.get(pending['contract']['symbol']),good,mid,in_session,minute);continue
            if pending and pending['kind']=='buy':
                self.prepare_buy(name,lane,now,spy,quotes,contracts,good,mid,in_session,minute);continue
            if not p:continue
            q=quotes.get(p['symbol']);valid=bool(in_session and fresh(q,now,5) and q.get('delay')==0 and q.get('bid_size',0)>=1)
            if valid:p['peak_bid']=max(p.get('peak_bid',0),q['bid'])
            if good and self.local_rules_active:local_rules.reversal_track(p,mid,self.bars,now)  # V12.2 reversal exit (OFF unless REVERSAL_EXIT_ENABLED)
            if good and self.local_rules_active and (local_rules.AI_EXIT_EVIDENCE_ENABLED or local_rules.AI_FAST_REVIEWS_ENABLED):v12_exit_evidence.track(p,mid,now)
            # V12: no 20% software premium stop and no forced exit when AI is slow/unavailable.
            # Protection = AI structure stop + broker-held -50% emergency stop + 3:45 session exit.
            p['ai_degraded']=False;p['local_protection_problem']=''
            reason=p.get('exit_reason')
            if not reason:
                if cal['exit_due'] or day!=datetime.fromtimestamp(p['time'],ET).date().isoformat():reason='Session exit'
                elif good and (1 if p['side']=='CALL' else -1)*(mid-p['stop_spy'])<=0:reason='AI structure stop invalidated'
                elif valid and self.local_rules_active:reason=local_rules.profit_lock_reason(p,q['bid']) or local_rules.option_trail_reason(p,q['bid'])  # V12.3 trail +20/15
                if not reason and valid and good and self.local_rules_active:reason=local_rules.reversal_exit_reason(p,mid,q['bid'])
            if not reason:continue
            if not p.get('exit_trigger_logged'):
                p.update(exit_reason=reason,exit_trigger_logged=True)
                self.event('exit_trigger',now,lane=name,symbol=p['symbol'],reason=reason,entry=p['entry'],
                           option_quote=q,spy_mid=mid,option_quote_eligible=valid,strategy_owner=POLICY)
            if not valid or now<p.get('next_exit',0) or self.s['review']:continue
            b=self.s['broker']
            if any(not 0<=now-b.get(op+'_at',0)<=30 or b.get(op+'_error') for op in ('positions','open_orders')):
                continue
            if any(identifier not in self.s['order_ids'] for identifier in b.get('open_orders',[])):
                continue
            if now-b.get('last_fill_at',0)>=30 and now-b.get('positions_at',0)<=30 and b.get('positions',{}).get(p['symbol'],0)!=1:
                e=p.get('estop') or {}
                if e.get('state') in ('working','cancelling','verify'):
                    e['last_detail']=0  # the broker stop may have filled; check it before flagging
                    continue
                self.s['review']='Paper position changed outside V12; reconcile Webull';self.event('review_required',now,reason=self.s['review']);continue
            if p['exit_attempts']>=MAX_EXIT_ORDERS:
                self.s['review']='Repeated close failure; check Webull';continue
            if self.estop_blocks_exit(name,p,now):continue
            p['exit_attempts']+=1
            pending={'kind':'sell','time':now,'contract':p['contract'],'reason':reason,
                     'strategy_owner':POLICY,'position_id':p['buy_id']}
            lane['pending']=pending;self.send_order(name,pending,max(.01,round(q['bid']-.01,2)),now)

    def step(self,now,spy,quotes,contracts,bars=None,bars_received=0,ai_result=None):
        self.now=now;self.consume(now);self.refresh_account(now)
        self.bars,self.bar_received=bars or [],bars_received
        self.s['vwap']=session_metrics(self.bars,bars_received,now);cal=session(now)
        if cal['day']!=self.s['day']:
            self.s.update(day=cal['day'],setup=None,healthy_since=0,continuation=None,reversal=None)
            self.pending_packet=None;self.next_request=0;self.deferred_reviews.clear()
        self.s['range']=opening_range_from_bars(self.bars,now) or {'high':None,'low':None,'minutes':[]}
        good=bool(fresh(spy,now,3) and trusted_spy(spy) and spy['ask']-spy['bid']<=.100000001 and
                  datetime.fromtimestamp(spy['ts'],ET).date().isoformat()==cal['day'])
        # Warmup grace (2026-11-20): one bad tick no longer restarts the 60s warmup;
        # only a quote that stays bad for >=5s (or market closed) resets it.
        if not cal['open']:self.s['healthy_since']=0;self.s['bad_since']=0
        elif not good:
            if not self.s.get('bad_since'):self.s['bad_since']=now
            if now-self.s['bad_since']>=5:self.s['healthy_since']=0
        else:
            self.s['bad_since']=0
            if not self.s.get('healthy_since'):self.s['healthy_since']=now
        for op,interval in (('balance',10),('positions',5),('open_orders',10)):
            if now-self.last_checks.get((op,''),0)>=interval:self.dispatch(op,now)
        if self.pending_packet and self.observation:self.observation.update(now,spy,good)
        self.record_health(now,spy)
        # consume() and current chart/health precede responses; outage evaluation follows.
        if ai_result:self.accept_result(ai_result,now,spy,quotes,contracts)
        self.retry_management(now,spy,quotes)
        self.manage_positions(now,spy,quotes,contracts,good,(spy['bid']+spy['ask'])/2 if good else None,
                              cal['open'],cal['day'],cal['minute'])
        self.estop_maintain(now)
        try:
            if self.local_rules_active and local_rules.FILL_FIX_SHADOW_ENABLED:import v12_fillfix_shadow;v12_fillfix_shadow.observe(self,now,quotes)  # HNI-39 log-only; fails open
        except Exception:pass
        try:  # HNI-45 live day tag (chop -> trend upgrade) cached for the local gate; transitions are logged
            if self.local_rules_active and now-getattr(self,'_day_state_at',0)>=5:
                self._day_state_at=now;_tr=local_rules.day_state_update(self.bars,now)
                if _tr:self.event('day_type_transition',now,**_tr)
        except Exception:pass
        self.refresh_account(now)
        evidence_key=chart_key(self.context)
        if evidence_key!=self.local_evidence_key:
            self.local_evidence=describe(self.context);self.local_evidence_key=evidence_key
        self.s['ai']['market_evidence']=self.local_evidence
        self.s['ai']['lane_evidence']={n:lane_evidence(l,quotes.get(l['position']['symbol']) if l.get('position') else None,spy,now) for n,l in self.s['lanes'].items()}
        self.s['ai']['evidence_at']=now
        self.s['execution_alert']=self.s['review'] or self.execution_problem(now)
        gate=self.eligible_gate(now,spy)
        self.s['status']=('Entries paused: '+gate) if gate else 'AI reading chart; waiting for a justified entry'
        self.s['strategy_status']={'AI':self.s['ai']['status'],'legacy':'Legacy entry strategies disabled'}
        if self.local_rules_active:local_rules.day_lock_update(self,now)  # V12.1 daily profit lock (shadow in paper)
        self.s['ai']['review_ages']={n:now-l['position'].get('ai_review_at',0) for n,l in self.s['lanes'].items() if l.get('position')}

        self.s['ai']['position_reviews']={n:{'age_seconds':now-l['position'].get('ai_review_at',0),
            'state':'exit_latched' if l['position'].get('exit_reason') else 'protected_degraded' if l['position'].get('ai_degraded') else 'waiting_for_quote' if n in self.deferred_reviews else 'review_current' if now-l['position'].get('ai_review_at',0)<=HELD_REVIEW_STALE_SECONDS else 'new_entries_paused',
            'exit_reason':l['position'].get('exit_reason',''),
            'quote_wait_deadline':self.deferred_reviews[n]['captured_at']+MANAGEMENT_APPLY_SECONDS if n in self.deferred_reviews else None}
            for n,l in self.s['lanes'].items() if l.get('position')}
        self.s['ai']['recovery']=copy.deepcopy(self.s['ai_recovery'])
        if False:
            pass
        if any(l.get('position') and l['position'].get('exit_reason') for l in self.s['lanes'].values()):
            self.s['ai']['status']='Position exit latched; see Orders for reason and execution status'
        if self.deferred_reviews:self.s['ai']['status']='Valid management response waiting for fresh option quote (original deadline retained)'
