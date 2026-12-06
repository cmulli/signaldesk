@echo off
setlocal
cd /d "%~dp0"
title SignalDesk SPY V12 - Webull PAPER
set "SPY_PY="
for %%P in (".venv\Scripts\python.exe" "..\SignalDesk-SPY-Setup\.venv\Scripts\python.exe" "..\SignalDesk-SPY-V11.3\.venv\Scripts\python.exe" "..\.venv\Scripts\python.exe") do if not defined SPY_PY if exist %%P set "SPY_PY=%%~fP"
if not defined SPY_PY set "SPY_PY=python"
rem 2026-11-25: start Ollama if 127.0.0.1:11434 does not answer, wait, confirm qwen3:4b-instruct, warm it (keep_alive 8h) with a real reply
"%SPY_PY%" "%~dp0v12_ollama_warm.py"
"%SPY_PY%" "%~dp0v12_control.py" start
if errorlevel 1 goto done
start "" "http://127.0.0.1:8780"
echo.
echo V12 runs in the background. This window can be closed.
echo Stop: Stop-SPY-V12.cmd   Restart: Restart-SPY-V12.cmd   Status: Status-SPY-V12.cmd
:done
if /i not "%~1"=="--no-pause" pause
