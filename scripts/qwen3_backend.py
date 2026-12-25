# -*- coding: utf-8 -*-
"""
Hybrid Qwen3-TTS Backend for LOTRO-TTS
Supports two zero-shot voice cloning backends behind one unified interface:
  1. AudioCppBackend (default): Local `audiocpp_server` (C++/GGML) running Qwen3-TTS GGUF
     (0.6B-Base or 1.7B-Base). Requires no PyTorch, ~1.5-3.5 GB VRAM, supports CUDA/Vulkan/CPU.
  2. PyTorchQwenBackend (fallback / optional): Official `qwen-tts` Python SDK (`Qwen3TTSModel`)
     with persistent `.pt` VoiceClonePrompt caching for 0.6B-Base and 1.7B-Base.
"""

from __future__ import annotations

import atexit
import base64
import hashlib
import http.client
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Iterator, Optional

import numpy as np
import soundfile as sf

TARGET_SAMPLE_RATE = 24000

QWEN_LANG_MAP = {
    "de": "German",
    "en": "English",
    "fr": "French",
    "es": "Spanish",
    "it": "Italian",
    "pt": "Portuguese",
    "ru": "Russian",
    "ja": "Japanese",
    "ko": "Korean",
    "zh": "Chinese",
    "nl": "Auto",
}

GGUF_FILENAMES = {
    "0.6b": [
        "qwen3-tts-12hz-0.6b-base-q8_0.gguf",
        "qwen3-tts-12hz-0.6b-base-bf16.gguf",
    ],
    "1.7b": [
        "qwen3-tts-12hz-1.7b-base-q8_0_v2.gguf",
        "qwen3-tts-12hz-1.7b-base-q8_0.gguf",
        "qwen3-tts-12hz-1.7b-base-bf16.gguf",
        "qwen3-tts-12hz-1.7b-base-orig.gguf",
    ],
}

HF_MODEL_IDS = {
    "0.6b": "Qwen/Qwen3-TTS-12Hz-0.6B-Base",
    "1.7b": "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
}


_QWEN_REF_HASH_CACHE: dict[tuple[str, int, int], str] = {}
_QWEN_REF_HASH_LOCK = threading.Lock()


def _ref_file_fingerprint(path: Path) -> str:
    """Stable 10-char MD5 content hash of a voice reference file (survives update mtime changes)."""
    try:
        p = Path(path)
        st = p.stat()
        key = (str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        return "missing"
    with _QWEN_REF_HASH_LOCK:
        cached = _QWEN_REF_HASH_CACHE.get(key)
        if cached is not None:
            return cached
    try:
        h = hashlib.md5()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        sig = h.hexdigest()[:10]
    except OSError:
        return "missing"
    with _QWEN_REF_HASH_LOCK:
        if len(_QWEN_REF_HASH_CACHE) > 2048:
            _QWEN_REF_HASH_CACHE.clear()
        _QWEN_REF_HASH_CACHE[key] = sig
    return sig


def map_qwen_language(lang: str | None) -> str:
    code = (lang or "en").lower().strip()
    return QWEN_LANG_MAP.get(code, "Auto")


def normalize_model_size(model_size: str | None) -> str:
    val = (model_size or "0.6b").lower().strip()
    if "1.7" in val or val in ("large", "high", "hq"):
        return "1.7b"
    return "0.6b"


def normalize_backend_choice(backend: str | None) -> str:
    val = (backend or "auto").lower().strip()
    if val in ("audiocpp", "audio.cpp", "gguf", "cpp"):
        return "audiocpp"
    if val in ("pytorch", "torch", "qwen-tts", "qwen_tts", "python"):
        return "pytorch"
    return "auto"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _resample_linear(wav: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    if src_sr == dst_sr or wav.size == 0:
        return wav.astype(np.float32, copy=False)
    # Fast exact 2:1 anti-aliased decimation (covers all 48 kHz -> 24 kHz LOTRO .ogg clips in <0.3 ms without scipy)
    if src_sr == dst_sr * 2 and wav.size >= 4:
        padded = np.pad(wav.astype(np.float32, copy=False), (1, 1), mode="edge")
        filtered = 0.25 * padded[:-2] + 0.5 * padded[1:-1] + 0.25 * padded[2:]
        return filtered[::2].astype(np.float32, copy=False)
    new_len = max(1, int(round(wav.size * (float(dst_sr) / float(src_sr)))))
    x_old = np.linspace(0.0, 1.0, wav.size, dtype=np.float64)
    x_new = np.linspace(0.0, 1.0, new_len, dtype=np.float64)
    return np.interp(x_new, x_old, wav).astype(np.float32)


def _apply_speed_stretch(wav: np.ndarray, speed: float, sample_rate: int = TARGET_SAMPLE_RATE) -> np.ndarray:
    """Applies high-quality pitch-preserving time-stretch when speed deviates from 1.0."""
    if wav.size < 256 or abs(speed - 1.0) < 0.025:
        return wav
    rate = max(0.55, min(1.85, float(speed)))
    # The GGUF setup includes FFmpeg but no librosa. Linear resampling
    # changes the speaker's pitch every time the speed slider moves.
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        try:
            result = subprocess.run(
                [ffmpeg, "-nostdin", "-loglevel", "error", "-f", "f32le",
                 "-ar", str(sample_rate), "-ac", "1", "-i", "pipe:0",
                 "-af", f"atempo={rate:.6f}", "-f", "f32le", "pipe:1"],
                input=np.asarray(wav, dtype="<f4").tobytes(), capture_output=True,
                timeout=15, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if result.stdout:
                return np.frombuffer(result.stdout, dtype="<f4").copy()
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"[Qwen3-TTS] FFmpeg tempo adjustment failed: {exc}")
    try:
        import librosa
    except ImportError:
        print("[Qwen3-TTS] Install FFmpeg for tempo adjustment. Keeping native speed.")
        return wav
    return librosa.effects.time_stretch(wav.astype(np.float32), rate=rate)


def find_audiocpp_server_binary(base_dir: Path) -> Optional[Path]:
    exe_name = "audiocpp_server.exe" if sys.platform.startswith("win") else "audiocpp_server"
    candidates = [
        base_dir / "engine" / "audiocpp" / exe_name,
        base_dir / "engine" / "audiocpp" / "bin" / exe_name,
    ]
    for c in candidates:
        if c.is_file():
            return c
    # Recursive fallback in case release zip extracted into a versioned subfolder
    root = base_dir / "engine" / "audiocpp"
    if root.is_dir():
        for match in root.rglob(exe_name):
            if match.is_file():
                return match
    return None


def find_gguf_model_path(base_dir: Path, model_size: str = "0.6b") -> Optional[Path]:
    size = normalize_model_size(model_size)
    models_root = base_dir / "models" / "qwen3-tts"
    if not models_root.is_dir():
        return None
    # Prefer requested size first, then fallback to the other size if present
    order = [size, "1.7b" if size == "0.6b" else "0.6b"]
    for sz in order:
        for fname in GGUF_FILENAMES.get(sz, []):
            direct = models_root / fname
            if direct.is_file():
                return direct
            for found in models_root.rglob(fname):
                if found.is_file():
                    return found
    # Any qwen3-tts GGUF as final fallback
    for found in sorted(models_root.rglob("*.gguf")):
        if "qwen3" in found.name.lower():
            return found
    return None


def is_pytorch_qwen_available() -> bool:
    try:
        import importlib.util
        return (
            importlib.util.find_spec("torch") is not None
            and importlib.util.find_spec("qwen_tts") is not None
        )
    except Exception:
        return False


def detect_audiocpp_hw_backend(requested_device: str | None = None, base_dir: Path | None = None) -> str:
    """Chooses the best ggml backend ('cuda', 'vulkan', 'metal', 'cpu') for audiocpp_server."""
    req = (requested_device or "auto").lower().strip()
    if req == "cpu":
        return "cpu"
    if req == "vulkan":
        return "vulkan"
    if req in ("cuda", "nvidia", "gpu"):
        return "cuda"
    if sys.platform == "darwin":
        return "metal"

    # Check which shared backend libs ship inside engine/audiocpp (handles flat & bin/+lib/ layouts on Linux)
    if base_dir is not None:
        engine_root = base_dir / "engine" / "audiocpp"
        if engine_root.is_dir():
            files = {p.name.lower() for p in engine_root.rglob("*") if p.is_file() or p.is_symlink()}
            has_cuda_lib = any("ggml-cuda" in f or "cudart" in f for f in files)
            has_vulkan_lib = any("ggml-vulkan" in f for f in files)
            if has_cuda_lib:
                return "cuda"
            if has_vulkan_lib:
                return "vulkan"

    # Probe nvidia-smi
    try:
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=3
        )
        if res.returncode == 0 and res.stdout.strip():
            return "cuda"
    except Exception:
        pass

    return "cpu"


class BaseQwen3Backend:
    """Common interface implemented by AudioCppBackend and PyTorchQwenBackend."""

    backend_name: str = "base"
    model_size: str = "0.6b"
    device_label: str = "cpu"
    sample_rate: int = TARGET_SAMPLE_RATE
    supports_streaming: bool = False

    def warmup(self) -> None:
        pass

    def prepare_voice(self, voice_id: str, ref_lang: str, ref_audio_path: Path, ref_text: str) -> tuple[object, float]:
        raise NotImplementedError

    def synthesize(
        self,
        text: str,
        voice_handle: object,
        lang: str,
        speed: float = 1.0,
        seed: Optional[int] = None,
    ) -> np.ndarray:
        raise NotImplementedError

    def synthesize_stream(
        self,
        text: str,
        voice_handle: object,
        lang: str,
        seed: Optional[int] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Iterator[np.ndarray]:
        wav = self.synthesize(text=text, voice_handle=voice_handle, lang=lang, speed=1.0, seed=seed)
        if wav.size > 0:
            yield wav

    def clear_vram_cache(self) -> None:
        pass

    def close(self) -> None:
        pass


class AudioCppBackend(BaseQwen3Backend):
    """
    Runs Qwen3-TTS GGUF via a local managed `audiocpp_server` process over HTTP (127.0.0.1).
    Converts authentic LOTRO `.ogg` reference clips to 24 kHz mono WAV in `cache/audiocpp_voices/`
    and maintains `prompt_text` so audio.cpp can clone any NPC voice cleanly.
    Supports persistent HTTP keep-alive and incremental SSE PCM streaming for ultra-low TTFA.
    """

    backend_name = "audiocpp"
    supports_streaming = True

    def __init__(
        self,
        base_dir: Path,
        model_size: str = "0.6b",
        requested_device: str | None = None,
        low_vram: bool = False,
    ):
        self.base_dir = Path(base_dir)
        self.model_size = normalize_model_size(model_size)
        self.low_vram = bool(low_vram)
        self.server_bin = find_audiocpp_server_binary(self.base_dir)
        if self.server_bin is None:
            raise FileNotFoundError(
                f"audiocpp_server binary not found under {self.base_dir / 'engine' / 'audiocpp'}. "
                "Run setup_tts.py --backend audiocpp first."
            )
        self.gguf_path = find_gguf_model_path(self.base_dir, self.model_size)
        if self.gguf_path is None:
            raise FileNotFoundError(
                f"Qwen3-TTS GGUF model not found under {self.base_dir / 'models' / 'qwen3-tts'}. "
                "Run setup_tts.py --backend audiocpp first."
            )

        # Detect actual model size from chosen GGUF filename
        if "1.7b" in self.gguf_path.name.lower():
            self.model_size = "1.7b"
        elif "0.6b" in self.gguf_path.name.lower():
            self.model_size = "0.6b"

        self.hw_backend = detect_audiocpp_hw_backend(requested_device, self.base_dir)
        self.device_label = f"audio.cpp/{self.hw_backend} ({self.gguf_path.name})"
        self.port = _find_free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.voice_dir = self.base_dir / "cache" / "audiocpp_voices"
        self.voice_dir.mkdir(parents=True, exist_ok=True)
        self.prompt_text_path = self.voice_dir / "prompt_text"
        self._voice_lock = threading.Lock()
        self._staged_voices: dict[str, tuple[str, Path, str, float]] = {}
        self._prompt_entries: dict[str, str] = {}
        self._load_existing_prompt_text()

        self._proc: Optional[subprocess.Popen] = None
        self._http_lock = threading.Lock()
        self._http_conn: Optional[http.client.HTTPConnection] = None
        self._config_path = self.base_dir / "cache" / f"audiocpp_server_{os.getpid()}.json"
        self._log_path = self.base_dir / "cache" / "audiocpp_server.log"

        self._start_server()
        atexit.register(self.close)

    def _sampling_defaults(self) -> dict[str, object]:
        """Returns EOS-stable, low-variance sampling defaults tuned per model size."""
        if self.model_size == "1.7b":
            return {
                "seed": 42,
                "temperature": 0.55,
                "top_p": 0.88,
                "top_k": 35,
                "subtalker_do_sample": True,
                "subtalker_temperature": 0.30,
                "subtalker_top_p": 0.82,
                "subtalker_top_k": 18,
                "repetition_penalty": 1.06,
            }
        # 0.6B stalls on EOS at overly low temperatures (0.40); 0.70 + rep 1.08 keeps crisp EOS & voice quality.
        return {
            "seed": 42,
            "temperature": 0.70,
            "top_p": 0.90,
            "top_k": 40,
            "subtalker_do_sample": True,
            "subtalker_temperature": 0.35,
            "subtalker_top_p": 0.85,
            "subtalker_top_k": 20,
            "repetition_penalty": 1.08,
        }

    def _load_existing_prompt_text(self) -> None:
        if not self.prompt_text_path.is_file():
            return
        try:
            for line in self.prompt_text_path.read_text(encoding="utf-8").splitlines():
                if "|" in line:
                    k, v = line.split("|", 1)
                    k = k.strip()
                    if k:
                        self._prompt_entries[k] = v.strip()
        except Exception:
            pass

    def _write_prompt_text(self) -> None:
        lines = [f"{k}|{v}" for k, v in sorted(self._prompt_entries.items())]
        tmp = self.prompt_text_path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        os.replace(tmp, self.prompt_text_path)

    def _start_server(self) -> None:
        n_logical = os.cpu_count() or 4
        # Match physical P-cores on hybrid/SMT CPUs (avoids slow E-core barrier stalls in ggml-cpu).
        cpu_threads = max(2, min(8, n_logical // 2 if n_logical >= 8 else n_logical))
        session_options: dict[str, object] = {
            "qwen3_tts.voice_prompt_cache_slots": 64,
        }
        if self.hw_backend == "cuda":
            session_options["qwen3_tts.perf_mode"] = "cuda_perf"
        elif self.hw_backend == "vulkan":
            session_options["qwen3_tts.perf_mode"] = "flash_attention"
            session_options["qwen3_tts.packed_projections"] = True
            session_options["qwen3_tts.kv_cache_write"] = "optimized"
            session_options["qwen3_tts.stream_decoder"] = "stateful"
        elif self.hw_backend == "cpu":
            # Keep f32 KV & conv weights on CPU for rock-solid EOS while enabling fused projections & stateful streaming.
            session_options["qwen3_tts.packed_projections"] = True
            session_options["qwen3_tts.kv_cache_write"] = "optimized"
            session_options["qwen3_tts.attention"] = "flash"
            session_options["qwen3_tts.stream_decoder"] = "stateful"

        cfg = {
            "host": "127.0.0.1",
            "port": self.port,
            "backend": self.hw_backend,
            "device": 0,
            "threads": cpu_threads,
            "lazy_load": False,
            "max_loaded_models": 1,
            "ui": False,
            "ui_management": False,
            "voice_dir": self.voice_dir.resolve().as_posix(),
            "models": [
                {
                    "id": "qwen3-clone",
                    "family": "qwen3_tts",
                    "path": self.gguf_path.resolve().as_posix(),
                    "task": "tts",
                    "mode": "streaming",
                    "session_options": session_options,
                    "default_request_options": self._sampling_defaults(),
                }
            ],
        }
        self._config_path.parent.mkdir(parents=True, exist_ok=True)
        self._config_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

        cmd = [
            str(self.server_bin),
            "--config",
            str(self._config_path),
            "--log",
            "--log-file",
            str(self._log_path),
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0
        env = os.environ.copy()
        # Ensure sibling shared libraries (CUDA runtime / Vulkan / ggml) are discoverable on Windows & Linux
        server_dir = str(self.server_bin.parent)
        env["PATH"] = server_dir + os.pathsep + env.get("PATH", "")
        if not sys.platform.startswith("win"):
            lib_dirs = [server_dir]
            engine_root = self.base_dir / "engine" / "audiocpp"
            for candidate in (engine_root, engine_root / "lib", engine_root / "lib64", self.server_bin.parent.parent / "lib"):
                if candidate.is_dir() and str(candidate) not in lib_dirs:
                    lib_dirs.append(str(candidate))
            existing_ld = env.get("LD_LIBRARY_PATH", "")
            env["LD_LIBRARY_PATH"] = os.pathsep.join(lib_dirs + ([existing_ld] if existing_ld else []))

        print(f"[Qwen3-TTS] Starting audio.cpp server ({self.hw_backend}) on 127.0.0.1:{self.port}...")
        self._proc = subprocess.Popen(
            cmd,
            cwd=server_dir,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            env=env,
        )

        # Wait up to 45s for /health to respond 200 OK
        deadline = time.monotonic() + 45.0
        health_url = f"{self.base_url}/health"
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                tail = ""
                try:
                    if self._log_path.is_file():
                        tail = self._log_path.read_text(encoding="utf-8", errors="ignore")[-800:]
                except Exception:
                    pass
                raise RuntimeError(
                    f"audiocpp_server exited unexpectedly with code {self._proc.returncode}.\n{tail}"
                )
            try:
                with urllib.request.urlopen(health_url, timeout=1.0) as resp:
                    if resp.status == 200:
                        print(f"[Qwen3-TTS] audio.cpp server ready ({self.device_label}).")
                        return
            except Exception:
                time.sleep(0.25)

        self.close()
        raise TimeoutError(f"audiocpp_server did not become ready on {health_url} within 45s.")

    def prepare_voice(self, voice_id: str, ref_lang: str, ref_audio_path: Path, ref_text: str) -> tuple[object, float]:
        """
        Converts LOTRO .ogg reference audio once into a clean 24 kHz mono 16-bit WAV inside
        `voice_dir` and registers its transcript in `prompt_text`.
        Returns (voice_handle_dict, ref_duration_seconds).
        """
        ref_audio_path = Path(ref_audio_path)
        ref_sig = _ref_file_fingerprint(ref_audio_path)
        clean_text = " ".join((ref_text or "").strip().split())
        sig = hashlib.md5(f"{ref_lang}_{voice_id}_{ref_sig}_{clean_text}".encode("utf-8")).hexdigest()[:10]
        safe_id = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in f"{ref_lang}_{voice_id}")
        voice_key = f"{safe_id}_{sig}"

        with self._voice_lock:
            cached = self._staged_voices.get(voice_key)
            if cached is not None:
                cached_key, wav_path, txt, dur = cached
                return {"voice_key": cached_key, "wav_path": wav_path, "ref_text": txt, "ref_lang": ref_lang}, dur

            wav_path = self.voice_dir / f"{voice_key}_v2.wav"
            voice_key_v2 = f"{voice_key}_v2"
            if not wav_path.is_file():
                audio, sr = sf.read(str(ref_audio_path), dtype="float32")
                if audio.ndim > 1:
                    audio = np.mean(audio, axis=1)
                if sr != TARGET_SAMPLE_RATE:
                    audio = _resample_linear(audio, sr, TARGET_SAMPLE_RATE)
                # Trim excessive leading/trailing silence and normalize reference loudness to -20 dBFS
                # so Qwen3-TTS clones a clean, consistent vocal timbre & volume across all NPCs.
                act = np.where(np.abs(audio) > 0.004)[0]
                if act.size > int(0.2 * TARGET_SAMPLE_RATE):
                    s0 = max(0, int(act[0]) - int(0.06 * TARGET_SAMPLE_RATE))
                    s1 = min(audio.size, int(act[-1]) + int(0.08 * TARGET_SAMPLE_RATE))
                    audio = audio[s0:s1]
                active = audio[np.abs(audio) > 0.008]
                if active.size > int(0.05 * TARGET_SAMPLE_RATE):
                    rms = float(np.sqrt(np.mean(active ** 2)))
                    peak = float(np.max(np.abs(audio)))
                    if rms > 1e-4 and peak > 1e-4:
                        gain = min(0.10 / rms, 0.92 / peak, 4.0)
                        audio = (audio * np.float32(gain)).astype(np.float32)
                dur = float(audio.size) / float(TARGET_SAMPLE_RATE)
                tmp_wav = wav_path.with_suffix(f".{os.getpid()}.tmp.wav")
                sf.write(str(tmp_wav), audio, TARGET_SAMPLE_RATE, subtype="PCM_16")
                os.replace(tmp_wav, wav_path)
            else:
                info = sf.info(str(wav_path))
                dur = float(info.duration)

            if self._prompt_entries.get(voice_key_v2) != clean_text:
                self._prompt_entries[voice_key_v2] = clean_text
                self._write_prompt_text()

            self._staged_voices[voice_key] = (voice_key_v2, wav_path, clean_text, dur)
            return {"voice_key": voice_key_v2, "wav_path": wav_path, "ref_text": clean_text, "ref_lang": ref_lang}, dur

    def _build_speech_request(
        self,
        text: str,
        voice_handle: dict,
        lang: str,
        seed: Optional[int] = None,
        streaming: bool = False,
        force_inline_ref: bool = False,
    ) -> dict:
        qwen_lang = map_qwen_language(lang)
        # Bound max_tokens (~12 codec frames/sec) tightly enough that a rare EOS stall cannot hang for minutes.
        est_max_tokens = max(80, min(640, int(len(text or "") * 2.2) + 64))
        options = self._sampling_defaults()
        options.update({
            "language": qwen_lang,
            "x_vector_only_mode": not bool(voice_handle["ref_text"]),
            "max_tokens": est_max_tokens,
        })
        if voice_handle["ref_text"]:
            options["reference_text"] = voice_handle["ref_text"]
        if seed is not None:
            options["seed"] = int(seed)
        if streaming:
            options["stream_chunk_policy"] = "grow"
            options["stream_frames_per_event"] = 12

        payload: dict[str, object] = {
            "model": "qwen3-clone",
            "input": text,
            "response_format": "pcm" if streaming else "wav",
            "options": options,
        }
        if streaming:
            payload["stream_format"] = "sse"
        if force_inline_ref:
            payload["voice_ref"] = Path(voice_handle["wav_path"]).resolve().as_posix()
        elif voice_handle.get("voice_ref"):
            payload["voice_ref"] = Path(voice_handle["voice_ref"]).resolve().as_posix()
        else:
            payload["voice"] = voice_handle["voice_key"]
        return payload

    def _ensure_server_running(self) -> None:
        if self._proc is None or self._proc.poll() is not None:
            print("[Qwen3-TTS] audio.cpp server is not running; restarting automatically...", flush=True)
            self._reset_http_conn()
            self._start_server()

    def _reset_http_conn(self) -> None:
        conn = self._http_conn
        self._http_conn = None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def _post_wav_keepalive(self, payload: dict) -> tuple[int, bytes]:
        body = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json", "Connection": "keep-alive"}
        with self._http_lock:
            for attempt in range(2):
                if self._http_conn is None:
                    self._http_conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=120.0)
                try:
                    self._http_conn.request("POST", "/v1/audio/speech", body=body, headers=headers)
                    resp = self._http_conn.getresponse()
                    data = resp.read()
                    status = resp.status
                    if resp.will_close:
                        self._reset_http_conn()
                    return status, data
                except (http.client.HTTPException, OSError):
                    self._reset_http_conn()
                    if attempt == 1:
                        raise
        raise RuntimeError("audiocpp_server HTTP keep-alive failed")

    def synthesize(
        self,
        text: str,
        voice_handle: object,
        lang: str,
        speed: float = 1.0,
        seed: Optional[int] = None,
    ) -> np.ndarray:
        if not isinstance(voice_handle, dict):
            raise ValueError("Invalid voice_handle for AudioCppBackend")

        self._ensure_server_running()
        payload = self._build_speech_request(text, voice_handle, lang, seed=seed, streaming=False)
        status, wav_bytes = self._post_wav_keepalive(payload)
        if status in (400, 404, 422):
            # Fallback: try inline voice_ref + reference_text in case server didn't reload voice_dir
            fallback_payload = self._build_speech_request(
                text, voice_handle, lang, seed=seed, streaming=False, force_inline_ref=True
            )
            status, wav_bytes = self._post_wav_keepalive(fallback_payload)
        if status != 200:
            err_body = wav_bytes.decode("utf-8", errors="ignore")
            raise RuntimeError(f"audiocpp_server HTTP {status}: {err_body}")

        wav, sr = sf.read(io.BytesIO(wav_bytes), dtype="float32")
        if wav.ndim > 1:
            wav = np.mean(wav, axis=1)
        if sr != TARGET_SAMPLE_RATE:
            wav = _resample_linear(wav, sr, TARGET_SAMPLE_RATE)
        if abs(speed - 1.0) >= 0.025:
            wav = _apply_speed_stretch(wav, speed, TARGET_SAMPLE_RATE)
        return wav.astype(np.float32, copy=False)

    def synthesize_stream(
        self,
        text: str,
        voice_handle: object,
        lang: str,
        seed: Optional[int] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Iterator[np.ndarray]:
        """
        Streams decoded 24 kHz float32 PCM deltas incrementally from audiocpp_server over SSE.
        Aborts cleanly and closes the socket immediately when cancel_event is set.
        """
        if not isinstance(voice_handle, dict):
            raise ValueError("Invalid voice_handle for AudioCppBackend")

        self._ensure_server_running()
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "Connection": "close",
        }

        def _open_stream(force_inline: bool):
            payload = self._build_speech_request(
                text, voice_handle, lang, seed=seed, streaming=True, force_inline_ref=force_inline
            )
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=120.0)
            conn.request("POST", "/v1/audio/speech", body=json.dumps(payload).encode("utf-8"), headers=headers)
            return conn, conn.getresponse()

        conn, resp = _open_stream(False)
        try:
            if resp.status in (400, 404, 422):
                resp.read()
                conn.close()
                conn, resp = _open_stream(True)
            if resp.status != 200:
                err_body = resp.read().decode("utf-8", errors="ignore")
                raise RuntimeError(f"audiocpp_server SSE HTTP {resp.status}: {err_body}")

            while True:
                if cancel_event is not None and cancel_event.is_set():
                    break
                raw_line = resp.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                ev = json.loads(data)
                ev_type = ev.get("type")
                if ev_type == "speech.audio.delta":
                    b64 = ev.get("audio")
                    if not b64:
                        continue
                    pcm_bytes = base64.b64decode(b64)
                    if len(pcm_bytes) >= 2:
                        # Ensure even byte count for int16 view
                        usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
                        delta = np.frombuffer(pcm_bytes[:usable], dtype="<i2").astype(np.float32) * (1.0 / 32768.0)
                        if delta.size > 0:
                            yield delta
                elif ev_type == "error":
                    msg = ev.get("error", {}).get("message", json.dumps(ev))
                    raise RuntimeError(f"audiocpp_server SSE error: {msg}")
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def close(self) -> None:
        self._reset_http_conn()
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=4.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        try:
            if self._config_path.is_file():
                self._config_path.unlink(missing_ok=True)
        except Exception:
            pass


class PyTorchQwenBackend(BaseQwen3Backend):
    """
    Runs official `Qwen/Qwen3-TTS-12Hz-0.6B-Base` or `1.7B-Base` via PyTorch (`qwen-tts`).
    Caches pre-encoded `voice_clone_prompt` objects in RAM and on disk (`cache/prompts/`)
    so repeated encounters with an NPC have 0 ms prompt encoding latency.
    """

    backend_name = "pytorch"

    def __init__(
        self,
        base_dir: Path,
        model_size: str = "0.6b",
        requested_device: str | None = None,
        low_vram: bool = False,
        engine_version: str = "qwen3_v1",
    ):
        import torch
        from qwen_tts import Qwen3TTSModel

        self.torch = torch
        self.base_dir = Path(base_dir)
        self.model_size = normalize_model_size(model_size)
        self.low_vram = bool(low_vram)
        self.engine_version = engine_version

        req = (requested_device or "auto").lower().strip()
        if req == "cpu" or not torch.cuda.is_available():
            self.device = "cpu"
            torch.set_flush_denormal(True)
            # Auto-probe CPU bfloat16 vs float32 (2x lower RAM bandwidth on AVX-512 BF16 / AMX / oneDNN CPUs)
            self.dtype = torch.float32
            try:
                a_f = torch.randn(192, 1024, dtype=torch.float32)
                b_f = torch.randn(1024, 3072, dtype=torch.float32)
                a_b, b_b = a_f.to(torch.bfloat16), b_f.to(torch.bfloat16)
                _ = a_f @ b_f; _ = a_b @ b_b
                t0 = time.perf_counter()
                for _ in range(6): _ = a_f @ b_f
                t_fp32 = time.perf_counter() - t0
                t0 = time.perf_counter()
                for _ in range(6): _ = a_b @ b_b
                t_bf16 = time.perf_counter() - t0
                if t_bf16 < t_fp32 * 0.95:
                    self.dtype = torch.bfloat16
            except Exception:
                self.dtype = torch.float32
        else:
            self.device = "cuda:0"
            if getattr(torch.version, "hip", None):
                torch.backends.cudnn.enabled = False
            # Prefer bfloat16 on modern CUDA (sm_80+), float16 on Turing/Volta
            self.dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16

        self.model_id = HF_MODEL_IDS[self.model_size]
        self.device_label = f"PyTorch/{self.device} ({self.model_id}, {self.dtype})"
        print(f"[Qwen3-TTS] Loading {self.device_label}...")

        load_kwargs = {
            "device_map": self.device,
            "dtype": self.dtype,
        }
        if self.device.startswith("cuda"):
            # Try SDPA first (built into PyTorch 2.x, fast & no extra wheel needed)
            load_kwargs["attn_implementation"] = "sdpa"

        try:
            self.model = Qwen3TTSModel.from_pretrained(self.model_id, **load_kwargs)
        except Exception:
            load_kwargs.pop("attn_implementation", None)
            self.model = Qwen3TTSModel.from_pretrained(self.model_id, **load_kwargs)

        self._prompt_cache: dict[str, tuple[object, float]] = {}
        self._prompt_lock = threading.Lock()
        print(f"[Qwen3-TTS] PyTorch model ready ({self.device_label}).")

    def warmup(self) -> None:
        # Warmup is performed with narrator voice in LotroSpeaker._warmup_engine
        pass

    def prepare_voice(self, voice_id: str, ref_lang: str, ref_audio_path: Path, ref_text: str) -> tuple[object, float]:
        ref_audio_path = Path(ref_audio_path)
        ref_sig = _ref_file_fingerprint(ref_audio_path)
        clean_text = " ".join((ref_text or "").strip().split())
        text_sig = hashlib.md5(clean_text.encode("utf-8")).hexdigest()[:8]
        cache_key = f"{self.engine_version}_{self.model_size}_{ref_lang}_{voice_id}_{ref_sig}_{text_sig}"

        with self._prompt_lock:
            if cache_key in self._prompt_cache:
                return self._prompt_cache[cache_key]

            info = sf.info(str(ref_audio_path))
            dur = float(info.duration)

            prompt_dir = self.base_dir / "cache" / "prompts"
            prompt_file = prompt_dir / f"{cache_key}.pt"
            prompt = None
            if prompt_file.is_file():
                try:
                    map_loc = "cpu" if self.low_vram else self.device
                    prompt = self.torch.load(str(prompt_file), map_location=map_loc, weights_only=False)
                except Exception:
                    prompt = None

            if prompt is None:
                with self.torch.inference_mode():
                    prompt = self.model.create_voice_clone_prompt(
                        ref_audio=str(ref_audio_path),
                        ref_text=clean_text,
                        x_vector_only_mode=(not bool(clean_text)),
                    )
                try:
                    prompt_dir.mkdir(parents=True, exist_ok=True)
                    tmp_file = prompt_file.with_suffix(f".pt.{os.getpid()}.{threading.get_ident()}.tmp")
                    self.torch.save(prompt, str(tmp_file))
                    os.replace(tmp_file, prompt_file)
                except Exception:
                    pass

            self._prompt_cache[cache_key] = (prompt, dur)
            return prompt, dur

    def synthesize(
        self,
        text: str,
        voice_handle: object,
        lang: str,
        speed: float = 1.0,
        seed: Optional[int] = None,
    ) -> np.ndarray:
        qwen_lang = map_qwen_language(lang)
        with self.torch.inference_mode():
            if seed is not None:
                self.torch.manual_seed(int(seed))
            wavs, sr = self.model.generate_voice_clone(
                text=text,
                language=qwen_lang,
                voice_clone_prompt=voice_handle,
            )
        wav = wavs[0]
        if hasattr(wav, "detach"):
            wav = wav.squeeze().detach().cpu().numpy().astype(np.float32)
        else:
            wav = np.asarray(wav, dtype=np.float32).squeeze()
        if sr != TARGET_SAMPLE_RATE:
            wav = _resample_linear(wav, int(sr), TARGET_SAMPLE_RATE)
        if abs(speed - 1.0) >= 0.025:
            wav = _apply_speed_stretch(wav, speed, TARGET_SAMPLE_RATE)
        return wav.astype(np.float32, copy=False)

    def clear_vram_cache(self) -> None:
        if self.device.startswith("cuda"):
            try:
                self.torch.cuda.empty_cache()
            except Exception:
                pass


def create_qwen3_backend(
    base_dir: Path,
    backend: str = "auto",
    model_size: str = "0.6b",
    requested_device: str | None = None,
    low_vram: bool = False,
    engine_version: str = "qwen3_v1",
) -> BaseQwen3Backend:
    """
    Factory that creates the requested Qwen3-TTS backend:
      - 'auto': prefers AudioCppBackend (fast C++/GGUF, low VRAM), falls back to PyTorchQwenBackend.
      - 'audiocpp': uses AudioCppBackend explicitly.
      - 'pytorch': uses PyTorchQwenBackend explicitly.
    """
    choice = normalize_backend_choice(backend)
    size = normalize_model_size(model_size)

    if choice == "audiocpp":
        return AudioCppBackend(base_dir, model_size=size, requested_device=requested_device, low_vram=low_vram)

    if choice == "pytorch":
        return PyTorchQwenBackend(
            base_dir, model_size=size, requested_device=requested_device, low_vram=low_vram, engine_version=engine_version
        )

    # Auto mode: prefer audio.cpp if binary + GGUF exist, else fall back to PyTorch qwen-tts
    has_acpp = (
        find_audiocpp_server_binary(base_dir) is not None
        and find_gguf_model_path(base_dir, size) is not None
    )
    if has_acpp:
        try:
            return AudioCppBackend(base_dir, model_size=size, requested_device=requested_device, low_vram=low_vram)
        except Exception as e:
            print(f"[Qwen3-TTS] audio.cpp initialization failed ({e}); checking PyTorch fallback...")
            if not is_pytorch_qwen_available():
                raise

    if is_pytorch_qwen_available():
        return PyTorchQwenBackend(
            base_dir, model_size=size, requested_device=requested_device, low_vram=low_vram, engine_version=engine_version
        )

    raise RuntimeError(
        "No Qwen3-TTS backend is installed!\n"
        "  - Option 1 (Recommended, fast & lightweight): run `scripts/setup_tts.py --backend audiocpp`\n"
        "  - Option 2 (PyTorch SDK): run `scripts/setup_tts.py --backend pytorch`"
    )
