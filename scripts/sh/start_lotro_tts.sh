#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR/../.."

PYTHON_EXE="python/linux64/bin/python3"

if [ ! -f "$PYTHON_EXE" ]; then
    echo "[ERROR] Standalone Python not found at $PYTHON_EXE"
    echo "Please run scripts/sh/setup_tts.sh first."
    exit 1
fi

echo "LOTRO-TTS background service and screen reader"
echo "Watching Script.log for LOTRO events"
echo "Use the plugin or the middle mouse button to read a dialogue."
echo "Tip: Run with --config to change your language settings."

"$PYTHON_EXE" scripts/lotro_service.py "$@"
