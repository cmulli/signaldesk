param([ValidateSet('Install','EnableStartup','DisableStartup')][string]$Action='Install')
$ErrorActionPreference='Stop'
$root=Split-Path -Parent $MyInvocation.MyCommand.Path
$startup=Join-Path ([Environment]::GetFolderPath('Startup')) 'SignalDesk SPY V11.3.lnk'
if($Action -eq 'DisableStartup') { if(Test-Path $startup) {Remove-Item -LiteralPath $startup}; exit 0 }
$candidates=@(
 (Join-Path $root '.venv\Scripts\pythonw.exe'),
 (Join-Path $root '..\SignalDesk-SPY-V11.2\.venv\Scripts\pythonw.exe'),
 (Join-Path $root '..\SignalDesk-SPY-V11.1\.venv\Scripts\pythonw.exe'),
 (Join-Path $root '..\SignalDesk-SPY-V11\.venv\Scripts\pythonw.exe'),
 (Join-Path $root '..\SignalDesk-SPY-V10\.venv\Scripts\pythonw.exe'),
 (Join-Path $root '..\SignalDesk-SPY-V9\.venv\Scripts\pythonw.exe'),
 (Join-Path $root '..\SignalDesk-SPY-V8\.venv\Scripts\pythonw.exe'),
 (Join-Path $root '..\SignalDesk-SPY-V7\.venv\Scripts\pythonw.exe'),
 (Join-Path $root '..\SignalDesk-SPY-V6\.venv\Scripts\pythonw.exe'),
 (Join-Path $root '..\SignalDesk-SPY-V5\.venv\Scripts\pythonw.exe'),
 (Join-Path $root '..\SignalDesk-SPY-Setup\.venv\Scripts\pythonw.exe'),
 (Join-Path $root '..\.venv\Scripts\pythonw.exe'),
 (Join-Path $root '..\SignalDesk-SPY-V4\.venv\Scripts\pythonw.exe'),
 (Join-Path $root '..\SignalDesk-SPY-V3\.venv\Scripts\pythonw.exe'),
 (Join-Path $root '..\SPY-V1\.venv\Scripts\pythonw.exe'))
$python=$null
foreach($candidate in $candidates) { if(Test-Path $candidate) {$python=(Resolve-Path $candidate).Path;break} }
if(-not $python) { $command=Get-Command pythonw.exe -ErrorAction SilentlyContinue; if($command){$python=$command.Source} }
if(-not $python) { throw 'Could not locate pythonw.exe. Keep V11.3 beside the working V11/prior folders with their Python environment.' }
# Verify the interpreter before creating a shortcut or stopping old viewers.
$console=Join-Path (Split-Path $python -Parent) 'python.exe'
& $console -c "import tkinter; from webull.core.client import ApiClient; from webull.data.data_streaming_client import DataStreamingClient; from webull.trade.trade_client import TradeClient"
if($LASTEXITCODE -ne 0){throw 'Python/Webull dependencies unavailable in this interpreter. Keep the working prior environment installed.'}
if($Action -eq 'Install') {
 $probe=New-Object System.Net.Sockets.TcpClient
 try {$probe.Connect('127.0.0.1',18781);$running=$true} catch {$running=$false} finally {$probe.Dispose()}
 if($running){throw 'A trader is still running. Use its Stop when flat button and wait for confirmed shutdown before upgrading.'}
 & $console (Join-Path $root 'v112_upgrade.py')
 if($LASTEXITCODE -ne 0){throw 'V11.3 upgrade checks failed. See the message above.'}
 # Offline, hash-verified Pillow wheels: no package-index connection required.
 & $console (Join-Path $root 'install_offline_pillow.py')
 if($LASTEXITCODE -ne 0){throw 'Offline Pillow installation failed. See the specific message above; keep this window open.'}
 # Retire the V11.1 viewer/launcher using its exact sibling paths.
 $processes=Get-CimInstance Win32_Process -ErrorAction SilentlyContinue
 $old111=Join-Path (Split-Path $root -Parent) 'SignalDesk-SPY-V11.2'
 foreach($script in 'SPY_V11_DESK.py','SignalDesk-V11.pyw'){
  $path=Join-Path $old111 $script
  foreach($process in $processes){if($process.CommandLine -and $process.CommandLine.Contains($path)){Stop-Process -Id $process.ProcessId -ErrorAction SilentlyContinue}}
 }
 $old111Startup=Join-Path ([Environment]::GetFolderPath('Startup')) 'SignalDesk SPY V11.2.lnk'
 if(Test-Path $old111Startup){Remove-Item -LiteralPath $old111Startup}
 # Only old viewer/launcher scripts in known sibling folders; never trader processes.
 $processes=Get-CimInstance Win32_Process -ErrorAction SilentlyContinue
 foreach($version in 6,7,8,9,10,11){
  $old=Join-Path (Split-Path $root -Parent) ('SignalDesk-SPY-V'+$version)
  foreach($script in ('SPY_V'+$version+'_DESK.py'),('SignalDesk-V'+$version+'.pyw')){
   $path=Join-Path $old $script
   foreach($process in $processes){if($process.CommandLine -and $process.CommandLine.Contains($path)){Stop-Process -Id $process.ProcessId -ErrorAction SilentlyContinue}}
  }
  $oldStartup=Join-Path ([Environment]::GetFolderPath('Startup')) ('SignalDesk SPY V'+$version+'.lnk')
  if(Test-Path $oldStartup){Remove-Item -LiteralPath $oldStartup}
 }
}
$shell=New-Object -ComObject WScript.Shell
if($Action -eq 'EnableStartup') {$destination=$startup;$extra=' --autostart'}
else {$destination=Join-Path ([Environment]::GetFolderPath('Desktop')) 'SignalDesk SPY V11.3.lnk';$extra=''}
$shortcut=$shell.CreateShortcut($destination)
$shortcut.TargetPath=$python
$shortcut.Arguments='"'+(Join-Path $root 'SignalDesk-V11.pyw')+'"'+$extra
$shortcut.WorkingDirectory=$root
$shortcut.IconLocation=Join-Path $root 'app-icon.ico'
$shortcut.Description='SignalDesk SPY V11.3 PAPER trader and dashboard'
$shortcut.Save()
if($Action -eq 'Install') {Start-Process -FilePath $python -ArgumentList ('"'+(Join-Path $root 'SignalDesk-V11.pyw')+'"')}
