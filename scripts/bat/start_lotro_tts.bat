@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0..\.."

set "PYTHON_EXE=python\win64\python.exe"

if not exist "%PYTHON_EXE%" (
    echo [ERROR] Embedded Python not found at "%PYTHON_EXE%"
    pause
    exit /b 1
)

echo LOTRO-TTS background service and screen reader
echo Watching Script.log for LOTRO events
echo Use the plugin or the middle mouse button to read a dialogue.
echo Tip: Run with --config to change your language settings.

"%PYTHON_EXE%" "scripts\lotro_service.py" %*

pause

