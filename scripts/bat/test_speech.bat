@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0..\.."

echo LOTRO-TTS voice test

set "PY_EXE=python\win64\python.exe"

if not exist "%PY_EXE%" (
    echo [ERROR] Embedded Python not found at "%PY_EXE%"
    echo Please run setup_tts.bat first.
    pause
    exit /b 1
)

echo.
echo [1/3] Testing the German dwarf voice for Gloin
"%PY_EXE%" "scripts\tts_speaker.py" --npc "Gloin" --lang de --text "Bei Durins Bart! Was treibt Euch in mein Lager, Reisender?" --output "audio_samples\gloin_de.wav"

echo.
echo [2/3] Testing the German elf voice for Galadriel
"%PY_EXE%" "scripts\tts_speaker.py" --npc "Galadriel" --lang de --text "Die Welt ist im Wandel. Ich spüre es im Wasser. Ich spüre es in der Erde." --output "audio_samples\galadriel_de.wav"

echo.
echo [3/3] Testing the English narrator
"%PY_EXE%" "scripts\tts_speaker.py" --npc "narrator" --lang en --text "The shadow lengthens across the northern lands, yet hope remains in the hearts of the free peoples." --output "audio_samples\narrator_en.wav"

echo.
echo Test complete. WAV files are saved in audio_samples\
pause
