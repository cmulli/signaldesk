import copy
import unittest
from test_v11 import at, ready, spy, parse_bars, bars_fixture
from v11_indicators import continuation_pattern
from v11_trend_research import wider_pullback, momentum_pattern, TrendResearch


class TrendComparisons(unittest.TestCase):
    def test_wick_extension_changes_only_the_bounded_pullback_allowance(self):
        b=parse_bars(bars_fixture(),at(9,50))[:-1]
        b[-1]['high']=b[-2]['high']+.08
        self.assertIsNone(continuation_pattern(b))
        p=wider_pullback(b)
        self.assertIsNotNone(p)
        self.assertEqual(p['stop_spy'],b[-1]['low']-.05)
        b[-1]['high']=b[-2]['high']+.11
        self.assertIsNone(wider_pullback(b))

    def test_wider_candidate_does_not_bypass_vwap_or_trend_boundary(self):
        b=parse_bars(bars_fixture(),at(9,50))[:-1];b[-1]['high']=b[-2]['high']+.08
        self.assertIsNotNone(wider_pullback(b))
        b[-1]['close']=b[-1]['vwap']-.01
        self.assertIsNone(wider_pullback(b))

    def test_steady_trend_candidate_is_symmetric_and_expires(self):
        b=[]
        for i in range(5):
            o=100.1+i*.15
            b.append({'ts':at(9,45)+i*60,'open':o,'close':o+.14,'high':o+.16,'low':o-.01,'vwap':100})
        p=momentum_pattern(b);self.assertEqual(p['side'],'CALL')
        put=copy.deepcopy(b)
        for x in put:
            x.update(open=200-x['open'],close=200-x['close'],high=200-x['low'],low=200-x['high'],vwap=100)
        self.assertEqual(momentum_pattern(put)['side'],'PUT')
        b[2]['ts']+=1;self.assertIsNone(momentum_pattern(b))

    def test_engine_research_does_not_place_or_consume_trade_signals(self):
        e,w,b=ready();t=at(9,50)
        class Detector:
            def step(self,*args):return {'variant':'momentum','pattern':{'side':'CALL','level':100.5},'spy_mid':100.6,'note':'Research only'}
        e.trend_detectors={'momentum':Detector()}
        before=copy.deepcopy(e.s['lanes']);used=copy.deepcopy(e.s['used_pullbacks'])
        e.trend_research_step(t,spy(t),{},[])
        self.assertEqual(w.sent,[]);self.assertEqual(e.s['lanes'],before)
        self.assertEqual(e.s['used_pullbacks'],used)
        self.assertEqual(len(e.s['trend_research']),1)


if __name__=='__main__':unittest.main()
