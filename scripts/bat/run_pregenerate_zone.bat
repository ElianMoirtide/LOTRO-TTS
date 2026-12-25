@echo off
setlocal
cd /d "%~dp0..\.."

echo ========================================================
echo LOTRO-TTS Offline Zone Pre-Generator (OGG/Opus)
echo ========================================================
echo.

set "PYTHON_EXE="
if exist "python\win64\python.exe" (
    set "PYTHON_EXE=python\win64\python.exe"
)
if not defined PYTHON_EXE (
    where python >nul 2>nul
    if %errorlevel% equ 0 set "PYTHON_EXE=python"
)

if not defined PYTHON_EXE (
    echo [ERROR] No Python runtime found in python\win64 or system PATH.
    pause
    exit /b 1
)

"%PYTHON_EXE%" "scripts\pregenerate_zone.py" %*

echo.
pause
