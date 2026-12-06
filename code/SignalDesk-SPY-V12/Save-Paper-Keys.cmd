@echo off
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Run-V11-Utility.ps1" -Script paper_credentials.py
if errorlevel 1 pause
