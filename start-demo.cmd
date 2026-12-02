@echo off
cd /d "%~dp0"
echo Open http://127.0.0.1:8765 in a browser while this window is running.
where py >nul 2>nul
if errorlevel 1 (
    python server.py --demo
) else (
    py -3 server.py --demo
)
pause
