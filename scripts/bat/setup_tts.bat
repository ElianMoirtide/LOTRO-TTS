@echo off
setlocal
cd /d "%~dp0..\.."

echo LOTRO-TTS audio setup for Windows

set "PY_EXE=python\win64\python.exe"

if not exist "%PY_EXE%" (
    echo [ERROR] Embedded Python not found at "%PY_EXE%"
    pause
    exit /b 1
)

echo Using Python: "%PY_EXE%"
echo.
echo OmniVoice downloads about 3 to 10 GB including first use. Allow 20 GB of free space.
echo CPU voice cloning can take minutes per sentence. Try Piper on older PCs.
echo Piper downloads about 0.2 to 0.4 GB. Allow 2 GB of free space. One voice per language.
echo Choose a speech mode.
echo   [1] Automatic detection of NVIDIA CUDA, AMD ROCm or CPU. Recommended.
echo   [2] NVIDIA GeForce RTX or GTX with CUDA
echo   [3] AMD ROCm 10.x for Radeon RX 7000 or 9000 and 780M or 890M APUs
echo       For RX 5000 or 6000 cards on Windows, choose CPU mode 4.
echo   [4] OmniVoice CPU
echo   [5] Piper CPU narrator without cloning
echo.

set "ENGINE=omnivoice"
set "VOICE_LANG=de"
set /p "CHOICE=Enter 1 to 5 or press Enter for 1: "
if "%CHOICE%"=="2" (
    set "MODE=nvidia"
) else if "%CHOICE%"=="3" (
    set "MODE=amd"
) else if "%CHOICE%"=="4" (
    set "MODE=cpu"
) else if "%CHOICE%"=="5" (
    set "MODE=cpu"
    set "ENGINE=piper"
    choice /C DEFS /M "German D, English E, French F, Spanish S"
    if errorlevel 2 set "VOICE_LANG=en"
    if errorlevel 3 set "VOICE_LANG=fr"
    if errorlevel 4 set "VOICE_LANG=es"
) else (
    set "MODE=auto"
)

echo.
echo Selected mode: %MODE%
"%PY_EXE%" "scripts\setup_tts.py" --engine %ENGINE% --mode %MODE% --lang %VOICE_LANG%
if errorlevel 1 exit /b 1

echo.
echo Setup completed successfully.
pause
