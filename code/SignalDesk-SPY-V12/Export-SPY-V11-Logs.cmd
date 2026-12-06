@echo off
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Run-V11-Utility.ps1" -Script Export-SPY-V11-Logs.py
if errorlevel 1 pause
