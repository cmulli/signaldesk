@echo off
setlocal
cd /d "%~dp0"
rem Dry run: connects to Webull paper data + OpenAI access check only. Places NO orders, no AI inference.
set "SPY_PY="
for %%P in (".venv\Scripts\python.exe" "..\SignalDesk-SPY-Setup\.venv\Scripts\python.exe" "..\SignalDesk-SPY-V11.3\.venv\Scripts\python.exe" "..\.venv\Scripts\python.exe") do if not defined SPY_PY if exist %%P set "SPY_PY=%%~fP"
if not defined SPY_PY set "SPY_PY=python"
set "SECS=%~1"
if "%SECS%"=="" set "SECS=180"
"%SPY_PY%" "%~dp0v12_control.py" start --dry-run --seconds %SECS%
echo Results: webull_v12_data\dry-run-feed.json and health.json (auto-stops after %SECS% s)
