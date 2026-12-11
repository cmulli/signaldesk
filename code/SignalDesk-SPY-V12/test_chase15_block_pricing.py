import json, os, tempfile, unittest, datetime as dt
import chop_block_pricing as P
import chase15_block_pricing as C

class T(unittest.TestCase):
    def test_defaults_unchanged_and_event_override(self):
        self.assertEqual(C.P.EVENT_NAME, 'chase15_filter'); self.assertTrue(C.P.REQUIRE_DECISIVE)
    def test_only_decisive_chase_blocks_loaded(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'e.jsonl')
            rows = [{'event': 'chase15_filter', 'block': True, 'decisive': True, 'time': 1.0, 'side': 'CALL', 'symbol': 'X'},
                    {'event': 'chase15_filter', 'block': True, 'decisive': False, 'time': 2.0, 'side': 'CALL', 'symbol': 'X'},
                    {'event': 'chase15_filter', 'block': False, 'decisive': False, 'time': 3.0, 'side': 'CALL', 'symbol': 'X'},
                    {'event': 'chop_day_break', 'block': True, 'decisive': True, 'time': 4.0, 'side': 'CALL', 'symbol': 'X'}]
            open(p, 'w').write('\n'.join(json.dumps(r) for r in rows))
            D = P.load(p)
            self.assertEqual([b['time'] for b in D['blocks']], [1.0])
if __name__ == '__main__': unittest.main()
