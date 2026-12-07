import copy, random, unittest
from v11_ai_wire import pack_frame, unpack_frame
from v11_ai_client import body
from v11_ai_benchmark import example

class LosslessPricesTests(unittest.TestCase):
    def test_random_prices_negative_offsets_null_indicators_and_gaps(self):
        rng=random.Random(531)
        rows=[]
        for i in range(300):
            o=round(rng.uniform(100,1000),6)
            rows.append([1793633400+i*60+(86400 if i>150 else 0),o,round(o+rng.random(),6),round(o-rng.random(),6),round(o+rng.uniform(-.5,.5),6),rng.randrange(1000000),None])
        f={'bars_columns':['ts','open','high','low','close','volume','vwap'],'bars':rows}
        before=copy.deepcopy(f)
        packed=pack_frame(f)
        self.assertEqual(unpack_frame(packed),before)
        self.assertEqual(f,before)
        self.assertEqual(packed['bar_price_offsets'],['high','low','close'])
    def test_missing_price_uses_absolute_fallback(self):
        f={'bars_columns':['ts','open','high','low','close'],'bars':[[0,770,None,769,770]]}
        packed=pack_frame(f)
        self.assertNotIn('bar_price_offsets',packed)
        self.assertEqual(unpack_frame(packed),f)
    def test_price_encoding_does_not_change_execution_catalog_or_quotes(self):
        p=example();before=copy.deepcopy(p)
        b=body(p,'gpt-6.1-sol')
        self.assertEqual(p,before)
        self.assertEqual(b['model'],'gpt-6.1-sol')
        self.assertEqual(b['reasoning'],{'effort':'low'})
        self.assertEqual(b['service_tier'],'default')
    def test_prompt_keeps_entry_protection_and_chop_semantics(self):
        from v11_ai_policy import PROMPT
        for text in ('20% initial premium','no daily profit lock','failed breaks','peak giveback','No fixed target','No opposing','no opposing','width >0 and <=.20'):
            if text=='No opposing':continue
            self.assertIn(text,PROMPT)
if __name__=='__main__':unittest.main()
