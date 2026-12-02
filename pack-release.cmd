@echo off
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
    python -B -m unittest -v test_release
    if errorlevel 1 goto failed
    python pack_release.py %*
) else (
    py -3 -B -m unittest -v test_release
    if errorlevel 1 goto failed
    py -3 pack_release.py %*
)
if errorlevel 1 goto failed
pause
exit /b 0

:failed
echo Release checks or packaging failed.
pause
exit /b 1
