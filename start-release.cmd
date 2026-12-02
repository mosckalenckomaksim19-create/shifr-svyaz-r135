@echo off
cd /d "%~dp0"
echo R135: http://127.0.0.1:8770/
where py >nul 2>nul
if errorlevel 1 (
    python release_server.py --demo --port 8770 --open
) else (
    py -3 release_server.py --demo --port 8770 --open
)
pause
