import copy, unittest
from datetime import datetime,timedelta
from v11_rules import ET
from v11_engine import Engine
from v11_account import refresh,summary,manual_action,record_fill,problem
from test_v11 import FakeWorker,pending_buy,contract

def at(h=8,m=0,day=26):return datetime(2026,10,day,h,m,tzinfo=ET).timestamp()
def snapshot(e,t,equity=3000,settled=3000,positions=None,orders=None):
 b=e.s['broker'];b.update(balance={'equity':equity,'cash':equity,'settled_cash':settled,'option_buying_power':equity},positions=positions or {},open_orders=orders or [])
 for op in ('balance','positions','open_orders'):b[op+'_at']=t;b[op+'_started_at']=t-.01
 return refresh(e.s,t)
def ready():
 e=Engine(worker=FakeWorker());t=at();snapshot(e,t);return e,t
class AccountAuthority(unittest.TestCase):
 def test_premarket_baseline_and_broker_only_funds(self):
  e,t=ready();self.assertEqual(summary(e.s,t)['start_equity'],3000)
  snapshot(e,t+10,settled=100);self.assertEqual(summary(e.s,t+10)['available'],100)
  self.assertNotIn('paper_ledger',e.s)
 def test_unsettled_headline_buying_power_does_not_fund_orders(self):
  e,t=ready();snapshot(e,t+10,settled=0);self.assertFalse(e.entry_cash_ok({},.5,t+10))
 def test_pending_caps_share_one_pool(self):
  e,t=ready();snapshot(e,t+10,settled=250);p=pending_buy(e,t);p.update(id='sd113'+'a'*27,limit=1.01,reserve_limit=1.10)
  other={'kind':'buy','contract':contract()}
  self.assertEqual(summary(e.s,t)['reserved'],111)
  self.assertFalse(e.entry_cash_ok(other,1.40,t));self.assertTrue(e.entry_cash_ok(p,1.10,t))
 def test_fill_debit_retained_until_new_balance_and_no_same_day_sale_credit(self):
  e,t=ready();record_fill(e.s,'buy','buy',1.50,.05,t+1);e.s['broker']['last_fill_at']=t+1
  self.assertAlmostEqual(summary(e.s,t+1)['available'],2849.95)
  refresh(e.s,t+1);self.assertIn('after fill',problem(e.s,t+1))
  record_fill(e.s,'sell','sell',1.75,None,t+2)
  self.assertAlmostEqual(summary(e.s,t+2)['available'],2849.95)
  snapshot(e,t+3,settled=2849.95);self.assertAlmostEqual(summary(e.s,t+3)['available'],2849.95)
 def test_profit_above_five_with_position_never_locks_or_exits(self):
  e,t=ready();e.s['lanes']['0DTE']['position']={'symbol':'held','qty':1};snapshot(e,t+10,3155,positions={'held':1})
  self.assertFalse(e.s['account_guard']['locked']);self.assertNotIn('exit_reason',e.s['lanes']['0DTE']['position'])
 def test_lock_only_fresh_flat_and_persists_restart(self):
  e,t=ready();e.s['trades']=[{'gross':151,'net':150}];e.s['applied_ids']=['b','s'];e.s['broker']['last_fill_at']=t+1
  b=e.s['broker'];b['balance']['equity']=3150;refresh(e.s,t+2)
  self.assertFalse(e.s['account_guard']['locked'])
  snapshot(e,t+10,3150);self.assertTrue(e.s['account_guard']['locked'])
  restored=Engine(copy.deepcopy(e.s),worker=FakeWorker());snapshot(restored,t+20,3140)
  self.assertTrue(restored.s['account_guard']['locked']);self.assertIn('5%',problem(restored.s,t+20))
 def test_buys_pending_at_threshold_are_blocked_and_reconciled(self):
  e,t=ready();e.s['trades']=[{'gross':150,'net':150}];e.s['applied_ids']=['b','s'];p=pending_buy(e,t);p.update(id='sd113'+'b'*29,limit=1,reserve_limit=1.05)
  snapshot(e,t+10,3150,orders=[p['id']]);self.assertTrue(e.s['account_guard']['locked'])
  self.assertIn('5%',e.working_entry_reason(p,t+11,True,100.5,True,600))
 def test_next_day_clears_lock_only_with_new_baseline(self):
  e,t=ready();e.s['account_guard'].update(locked=True,locked_at=t)
  snapshot(e,at(day=27),3150);self.assertFalse(e.s['account_guard']['locked']);self.assertEqual(e.s['account_guard']['start_equity'],3150)
 def test_unexplained_cash_increase_is_not_profit(self):
  e,t=ready();snapshot(e,t+10,3300);self.assertFalse(e.s['account_guard']['locked']);self.assertIn('reconciliation',problem(e.s,t+10))
  manual_action(e.s,{'type':'cash_adjustment','day':'2026-10-26','amount':300},t+10)
  self.assertEqual(summary(e.s,t+10)['day_pl'],0);self.assertFalse(e.s['account_guard']['locked'])
 def test_cash_action_cannot_clear_lock_or_run_with_positions(self):
  e,t=ready();e.s['account_guard']['locked']=True;manual_action(e.s,{'type':'cash_adjustment','day':'2026-10-26','amount':20},t)
  self.assertTrue(e.s['account_guard']['locked']);e.s['lanes']['0DTE']['position']={'symbol':'held'}
  with self.assertRaises(ValueError):manual_action(e.s,{'type':'cash_adjustment','day':'2026-10-26','amount':20},t)
 def test_midday_boot_needs_day_start_confirm_and_never_guesses_zero(self):
  e=Engine(worker=FakeWorker());t=at(11);snapshot(e,t,3100);self.assertIsNone(summary(e.s,t)['day_pl']);self.assertIn('baseline',problem(e.s,t))
  manual_action(e.s,{'type':'baseline','day':'2026-10-26','amount':3000},t)
  self.assertEqual(summary(e.s,t)['day_pl'],100);self.assertAlmostEqual(summary(e.s,t)['day_percent'],100/30)
 def test_negative_settled_funds_block_without_overriding_broker(self):
  e,t=ready();snapshot(e,t+10,settled=-1912.04);self.assertEqual(summary(e.s,t+10)['available'],0)
 def test_nonfinite_manual_baseline_and_stale_action_rejected(self):
  e,t=ready()
  for action in ({'type':'cash_adjustment','day':'2026-10-26','amount':float('nan')},{'type':'cash_adjustment','day':'2026-10-25','amount':0}):
   with self.assertRaises(ValueError):manual_action(e.s,action,t)

class DurableAccountActions(unittest.TestCase):
 def test_cash_action_replay_is_idempotent(self):
  e,t=ready();action={'id':'unique-action','type':'cash_adjustment','day':'2026-10-26','amount':100}
  manual_action(e.s,action,t);manual_action(e.s,action,t)
  self.assertEqual(e.s['account_guard']['adjustments'],100)
 def test_profit_lock_checkpoints_immediately(self):
  e,t=ready();events=[];e.emit=events.append;e.s['trades']=[{'gross':150,'net':150}];e.s['applied_ids']=['b','s']
  b=e.s['broker'];b['balance']['equity']=3150
  e.refresh_account(t);e.refresh_account(t)
  self.assertEqual(len([x for x in events if x['event']=='daily_profit_lock']),1)
