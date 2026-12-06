"""Nov3 incident regressions; injected I/O failures, no broker/model calls."""
import copy
import json
import os
import runpy
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile
from v112_checkpoints import CheckpointStore
from v112_diagnostics import child_state, desktop_diagnostics, write_failure
from test_v11_ai import fixture, submit, filled
from v11_ai_engine import Engine

class Checkpoints(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.store=CheckpointStore(self.root);self.store.load()
    def error(self):
        e=PermissionError(13,'synthetic locked state.json');e.winerror=5;return e
    def test_locked_mirror_does_not_stop_50_durable_commits_or_restart(self):
        (self.root/'state.json').write_text('{"old":true}')
        with patch('v112_checkpoints.atomic_json',side_effect=self.error()):
            for i in range(50):self.store.commit({'value':i})
        self.assertEqual(json.loads((self.root/'state.json').read_text()),{'old':True})
        self.assertEqual(CheckpointStore(self.root).load(),{'value':49})
        self.assertIn('winerror=5',self.store.status()['mirror_warning'])
        self.assertLessEqual(len(list(self.store.directory.glob('checkpoint-0*.json'))),24)
    def test_real_state_replace_path_denied_while_new_destinations_succeed(self):
        original=os.replace
        def replace(src,dst):
            if Path(dst).name=='state.json':raise self.error()
            return original(src,dst)
        with patch('os.replace',side_effect=replace):
            self.store.commit({'pending':{'id':'sd113-exact'}})
        self.assertEqual(CheckpointStore(self.root).load()['pending']['id'],'sd113-exact')
    def test_mirror_recovers_after_throttle_and_remains_non_authoritative(self):
        with patch('v112_checkpoints.atomic_json',side_effect=self.error()):
            self.store.commit({'value':1})
        self.store.mirror_due=0;self.store.commit({'value':2})
        self.assertEqual(self.store.mirror_error,'')
        self.assertEqual(json.loads((self.root/'state.json').read_text())['_checkpoint_generation'],2)
        (self.root/'state.json').write_text('{bad')
        self.assertEqual(CheckpointStore(self.root).load(),{'value':2})
    def test_newest_corrupt_never_falls_back_to_prior_generation(self):
        self.store.commit({'value':1});self.store.commit({'value':2})
        self.store.retained[-1].write_text('{broken')
        with self.assertRaises(ValueError):CheckpointStore(self.root).load()
    def test_checksum_tamper_rejected(self):
        self.store.commit({'value':1})
        p=self.store.retained[-1];x=json.loads(p.read_text());x['state']['value']=2;p.write_text(json.dumps(x))
        with self.assertRaisesRegex(ValueError,'checksum'):CheckpointStore(self.root).load()
    def test_all_checkpoints_missing_refuses_legacy_mirror(self):
        self.store.commit({'value':1})
        for p in self.store.retained:p.unlink()
        (self.root/'state.json').write_text('{"old":true}')
        with self.assertRaisesRegex(ValueError,'missing'):CheckpointStore(self.root).load()
    def test_newer_mirror_refuses_missing_latest_checkpoint(self):
        self.store.commit({'value':1});self.store.mirror_due=0;self.store.commit({'value':2})
        self.store.retained[-1].unlink()
        with self.assertRaisesRegex(ValueError,'Newer'):CheckpointStore(self.root).load()
    def test_new_checkpoint_rename_failure_preserves_last_durable_state(self):
        self.store.commit({'value':1})
        with patch('v112_checkpoints.os.rename',side_effect=self.error()),patch('v11_storage.time.sleep') as sleep:
            with self.assertRaises(PermissionError):self.store.commit({'value':2})
        self.assertEqual(sleep.call_count,8);self.assertEqual(self.store.generation,1)
        self.assertEqual(CheckpointStore(self.root).load(),{'value':1})
        self.assertFalse(list(self.store.directory.glob('pending-*.tmp')))
    def test_fsync_failure_is_not_reported_as_success(self):
        self.store.commit({'value':1})
        with patch('v112_checkpoints.os.fsync',side_effect=OSError(28,'full')):
            with self.assertRaises(OSError):self.store.commit({'value':2})
        self.assertEqual(self.store.generation,1)
        self.assertEqual(CheckpointStore(self.root).load(),{'value':1})
    def test_partial_unpromoted_file_is_ignored(self):
        self.store.commit({'value':1});(self.store.directory/'pending-interrupted.tmp').write_text('{')
        self.assertEqual(CheckpointStore(self.root).load(),{'value':1})
    def test_load_required_and_nonfinite_state_refused(self):
        with self.assertRaises(RuntimeError):CheckpointStore(self.root).commit({})
        with self.assertRaises(ValueError):self.store.commit({'bad':float('nan')})
        self.assertEqual(self.store.generation,0)
    def test_concurrent_callers_have_unique_generations(self):
        errors=[]
        def commit(i):
            try:self.store.commit({'value':i})
            except Exception as e:errors.append(e)
        threads=[threading.Thread(target=commit,args=(i,)) for i in range(12)]
        for t in threads:t.start()
        for t in threads:t.join()
        self.assertEqual(errors,[]);self.assertEqual(self.store.generation,12)
        restored=CheckpointStore(self.root);restored.load();self.assertEqual(restored.generation,12)
    def test_retention_locked_old_file_does_not_invalidate_new_commit(self):
        self.store.commit({'value':0});old=self.store.retained[0];original=Path.unlink
        def unlink(p,*a,**kw):
            if p==old:raise self.error()
            return original(p,*a,**kw)
        with patch.object(Path,'unlink',unlink):
            for i in range(1,30):self.store.commit({'value':i})
        self.assertEqual(CheckpointStore(self.root).load(),{'value':29})
    def test_exact_pending_order_exit_latch_and_profit_lock_survive_restart(self):
        e,w,t,s,q,c,ev=filled();p=e.s['lanes']['0DTE']['position']
        p['exit_reason']='AI management unavailable for 30 seconds'
        e.s['account_guard']['locked']=True
        e.s['lanes']['0DTE']['pending']={'id':'sd113-exact-sell','kind':'sell','status':'submitted'}
        with patch('v112_checkpoints.atomic_json',side_effect=self.error()):self.store.commit(e.s)
        recovered=Engine(CheckpointStore(self.root).load())
        lane=recovered.s['lanes']['0DTE']
        self.assertEqual(lane['position']['buy_id'],p['buy_id'])
        self.assertEqual(lane['position']['exit_reason'],p['exit_reason'])
        self.assertEqual(lane['pending']['id'],'sd113-exact-sell')
        self.assertEqual(lane['pending']['broker_status'],'RECOVERING')
        self.assertTrue(recovered.s['account_guard']['locked'])
    def test_commit_failure_before_entry_intent_prevents_order_dispatch(self):
        e,w,t,s,q,c,ev=fixture();self.store.commit(e.s)
        e.emit=lambda row:self.store.commit(e.s)
        with patch('v112_checkpoints.os.rename',side_effect=self.error()),patch('v11_storage.time.sleep'):
            with self.assertRaises(PermissionError):submit(e,t,s,q,c)
        self.assertFalse([x for x in w.sent if x['op']=='place'])
    def test_mirror_denial_allows_persisted_entry_intent(self):
        e,w,t,s,q,c,ev=fixture();e.emit=lambda row:self.store.commit(e.s)
        with patch('v112_checkpoints.atomic_json',side_effect=self.error()):
            submit(e,t,s,q,c)
        pending=e.s['lanes']['0DTE']['pending']
        self.assertIsNotNone(pending)
        self.assertEqual(CheckpointStore(self.root).load()['lanes']['0DTE']['pending']['id'],pending['id'])

class Diagnostics(unittest.TestCase):
    def test_export_includes_recovery_and_sanitized_failure_without_credentials(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);data=root/'webull_v113_data';data.mkdir()
            script=root/'Export-SPY-V11-Logs.py'
            shutil.copyfile(Path(__file__).parent/script.name,script)
            store=CheckpointStore(data);store.load();store.commit({'pending':{'id':'exact-order'}})
            (data/'desktop-SPY_V11_TRADER.log').write_text('Trader stopped: PermissionError errno=13 SECRET\n')
            (root/'ai-key.dpapi').write_text('SECRET');(root/'.env').write_text('SECRET')
            (root/'ai-api-budget.json').write_text('{"version":1,"days":{}}')
            with patch('sys.argv',[str(script),'--no-prompt']),patch('builtins.print'):
                runpy.run_path(str(script))
            with ZipFile(next(root.glob('SPY-V11.3-Logs-*.zip'))) as z:
                self.assertTrue(any('checkpoint-00000000000000000001.json' in x for x in z.namelist()))
                self.assertIn('webull_v113_data/desktop-trader-diagnostics.txt',z.namelist())
                self.assertFalse(any('ai-key' in x or x.endswith('.env') or x.endswith('.log') for x in z.namelist()))
                self.assertFalse(any(b'SECRET' in z.read(x) for x in z.namelist()))
    def test_exited_child_cannot_stay_starting_even_with_fresh_snapshot(self):
        self.assertIn('exited with code 1',child_state(Mock(poll=lambda:1),100,101,{'now':101,'installation':'a'},'a'))
    def test_slow_start_reports_alive_no_fresh_heartbeat(self):
        self.assertIn('alive but no fresh',child_state(Mock(poll=lambda:None),100,121,{'now':99,'installation':'a'},'a'))
    def test_healthy_child_clears_starting(self):
        self.assertEqual(child_state(Mock(poll=lambda:None),100,102,{'now':101,'installation':'a'},'a'),'')
    def test_wrong_installation_does_not_confirm_start(self):
        self.assertIn('alive but no fresh',child_state(Mock(poll=lambda:None),100,121,{'now':120,'installation':'old'},'a'))
    def test_export_redacts_raw_tokens_paths_and_nonfailure_lines(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/'desktop-SPY_V11_TRADER.log').write_text('Authorization: Bearer SECRET\nTrader stopped: PermissionError errno=13 winerror=5 C:/SECRET/key SPY_V11_TRADER.py:422\n')
            out=desktop_diagnostics(root)
            self.assertIn('winerror=5',out);self.assertIn('SPY_V11_TRADER.py:422',out)
            self.assertNotIn('SECRET',out);self.assertNotIn('Bearer',out)
    def test_diagnostic_write_failure_does_not_mask_original(self):
        with patch('v112_diagnostics.atomic_json',side_effect=PermissionError()):
            row=write_failure('.',ValueError('SECRET'),'trader_stopped')
        self.assertEqual(row['error_type'],'ValueError');self.assertNotIn('SECRET',str(row))

if __name__=='__main__':unittest.main()

