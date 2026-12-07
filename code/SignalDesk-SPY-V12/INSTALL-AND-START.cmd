@echo off
cd /d "%~dp0"
set "SPY_PY="
for %%P in (".venv\Scripts\python.exe" "..\SignalDesk-SPY-Setup\.venv\Scripts\python.exe" "..\SignalDesk-SPY-V11.3\.venv\Scripts\python.exe" "..\.venv\Scripts\python.exe") do if not defined SPY_PY if exist %%P set "SPY_PY=%%~fP"
if not defined SPY_PY set "SPY_PY=python"
rem 2026-11-25: make sure local Ollama answers and qwen3:4b-instruct is warm before anything starts
"%SPY_PY%" "%~dp0v12_ollama_warm.py"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install-V11.ps1"
if errorlevel 1 pause
