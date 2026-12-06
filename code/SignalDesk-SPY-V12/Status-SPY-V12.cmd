@echo off
setlocal
cd /d "%~dp0"
set "SPY_PY="
for %%P in (".venv\Scripts\python.exe" "..\SignalDesk-SPY-Setup\.venv\Scripts\python.exe" "..\SignalDesk-SPY-V11.3\.venv\Scripts\python.exe" "..\.venv\Scripts\python.exe") do if not defined SPY_PY if exist %%P set "SPY_PY=%%~fP"
if not defined SPY_PY set "SPY_PY=python"
"%SPY_PY%" "%~dp0v12_control.py" status
