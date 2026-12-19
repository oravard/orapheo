@echo off
rem Orapheo: double click to uninstall (the settings, keys and models are kept).
setlocal
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
where uv >nul 2>nul || (echo uv introuvable : Orapheo ne semble pas installe. & goto end)
echo Desinstallation d'Orapheo (reglages, cles et modeles conserves).
choice /C ON /M "Continuer"
if errorlevel 2 goto end
for /f "usebackq delims=" %%d in (`uv tool dir`) do set "TOOLS=%%d"
rem the running assistant holds its program files
powershell.exe -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { ($_.CommandLine -match '\s-m\s+orapheo(\s|\.|$)') -or ($_.ExecutablePath -and $_.ExecutablePath.StartsWith('%TOOLS%\orapheo', 'OrdinalIgnoreCase')) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
for /f "usebackq delims=" %%d in (`uv tool dir --bin`) do set "BIN=%%d"
if exist "%BIN%\orapheo.exe" "%BIN%\orapheo.exe" setup --remove
uv tool uninstall orapheo
:end
echo.
pause
