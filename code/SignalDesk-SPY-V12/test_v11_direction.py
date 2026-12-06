import unittest
from v11_direction import directional_hold,reentry_ready
class DirectionTests(unittest.TestCase):
 def test_rebound_from_chase_does_not_trigger(self):
  s={}
  for i,d in enumerate([.41,.22,.18,.16,.15,.17]):self.assertFalse(directional_hold(s,d,100+i,100+i)[0])
 def test_fresh_break_and_hold_both_sides(self):
  for sign in [1,-1]:
   s={}
   for i,d in enumerate([.02,.06,.08,.09,.11]):
    price=100+sign*d;result=directional_hold(s,sign*(price-100),100+i,100+i)[0]
    self.assertEqual(result,i==4)
 def test_repeated_source_ticks_do_not_confirm(self):
  s={};directional_hold(s,.02,100,100);directional_hold(s,.06,101,101)
  self.assertFalse(directional_hold(s,.08,101,104)[0])
 def test_gap_requires_fresh_approach(self):
  s={};directional_hold(s,.02,100,100);directional_hold(s,.06,101,101)
  self.assertFalse(directional_hold(s,.08,110,110)[0])
 def test_outside_band_breaks_hold(self):
  s={}
  for i,d in enumerate([.02,.06,.25,.15,.14,.13,.12]):self.assertFalse(directional_hold(s,d,100+i,100+i)[0])
 def test_reentry_after_target_requires_new_bar_start(self):
  t=[{'lane':'NEXT','exit_time':150,'reason':'10% premium target'}]
  self.assertFalse(reentry_ready(t,'NEXT',{'last_bar':120}))
  self.assertFalse(reentry_ready(t,'NEXT',{'last_bar':150}))
  self.assertTrue(reentry_ready(t,'NEXT',{'last_bar':180}))
  self.assertTrue(reentry_ready(t,'0DTE',{'last_bar':120}))
