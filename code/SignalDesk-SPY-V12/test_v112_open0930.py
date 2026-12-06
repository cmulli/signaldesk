"""Opening-window acceptance with real readiness logic and fake order transport."""
import copy
import unittest
from datetime import datetime, timedelta, timezone
from v11_rules import ET
from v11_ai_features import session, context
from v11_indicators import parse_bars
from v11_transmission import validate as transmit
from test_v11_ai import fixture, decision


def stamp(hour, minute, second=0, date=(2026, 11, 2)):
    return datetime(*date, hour, minute, second, tzinfo=ET).timestamp()


def opening_fixture():
    e,w,_,spy,quotes,contracts,events=fixture()
    start=stamp(9,30)
    history={}
    for frame,size in [('M1',1),('M5',5),('M15',15)]:
        bars=[]
        for ago in range(18,0,-1):
            day=datetime.fromtimestamp(start,ET)-timedelta(days=ago)
            if day.weekday()>=5:continue
            for i in range(390//size):
                t=day.timestamp()+i*size*60
                bars.append(dict(ts=t,end=t+size*60,received=start-1,complete=True,
                    period='RTH',open=770,high=770.1,low=769.9,close=770.02,volume=100000))
        history[frame]=bars[-500:]
    e.s['healthy_since']=0
    return e,w,spy,quotes,contracts,events,history


def tick(f, now, count):
    e,w,spy,quotes,contracts,events,history=f
    spy.update(ts=now,received=now,bid=770.01,ask=770.03)
    for q in quotes.values():q.update(ts=now,received=now)
    for op in ('balance','positions','open_orders'):
        e.s['broker'][op+'_at']=now
        e.s['broker'][op+'_started_at']=now
    raw=[dict(time=stamp(9,30)+60*i,open=770,high=770.1,low=769.9,
              close=770.02,volume=100000) for i in range(count)]
    bars=parse_bars({'result':[{'symbol':'SPY','result':raw}]},now)
    e.context=context(history,bars,now,now)
    e.step(now,spy,quotes,contracts,bars,now)
    return bars


class OpeningWindowTests(unittest.TestCase):
    def test_calendar_open_boundaries_and_existing_cutoff(self):
        for dt in ((2026,10,30),(2026,11,2),(2027,3,15)):
            for h,m,s,expected in [(9,29,59,False),(9,30,0,True),(9,49,59,True),
                                    (14,59,59,True),(15,0,0,False)]:
                self.assertEqual(session(stamp(h,m,s,dt))['entry'],expected)
        self.assertEqual(datetime.fromtimestamp(stamp(9,30,date=(2026,10,30)),timezone.utc).hour,13)
        self.assertEqual(datetime.fromtimestamp(stamp(9,30),timezone.utc).hour,14)

    def test_closed_days_and_unknown_year_stay_blocked(self):
        for date in ((2026,11,1),(2026,11,26),(2027,12,24),(2028,1,3)):
            self.assertFalse(session(stamp(9,30,date=date))['entry'])

    def test_early_close_and_session_exit_unchanged(self):
        date=(2026,11,27)
        self.assertTrue(session(stamp(9,30,date=date))['entry'])
        self.assertTrue(session(stamp(11,59,59,date))['entry'])
        self.assertFalse(session(stamp(12,0,date=date))['entry'])
        self.assertFalse(session(stamp(12,44,59,date))['exit_due'])
        self.assertTrue(session(stamp(12,45,date=date))['exit_due'])
        self.assertFalse(session(stamp(15,44,59))['exit_due'])
        self.assertTrue(session(stamp(15,45))['exit_due'])

    def test_no_request_premarket_or_before_first_completed_bar(self):
        f=opening_fixture();e,w,s,q,c,ev,h=f
        for t in (stamp(9,29,59),stamp(9,30),stamp(9,30,59)):
            tick(f,t,1)
            self.assertIsNone(e.make_packet(t,s,q,c))
        self.assertFalse(any(x['op']=='place' for x in w.sent))

    def test_enter_and_final_transmit_at_0931_without_opening_range(self):
        f=opening_fixture();e,w,s,q,c,ev,h=f
        tick(f,stamp(9,30),0);t=stamp(9,31);tick(f,t,1)
        self.assertTrue(e.context['ready']);self.assertTrue(e.s['vwap']['ready'])
        self.assertEqual(e.s['range']['minutes'],[])
        self.assertEqual(e.eligible_gate(t,s),'')
        p=e.make_packet(t,s,q,c);self.assertIsNotNone(p)
        self.assertTrue(e.apply_decision({'snapshot_id':p['snapshot_id'],'decision':decision(p)},t+.1,s,q,c))
        buys=[x for x in w.sent if x['op']=='place']
        self.assertEqual(len(buys),1)
        transmit(e,copy.deepcopy(buys[0]),t+.2,s,q)
        self.assertEqual(e.s['config']['build_revision'],'v11.3-feed-repair-2')

    def test_late_start_still_requires_full_health_warmup(self):
        f=opening_fixture();e,w,s,q,c,ev,h=f
        t=stamp(9,31);tick(f,t,1)
        self.assertIn('60-second',e.eligible_gate(t,s))
        self.assertIsNone(e.make_packet(t,s,q,c))
        tick(f,t+59,1);self.assertIsNone(e.make_packet(t+59,s,q,c))
        tick(f,t+60,2);self.assertIsNotNone(e.make_packet(t+60,s,q,c))

    def test_missing_history_and_session_gaps_still_block(self):
        f=opening_fixture();e,w,s,q,c,ev,h=f
        tick(f,stamp(9,30),0);t=stamp(9,31)
        h['M15']=h['M15'][-199:];tick(f,t,1)
        self.assertIn('history',e.eligible_gate(t,s))
        self.assertIsNone(e.make_packet(t,s,q,c))
        f=opening_fixture();e,w,s,q,c,ev,h=f
        tick(f,stamp(9,30),0);tick(f,stamp(9,33),3)
        bars=[e.bars[0],e.bars[2]]
        e.context=context(h,bars,stamp(9,33),stamp(9,33))
        e.step(stamp(9,33),s,q,c,bars,stamp(9,33))
        self.assertIsNone(e.make_packet(stamp(9,33),s,q,c))

    def test_account_budget_profit_lock_and_quote_guards_at_open(self):
        for guard in ('account','budget','profit','quote','stop'):
            f=opening_fixture();e,w,s,q,c,ev,h=f
            tick(f,stamp(9,30),0);t=stamp(9,31);tick(f,t,1)
            if guard=='account':e.s['broker']['balance_at']=t-31
            if guard=='budget':e.api_budget={'entry_allowed':False};e.api_budget_at=t
            if guard=='profit':e.s['account_guard']['locked']=True
            if guard=='quote':s['ts']=t-4
            if guard=='stop':e.s['stop_when_flat']=True
            self.assertTrue(e.eligible_gate(t,s),guard)
            self.assertIsNone(e.make_packet(t,s,q,c),guard)

    def test_cash_rechecked_at_open_transmission(self):
        f=opening_fixture();e,w,s,q,c,ev,h=f
        tick(f,stamp(9,30),0);t=stamp(9,31);tick(f,t,1)
        p=e.make_packet(t,s,q,c)
        e.apply_decision({'snapshot_id':p['snapshot_id'],'decision':decision(p)},t+.1,s,q,c)
        cmd=next(x for x in w.sent if x['op']=='place')
        e.s['broker']['balance']['settled_cash']=10
        with self.assertRaisesRegex(ValueError,'funds'):transmit(e,cmd,t+.2,s,q)

    def test_queued_buy_cannot_cross_entry_cutoff(self):
        f=opening_fixture();e,w,s,q,c,ev,h=f
        tick(f,stamp(9,30),0);t=stamp(14,59,59);tick(f,t,329)
        p=e.make_packet(t,s,q,c);self.assertIsNotNone(p)
        e.apply_decision({'snapshot_id':p['snapshot_id'],'decision':decision(p)},t+.1,s,q,c)
        cmd=next(x for x in w.sent if x['op']=='place')
        with self.assertRaisesRegex(ValueError,'session'):transmit(e,cmd,t+1,s,q)


if __name__=='__main__':unittest.main()
