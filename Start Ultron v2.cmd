@echo off
rem Launches Nexus Pilot (OpenUltron v2) standalone with isolated D:\OpenUltron-v2-data state.
rem Cleanly stops any old v1 background process from scratch\OpenUltron\.venv so only v2 owns mic & HUD.
powershell -NoProfile -Command "Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.Path -like '*\scratch\OpenUltron\.venv\*' } | Stop-Process -Force -ErrorAction SilentlyContinue"
cd /d "%~dp0"
set "OPENJARVIS_HOME=D:\OpenUltron-v2-data"
set "ULTRON_V2_ISOLATE=1"
if "%ULTRON_API_PORT%"=="" set "ULTRON_API_PORT=8010"
if "%ULTRON_HUD_PORT%"=="" set "ULTRON_HUD_PORT=5174"
start "" ".venv\Scripts\pythonw.exe" -m ultron.ultron_desktop --open
