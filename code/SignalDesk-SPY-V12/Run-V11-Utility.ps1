param([ValidateSet('paper_credentials.py','Export-SPY-V11-Logs.py','Monitor-V11.py')][string]$Script)
$ErrorActionPreference='Stop'
$root=Split-Path -Parent $MyInvocation.MyCommand.Path
$candidates=@((Join-Path $root '.venv\Scripts\python.exe'))
foreach($folder in 'SignalDesk-SPY-V11.2','SignalDesk-SPY-V11.1','SignalDesk-SPY-V11','SignalDesk-SPY-V10','SignalDesk-SPY-V9','SignalDesk-SPY-V8','SignalDesk-SPY-V7','SignalDesk-SPY-V6','SignalDesk-SPY-V5','SignalDesk-SPY-Setup'){$candidates+=Join-Path $root ('..\'+$folder+'\.venv\Scripts\python.exe')}
$python=$null
foreach($p in $candidates){if(Test-Path $p){$python=(Resolve-Path $p).Path;break}}
if(-not $python){$command=Get-Command python.exe -ErrorAction SilentlyContinue;if($command){$python=$command.Source}}
if(-not $python){throw 'Python was not found. Keep the working prior Python environment installed.'}
& $python (Join-Path $root $Script)
exit $LASTEXITCODE
