#!/usr/bin/env bash
set -e

# Change directory to project root
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR/../.."

echo "LOTRO-TTS audio setup for Linux"

echo "OmniVoice downloads about 3 to 10 GB including first use. Allow 20 GB of free space."
echo "CPU voice cloning can take minutes per sentence. Try Piper on older PCs."
echo "Piper downloads about 0.2 to 0.4 GB. Allow 2 GB of free space. One voice per language."
LINUX_PY="python/linux64/bin/python3"

# 1. Download portable standalone Python for Linux if not present
if [ ! -f "$LINUX_PY" ]; then
    echo ""
    echo "[INFO] Standalone Python for Linux not found."
    echo "[INFO] Downloading portable Python 3.13 for x86_64"
    mkdir -p python/linux64

    STANDALONE_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20241016/cpython-3.13.0+20241016-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
    TEMP_TAR="python/linux64_python.tar.gz"

    if command -v curl >/dev/null 2>&1; then
        curl -fSL "$STANDALONE_URL" -o "$TEMP_TAR"
    elif command -v wget >/dev/null 2>&1; then
        wget -q --show-progress "$STANDALONE_URL" -O "$TEMP_TAR"
    else
        echo "[ERROR] Neither curl nor wget was found on your system."
        echo "Install curl or wget using your package manager."
        exit 1
    fi

    echo "[INFO] Extracting portable Python to python/linux64"
    tar -xzf "$TEMP_TAR" -C python/linux64 --strip-components=1
    rm -f "$TEMP_TAR"
    chmod +x "$LINUX_PY"
    echo "[OK] Portable Python successfully installed."
fi

if [ ! -f "$LINUX_PY" ]; then
    echo "[ERROR] Python executable not found at $LINUX_PY"
    exit 1
fi

echo "Using $LINUX_PY"
"$LINUX_PY" --version
echo ""

echo "Choose a speech mode."
echo "  [1] Automatic detection of NVIDIA CUDA, AMD ROCm or CPU. Recommended."
echo "  [2] NVIDIA GeForce RTX or GTX with CUDA"
echo "  [3] AMD ROCm for Radeon RX 7000, RX 9000 and newer RDNA GPUs"
echo "  [4] OmniVoice CPU"
echo "  [5] Piper CPU narrator without cloning"
echo ""

ENGINE=omnivoice
VOICE_LANG=de
read -rp "Enter 1 to 5 or press Enter for 1: " CHOICE
case "$CHOICE" in
    2)
        MODE="nvidia"
        ;;
    3)
        MODE="amd"
        ;;
    4)
        MODE="cpu"
        ;;
    5)
        ENGINE=piper
        MODE=cpu
        read -rp "Choose de, en, fr or es. Press Enter for de: " VOICE_LANG
        ;;
    *)
        MODE="auto"
        ;;
esac

echo ""
echo "Selected mode: $MODE"
"$LINUX_PY" "scripts/setup_tts.py" --engine "$ENGINE" --mode "$MODE" --lang "${VOICE_LANG:-de}"

echo ""
echo "Setup completed successfully."
