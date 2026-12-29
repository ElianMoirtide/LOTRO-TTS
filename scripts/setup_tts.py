#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LOTRO-TTS Setup Script
1. Enables site-packages for embedded Python by activating 'import site' in *._pth.
2. Installs pip into embedded Python if not present (via get-pip.py).
3. Installs the selected engine and shared audio / OCR packages.
4. For Piper, downloads and verifies only the selected narrator.
"""

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
WIN64_DIR = BASE_DIR / "python" / "win64"
LINUX64_DIR = BASE_DIR / "python" / "linux64"
SETUP_MARKER = BASE_DIR / "python" / ".setup_incomplete"
AUDIOCPP_DIR = BASE_DIR / "engine" / "audiocpp"
MODELS_DIR = BASE_DIR / "models" / "qwen3-tts"

AUDIOCPP_VERSION = "v0.9.9"
AUDIOCPP_RELEASE_BASE = f"https://github.com/0xShug0/audio.cpp/releases/download/{AUDIOCPP_VERSION}"

GGUF_DOWNLOAD_URLS = {
    "0.6b": (
        "qwen3-tts-12hz-0.6b-base-q8_0.gguf",
        "https://huggingface.co/audio-cpp/audio.cpp-gguf/resolve/main/Qwen3-TTS-12Hz-0.6B-Base-GGUF/qwen3-tts-12hz-0.6b-base-q8_0.gguf",
    ),
    "1.7b": (
        "qwen3-tts-12hz-1.7b-base-q8_0_v2.gguf",
        "https://huggingface.co/audio-cpp/audio.cpp-gguf/resolve/main/Qwen3-TTS-12Hz-1.7B-Base-GGUF/qwen3-tts-12hz-1.7b-base-q8_0_v2.gguf",
    ),
}

STANDALONE_PYTHON_LINUX_URL = (
    "https://github.com/astral-sh/python-build-standalone/releases/download/20241016/"
    "cpython-3.13.0+20241016-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
)

if sys.platform.startswith("linux"):
    PYTHON_EXE = LINUX64_DIR / "bin" / "python3"
else:
    PYTHON_EXE = WIN64_DIR / "python.exe"


def ensure_linux_python():
    """Ensures portable standalone Python 3.13 is downloaded and extracted into python/linux64."""
    if not sys.platform.startswith("linux"):
        return

    linux_py = LINUX64_DIR / "bin" / "python3"
    if linux_py.exists():
        return

    print("========================================================")
    print("Standalone Python for Linux not found.")
    print("Downloading portable Python 3.13 from python-build-standalone...")
    print("========================================================")

    LINUX64_DIR.mkdir(parents=True, exist_ok=True)
    temp_tar = BASE_DIR / "python" / "linux64_python.tar.gz"

    import tarfile
    urllib.request.urlretrieve(STANDALONE_PYTHON_LINUX_URL, str(temp_tar))

    print("Extracting portable Python to python/linux64...")
    with tarfile.open(temp_tar, "r:gz") as tar:
        for member in tar.getmembers():
            parts = Path(member.name).parts
            if len(parts) > 1:
                member.name = str(Path(*parts[1:]))
                tar.extract(member, path=str(LINUX64_DIR))

    if temp_tar.exists():
        temp_tar.unlink()

    try:
        linux_py.chmod(0o755)
    except Exception:
        pass

    print("[OK] Portable Python successfully installed to python/linux64!")

    if Path(sys.executable).resolve() != linux_py.resolve():
        print(f"Re-executing setup using standalone Python: {linux_py}")
        os.execv(str(linux_py), [str(linux_py)] + sys.argv)

PYTORCH_CUDA12_INDEX = "https://download.pytorch.org/whl/cu126"
PYTORCH_CUDA13_INDEX = "https://download.pytorch.org/whl/cu130"
# Linux ROCm index must provide cp313 wheels for the bundled Python 3.13
# (rocm6.2 stops at cp312 and predates RDNA 4 support)
PYTORCH_ROCM_INDEX = (
    "https://download.pytorch.org/whl/rocm7.2"
    if sys.platform.startswith("linux")
    else "https://stable.repo.amd.com/rocm/whl-next/"
)


def detect_nvidia_gpu() -> dict:
    """
    Detects NVIDIA GPU model, compute capability, and driver version.
    Determines whether the GPU uses Blackwell architecture (sm_120+, e.g. RTX 5070 / 5070 Ti / 5080 / 5090)
    which requires CUDA 13.0 (cu130), or older architectures (sm_75 - sm_90) which use CUDA 12.6 (cu126).
    """
    gpu_name = ""
    compute_cap = 0.0
    driver_version = ""

    # 1. Primary query via nvidia-smi
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,compute_cap,driver_version", "--format=csv,noheader"],
            text=True, stderr=subprocess.DEVNULL
        ).strip()
        lines = [l for l in out.splitlines() if l.strip()]
        if lines:
            parts = [p.strip() for p in lines[0].split(",")]
            if len(parts) >= 1:
                gpu_name = parts[0]
            if len(parts) >= 2:
                try:
                    compute_cap = float(parts[1])
                except ValueError:
                    pass
            if len(parts) >= 3:
                driver_version = parts[2]
    except Exception:
        pass

    # 2. Secondary fallback via general nvidia-smi
    if not gpu_name:
        try:
            out = subprocess.check_output(["nvidia-smi"], text=True, stderr=subprocess.DEVNULL)
            for line in out.splitlines():
                if any(k in line for k in ["GeForce", "RTX", "GTX", "Quadro", "Tesla"]):
                    gpu_name = line.split("|")[1].strip() if "|" in line else line.strip()
                    break
        except Exception:
            pass

    # 3. Tertiary fallback via WMI / PowerShell on Windows
    if not gpu_name and sys.platform.startswith("win"):
        try:
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name }"],
                text=True, stderr=subprocess.DEVNULL
            )
            for line in out.splitlines():
                if any(k in line.lower() for k in ["nvidia", "geforce", "rtx", "gtx"]):
                    gpu_name = line.strip()
                    break
        except Exception:
            pass

    # 4. Quaternary fallback via lspci on Linux
    if not gpu_name and sys.platform.startswith("linux"):
        try:
            out = subprocess.check_output(["lspci"], text=True, stderr=subprocess.DEVNULL)
            for line in out.splitlines():
                if ("VGA" in line or "3D" in line) and "nvidia" in line.lower():
                    gpu_name = line.strip()
                    break
        except Exception:
            pass

    # Architecture evaluation:
    # Blackwell / RTX 5000 Series (RTX 5070, 5070 Ti, 5080, 5090, 5060, B200) has compute capability >= 12.0 (sm_120)
    # PyTorch cu126 throws "no kernel image is available for execution on the device" on sm_120.
    # cu130 (CUDA 13.0) provides native sm_120 kernels.
    is_blackwell = compute_cap >= 12.0 or bool(re.search(r"RTX\s*50\d\d", gpu_name, re.IGNORECASE)) or "blackwell" in gpu_name.lower()

    if is_blackwell:
        cuda_tag = "cu130"
        cuda_label = "CUDA 13.0 (cu130 - Blackwell sm_120)"
        index_url = PYTORCH_CUDA13_INDEX
    else:
        cuda_tag = "cu126"
        cuda_label = "CUDA 12.6 (cu126)"
        index_url = PYTORCH_CUDA12_INDEX

    return {
        "gpu_name": gpu_name,
        "compute_cap": compute_cap,
        "driver_version": driver_version,
        "is_blackwell": is_blackwell,
        "cuda_tag": cuda_tag,
        "cuda_label": cuda_label,
        "index_url": index_url
    }


def detect_amd_gpu() -> str:
    """Detects whether an AMD Radeon GPU is installed (Windows or Linux)."""
    # 1. Linux tools
    if sys.platform.startswith("linux"):
        for tool in ("rocminfo", "rocm-smi"):
            try:
                out = subprocess.check_output([tool], text=True, stderr=subprocess.DEVNULL)
                if out:
                    return "AMD Radeon GPU (ROCm)"
            except Exception:
                pass
        try:
            out = subprocess.check_output(["lspci"], text=True, stderr=subprocess.DEVNULL)
            for line in out.splitlines():
                if ("VGA" in line or "3D" in line) and any(k in line.lower() for k in ["amd", "radeon", "advanced micro devices"]):
                    return line.strip()
        except Exception:
            pass

    # 2. Windows WMI / PowerShell
    if sys.platform.startswith("win"):
        try:
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name }"],
                text=True, stderr=subprocess.DEVNULL
            )
            for line in out.splitlines():
                if any(k in line.lower() for k in ["radeon", "amd"]):
                    return line.strip()
        except Exception:
            pass

    return ""


def detect_compute_mode() -> str:
    """Automatically detects hardware: NVIDIA -> AMD -> CPU."""
    nvidia_info = detect_nvidia_gpu()
    if nvidia_info.get("gpu_name"):
        return "nvidia"

    amd_gpu = detect_amd_gpu()
    if amd_gpu:
        return "amd"

    return "cpu"


def enable_site_packages():
    """Uncomments 'import site' in python3*._pth so site-packages works."""
    # Only touch the Python of the current platform: on Linux, editing python/win64 would just
    # modify the tracked Windows file (the portable Linux Python has no ._pth file)
    target_dirs = [LINUX64_DIR] if sys.platform.startswith("linux") else [WIN64_DIR]

    for pdir in target_dirs:
        for pth in pdir.glob("*._pth"):
            content = pth.read_text(encoding="utf-8")
            lines = content.splitlines()
            modified = False
            new_lines = []
            for line in lines:
                if line.strip() == "#import site":
                    new_lines.append("import site")
                    modified = True
                else:
                    new_lines.append(line)
            if modified:
                pth.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
                print(f"Enabled site-packages in {pth.name}")


def install_pip():
    """Downloads get-pip.py and installs pip into embedded python."""
    res = subprocess.run([str(PYTHON_EXE), "-c", "import pip"], capture_output=True)
    if res.returncode == 0:
        print("Pip is already installed.")
        return

    print("Downloading get-pip.py...")
    get_pip_url = "https://bootstrap.pypa.io/get-pip.py"
    get_pip_dir = WIN64_DIR if sys.platform.startswith("win") else LINUX64_DIR
    get_pip_path = get_pip_dir / "get-pip.py"
    download_file(get_pip_url, get_pip_path)

    print("Installing pip into embedded Python...")
    subprocess.run([str(PYTHON_EXE), str(get_pip_path), "--no-warn-script-location"], check=True)
    if get_pip_path.exists():
        get_pip_path.unlink()
    print("Pip installation successful!")


def linux_pip_build_env():
    """
    Linux only: environment for the pip subprocesses, some of which build C extensions from source
    (evdev, required by pynput for hotkeys and the mouse trigger, has no wheels on PyPI).
    The portable Python records CC='clang -pthread'; if clang is missing but cc/gcc exists, CC points
    at that compiler instead (setuptools derives LDSHARED from CC). Warns about a missing compiler or
    missing kernel input headers. Returns None elsewhere (pip inherits the environment unchanged).
    """
    if not sys.platform.startswith("linux"):
        return None
    import shutil

    env = os.environ.copy()
    if "CC" not in env and not shutil.which("clang"):
        compiler = next((c for c in ("cc", "gcc") if shutil.which(c)), None)
        if compiler:
            env["CC"] = f"{compiler} -pthread"
            print(f"[NOTICE] 'clang' not found on PATH: building C extensions (evdev) with '{compiler}' instead.", flush=True)
        else:
            print(
                "\n[WARNING] No C compiler found (clang, cc or gcc)!\n"
                "  'evdev' (needed by pynput for hotkeys and the mouse trigger) is built from source on Linux.\n"
                "  Recommended install:\n"
                "    - Ubuntu/Debian/Mint: sudo apt install build-essential\n"
                "    - Arch/SteamOS:       sudo pacman -S base-devel\n"
                "    - Fedora:             sudo dnf install gcc",
                flush=True,
            )
    if not Path("/usr/include/linux/input.h").exists():
        print(
            "\n[WARNING] Kernel headers not found (/usr/include/linux/input.h)!\n"
            "  'evdev' (needed by pynput for hotkeys and the mouse trigger) needs them to build.\n"
            "  Recommended install:\n"
            "    - Ubuntu/Debian/Mint: sudo apt install linux-libc-dev\n"
            "    - Arch/SteamOS:       sudo pacman -S linux-api-headers\n"
            "    - Fedora:             sudo dnf install kernel-headers",
            flush=True,
        )
    return env


def install_packages(mode: str):
    """Installs PyTorch, OmniVoice, Whisper and all audio support packages."""
    mode = mode.lower().strip()
    if mode == "auto":
        detected = detect_compute_mode()
        print(f"\n[AUTO-DETECTION] Detected hardware backend: {detected.upper()}")
        mode = detected

    cuda_tag = None

    if mode in ["nvidia", "cuda", "gpu", "cu126", "cu128", "cu130"]:
        if mode == "cu130":
            cuda_tag = "cu130"
            mode_label = "NVIDIA GPU (CUDA 13.0 - Manual Override)"
            torch_index = PYTORCH_CUDA13_INDEX
        elif mode == "cu128":
            cuda_tag = "cu128"
            mode_label = "NVIDIA GPU (CUDA 12.8 - Manual Override)"
            torch_index = "https://download.pytorch.org/whl/cu128"
        elif mode == "cu126":
            cuda_tag = "cu126"
            mode_label = "NVIDIA GPU (CUDA 12.6 - Manual Override)"
            torch_index = PYTORCH_CUDA12_INDEX
        else:
            gpu_info = detect_nvidia_gpu()
            cuda_tag = gpu_info["cuda_tag"]
            torch_index = gpu_info["index_url"]
            if gpu_info.get("gpu_name"):
                mode_label = f"NVIDIA GPU ({gpu_info['cuda_label']} -> {gpu_info['gpu_name']})"
            else:
                mode_label = f"NVIDIA GPU ({gpu_info['cuda_label']})"

            if gpu_info.get("is_blackwell"):
                print(f"[NVIDIA ARCHITECTURE] Detected Blackwell / sm_120 GPU: {gpu_info.get('gpu_name')}")
                print(f"  -> Automatically selected PyTorch CUDA 13.0 ({cuda_tag}) build for native sm_120 support.")
            elif gpu_info.get("gpu_name"):
                print(f"[NVIDIA ARCHITECTURE] Detected GPU: {gpu_info.get('gpu_name')} (Compute Cap: {gpu_info.get('compute_cap')})")
                print(f"  -> Automatically selected PyTorch CUDA 12.6 ({cuda_tag}) build.")
    elif mode in ["amd", "rocm"]:
        if sys.platform.startswith("linux"):
            mode_label = "AMD GPU (ROCm 7.2 - RDNA 3/4)"
        else:
            mode_label = "AMD GPU (ROCm 6.x / 10.x - RDNA 3/4)"
        torch_index = PYTORCH_ROCM_INDEX
    else:
        mode_label = "CPU ONLY"
        torch_index = "https://download.pytorch.org/whl/cpu"

    print(f"\n========================================================")
    print(f"Installing PyTorch & TorchAudio in mode: {mode_label}...")
    print(f"========================================================")
    print(f"Using PyTorch wheel index: {torch_index}", flush=True)

    # Build environment for pip (Linux: compiler fallback + header checks; None elsewhere)
    pip_env = linux_pip_build_env()

    cmd_torch = [
        str(PYTHON_EXE), "-m", "pip", "install",
        "--upgrade", "--force-reinstall", "--no-input", "--disable-pip-version-check", "--no-warn-script-location",
        "torch", "torchaudio",
        "--index-url", torch_index
    ]
    subprocess.run(cmd_torch, check=True, env=pip_env)

    # Core Audio, Speech, Zero-Shot Voice Cloning, Translation & Screenreader packages
    extra_packages = [
        "omnivoice",
        "openai-whisper",
        "soundfile",
        "sounddevice",
        "imageio-ffmpeg",
        "scipy",
        "librosa",
        "transformers",
        "sentencepiece",
        "numpy",
        "rapidocr_onnxruntime",
        "mss",
        "psutil",
        "pynput",
        "Pillow",
    ]
    if sys.platform.startswith("linux"):
        # Pure-Python D-Bus client for the xdg-desktop-portal screen capture backend (Wayland)
        extra_packages.append("jeepney")
    print(f"\n========================================================", flush=True)
    print(f"Installing Voice Cloning, Screenreader & Dependencies:", flush=True)
    print(f"  {', '.join(extra_packages)}", flush=True)
    print(f"========================================================", flush=True)
    cmd_extra = [
        str(PYTHON_EXE), "-m", "pip", "install",
        "--upgrade", "--no-input", "--disable-pip-version-check", "--no-warn-script-location"
    ] + extra_packages
    subprocess.run(cmd_extra, check=True, env=pip_env)

    if cuda_tag:
        # Install onnxruntime-gpu matching the CUDA generation after rapidocr
        # so CPU onnxruntime does not shadow CUDAExecutionProvider
        print(f"\nConfiguring ONNX Runtime GPU for {cuda_tag.upper()}...", flush=True)
        if cuda_tag == "cu130":
            # CUDA 13.0 / Blackwell uses modern onnxruntime-gpu
            cmd_ort_gpu = [
                str(PYTHON_EXE), "-m", "pip", "install",
                "onnxruntime-gpu", "--upgrade", "--no-deps",
                "--no-input", "--disable-pip-version-check", "--no-warn-script-location"
            ]
        else:
            # CUDA 12.6 uses pinned onnxruntime-gpu 1.20.0
            cmd_ort_gpu = [
                str(PYTHON_EXE), "-m", "pip", "install",
                "onnxruntime-gpu==1.20.0", "--force-reinstall", "--no-deps",
                "--no-input", "--disable-pip-version-check", "--no-warn-script-location"
            ]
        try:
            subprocess.run(cmd_ort_gpu, check=False, env=pip_env)
        except Exception as e:
            print(f"Notice: ONNX Runtime GPU installation notice: {e}", flush=True)

    # Provision portable ffmpeg binary into python environment so pydub/audio tools find it without system install
    provision_code = (
        "import shutil, sys; from pathlib import Path; "
        "import imageio_ffmpeg; "
        "src = Path(imageio_ffmpeg.get_ffmpeg_exe()); "
        "py_dir = Path(sys.executable).resolve().parent; "
        "dst_dir = (py_dir / 'Scripts') if sys.platform.startswith('win') else py_dir; "
        "dst_dir.mkdir(parents=True, exist_ok=True); "
        "dst = dst_dir / ('ffmpeg.exe' if sys.platform.startswith('win') else 'ffmpeg'); "
        "shutil.copy2(src, dst) if (src.is_file() and not dst.exists()) else None; "
        "(dst.chmod(0o755) if (not sys.platform.startswith('win') and dst.exists()) else None); "
        "print(f'Portable FFmpeg ready: {dst}')"
    )
    try:
        subprocess.run([str(PYTHON_EXE), "-c", provision_code], check=False)
    except Exception as e:
        print(f"Notice: Portable FFmpeg provisioning notice: {e}", flush=True)

    # Linux host system library diagnostics (portaudio / wmctrl / pactl)
    if sys.platform.startswith("linux"):
        import ctypes.util
        import shutil
        if not ctypes.util.find_library("portaudio"):
            print(
                "\n[WARNING] System library 'libportaudio.so.2' (PortAudio) was not found!\n"
                "  'sounddevice' real-time streaming needs PortAudio on Linux (fallback CLI players will be used otherwise).\n"
                "  Recommended install:\n"
                "    - Ubuntu/Debian/Mint: sudo apt install libportaudio2\n"
                "    - Arch/SteamOS:       sudo pacman -S portaudio\n"
                "    - Fedora:             sudo dnf install portaudio",
                flush=True,
            )
        if not shutil.which("wmctrl") and not shutil.which("xdotool"):
            print(
                "[NOTICE] Neither 'wmctrl' nor 'xdotool' found on PATH (needed for LOTRO window detection on Linux).\n"
                "  Recommended: sudo apt install wmctrl  (or xdotool)",
                flush=True,
            )
        if not shutil.which("pactl"):
            print(
                "[NOTICE] 'pactl' not found on PATH (optional, needed for live slider volume adjustments on PipeWire/PulseAudio).",
                flush=True,
            )

    # Verification with portable ffmpeg bin/Scripts prepended to PATH
    verify_env = os.environ.copy()
    ff_bin_dir = str((WIN64_DIR / "Scripts") if not sys.platform.startswith("linux") else (LINUX64_DIR / "bin"))
    verify_env["PATH"] = ff_bin_dir + os.pathsep + verify_env.get("PATH", "")

    verify_code = (
        "import torch, soundfile, omnivoice, whisper\n"
        "is_rocm = hasattr(torch.version, 'hip') and torch.version.hip is not None\n"
        "is_cuda = torch.cuda.is_available()\n"
        "hw = 'ROCm (AMD)' if is_rocm else ('CUDA (NVIDIA)' if is_cuda else 'CPU')\n"
        "dev = torch.cuda.get_device_name(0) if is_cuda else 'CPU'\n"
        "print(f'PyTorch: {torch.__version__} | Acceleration: {hw} | Device: {dev}')\n"
        "if is_cuda:\n"
        "    for idx in range(torch.cuda.device_count()):\n"
        "        try:\n"
        "            d = torch.device(f'cuda:{idx}')\n"
        "            test = torch.randn(16, 16, device=d)\n"
        "            res = test @ test\n"
        "            print(f'  [GPU {idx}] {torch.cuda.get_device_name(idx)}: Tensor computation test OK')\n"
        "        except Exception as e:\n"
        "            print(f'  [GPU {idx}] Tensor test warning: {e}')\n"
        "            print('  [INFO] This GPU lacks compatible ROCm/CUDA kernels; LOTRO-TTS will automatically fall back to CPU at runtime.')\n"
        "elif is_rocm:\n"
        "    print('  [WARNING] ROCm PyTorch installed, but no compatible ROCm GPU device was detected (falling back to CPU at runtime).')\n"
        "print('OmniVoice & Whisper: Successfully loaded!')\n"
    )
    verify_cmd = [str(PYTHON_EXE), "-c", verify_code]
    print("\n========================================================", flush=True)
    print("Verifying Installation:", flush=True)
    print("========================================================", flush=True)
    subprocess.run(verify_cmd, check=True, env=verify_env)


def download_file(url: str, dest: Path, label: str = "", max_retries: int = 5):
    """Downloads a URL to dest atomically with automatic retries and HTTP Range resume support."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    tag = label or dest.name

    for attempt in range(1, max_retries + 1):
        try:
            existing = tmp.stat().st_size if tmp.exists() else 0
            headers = {"User-Agent": "LOTRO-TTS-Setup/2.0"}
            if existing > 0:
                headers["Range"] = f"bytes={existing}-"

            if attempt == 1:
                print(f"Downloading {tag}...", flush=True)
            else:
                print(f"Retrying {tag} (attempt {attempt}/{max_retries}, resuming at {existing // 1048576} MB)...", flush=True)

            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=60) as resp:
                status = getattr(resp, "status", 200)
                if existing > 0 and status == 206:
                    content_len = int(resp.headers.get("Content-Length") or 0)
                    total = existing + content_len if content_len > 0 else 0
                    mode = "ab"
                    done = existing
                else:
                    total = int(resp.headers.get("Content-Length") or 0)
                    mode = "wb"
                    done = 0

                last_pct = int(done * 100 / total) - 5 if total > 0 else -5
                with open(tmp, mode) as f:
                    while True:
                        chunk = resp.read(1024 * 512)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        if total > 0:
                            pct = int(done * 100 / total)
                            if pct >= last_pct + 5 or pct == 100:
                                print(f"  {tag}: {pct}% ({done // 1048576} / {total // 1048576} MB)", flush=True)
                                last_pct = pct

                if total > 0 and done < total:
                    raise IOError(f"Incomplete download ({done} / {total} bytes)")

            os.replace(tmp, dest)
            print(f"[OK] Saved {dest.name} ({dest.stat().st_size // 1048576} MB)", flush=True)
            return
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
            if attempt >= max_retries:
                raise
            wait_s = min(15, 2 * attempt)
            print(f"  [WARN] Network error on {tag}: {e} — retrying in {wait_s}s...", flush=True)
            time.sleep(wait_s)


def _extract_archive_flat_into(archive_path: Path, target_dir: Path):
    """Extracts zip or tar.gz archive into target_dir, flattening a single top-level folder if present."""
    target_dir.mkdir(parents=True, exist_ok=True)
    if archive_path.suffix == ".zip":
        with zipfile.ZipFile(archive_path, "r") as zf:
            names = [n for n in zf.namelist() if not n.endswith("/")]
            top_dirs = {n.split("/", 1)[0] for n in names if "/" in n}
            strip_top = len(top_dirs) == 1 and all("/" in n for n in names)
            for member in zf.infolist():
                if member.is_dir():
                    continue
                rel = member.filename.split("/", 1)[1] if strip_top else member.filename
                out_path = target_dir / rel
                out_path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member, "r") as src, open(out_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    else:
        with tarfile.open(archive_path, "r:gz") as tf:
            all_members = [m for m in tf.getmembers() if m.isfile() or m.issym() or m.islnk()]
            top_dirs = {m.name.split("/", 1)[0] for m in all_members if "/" in m.name}
            strip_top = len(top_dirs) == 1 and all("/" in m.name for m in all_members)
            for m in all_members:
                rel = m.name.split("/", 1)[1] if strip_top else m.name
                if not rel or rel.startswith("/") or ".." in Path(rel).parts:
                    continue
                out_path = target_dir / rel
                out_path.parent.mkdir(parents=True, exist_ok=True)
                if m.issym():
                    if out_path.exists() or out_path.is_symlink():
                        out_path.unlink()
                    os.symlink(m.linkname, out_path)
                elif m.islnk():
                    link_rel = m.linkname.split("/", 1)[1] if (strip_top and "/" in m.linkname) else m.linkname
                    src_target = target_dir / link_rel
                    if out_path.exists() or out_path.is_symlink():
                        out_path.unlink()
                    if src_target.exists():
                        os.link(src_target, out_path)
                elif m.isfile():
                    with tf.extractfile(m) as src, open(out_path, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    if not sys.platform.startswith("win") and ((m.mode & 0o111) or "audiocpp" in out_path.name):
                        out_path.chmod(0o755)


def install_qwen3_audiocpp(mode: str, model_size: str):
    """Downloads audio.cpp server binaries + Qwen3-TTS GGUF model + lightweight Python/OCR runtime (no PyTorch)."""
    hw = mode.lower().strip()
    if hw == "auto":
        nvidia_info = detect_nvidia_gpu()
        if nvidia_info.get("gpu_name"):
            hw = "nvidia"
        elif detect_amd_gpu():
            hw = "vulkan"
        else:
            hw = "cpu"
        print(f"\n[AUTO-DETECTION] Qwen3-TTS audio.cpp hardware backend: {hw.upper()}", flush=True)

    is_win = sys.platform.startswith("win")
    cuda_tag = None
    if hw in ("nvidia", "cuda", "gpu", "cu126", "cu128", "cu130"):
        gpu_info = detect_nvidia_gpu()
        use_cu13 = (hw == "cu130") or (hw not in ("cu126", "cu128") and gpu_info.get("is_blackwell", False))
        cuda_tag = "cu130" if use_cu13 else "cu126"
        if is_win:
            if use_cu13:
                archives = [
                    f"audio-{AUDIOCPP_VERSION}-bin-windows-x64-cuda13.3.zip",
                    f"audio-{AUDIOCPP_VERSION}-cudart-windows-x64-cuda13.3.zip",
                ]
            else:
                archives = [
                    f"audio-{AUDIOCPP_VERSION}-bin-windows-x64-cuda12.4.zip",
                    f"audio-{AUDIOCPP_VERSION}-cudart-windows-x64-cuda12.4.zip",
                ]
        else:
            archives = [
                f"audio-{AUDIOCPP_VERSION}-bin-ubuntu-x64-cuda12.8-colab.tar.gz",
                f"audio-{AUDIOCPP_VERSION}-cudart-ubuntu-x64-cuda12.8.tar.gz",
            ]
    elif hw in ("vulkan", "amd", "rocm", "intel"):
        archives = [
            f"audio-{AUDIOCPP_VERSION}-bin-windows-x64-vulkan-portable.zip"
            if is_win
            else f"audio-{AUDIOCPP_VERSION}-bin-ubuntu-x64-vulkan-portable.tar.gz"
        ]
    else:
        archives = [
            f"audio-{AUDIOCPP_VERSION}-bin-windows-x64-cpu-portable.zip"
            if is_win
            else f"audio-{AUDIOCPP_VERSION}-bin-ubuntu-x64-cpu-portable.tar.gz"
        ]

    print("\n========================================================", flush=True)
    print(f"Installing audio.cpp {AUDIOCPP_VERSION} ({hw.upper()}) into {AUDIOCPP_DIR}...", flush=True)
    print("========================================================", flush=True)

    AUDIOCPP_DIR.mkdir(parents=True, exist_ok=True)
    marker_file = AUDIOCPP_DIR / ".installed_archives"
    installed_set = set()
    if marker_file.is_file():
        try:
            installed_set = {l.strip() for l in marker_file.read_text(encoding="utf-8").splitlines() if l.strip()}
        except Exception:
            installed_set = set()

    if installed_set and not installed_set.issubset(set(archives)):
        shutil.rmtree(AUDIOCPP_DIR, ignore_errors=True)
        AUDIOCPP_DIR.mkdir(parents=True, exist_ok=True)
        installed_set = set()

    tmp_dir = BASE_DIR / "cache" / "setup_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    for asset_name in archives:
        if asset_name in installed_set:
            print(f"[OK] Already installed: {asset_name}", flush=True)
            continue
        url = f"{AUDIOCPP_RELEASE_BASE}/{asset_name}"
        dest = tmp_dir / asset_name
        download_file(url, dest, asset_name)
        print(f"Extracting {asset_name}...", flush=True)
        _extract_archive_flat_into(dest, AUDIOCPP_DIR)
        dest.unlink(missing_ok=True)
        installed_set.add(asset_name)
        marker_file.write_text("\n".join(sorted(installed_set)) + "\n", encoding="utf-8")

    gguf_name, gguf_url = GGUF_DOWNLOAD_URLS[model_size]
    gguf_dest = MODELS_DIR / gguf_name
    if gguf_dest.is_file() and gguf_dest.stat().st_size > 100_000_000:
        print(f"\n[OK] Qwen3-TTS GGUF already present: {gguf_dest} ({gguf_dest.stat().st_size // 1048576} MB)", flush=True)
    else:
        print("\n========================================================", flush=True)
        print(f"Downloading Qwen3-TTS {model_size.upper()} Base GGUF model...", flush=True)
        print("========================================================", flush=True)
        download_file(gguf_url, gguf_dest, gguf_name)

    install_audio_dependencies(["imageio-ffmpeg"], upgrade=True)

    if cuda_tag:
        pip_env = linux_pip_build_env()
        print(f"\nConfiguring ONNX Runtime GPU for {cuda_tag.upper()} (no PyTorch required)...", flush=True)
        ort_pkg = "onnxruntime-gpu" if cuda_tag == "cu130" else "onnxruntime-gpu==1.20.0"
        subprocess.run(
            [
                str(PYTHON_EXE), "-m", "pip", "install", ort_pkg,
                "--upgrade", "--no-deps", "--no-input",
                "--disable-pip-version-check", "--no-warn-script-location",
            ],
            check=False,
            env=pip_env,
        )
        subprocess.run(
            [
                str(PYTHON_EXE), "-m", "pip", "install", "nvidia-cudnn-cu12",
                "--no-input", "--disable-pip-version-check", "--no-warn-script-location",
            ],
            check=False,
            env=pip_env,
        )

    provision_code = (
        "import shutil, sys; from pathlib import Path; "
        "import imageio_ffmpeg; "
        "src = Path(imageio_ffmpeg.get_ffmpeg_exe()); "
        "py_dir = Path(sys.executable).resolve().parent; "
        "dst_dir = (py_dir / 'Scripts') if sys.platform.startswith('win') else py_dir; "
        "dst_dir.mkdir(parents=True, exist_ok=True); "
        "dst = dst_dir / ('ffmpeg.exe' if sys.platform.startswith('win') else 'ffmpeg'); "
        "shutil.copy2(src, dst) if (src.is_file() and not dst.exists()) else None; "
        "(dst.chmod(0o755) if (not sys.platform.startswith('win') and dst.exists()) else None); "
        "print(f'Portable FFmpeg ready: {dst}')"
    )
    subprocess.run([str(PYTHON_EXE), "-c", provision_code], check=False)

    verify_code = (
        "import sys; sys.path.insert(0, 'scripts'); "
        "import soundfile, rapidocr_onnxruntime, qwen3_backend; "
        "from pathlib import Path; base = Path('.').resolve(); "
        "srv = qwen3_backend.find_audiocpp_server_binary(base); "
        f"gguf = qwen3_backend.find_gguf_model_path(base, {model_size!r}); "
        "print(f'audio.cpp server: {srv}'); "
        "print(f'Qwen3-TTS GGUF  : {gguf}'); "
        "assert srv is not None and gguf is not None, 'audio.cpp binary or GGUF model missing!'"
    )
    print("\n========================================================", flush=True)
    print("Verifying Qwen3-TTS Installation:", flush=True)
    print("========================================================", flush=True)
    subprocess.run([str(PYTHON_EXE), "-c", verify_code], cwd=str(BASE_DIR), check=True)


def install_audio_dependencies(extra, *, upgrade=False):
    upgrade_args = ["--upgrade"] if upgrade else []
    core_packages = [
        "soundfile",
        "sounddevice",
        "scipy",
        "numpy",
        "rapidocr_onnxruntime",
        "mss",
        "psutil",
        "pynput",
        "Pillow",
    ]
    core_packages.extend(extra)
    if sys.platform.startswith("linux"):
        core_packages.append("jeepney")

    pip_env = linux_pip_build_env()
    print("\n========================================================", flush=True)
    print("Installing Lightweight Python Audio & OCR Dependencies:", flush=True)
    print(f"  {', '.join(core_packages)}", flush=True)
    print("========================================================", flush=True)
    subprocess.run(
        [
            str(PYTHON_EXE), "-m", "pip", "install",
            *upgrade_args, "--no-input", "--disable-pip-version-check", "--no-warn-script-location",
        ] + core_packages,
        check=True,
        env=pip_env,
    )


def install_piper(lang):
    sys.path.insert(0, str(BASE_DIR / "scripts"))
    from piper_backend import voice_spec
    spec = voice_spec(BASE_DIR, lang)
    voice = spec["voice"]
    locale, name, quality = voice.split("-")
    revision = "b35e8d70c72a6e090b48d2886a80bce91d8a9593"
    url = f"https://huggingface.co/rhasspy/piper-voices/resolve/{revision}/{lang}/{locale}/{name}/{quality}"
    folder = BASE_DIR / "models" / "piper"
    install_audio_dependencies(["piper-tts==1.9.3"])

    def checksum(path):
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    for suffix, key in [(".onnx.json", "config_sha256"), (".onnx", "sha256")]:
        dest = folder / (voice + suffix)
        if dest.is_file() and checksum(dest) == spec[key]:
            continue
        pending = dest.with_name(dest.name + ".download")
        download_file(f"{url}/{dest.name}", pending, dest.name)
        if checksum(pending) != spec[key]:
            pending.unlink()
            raise RuntimeError(f"Invalid Piper download: {dest.name}. Please retry Setup TTS.")
        pending.replace(dest)
    card = folder / (voice + ".MODEL_CARD")
    if not card.is_file():
        download_file(f"{url}/MODEL_CARD", card)
    verify = (
        "import sys, threading, rapidocr_onnxruntime, soundfile, sounddevice; "
        "sys.path.insert(0, 'scripts'); from pathlib import Path; from piper_backend import PiperBackend; "
        f"speaker = PiperBackend(Path.cwd(), {lang!r}); "
        "assert speaker.synthesize('Test.', 1.0, threading.Event()).size > 0"
    )
    subprocess.run([str(PYTHON_EXE), "-c", verify], cwd=BASE_DIR, check=True)


def main():
    # Applies to get-pip, pip and its build subprocesses, never to the user's other projects.
    os.environ["PIP_NO_CACHE_DIR"] = "1"

    parser = argparse.ArgumentParser(description="LOTRO-TTS Setup")
    parser.add_argument(
        "--engine",
        choices=["omnivoice", "qwen3", "piper"],
        default="omnivoice",
        help="TTS engine to install: omnivoice (default, quality PyTorch), qwen3 (audio.cpp GGUF), or piper (CPU narrator)",
    )
    parser.add_argument(
        "--model",
        choices=["0.6b", "1.7b"],
        default="0.6b",
        help="Qwen3-TTS GGUF model size (only used with --engine qwen3): 0.6b (default) or 1.7b",
    )
    parser.add_argument(
        "--mode",
        choices=["auto", "gpu", "nvidia", "cuda", "cu126", "cu128", "cu130", "amd", "rocm", "vulkan", "cpu"],
        default="auto",
        help="Compute mode: auto, nvidia, cu130, cu126, amd, vulkan (Qwen3), or cpu"
    )
    parser.add_argument("--lang", choices=["de", "en", "fr", "es"], default="de", help="Piper voice language")
    args = parser.parse_args()

    print("=" * 60)
    print("LOTRO-TTS Audio & TTS Environment Setup")
    if args.engine == "piper":
        print(f"Engine: Piper | CPU narrator | {args.lang.upper()}")
        print("Estimated download 0.2-0.4 GB. Allow 2 GB free. No voice cloning or machine translation.")
    elif args.engine == "qwen3":
        print(f"Engine: QWEN3-TTS (audio.cpp) | Model: {args.model.upper()} | Mode: {args.mode.upper()}")
        print("Estimated download 3-5 GB. Allow 9 GB free." if args.model == "1.7b"
              else "Estimated download 2-4 GB. Allow 8 GB free.")
    else:
        print(f"Engine: OMNIVOICE | Target Mode: {args.mode.upper()}")
        print("Estimated download 3-10 GB including first use. Allow 20 GB free.")
    if args.engine != "piper" and args.mode in ("auto", "cpu"):
        print("CPU cloning can take minutes per sentence. For older CPUs try --engine piper --lang de.")
    print("=" * 60, flush=True)

    ensure_linux_python()
    SETUP_MARKER.parent.mkdir(parents=True, exist_ok=True)
    SETUP_MARKER.write_text("incomplete\n", encoding="utf-8")

    enable_site_packages()
    install_pip()
    if args.engine == "piper":
        install_piper(args.lang)
    elif args.engine == "qwen3":
        install_qwen3_audiocpp(args.mode, args.model)
    else:
        install_packages(args.mode)

    if SETUP_MARKER.exists():
        SETUP_MARKER.unlink()

    print("\nLOTRO-TTS environment is ready!")


if __name__ == "__main__":
    main()
