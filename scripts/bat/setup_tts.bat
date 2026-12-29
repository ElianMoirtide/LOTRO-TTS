@echo off
setlocal
cd /d "%~dp0..\.."

echo ========================================================
echo LOTRO-TTS Audio ^& AI Environment Setup
echo ========================================================

set "PY_EXE=python\win64\python.exe"

if not exist "%PY_EXE%" (
    echo [ERROR] Embedded Python not found at: %PY_EXE%
    pause
    exit /b 1
)

echo Using Python: %PY_EXE%
echo.
echo OmniVoice: ~3-10 GB download including first use, allow 20 GB free.
echo CPU voice cloning can take minutes per sentence. Try Piper on older PCs.
echo Piper: ~0.2-0.4 GB download, allow 2 GB free. One voice per language.
echo Please select the compute mode for AI voices:
echo   [1] Auto-Detect (Recommended - NVIDIA CUDA / AMD ROCm / CPU)
echo   [2] NVIDIA GPU (GeForce RTX / GTX with CUDA)
echo   [3] AMD GPU (ROCm 10.x - Radeon RX 7000/9000 ^& 780M/890M APUs)
echo       * NOTE: Older AMD GPUs (RX 5000/6000) not supported by Windows ROCm. Please select CPU (4)!
echo   [4] OmniVoice CPU
echo   [5] Piper CPU narrator without cloning
echo.

set "ENGINE=omnivoice"
set "VOICE_LANG=de"
set /p "CHOICE=Your choice (1-5, Default: 1): "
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
echo ========================================================
"%PY_EXE%" "scripts\setup_tts.py" --engine %ENGINE% --mode %MODE% --lang %VOICE_LANG%
if errorlevel 1 exit /b 1

echo.
echo ========================================================
echo Setup completed successfully!
echo ========================================================
pause
