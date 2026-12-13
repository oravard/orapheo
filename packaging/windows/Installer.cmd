@echo off
rem AIVoiceControl: double click to install or update (runs install.ps1 next to this file).
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
echo.
pause
