"""Stopped/flat V11.2 -> V11.3 setup transfer. No old orders or activation."""
import json
import shutil
import socket
from pathlib import Path
from v11_storage import atomic_json, read_bytes_shared

def migrate(root):
    root=Path(root).resolve();source=root.parent/'SignalDesk-SPY-V11.2'
    marker=root/'V11.3-UPGRADE.json'
    if marker.exists():return json.loads(read_bytes_shared(marker))
    with socket.socket() as probe:
        if probe.connect_ex(('127.0.0.1',18781))==0:raise ValueError('Stop the existing trader when flat before installing V11.3.')
    statefile=source/'webull_v112_data/state.json'
    if not statefile.parent.is_dir():raise ValueError('Keep V11.3 beside SignalDesk-SPY-V11.2 with its stopped, flat state.')
    from v112_checkpoints import CheckpointStore
    state=CheckpointStore(statefile.parent).load()
    if not state:raise ValueError('V11.2 authoritative state missing.')
    b=state.get('broker',{})
    if (state.get('version')!='SPY V11.2' or state.get('review') or
        not state.get('lanes') or any(l.get('position') or l.get('pending') for l in state['lanes'].values()) or
        b.get('positions')!={} or b.get('open_orders')!=[] or
        any(not b.get(op+'_at') or b.get(op+'_error') for op in ('balance','positions','open_orders'))):
        raise ValueError('V11.2 state does not establish flat/no orders; reconcile Webull before upgrading.')
    from v11_account import validate_guard
    validate_guard(state)
    # Validate all required inputs before creating any new enabled configuration.
    required=[source/'ai-key.dpapi',source/'AI-CONNECTION-TEST.json',root.parent/'SignalDesk-SPY-V11/ai-api-budget.json']
    if not all(p.is_file() for p in required):raise ValueError('Original setup evidence/key/shared V11 budget missing. Keep V11 and V11.2 intact.')
    for src in required[:2]:
        target=root/src.name
        if not target.exists():shutil.copyfile(src,target)
    atomic_json(root/'api-budget-location.json',{'sibling':'SignalDesk-SPY-V11'})
    atomic_json(root/'account-guard-seed.json',state['account_guard'])
    if not (root/'ai-config.json').exists():atomic_json(root/'ai-config.json',{'enabled':False})
    result={'release':'11.3','source':'SignalDesk-SPY-V11.2','broker_state_imported':False,
            'day_guard_preserved':True,'shared_api_budget':True,'activation_imported':False}
    atomic_json(marker,result);return result

if __name__=='__main__':
    try:
        migrate(Path(__file__).resolve().parent)
        print('V11.3 setup transferred. Run Configure AI step 3: the new inputs require a new paid local test before activation.')
    except Exception as exc:
        print(str(exc) if isinstance(exc,ValueError) else 'Upgrade transfer failed; trading remains disabled.')
        raise SystemExit(1)
