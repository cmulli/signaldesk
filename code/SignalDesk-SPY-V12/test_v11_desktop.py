import unittest
from datetime import datetime
from v11_rules import ET
from v11_desktop_support import safe_to_stop
import test_v11 as fixtures
def at():return datetime(2026,10,19,10,tzinfo=ET).timestamp()
class DesktopSafetyTests(unittest.TestCase):
    def test_stop_only_after_fresh_broker_flat_no_pending_or_inflight(self):
        e,w,_=fixtures.ready(t=at());s=e.s
        self.assertTrue(safe_to_stop(s,at()))
        self.assertFalse(safe_to_stop(s,at()+11))
        self.assertFalse(safe_to_stop(s,at(), [('detail','x')]))
        for key,value in [('review','unresolved'),('execution_alert','closing')]:
            s[key]=value;self.assertFalse(safe_to_stop(s,at()));s[key]=''
        s['broker']['open_orders']=['unexpected'];self.assertFalse(safe_to_stop(s,at()));s['broker']['open_orders']=[]
        fixtures.pending_buy(e,at());self.assertFalse(safe_to_stop(s,at()))

    def test_stop_request_blocks_entry_but_still_manages_stop(self):
        e,w,_=fixtures.ready();t=fixtures.at(9,50);fixtures.open_position(e,t)
        e.s['stop_when_flat']=True
        self.assertFalse(e.entry_gate('CALL',100.5,t))
        fixtures.manage(e,t,bid=.79)
        self.assertEqual(w.sent[-1]['kind'],'sell')


if __name__=='__main__':unittest.main(verbosity=2)
