@echo off
rem Launches standalone OpenUltron v2 cleanly with isolated state (D:\OpenUltron-v2-data).
rem Runs on alternate ports 8010/5174 when v1 is already running so both versions stay isolated.
cd /d "%~dp0"
set "OPENJARVIS_HOME=D:\OpenUltron-v2-data"
set "ULTRON_V2_ISOLATE=1"
if "%ULTRON_API_PORT%"=="" set "ULTRON_API_PORT=8010"
if "%ULTRON_HUD_PORT%"=="" set "ULTRON_HUD_PORT=5174"
start "" ".venv\Scripts\pythonw.exe" -m ultron.ultron_desktop --open
