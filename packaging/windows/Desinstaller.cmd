@echo off
rem AIVoiceControl: double click to uninstall (the settings, keys and models are kept).
setlocal
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
where uv >nul 2>nul || (echo uv introuvable : AIVoiceControl ne semble pas installe. & goto end)
echo Desinstallation d'AIVoiceControl (reglages, cles et modeles conserves).
choice /C ON /M "Continuer"
if errorlevel 2 goto end
for /f "usebackq delims=" %%d in (`uv tool dir`) do set "TOOLS=%%d"
rem the running assistant holds its program files
powershell.exe -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith('%TOOLS%\aivoicecontrol', 'OrdinalIgnoreCase') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
for /f "usebackq delims=" %%d in (`uv tool dir --bin`) do set "BIN=%%d"
if exist "%BIN%\aivc.exe" "%BIN%\aivc.exe" setup --remove
uv tool uninstall aivoicecontrol
:end
echo.
pause
