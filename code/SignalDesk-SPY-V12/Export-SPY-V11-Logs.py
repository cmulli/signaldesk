"""Export only V11 research state and logs, never credentials."""
from datetime import datetime
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
from v11_storage import read_bytes_shared, retry_permission
from v112_diagnostics import desktop_diagnostics

root = Path(__file__).resolve().parent
destination = root / ('SPY-V11.3-Logs-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '.zip')
with ZipFile(destination, 'w', ZIP_DEFLATED) as archive:
    for name in ('AI-ACCESS-TEST.json','AI-DIAGNOSTIC-TEST.json','AI-CONNECTION-TEST.json','AI-SAVED-TEST-RECHECK.json','V11.3-UPGRADE.json'):
        source=root/name
        if source.is_file():archive.writestr(name,retry_permission(lambda: read_bytes_shared(source)))
    from v11_ai_budget import Ledger
    budget=Ledger(root).path
    if budget.is_file():archive.writestr('ai-api-budget.json',retry_permission(lambda: read_bytes_shared(budget)))
    for source in (root / 'webull_v113_data').rglob('*'):
        if source.is_file() and (source.name in ('state.json', 'desk.json','runtime-diagnostic.json') or
                                (source.parent.name=='checkpoints' and source.name.startswith('checkpoint-') and source.suffix=='.json') or
                                (source.name.startswith(('events-','equity-','monitor-')) and source.suffix == '.jsonl')):
            archive.writestr('webull_v113_data/' + source.relative_to(root/'webull_v113_data').as_posix(), retry_permission(lambda: read_bytes_shared(source)))
    archive.writestr('webull_v113_data/desktop-trader-diagnostics.txt',desktop_diagnostics(root/'webull_v113_data'))
print('Upload this file in chat:\n' + str(destination))
import sys
if '--no-prompt' not in sys.argv: input('Press Enter to close.')
