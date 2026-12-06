@echo off
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Run-V11-Utility.ps1" -Script Monitor-V11.py
if errorlevel 1 pause
