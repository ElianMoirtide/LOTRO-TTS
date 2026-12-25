# -*- coding: utf-8 -*-
"""
Production LOTRO-TTS Speaker Engine
Uses local OmniVoice Zero-Shot Voice Cloning on NVIDIA RTX GPU.
Clones speech dynamically from authentic LOTRO reference audio files in voices/{lang}/{category}/.
"""
import os
import re
import sys
import json
import time
import hashlib
import shutil
import sqlite3
import argparse
import random
import unicodedata
import threading
from pathlib import Path
import warnings
import numpy as np
import soundfile as sf
try:
    import torch
except ImportError:
    torch = None

# Suppress noisy HuggingFace Hub unauthenticated warnings and verbose HTTP logs
os.environ["HF_HUB_VERBOSITY"] = "error"
os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
warnings.filterwarnings("ignore", message=".*unauthenticated requests.*")
warnings.filterwarnings("ignore", message=".*HF_TOKEN.*")
warnings.filterwarnings("ignore", module="huggingface_hub.*")


def _ensure_ffmpeg_in_path():
    """Ensures pydub/torchaudio find a portable ffmpeg binary (suppresses RuntimeWarning)."""
    exe_name = "ffmpeg.exe" if sys.platform.startswith("win") else "ffmpeg"
    py_dir = Path(sys.executable).resolve().parent
    candidate_dirs = [py_dir / "Scripts", py_dir]
    for cdir in candidate_dirs:
        if (cdir / exe_name).is_file():
            os.environ["PATH"] = str(cdir) + os.pathsep + os.environ.get("PATH", "")
            return
    if shutil.which("ffmpeg") or shutil.which("avconv"):
        return
    try:
        import imageio_ffmpeg
        src_ffmpeg = Path(imageio_ffmpeg.get_ffmpeg_exe())
        if src_ffmpeg.is_file():
            target_dir = py_dir / "Scripts" if sys.platform.startswith("win") else py_dir
            target_dir.mkdir(parents=True, exist_ok=True)
            dst_ffmpeg = target_dir / exe_name
            if not dst_ffmpeg.exists():
                try:
                    shutil.copy2(src_ffmpeg, dst_ffmpeg)
                except Exception:
                    target_dir = src_ffmpeg.parent
            os.environ["PATH"] = str(target_dir) + os.pathsep + os.environ.get("PATH", "")
    except Exception:
        pass


_ensure_ffmpeg_in_path()

# Embedded Python on Windows can omit the script directory from sys.path.
_scripts_dir = str(Path(__file__).resolve().parent)
if _scripts_dir not in sys.path:
    sys.path.insert(0, _scripts_dir)
from speech_levels import level_speech
try:
    from qwen3_backend import (
        create_qwen3_backend,
        normalize_backend_choice,
        normalize_model_size,
    )
except ImportError:
    create_qwen3_backend = None
    normalize_backend_choice = lambda b: (b or "audiocpp").strip().lower()
    normalize_model_size = lambda m: "1.7b" if "1.7" in str(m or "") else "0.6b"

# Voice prompts are reusable across changes to the waveform trimming rules.
SPEAKER_ENGINE_VERSION = "v8"
WAV_CACHE_VERSION = "v18"
QWEN_ENGINE_VERSION = "qwen3_v2"
QWEN_WAV_CACHE_VERSION = "qwen3_v11"


def _norm_npc_key(name: str | None) -> str:
    if not name:
        return ""
    s = str(name).strip().strip("'\"` \t\r\n").lower()
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


def _int_to_words(n: int, lang: str) -> str:
    """Converts non-negative integers 0..999999 into spoken words for DE/EN/FR/ES."""
    if n < 0 or n > 999999:
        return str(n)

    l = (lang or "en").lower().strip()
    if l == "de":
        ones = ["null", "eins", "zwei", "drei", "vier", "fünf", "sechs", "sieben", "acht", "neun",
                "zehn", "elf", "zwölf", "dreizehn", "vierzehn", "fünfzehn", "sechzehn", "siebzehn", "achtzehn", "neunzehn"]
        tens = ["", "", "zwanzig", "dreißig", "vierzig", "fünfzig", "sechzig", "siebzig", "achtzig", "neunzig"]

        def _de(num: int) -> str:
            if num < 20:
                return ones[num]
            if num < 100:
                t, u = divmod(num, 10)
                if u == 0:
                    return tens[t]
                u_str = "ein" if u == 1 else ones[u]
                return f"{u_str}und{tens[t]}"
            if num < 1000:
                h, rem = divmod(num, 100)
                prefix = "ein" if h == 1 else ones[h]
                return f"{prefix}hundert" + (_de(rem) if rem else "")
            th, rem = divmod(num, 1000)
            prefix = "ein" if th == 1 else _de(th)
            return f"{prefix}tausend" + (_de(rem) if rem else "")

        return _de(n)

    if l == "en":
        ones = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
                "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
        tens = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]

        def _en(num: int) -> str:
            if num < 20:
                return ones[num]
            if num < 100:
                t, u = divmod(num, 10)
                return tens[t] if u == 0 else f"{tens[t]}-{ones[u]}"
            if num < 1000:
                h, rem = divmod(num, 100)
                return f"{ones[h]} hundred" + (f" {_en(rem)}" if rem else "")
            th, rem = divmod(num, 1000)
            return f"{_en(th)} thousand" + (f" {_en(rem)}" if rem else "")

        return _en(n)

    if l == "fr":
        ones = ["zéro", "un", "deux", "trois", "quatre", "cinq", "six", "sept", "huit", "neuf",
                "dix", "onze", "douze", "treize", "quatorze", "quinze", "seize", "dix-sept", "dix-huit", "dix-neuf"]
        tens = ["", "", "vingt", "trente", "quarante", "cinquante", "soixante", "soixante", "quatre-vingt", "quatre-vingt"]

        def _fr(num: int, plural_80: bool = True) -> str:
            if num < 20:
                return ones[num]
            if num < 100:
                t, u = divmod(num, 10)
                if t in (7, 9):
                    u += 10
                if t == 8 and u == 0:
                    return "quatre-vingts" if plural_80 else "quatre-vingt"
                if u == 0:
                    return tens[t]
                if u in (1, 11) and t in (2, 3, 4, 5, 6, 7):
                    return f"{tens[t]} et {ones[u]}"
                return f"{tens[t]}-{ones[u]}"
            if num < 1000:
                h, rem = divmod(num, 100)
                if h == 1:
                    base = "cent"
                elif rem == 0 and plural_80:
                    base = f"{ones[h]} cents"
                else:
                    base = f"{ones[h]} cent"
                return base if rem == 0 else f"{base} {_fr(rem, plural_80)}"
            th, rem = divmod(num, 1000)
            base = "mille" if th == 1 else f"{_fr(th, plural_80=False)} mille"
            return base if rem == 0 else f"{base} {_fr(rem, plural_80)}"

        return _fr(n)

    if l == "es":
        ones = ["cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve",
                "diez", "once", "doce", "trece", "catorce", "quince", "dieciséis", "diecisiete", "dieciocho", "diecinueve"]
        twenties = ["veinte", "veintiuno", "veintidós", "veintitrés", "veinticuatro",
                    "veinticinco", "veintiséis", "veintisiete", "veintiocho", "veintinueve"]
        tens = ["", "", "", "treinta", "cuarenta", "cincuenta", "sesenta", "setenta", "ochenta", "noventa"]
        hundreds = ["", "ciento", "doscientos", "trescientos", "cuatrocientos",
                    "quinientos", "seiscientos", "setecientos", "ochocientos", "novecientos"]

        def _es(num: int) -> str:
            if num < 20:
                return ones[num]
            if num < 30:
                return twenties[num - 20]
            if num < 100:
                t, u = divmod(num, 10)
                return tens[t] if u == 0 else f"{tens[t]} y {ones[u]}"
            if num == 100:
                return "cien"
            if num < 1000:
                h, rem = divmod(num, 100)
                return hundreds[h] if rem == 0 else f"{hundreds[h]} {_es(rem)}"
            th, rem = divmod(num, 1000)
            base = "mil" if th == 1 else f"{_es(th)} mil"
            return base if rem == 0 else f"{base} {_es(rem)}"

        return _es(n)

    return str(n)


_GREETING_EXCLAIM_RE = re.compile(
    r"(^|\n|[.!?]\s+)(Hallo|Guten Tag|Guten Morgen|Guten Abend|Seid gegrüßt|Grüße|Willkommen|"
    r"Hello|Greetings|Good day|Good morning|Welcome|Well met|Hail|"
    r"Bonjour|Salut|Bienvenue|Hola|Saludos|Bienvenidos)\s*!+(?=\s+\S)",
    re.IGNORECASE,
)


def _strip_lotro_markup(text: str) -> str:
    """Strips LOTRO UI color tags/escapes and normalizes inline typography while preserving paragraph breaks."""
    s = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"</?rgb(?:=[^>]*)?>", "", s, flags=re.IGNORECASE)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.IGNORECASE)
    s = s.replace(r"\q", '"').replace("\u00a0", " ").replace("\u202f", " ")
    s = s.replace("…", "...")
    s = re.sub(r"[ \t]+", " ", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def _normalize_dialogue_for_tts(text: str, lang: str = "de") -> str:
    """Applies natural cadence normalization (ellipsis pacing, greeting softening, number expansion)."""
    s = _strip_lotro_markup(text)
    if not s:
        return ""
    s = re.sub(r"[ \t]*\.{3,}[ \t]*", "... ", s)
    s = _GREETING_EXCLAIM_RE.sub(r"\1\2,", s)
    l = (lang or "de").lower().strip()
    if l in ("de", "en", "fr", "es"):
        s = re.sub(r"(?<![\d.,])(\d{1,6})(?![\d.,])", lambda m: _int_to_words(int(m.group(1)), l), s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r" *\n *", "\n", s).strip()
    # A single quotation can span many paragraphs. Otherwise OmniVoice
    # receives a dangling apostrophe on the first and last sentence. Keep
    # internal quotes for voice switching and apostrophes in contractions.
    if (len(s) > 2 and s[0] in _QUOTE_PAIRS and _is_valid_closer(s, len(s) - 1, s[0])
            and not any(_is_valid_closer(s, i, s[0]) for i in range(1, len(s) - 1))):
        return s[1:-1].strip()
    return s


_QUOTE_PAIRS = {
    "'": "'\u2019",
    '"': '"\u201d',
    "\u201e": "\u201c\u201d",   # „ ... “ (German)
    "\u201c": "\u201d",         # “ ... ”
    "\u00ab": "\u00bb",         # « ... » (French)
    "\u2018": "\u2019",         # ‘ ... ’
    "\u201a": "\u2018\u2019",   # ‚ ... ‘
    "\u2039": "\u203a",         # ‹ ... ›
}
_OPEN_QUOTES = "".join(_QUOTE_PAIRS.keys())
_ALL_QUOTES = _OPEN_QUOTES + "".join(_QUOTE_PAIRS.values())
_SPEECH_END_PUNCT = ".,!?;:\u2026-\u2014\u2013"
_OPEN_PREV_OK = " \t([\u2014\u2013:"
_FIRST_PERSON_RE = re.compile(
    r"\$\{PLAYER|\bI(?:'m|'ve|'ll|'d)?\b|\b[Jj]'"
    r"|\b(?i:me|my|mine|myself|we|our|ours|us|ich|mich|mir|mein|meine|meinen|meinem|meiner|wir|uns|unser|unsere"
    r"|euch|euer|eure|euren|eurem|eurer"
    r"|je|moi|nous|notre|nos|yo|m\u00ed|nosotros|nuestro|nuestra)\b"
)


def _clean_segment(text: str) -> str:
    s = (text or "").strip()
    s = re.sub(r"^[,;:\s\u2014\u2013-]+", "", s)
    s = re.sub(r"[\s\u2014\u2013-]+$", "", s)
    return s.strip()


def _is_valid_closer(para: str, i: int, opener: str) -> bool:
    """Closing quote must end a word; ASCII apostrophes additionally need preceding punctuation
    so contractions/possessives ("Thorin's", "dwarves' hall", "j'aimerais") never close speech."""
    c = para[i]
    if c not in _QUOTE_PAIRS[opener]:
        return False
    nxt = para[i + 1] if i + 1 < len(para) else ""
    if nxt and (nxt.isalnum() or nxt == "_"):
        return False
    prev = para[i - 1] if i > 0 else ""
    if opener == "\u00ab" or opener == "\u2039":
        return True
    if not prev or prev.isspace():
        return False
    if c in ("'", "\u2019") and opener in ("'", "\u2018", "\u201a"):
        return prev in _SPEECH_END_PUNCT or nxt == ""
    return True


def _split_narration_segments(text: str) -> list[tuple[str, bool]]:
    """
    Splits LOTRO dialogue text into ordered (segment, is_narration) parts.
    Quoted speech ('...', "...", „...“, «...») -> NPC voice; unquoted stage directions -> narrator.
    Handles LOTRO conventions: multi-paragraph quotes (closing quote only on the last paragraph,
    optionally re-opened at each paragraph start), nested quotes inside speech, and short quoted
    names inside narration ('Prancing Pony'), which stay with the narrator.
    Returns [] when the text is not mixed (pure speech or pure monologue without any quotes),
    so legacy quests without quotation marks keep using the NPC voice for everything.
    """
    s = (text or "").strip()
    if not s or not any(q in s for q in _OPEN_QUOTES):
        return []

    segments: list[tuple[str, bool]] = []
    breaks = set()

    def emit(seg: str, narr: bool):
        seg = _clean_segment(seg)
        if seg and re.search(r"\w", seg):
            segments.append((seg, narr))

    carry_opener = ""
    for para in [p.strip() for p in s.split("\n") if p.strip()]:
        if segments:
            breaks.add(len(segments))
        n = len(para)
        i = 0
        narr_start = 0      # start of pending narration text (emitted lazily)
        opener = ""
        open_pos = -1
        carried = False

        if carry_opener:
            # Continuation of a multi-paragraph quote (paragraph may re-open with the same quote mark)
            opener, carried = carry_opener, True
            i = 1 if para[0] in _OPEN_QUOTES else 0
            open_pos = i - 1

        while i < n:
            c = para[i]
            if not opener:
                if c in _OPEN_QUOTES and (i == 0 or para[i - 1] in _OPEN_PREV_OK):
                    nxt = para[i + 1] if i + 1 < n else ""
                    if nxt and (not nxt.isspace() or c in ("\u00ab", "\u2039")):
                        opener, open_pos, carried = c, i, False
            elif _is_valid_closer(para, i, opener):
                inner = para[open_pos + 1:i]
                is_name = (
                    not carried and open_pos > 0
                    and len(inner.split()) <= 4
                    and not re.search(r"[.!?,;:\u2026]", inner)
                )
                if not is_name:
                    # Short quoted titles/names inside narration ('Prancing Pony') stay with the narrator
                    if not carried:
                        emit(para[narr_start:open_pos], True)
                    emit(inner, False)
                    narr_start = i + 1
                opener, open_pos, carried = "", -1, False
            i += 1

        if opener:
            sentence_start = not para[narr_start:open_pos].strip() or re.search(
                r"[.!?:\u2026]\s*$", para[narr_start:open_pos] if open_pos > 0 else ""
            )
            if not carried and open_pos > 0 and not sentence_start:
                # Quote opened mid-sentence but never closed -> treat the quote mark literally
                emit(para[narr_start:], True)
                carry_opener = ""
            else:
                if not carried:
                    emit(para[narr_start:open_pos], True)
                emit(para[open_pos + 1:], False)
                carry_opener = opener
        else:
            emit(para[narr_start:], True)
            carry_opener = ""

    # LOTRO texts sometimes omit the opening quote on the first paragraph. Stage directions are always
    # third person, so unquoted text addressing the player in first person is reclassified as speech.
    segments = [
        (seg, False) if narr and _FIRST_PERSON_RE.search(seg) else (seg, narr)
        for seg, narr in segments
    ]

    has_speech = any(not narr for _, narr in segments)
    has_narration = any(narr and len(re.sub(r"\W+", "", seg)) >= 3 for seg, narr in segments)
    if not (has_speech and has_narration):
        return []

    merged: list[tuple[str, bool]] = []
    for idx, (seg, narr) in enumerate(segments):
        if idx in breaks and merged:
            merged[-1] = (merged[-1][0] + "\n\n", merged[-1][1])
        seg = seg.strip(_ALL_QUOTES + " ") if not narr else seg
        if not seg or not re.search(r"\w", seg):
            continue
        if merged and merged[-1][1] == narr:
            merged[-1] = (merged[-1][0] + ("" if idx in breaks else " ") + seg, narr)
        else:
            merged.append((seg, narr))
    return merged if len({nr for _, nr in merged}) > 1 else []


class WarmAudioPlayer:
    """
    Persistent real-time audio stream player. Keeps an active WASAPI/ALSA/PulseAudio
    OutputStream streaming continuous silence when idle, eliminating the 15-40ms stream
    negotiation/open latency when speech chunks arrive. Supports instantaneous thread-safe cancellation.
    """
    def __init__(self, sample_rate=24000):
        import queue
        self.sample_rate = sample_rate
        self.queue = queue.Queue()
        self.stream = None
        self._active = False
        self.gain = 1.0
        self.cancel = None
        self.first_block_at = None
        self._current_chunk = None
        self._current_offset = 0
        self._lock = threading.Lock()
        try:
            import sounddevice as sd
            self.stream = sd.OutputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="float32",
                callback=self._callback
            )
            self.stream.start()
            self._active = True
        except Exception:
            self._active = False

    def _callback(self, outdata, frames, time_info, status):
        outdata.fill(0)
        written = 0
        with self._lock:
            while written < frames:
                if self._current_chunk is None:
                    try:
                        self._current_chunk = self.queue.get_nowait()
                        self._current_offset = 0
                    except Exception:
                        break

                if self.first_block_at is None:
                    self.first_block_at = time.monotonic()
                chunk = self._current_chunk
                offset = self._current_offset
                needed = frames - written
                avail = len(chunk) - offset
                take = min(needed, avail)
                outdata[written:written + take, 0] = chunk[offset:offset + take]
                if self.gain < 0.999:
                    outdata[written:written + take, 0] *= self.gain
                written += take
                offset += take
                if offset >= len(chunk):
                    self._current_chunk = None
                    self._current_offset = 0
                else:
                    self._current_offset = offset

    def play(self, data, vol_scale=1.0):
        data = np.asarray(data, dtype=np.float32)
        if data.ndim > 1:
            data = data.mean(axis=1)
        with self._lock:
            if self.cancel is not None and self.cancel.is_set():
                return
            self.gain = vol_scale
            self.queue.put(data)

    def stop(self):
        with self._lock:
            while not self.queue.empty():
                try:
                    self.queue.get_nowait()
                except Exception:
                    break
            self._current_chunk = None
            self._current_offset = 0

    def is_playing(self):
        with self._lock:
            return not self.queue.empty() or (self._current_chunk is not None)

    def close(self):
        if self.stream is not None:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass


LOW_VRAM_THRESHOLD_BYTES = int(6.5 * (1024 ** 3))
LOW_GPU_MODES = frozenset({"low-gpu", "low_gpu", "low-vram", "low_vram", "low-end", "low_end"})


def _probe_nvidia_smi() -> tuple[str, int]:
    """Returns (gpu_name, total_vram_bytes) via nvidia-smi when PyTorch is not installed."""
    import subprocess
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=3,
        ).strip()
        lines = [l.strip() for l in out.splitlines() if l.strip()]
        if lines:
            parts = [p.strip() for p in lines[0].split(",")]
            name = parts[0] if parts else "NVIDIA GPU"
            vram_mb = int(float(parts[1])) if len(parts) > 1 else 0
            return name, vram_mb * 1024 * 1024
    except Exception:
        pass
    return "", 0


def resolve_compute_profile(
    requested_device=None,
    low_vram_threshold_bytes: int = LOW_VRAM_THRESHOLD_BYTES,
) -> tuple[str, bool, str]:
    """Resolves (device, low_vram, description) supporting PyTorch CUDA/ROCm, audio.cpp Vulkan/CUDA, and CPU."""
    mode = (requested_device or "auto").strip().lower()
    if mode == "cpu":
        return ("cpu", False, "CPU Only (manual)")
    if mode == "vulkan":
        return ("vulkan", False, "Vulkan GPU (AMD / Intel / universal — manual)")

    if torch is not None and torch.cuda.is_available():
        try:
            t = torch.randn(4, 4, device="cuda")
            _ = t @ t
            torch.cuda.synchronize()
            del t
        except Exception as e:
            print(f"[WARNING] GPU acceleration test failed ({e}). Falling back to CPU!")
            return ("cpu", False, f"CPU fallback ({e})")

        gpu_name = "GPU"
        total_vram_bytes = 0
        try:
            props = torch.cuda.get_device_properties(0)
            gpu_name = getattr(props, "name", "GPU") or "GPU"
            total_vram_bytes = int(getattr(props, "total_memory", 0) or 0)
        except Exception:
            pass
        vram_gb = total_vram_bytes / (1024 ** 3) if total_vram_bytes > 0 else 0.0

        if mode in LOW_GPU_MODES:
            desc = (
                f"Low-End GPU ({gpu_name}, {vram_gb:.1f} GB VRAM — manual)"
                if total_vram_bytes > 0
                else f"Low-End GPU ({gpu_name} — manual)"
            )
            return ("cuda", True, desc)

        if mode in ("cuda", "gpu"):
            desc = (
                f"CUDA GPU ({gpu_name}, {vram_gb:.1f} GB VRAM — manual)"
                if total_vram_bytes > 0
                else f"CUDA GPU ({gpu_name} — manual)"
            )
            return ("cuda", False, desc)

        if total_vram_bytes > 0 and total_vram_bytes <= low_vram_threshold_bytes:
            return ("cuda", True, f"Auto -> Low-End GPU ({gpu_name}, {vram_gb:.1f} GB VRAM <= 6.5 GB)")

        desc = (
            f"Auto -> CUDA GPU ({gpu_name}, {vram_gb:.1f} GB VRAM)"
            if total_vram_bytes > 0
            else f"Auto -> CUDA GPU ({gpu_name})"
        )
        return ("cuda", False, desc)

    # Lightweight / no-PyTorch path (e.g. Qwen3-TTS audio.cpp): probe NVIDIA GPU via nvidia-smi
    gpu_name, total_vram_bytes = _probe_nvidia_smi()
    if gpu_name:
        vram_gb = total_vram_bytes / (1024 ** 3) if total_vram_bytes > 0 else 0.0
        is_low = (mode in LOW_GPU_MODES) or (0 < total_vram_bytes <= low_vram_threshold_bytes)
        label = "Low-End GPU" if is_low else "CUDA GPU"
        prefix = "Auto -> " if mode == "auto" else ""
        desc = f"{prefix}{label} ({gpu_name}, {vram_gb:.1f} GB VRAM, no-PyTorch)" if vram_gb > 0 else f"{prefix}{label} ({gpu_name}, no-PyTorch)"
        return ("cuda", is_low, desc)

    return ("cpu", False, "CPU fallback (no CUDA GPU detected)")


def resolve_compute_device(requested_device=None) -> str:
    """Resolves the PyTorch compute device ('cuda' or 'cpu') and verifies GPU kernel execution."""
    device, _, _ = resolve_compute_profile(requested_device)
    return device


class LotroSpeaker:
    def __init__(
        self,
        voices_dir="data/voices",
        db_path="data/lotro.db",
        device=None,
        narrator_mode: bool = False,
        narrator_voice: str = "man_male_1",
        volume: int = 80,
        speed: int = 100,
        paragraph_pause_ms: int = 550,
        active_lang: str | None = None,
        low_vram: bool | None = None,
        emit_duck_events: bool = False,
        background_precache: bool = True,
        emit_voice_meta: bool = False,
        voice_meta_callback=None,
        tts_engine: str = "omnivoice",
        qwen_backend: str = "audiocpp",
        qwen_model: str = "0.6b",
    ):
        self.base_dir = Path(__file__).resolve().parent.parent
        self.tts_engine = "qwen3" if (tts_engine or "").strip().lower().startswith("qwen") else "omnivoice"
        self.qwen_backend_choice = normalize_backend_choice(qwen_backend)
        self.qwen_model_size = normalize_model_size(qwen_model)
        self.qwen_backend = None
        self.model = None
        self.background_precache = bool(background_precache)
        self.emit_voice_meta = bool(emit_voice_meta)
        self.voice_meta_callback = voice_meta_callback
        self.last_spoken_meta = None
        self.voices_dir = self.base_dir / voices_dir
        self.db_path = self.base_dir / db_path
        self.narrator_mode = bool(narrator_mode)
        self.narrator_voice = str(narrator_voice).strip() if narrator_voice else "man_male_1"
        self.volume = max(0, min(100, int(volume)))
        self.speed = max(50, min(200, int(speed)))
        self.paragraph_pause_ms = max(0, min(3000, int(paragraph_pause_ms)))
        self.active_lang = active_lang.lower().strip() if active_lang else None
        self._cached_vol_scale = max(0.0, min(1.0, float(self.volume) / 100.0))
        self._cached_speed_factor = max(0.5, min(2.0, float(self.speed) / 100.0))
        cfg_file = self.base_dir / "config.json"
        try:
            self._config_vol_mtime = cfg_file.stat().st_mtime if cfg_file.exists() else None
        except OSError:
            self._config_vol_mtime = None
        self._db_local = threading.local()

        resolved_device, detected_low_vram, profile_desc = resolve_compute_profile(device)
        self.device = resolved_device
        self.low_vram = (bool(low_vram) if low_vram is not None else detected_low_vram) and (self.device == "cuda")

        # Initialize audio backend and register WASAPI audio session with OS mixer immediately (0.01s silent warmup)
        try:
            import sounddevice as sd
            sd.play(np.zeros(240, dtype=np.float32), 24000)
            sd.wait()
        except Exception:
            pass

        # Initialize persistent warm audio stream (0ms start delay)
        self._warm_player = WarmAudioPlayer(sample_rate=24000)

        if self.tts_engine == "qwen3":
            if create_qwen3_backend is None:
                raise RuntimeError("qwen3_backend.py not found in scripts/.")
            print(
                f"Initializing LOTRO-TTS Qwen3-TTS Engine on [{self.device}] ({profile_desc}) "
                f"[backend={self.qwen_backend_choice}, model={self.qwen_model_size}]..."
            )
            self.qwen_backend = create_qwen3_backend(
                base_dir=self.base_dir,
                backend=self.qwen_backend_choice,
                model_size=self.qwen_model_size,
                requested_device=device,
                low_vram=self.low_vram,
                engine_version=QWEN_ENGINE_VERSION,
            )
            print(f"Qwen3-TTS backend loaded successfully: {self.qwen_backend.device_label}")
        else:
            if torch is None:
                raise RuntimeError("PyTorch is not installed. Run 'Setup AI Environment' for OmniVoice or switch to Qwen3-TTS.")
            try:
                from omnivoice import OmniVoice
            except ImportError as exc:
                raise RuntimeError("omnivoice is not installed. Run 'Setup AI Environment' for OmniVoice.") from exc

            print(f"Initializing LOTRO-TTS OmniVoice Engine on [{self.device}] ({profile_desc})...")

            # On AMD ROCm, route convolutions through PyTorch's own kernels instead of MIOpen.
            if self.device == "cuda" and getattr(torch.version, "hip", None):
                torch.backends.cudnn.enabled = False
                print("ROCm detected: MIOpen convolution backend disabled (avoids per-shape solver searches).")

            # Load OmniVoice model once (FP16 half-precision on CUDA for 2x faster Tensor Core inference)
            model_dtype = torch.float16 if self.device == "cuda" else torch.float32
            self.model = OmniVoice.from_pretrained("k2-fsa/OmniVoice", torch_dtype=model_dtype)
            if self.device == "cuda" and self.low_vram and getattr(self.model, "audio_tokenizer", None) is not None:
                audio_tok = self.model.audio_tokenizer
                del self.model.audio_tokenizer
                self.model = self.model.to(self.device)
                self.model.audio_tokenizer = audio_tok
            else:
                self.model = self.model.to(self.device)
            tok_note = " | audio_tokenizer: cpu" if (self.device == "cuda" and self.low_vram) else ""
            first_steps, cont_steps = self._get_diffusion_step_counts()
            step_note = f" | steps: {first_steps}/{cont_steps}" if (self.low_vram or self.device == "cpu") else ""
            print(f"OmniVoice model loaded successfully (dtype: {model_dtype}{tok_note}{step_note})!")

        # Cache of pre-encoded VoiceClonePrompt objects & reference audio durations
        self._prompt_cache = {}
        self._ref_duration_cache = {}

        # Thread synchronization & playback control
        self._synthesis_lock = threading.Lock()
        self._active_stop_event = threading.Event()
        self._turn_lock = threading.Lock()
        self._speech_settings = None
        self._next_volume_poll = 0.0
        self._triggered_at = None
        self._is_speaking_event = threading.Event()
        self.emit_duck_events = bool(emit_duck_events)
        self._duck_active = False
        self._duck_lock = threading.Lock()

        # Pronunciation dictionary (hot-reloaded from data/pronunciation*.json via mtime)
        self.pronunciation_path = self.base_dir / "data" / "pronunciation.json"
        self.pronunciation_custom_path = self.base_dir / "data" / "pronunciation_custom.json"
        self._pronunciation_lock = threading.Lock()
        self._pronunciation_mtimes = None
        self._pronunciation_compiled = {}

        # Load voice indexes for all supported native voice libraries (de, en, fr)
        self.indices = {}
        self.by_voice_id = {}
        self.by_npc_name = {}
        for lang in ["de", "en", "fr"]:
            idx_file = self.voices_dir / lang / "voice_index.json"
            if idx_file.exists():
                with open(idx_file, "r", encoding="utf-8") as f:
                    items = json.load(f)
                # Index files store Windows-style relative paths (e.g. 'fr\man_male\x.ogg');
                # use '/' so they resolve on Linux too (Windows accepts both separators)
                for it in items:
                    if isinstance(it.get("audio_file"), str):
                        it["audio_file"] = it["audio_file"].replace("\\", "/")
                self.indices[lang] = items
                self.by_voice_id[lang] = {it["voice_id"]: it for it in items}
                name_map = {}
                for it in items:
                    if it.get("npc_name"):
                        k = _norm_npc_key(it["npc_name"])
                        if k:
                            name_map[k] = it
                    for nname in it.get("verified_npc_names", []):
                        k = _norm_npc_key(nname)
                        if k and k not in name_map:
                            name_map[k] = it
                self.by_npc_name[lang] = name_map
            else:
                self.indices[lang] = []
                self.by_voice_id[lang] = {}
                self.by_npc_name[lang] = {}

        # Custom NPC overrides (src/npc/npc_races_custom.json)
        self.custom_races_path = self.base_dir / "src" / "npc" / "npc_races_custom.json"
        self._custom_races_mtime = 0
        self._custom_races_cache = {}

        # Warm up OmniVoice with a silent mini-generation to initialize CUDA kernels & VRAM allocations,
        # and pre-cache default narrator voice prompts so quest dialogues start with 0ms prompt latency.
        self._warmup_engine()

    def _get_target_voice_libraries(self) -> list[str]:
        """Determines which voice libraries to pre-warm based on active_lang."""
        if self.active_lang in ("de", "en", "fr"):
            return [self.active_lang]
        if self.active_lang in ("es", "it", "nl"):
            return ["en"]
        return ["de", "en", "fr"]

    def _get_db_conn(self) -> sqlite3.Connection | None:
        """Returns a persistent thread-local read-only SQLite connection with mmap enabled."""
        if not self.db_path.exists():
            return None
        try:
            st = self.db_path.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

        conn = getattr(self._db_local, "conn", None)
        conn_sig = getattr(self._db_local, "sig", None)
        if conn is not None and conn_sig == sig:
            return conn

        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self._db_local.conn = None

        try:
            conn = sqlite3.connect(f"{self.db_path.resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False)
            conn.execute("PRAGMA mmap_size=268435456;")
        except Exception:
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._db_local.conn = conn
        self._db_local.sig = sig
        return conn

    def close(self):
        """Closes warm audio player, Qwen3 backend (if active), and cached SQLite connection."""
        if hasattr(self, "_warm_player") and self._warm_player:
            self._warm_player.close()
        if getattr(self, "qwen_backend", None) is not None:
            try:
                self.qwen_backend.close()
            except Exception:
                pass
        conn = getattr(self._db_local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self._db_local.conn = None

    def _warmup_engine(self):
        """Performs a silent mini-generation to pre-warm kernels and pre-caches narrator voice prompts."""
        try:
            narrator_defaults = [("de", "man_male_1"), ("en", "man_male_1"), ("fr", "man_male_15")]
            active_libs = set(self._get_target_voice_libraries())

            if self.tts_engine == "qwen3" and self.qwen_backend is not None:
                print(f"Pre-warming Qwen3-TTS engine ({self.qwen_backend.device_label})...")
                warmed = False
                for l, narr_id in narrator_defaults:
                    if l in active_libs and l in self.indices and narr_id in self.by_voice_id.get(l, {}):
                        cand = self.by_voice_id[l][narr_id]
                        p_path = self.voices_dir / cand["audio_file"]
                        if p_path.exists():
                            ref_l = "fr" if (l == "fr" and cand.get("is_native_french", True)) else ("en" if l != "de" else "de")
                            handle, _ = self._get_voice_prompt_and_duration(narr_id, ref_l, p_path, cand["text"])
                            if not warmed:
                                _ = self.qwen_backend.synthesize("Hallo." if l == "de" else "Hello.", handle, lang=l, speed=1.0, seed=42)
                                warmed = True
                print("Qwen3-TTS engine pre-warmed and narrator voices ready for instant playback!")
                if self.low_vram:
                    self.qwen_backend.clear_vram_cache()
                if self.background_precache and getattr(self.qwen_backend, "backend_name", "") != "audiocpp":
                    threading.Thread(target=self._background_precache_worker, daemon=True).start()
                return

            print(f"Pre-warming OmniVoice engine kernels on [{self.device}]...")
            _ = self.model.generate(
                text="Greetings.",
                language="en",
                num_step=16,
                postprocess_output=False
            )
            for l, narr_id in narrator_defaults:
                if l in active_libs and l in self.indices and narr_id in self.by_voice_id.get(l, {}):
                    cand = self.by_voice_id[l][narr_id]
                    p_path = self.voices_dir / cand["audio_file"]
                    if p_path.exists():
                        ref_l = "fr" if (l == "fr" and cand.get("is_native_french", True)) else ("en" if l != "de" else "de")
                        self._get_voice_prompt_and_duration(narr_id, ref_l, p_path, cand["text"])
            print("OmniVoice engine pre-warmed and narrator voices ready for instant playback!")
            if self.low_vram and self.device == "cuda" and torch is not None:
                torch.cuda.empty_cache()
            if self.background_precache:
                threading.Thread(target=self._background_precache_worker, daemon=True).start()
        except Exception as e:
            print(f"TTS warm-up notice: {e}")

    def _background_precache_worker(self):
        """
        Background daemon thread that pre-computes (or loads from disk cache) VoiceClonePrompt tensors
        for frequently used voices in the active language library.
        Eliminates the ~375ms prompt extraction delay upon first encountering an NPC.
        Yields immediately if user triggers speech synthesis.
        """
        import time

        time.sleep(1.0)
        priority_prefixes = (
            "man_male_", "man_female_", "dwarf_male_", "dwarf_female_",
            "elf_male_", "elf_female_", "hobbit_male_", "hobbit_female_",
            "orc_", "dead_"
        )

        for lang in self._get_target_voice_libraries():
            items = self.indices.get(lang, [])
            for it in items:
                v_id = it.get("voice_id", "")
                try:
                    num = int(v_id.rsplit("_", 1)[-1])
                except (ValueError, IndexError):
                    num = 99
                # Pre-cache top 10 voices per category (instant on repeat runs via disk cache)
                if num > 10:
                    continue
                if not any(v_id.startswith(p) for p in priority_prefixes):
                    continue

                audio_rel = it.get("audio_file")
                if not audio_rel:
                    continue
                audio_path = self.voices_dir / audio_rel
                if not audio_path.exists():
                    continue

                ref_l = "fr" if (lang == "fr" and it.get("is_native_french", True)) else ("en" if lang != "de" else "de")
                cache_key = (ref_l, v_id, str(audio_path), it.get("text", ""))
                if cache_key in self._prompt_cache:
                    continue

                # Yield immediately to user speech synthesis if active
                while self._is_speaking_event.is_set():
                    time.sleep(0.5)

                try:
                    self._get_voice_prompt_and_duration(v_id, ref_l, audio_path, it.get("text", ""))
                except Exception:
                    pass
                time.sleep(0.02)

    def _get_custom_npc_overrides(self) -> dict:
        """Loads or reloads custom NPC overrides from src/npc/npc_races_custom.json if modified."""
        if not self.custom_races_path.exists():
            return {}
        try:
            mtime = self.custom_races_path.stat().st_mtime
            if mtime != self._custom_races_mtime:
                with open(self.custom_races_path, "r", encoding="utf-8") as f:
                    cdata = json.load(f)
                parsed = {}
                for k, v in cdata.items():
                    if str(k).startswith("_"):
                        continue
                    clean_k = str(k).strip().strip("'\"`")
                    norm_k = _norm_npc_key(clean_k)
                    entry = {"race": v} if isinstance(v, str) else v
                    parsed[clean_k] = entry
                    parsed[clean_k.lower()] = entry
                    if norm_k:
                        parsed[norm_k] = entry
                self._custom_races_cache = parsed
                self._custom_races_mtime = mtime
            return self._custom_races_cache
        except Exception as e:
            print(f"[WARN] Could not parse custom NPC overrides from {self.custom_races_path}: {e}")
            return self._custom_races_cache

    @staticmethod
    def _map_race_gender_to_category(race: str | None, gender: str | None) -> tuple[str, str]:
        """Maps canonical or raw race & gender strings to TTS category and gender."""
        race_str = (race or "man").lower().strip()
        gender_str = (gender or "male").lower().strip()
        if "river-maid" in race_str:
            return "elf_female", "female"
        elif "elf" in race_str or "kinta" in race_str:
            r = "elf"
        elif "hobbit" in race_str or "halfling" in race_str or "stoor" in race_str or "river" in race_str:
            r = "hobbit"
        elif "dwarf" in race_str or "stout" in race_str or "zhélruka" in race_str or "zhelruka" in race_str or "temámir" in race_str or "temamir" in race_str:
            r = "dwarf"
        elif "orc" in race_str or "uruk" in race_str or "goblin" in race_str or "ordâkhai" in race_str or "ordakhai" in race_str:
            return "orc", "male"
        elif "troll" in race_str or "giant" in race_str or "rogmul" in race_str:
            return "troll", "male"
        elif "ent" in race_str or "huorn" in race_str:
            return "ent", "neutral"
        elif "dead" in race_str or "shade" in race_str or "wraith" in race_str or "nazgûl" in race_str or "nazgul" in race_str:
            return "dead", "neutral"
        else:
            r = "man"

        g = "female" if gender_str in ("female", "f", "woman") else "male"
        return f"{r}_{g}", g

    def _resolve_npc_details(self, npc_name_or_id) -> dict:
        """Resolves full NPC metadata (id, name, race, gender, category, voice_id) from custom overrides and lotro.db."""
        custom_overrides = self._get_custom_npc_overrides()
        raw_key = str(npc_name_or_id).strip().strip("'\"`")
        norm_key = _norm_npc_key(raw_key)

        # 1. Direct custom override lookup before DB query
        custom = (
            custom_overrides.get(raw_key)
            or custom_overrides.get(raw_key.lower())
            or (norm_key and custom_overrides.get(norm_key))
        )

        row = None
        conn = self._get_db_conn()
        if conn is not None:
            c = conn.cursor()
            if isinstance(npc_name_or_id, int) or (isinstance(npc_name_or_id, str) and npc_name_or_id.isdigit()):
                c.execute("SELECT id, name_en, race, gender, voice_id FROM NPCs WHERE id = ?", (int(npc_name_or_id),))
                row = c.fetchone()
            else:
                name_query = raw_key
                c.execute(
                    "SELECT id, name_en, race, gender, voice_id FROM NPCs "
                    "WHERE LOWER(name_en) = LOWER(?) OR LOWER(name_de) = LOWER(?) "
                    "OR LOWER(name_fr) = LOWER(?) OR LOWER(name_es) = LOWER(?) "
                    "ORDER BY CASE WHEN race IS NOT NULL AND length(race) > 0 THEN 0 ELSE 1 END, id ASC LIMIT 1",
                    (name_query, name_query, name_query, name_query)
                )
                row = c.fetchone()
                if not row and len(name_query) >= 4:
                    c.execute(
                        "SELECT id, name_en, race, gender, voice_id FROM NPCs "
                        "WHERE name_en LIKE ? OR name_de LIKE ? OR name_fr LIKE ? OR name_es LIKE ? "
                        "ORDER BY CASE WHEN race IS NOT NULL AND length(race) > 0 THEN 0 ELSE 1 END, id ASC LIMIT 1",
                        (f"%{name_query}%", f"%{name_query}%", f"%{name_query}%", f"%{name_query}%")
                    )
                    row = c.fetchone()

        if row:
            db_id, db_name, db_race, db_gender, db_voice_id = row
            # If not matched earlier, check custom overrides by DB English name
            if not custom and db_name:
                custom = (
                    custom_overrides.get(db_name)
                    or custom_overrides.get(db_name.lower())
                    or custom_overrides.get(_norm_npc_key(db_name))
                )

            name = db_name
            race = custom.get("race") if (custom and custom.get("race")) else db_race
            gender = custom.get("gender") if (custom and custom.get("gender")) else db_gender

            if custom and custom.get("voice_id"):
                voice_id = custom["voice_id"]
            elif custom and (custom.get("race") or custom.get("gender")):
                voice_id = None
            else:
                voice_id = db_voice_id

            category, g = self._map_race_gender_to_category(race, gender)
            if custom:
                print(f"[CUSTOM NPC OVERRIDE] Applied custom settings for '{name}': category={category}, gender={g}, voice_id={voice_id}")
            return {
                "npc_id": db_id,
                "name": name,
                "db_race": race or "",
                "db_gender": gender or g,
                "category": category,
                "gender": g,
                "voice_id": voice_id,
            }

        if custom:
            name = custom.get("name") or raw_key
            race = custom.get("race")
            gender = custom.get("gender")
            voice_id = custom.get("voice_id")
            category, g = self._map_race_gender_to_category(race, gender)
            print(f"[CUSTOM NPC OVERRIDE] Applied custom settings for '{name}': category={category}, gender={g}, voice_id={voice_id}")
            return {
                "npc_id": None,
                "name": name,
                "db_race": race or "",
                "db_gender": gender or g,
                "category": category,
                "gender": g,
                "voice_id": voice_id,
            }

        # Diacritic-insensitive fallback via pre-indexed verified NPC names (e.g. 'Gloin' -> 'Glóin', 'Eowyn' -> 'Éowyn')
        if norm_key:
            for l in ("en", "de", "fr"):
                if norm_key in self.by_npc_name.get(l, {}):
                    it = self.by_npc_name[l][norm_key]
                    return {
                        "npc_id": it.get("npc_id"),
                        "name": raw_key,
                        "db_race": it.get("race", ""),
                        "db_gender": it.get("gender", "male"),
                        "category": it.get("category", "man_male"),
                        "gender": it.get("gender", "male"),
                        "voice_id": it["voice_id"],
                    }

        return {
            "npc_id": None,
            "name": raw_key,
            "db_race": "",
            "db_gender": "male",
            "category": "narrator",
            "gender": "male",
            "voice_id": None,
        }

    def get_npc_info(self, npc_name_or_id):
        """Looks up NPC race, gender, and assigned voice_id from custom overrides and data/lotro.db."""
        info = self._resolve_npc_details(npc_name_or_id)
        return info["name"], info["category"], info["gender"], info["voice_id"]

    def select_voice_template(self, category, lang="de", seed_key=None, preferred_voice_id=None):
        """Selects reference audio and sidecar transcript for cloning (prioritizing 1:1 NPC voice when available)."""
        # For languages without authentic LOTRO audio samples (e.g. Spanish 'es', Italian 'it', Dutch 'nl'),
        # use the authentic English reference audio pool for cross-lingual zero-shot cloning.
        ref_lang = lang if lang in self.indices and self.indices[lang] else "en"
        lang_items = self.indices.get(ref_lang, [])
        voice_map = self.by_voice_id.get(ref_lang, {})
        npc_map = self.by_npc_name.get(ref_lang, {})

        # 1. Fixed narrator voice for inanimate objects & untargeted narrator texts
        # In French, man_male_15 (Athelward: "Bienvenue à Cléving, ami venu de loin.") is used
        # to ensure a calm, welcoming storyteller voice and avoid Horn's distressed delivery.
        if category == "narrator" and not preferred_voice_id:
            if lang == "fr":
                preferred_voice_id = "man_male_15"
            else:
                preferred_voice_id = "man_male_1"

        # 2. Direct voice_id match from lotro.db (verified voice actor or deterministic category voice)
        if preferred_voice_id and preferred_voice_id in voice_map:
            cand = voice_map[preferred_voice_id]
            cand_path = self.voices_dir / cand["audio_file"]
            if cand_path.exists():
                c_lang = "en" if cand.get("is_native_french") is False else ref_lang
                return cand["voice_id"], cand_path, cand["text"], c_lang

        # 3. Direct verified NPC name match (covers diacritic variants like Gloin -> Glóin)
        if seed_key:
            norm_seed = _norm_npc_key(seed_key)
            if norm_seed in npc_map:
                cand = npc_map[norm_seed]
                cand_path = self.voices_dir / cand["audio_file"]
                if cand_path.exists():
                    c_lang = "en" if cand.get("is_native_french") is False else ref_lang
                    return cand["voice_id"], cand_path, cand["text"], c_lang

        # 4. Category pool lookup
        cat_matches = [it for it in lang_items if it["category"] == category]

        if not cat_matches:
            cat_matches = (
                [it for it in lang_items if it["category"] == "narrator"]
                or [it for it in lang_items if it["category"] == "man_male"]
                or lang_items
            )

        if not cat_matches:
            raise FileNotFoundError(f"No voice templates found for category '{category}' and language '{lang}'")

        # For French, prioritize authentic French LOTRO voice recordings when available in the pool
        if lang == "fr":
            native_matches = [it for it in cat_matches if it.get("is_native_french")]
            if native_matches:
                cat_matches = native_matches

        if seed_key:
            import zlib
            idx = zlib.crc32(str(seed_key).encode("utf-8")) % len(cat_matches)
            selected = cat_matches[idx]
        else:
            selected = random.choice(cat_matches)

        ref_audio_path = self.voices_dir / selected["audio_file"]
        ref_text = selected["text"]
        selected_ref_lang = "en" if selected.get("is_native_french") is False else ref_lang

        return selected["voice_id"], ref_audio_path, ref_text, selected_ref_lang

    def _get_voice_prompt_and_duration(self, voice_id, ref_lang, ref_audio_path, ref_text):
        """
        Builds and caches (RAM + persistent disk cache) the voice clone prompt for either
        Qwen3-TTS (audio.cpp / PyTorch) or OmniVoice.
        """
        if self.tts_engine == "qwen3" and self.qwen_backend is not None:
            cache_key = ("qwen3", ref_lang, voice_id, str(ref_audio_path), ref_text)
            if cache_key not in self._prompt_cache:
                handle, dur = self.qwen_backend.prepare_voice(voice_id, ref_lang, Path(ref_audio_path), ref_text)
                self._prompt_cache[cache_key] = handle
                self._ref_duration_cache[cache_key] = float(dur)
            return self._prompt_cache[cache_key], self._ref_duration_cache[cache_key]

        cache_key = (ref_lang, voice_id, str(ref_audio_path), ref_text)
        if cache_key not in self._prompt_cache:
            from omnivoice import VoiceClonePrompt
            info = sf.info(str(ref_audio_path))
            self._ref_duration_cache[cache_key] = float(info.duration)

            prompt_dir = self.base_dir / "cache" / "prompts"
            ref_mtime = int(ref_audio_path.stat().st_mtime) if ref_audio_path.exists() else 0
            text_sig = hashlib.md5((ref_text or "").encode("utf-8")).hexdigest()[:8]
            prompt_file = prompt_dir / f"{SPEAKER_ENGINE_VERSION}_{ref_lang}_{voice_id}_{ref_mtime}_{text_sig}.pt"

            prompt = None
            if prompt_file.exists():
                try:
                    prompt_map_loc = "cpu" if self.low_vram else self.device
                    prompt = VoiceClonePrompt.load(str(prompt_file), map_location=prompt_map_loc)
                except Exception:
                    prompt = None

            if prompt is None:
                # Use the same mono conversion and resampler as OmniVoice.
                # Run once per prompt, never once per sentence.
                from omnivoice.utils.audio import load_audio
                rate = self.model.sampling_rate
                ref = self._level_reference(load_audio(str(ref_audio_path), rate))
                prompt = self.model.create_voice_clone_prompt(
                    ref_audio=(ref, rate),
                    ref_text=ref_text,
                    preprocess_prompt=True
                )
                try:
                    prompt_dir.mkdir(parents=True, exist_ok=True)
                    tmp_file = prompt_file.with_suffix(f".pt.{os.getpid()}.{threading.get_ident()}.tmp")
                    prompt.save(str(tmp_file))
                    os.replace(tmp_file, prompt_file)
                except Exception:
                    pass

            self._prompt_cache[cache_key] = prompt
        return self._prompt_cache[cache_key], self._ref_duration_cache[cache_key]

    @staticmethod
    def _level_reference(ref):
        """One gain for the whole clip. Keep syllable dynamics and pitch intact."""
        rms = float(np.sqrt(np.mean(ref ** 2))) if ref.size else 0.
        if not np.isfinite(rms) or rms < 1e-5:
            raise ValueError("Empty or invalid voice reference")
        # OmniVoice itself boosts quieter inputs to 0.1 RMS. Leave a small
        # margin above its threshold and protect the int16 preprocessing step.
        scaled = ref * np.float32(0.1001 / rms)
        hot = np.abs(scaled) > 0.94
        if hot.any():
            peaks = scaled[hot]
            scaled[hot] = np.sign(peaks) * (0.94 + 0.05 * np.tanh((np.abs(peaks) - 0.94) / 0.05))
        return scaled

    def _pacing_speed(self, text, prompt, ref_text, ref_duration, category):
        """Limit excessive frame budgets while leaving natural phrasing intact."""
        target_rate = 12.2 if category in ("ent", "dead") else 13.6
        ref_rate = len((ref_text or "").strip()) / max(float(ref_duration or 3.), 0.8)
        base = max(0.90, min(1.12, target_rate / max(ref_rate, 6.)))
        max_cap = 1.08 if len((text or "").strip()) < 55 else 1.16
        estimator = getattr(self.model, "duration_estimator", None)
        tokens = getattr(prompt, "ref_audio_tokens", None)
        tokenizer = getattr(self.model, "audio_tokenizer", None)
        fps = getattr(getattr(tokenizer, "config", None), "frame_rate", None)
        if tokens is None or not fps or estimator is None:
            return min(base, max_cap)

        # Match OmniVoice's estimate in *frames*, including its boost below
        # 50 frames. The encoded prompt has already had silence removed.
        frames = estimator.estimate_duration(text, prompt.ref_text, tokens.size(-1))
        natural = frames / fps
        # Latin letters weigh 1, spaces 0.2 and punctuation 0.5. Retain
        # generous headroom so short declarative sentences never feel rushed or clipped.
        weight = estimator.calculate_total_weight(text)
        headroom = 0.24 + (0.20 if "..." in text or "…" in text else 0.)
        ceiling = max(0.95, weight / (0.82 * target_rate) + headroom)
        return max(base, min(max_cap, natural / ceiling))

    @staticmethod
    def _ease_final_vowel(wav, sample_rate=24000):
        """Fade an unusually long decaying vowel only if no new attack follows."""
        hop = sample_rate // 25
        if wav.size < 16 * hop:
            return wav
        levels = np.sqrt(np.mean(wav[-16*hop:].reshape(16, hop) ** 2, axis=1))
        # Find the last syllable after a local minimum. A final rise,
        # short release or intervening closure rules out a sustained vowel.
        for i in range(6, 0, -1):
            peak = levels[i]
            if peak < 0.025 or levels[i-1] > peak * 0.7:
                continue
            tail = levels[i:]
            if (np.any(tail[1:] > tail[:-1] * 1.3 + peak * 0.035)
                    or tail[:6].min() < peak * 0.15 or tail[-1] > peak * 0.1):
                return wav
            start = wav.size - (16 - i - 3) * hop
            result = wav[:start + 4*hop].copy()
            result[start:] *= np.cos(np.linspace(0, np.pi / 2, 4*hop)) ** 2
            return result
        return wav

    @staticmethod
    def _shorten_held_tones(wav, sample_rate=24000):
        """Shorten only sustained, nearly identical periods. Never resample speech."""
        hop = sample_rate // 100
        if wav.size < 34 * hop:
            return wav
        from scipy.fft import rfft

        # Compare 200 Hz spectral bands 40 ms apart. A steady level alone
        # cannot distinguish a held vowel from several different syllables.
        frames = np.lib.stride_tricks.sliding_window_view(wav, 3 * hop)[::hop]
        window = np.hanning(3 * hop).astype(np.float32)
        spectrum = np.abs(rfft(frames * window, axis=1)[:, :120])
        bands = spectrum.reshape(len(frames), 20, 6).sum(axis=2)
        bands /= np.maximum(np.linalg.norm(bands, axis=1, keepdims=True), 1e-8)
        similar = (bands[4:] * bands[:-4]).sum(axis=1) > 0.92
        audible = np.mean(frames[2:-2, hop:2*hop] ** 2, axis=1) > 0.012 ** 2
        edges = np.flatnonzero(np.diff(np.r_[False, similar & audible, False]))
        pieces = []
        cursor = 0
        for a, b in edges.reshape(-1, 2):
            if b - a < 26:  # at least 300 ms of stable sound
                continue
            # Find a phase-matched 40 ms overlap around the middle. If no
            # close match exists, preserve the original audio in full.
            skip = min(12, (b - a - 16) // 2) * hop
            left = (a + b + 7) * hop // 2 - skip // 2 - 2 * hop
            x = wav[left:left + 4*hop]
            search = left + skip - hop
            region = wav[search:search + 6*hop]
            energies = np.convolve(region ** 2, np.ones_like(x), mode="valid")
            corr = np.correlate(region, x) / np.sqrt(np.maximum(energies * (x @ x), 1e-12))
            offset = int(np.argmax(corr))
            if corr[offset] < 0.92:
                continue
            right = search + offset
            fade = np.linspace(0., 1., x.size, dtype=np.float32)
            pieces.extend((wav[cursor:left], x * (1 - fade) + wav[right:right+x.size] * fade))
            cursor = right + x.size
        return np.concatenate([*pieces, wav[cursor:]]) if pieces else wav

    @staticmethod
    def _shorten_internal_pauses(wav, sample_rate=24000):
        """Ease long internal silences down to 190–230 ms without cutting speech."""
        hop = sample_rate // 100
        frames = wav[:wav.size // hop * hop].reshape(-1, hop)
        voiced = np.flatnonzero(np.mean(frames ** 2, axis=1) > 0.003 ** 2)
        gaps = np.flatnonzero(np.diff(voiced) > 24)
        if not gaps.size:
            return wav
        pieces = []
        cursor = 0
        ramp = np.linspace(0., 1., hop, dtype=np.float32)
        for i in gaps:
            # Keep both edges and vary the remaining silence with the
            # original phrasing. Do not quantize every breath to one length.
            span = voiced[i+1] - voiced[i] - 1
            keep = min(24, 20 + (span - 24) // 4)
            left = (voiced[i] + 1 + keep // 2) * hop
            right = (voiced[i+1] - (keep - keep // 2)) * hop
            pieces.append(wav[cursor:left-hop])
            pieces.append(wav[left-hop:left] * (1 - ramp) + wav[right:right+hop] * ramp)
            cursor = right + hop
        pieces.append(wav[cursor:])
        return np.concatenate(pieces)

    def _trim_raw_chunk(self, audio_tensor, sample_rate=24000):
        """
        Trims leading/trailing silence and breath tails using 10ms RMS-frame energy detection
        so inter-sentence pauses stay consistent (no 1.5-2s dead-air/inhale tails), while
        preserving 45ms lead / 110ms trail for natural consonant/vowel decay.
        Only discard very short isolated clicks. A quiet word such as "Ich"
        can be followed by a pause even within a sentence.
        """
        if hasattr(audio_tensor, "detach"):
            wav = audio_tensor.squeeze().detach().cpu().numpy().astype(np.float32)
        else:
            wav = np.asarray(audio_tensor, dtype=np.float32).squeeze()
        if wav.size == 0:
            return wav

        hop = int(0.01 * sample_rate)  # 10ms frames
        n_frames = wav.size // hop
        if n_frames < 5:
            return wav

        rms = np.sqrt(np.mean(wav[: n_frames * hop].reshape(n_frames, hop) ** 2, axis=1))
        speech_frames = np.where(rms > 0.008)[0]
        if speech_frames.size == 0:
            active = np.where(np.abs(wav) > 0.003)[0]
            if active.size == 0:
                return wav
            first_act, last_act = int(active[0]), int(active[-1])
        else:
            first_f = int(speech_frames[0])
            last_f = int(speech_frames[-1])

            # At most 40 ms of low-level noise before a 130 ms silence.
            if (last_f - first_f) > 45:
                scan_limit = min(last_f, first_f + 17)
                run = 0
                gap_start = None
                for f_i in range(first_f, scan_limit):
                    if rms[f_i] < 0.004:
                        if run == 0:
                            gap_start = f_i
                        run += 1
                        if run >= 13 and gap_start is not None and (gap_start - first_f) <= 4:
                            pre_slice = wav[first_f * hop : max(first_f + 1, gap_start) * hop]
                            pre_peak = float(np.max(np.abs(pre_slice))) if pre_slice.size > 0 else 1.0
                            post_speech = np.where(rms[f_i : last_f + 1] > 0.008)[0]
                            if pre_peak < 0.08 and post_speech.size >= 15:
                                first_f = f_i + int(post_speech[0])
                            break
                    else:
                        run = 0
                        gap_start = None

            # A quiet fricative may precede the vowel. Final stops like the
            # "t" in "könnt" can be separated from it by a silent interval.
            lead_start = max(0, first_f - 10)
            lead = np.flatnonzero(rms[lead_start:first_f] > 0.0025)
            trail = np.flatnonzero(rms[last_f + 1:last_f + 29] > 0.002)
            if lead.size:
                first_f = lead_start + int(lead[0])
            if trail.size:
                last_f += 1 + int(trail[-1])
            first_act = first_f * hop
            last_act = (last_f + 1) * hop

        lead_keep = int(0.045 * sample_rate)
        trail_keep = int(0.130 * sample_rate)
        start_idx = max(0, first_act - lead_keep)
        end_idx = min(wav.size, last_act + trail_keep)
        if end_idx > start_idx:
            wav = wav[start_idx:end_idx]
        return wav

    @staticmethod
    def _evaluate_chunk_envelope(wav_trimmed: np.ndarray, expected_text: str, sample_rate: int = 24000,
                                 *, continuation=False) -> tuple[bool, float, bool]:
        """
        Sub-millisecond CPU envelope sanity check (0 extra VRAM, ~0.2ms runtime).
        Detects empty/collapsed chunks, clipped tails, sustained vowel drones ("hätteeeeee"),
        extreme speaking-rate rush, severe waveform clipping, and unnatural internal silence gaps.
        Returns (passed, quality_score, clipped_end).
        """
        if wav_trimmed.size < int(0.14 * sample_rate):
            return False, -100.0, False

        act = np.where(np.abs(wav_trimmed) > 0.005)[0]
        if act.size < int(0.10 * sample_rate):
            return False, -100.0, False

        a, b = int(act[0]), int(act[-1])
        active_dur = max(0.12, float(b - a) / float(sample_rate))
        tail_n = min(wav_trimmed.size, int(0.030 * sample_rate))
        tail_rms = float(np.sqrt(np.mean(wav_trimmed[-tail_n:] ** 2))) if tail_n > 0 else 0.0
        clip_frac = float(np.mean(np.abs(wav_trimmed[a : b + 1]) > 0.99))

        max_gap_s = 0.0
        has_vowel_drone = False
        hop = int(0.02 * sample_rate)
        n_frames = wav_trimmed.size // hop
        if n_frames >= 5:
            rms_frames = np.sqrt(np.mean(wav_trimmed[: n_frames * hop].reshape(n_frames, hop) ** 2, axis=1))
            act_f = np.where(rms_frames > 0.008)[0]
            if act_f.size >= 3:
                inner = rms_frames[int(act_f[0]) : int(act_f[-1]) + 1] < 0.006
                max_run, cur = 0, 0
                for is_sil in inner:
                    cur = cur + 1 if is_sil else 0
                    if cur > max_run:
                        max_run = cur
                max_gap_s = max_run * 0.02

            # Detect sustained vowel elongation/drone (e.g. "hätteeeeeee"):
            # >=640ms of continuous energy with abnormally flat amplitude envelope (low CV)
            drone_win = 32  # 32 * 20ms = 640ms
            if n_frames >= drone_win:
                for i in range(0, n_frames - drone_win + 1, 4):
                    w = rms_frames[i : i + drone_win]
                    if float(np.min(w)) > 0.020:
                        mean_w = float(np.mean(w))
                        if mean_w > 0.030 and (float(np.std(w)) / mean_w) < 0.17:
                            has_vowel_drone = True
                            break

        body_inner = (expected_text or "").strip()[:-1]
        has_pause_punct = ("..." in expected_text) or ("…" in expected_text) or ("?" in body_inner) or ("!" in body_inner)
        max_allowed_gap = 1.45 if has_pause_punct else 1.25
        tlen = len((expected_text or "").strip())
        cps = float(tlen) / active_dur

        # Keep the existing retry threshold on the latency-sensitive first
        # chunk. Subsequent sentences can retry while playback is underway.
        clipped_end = tail_rms > (0.018 if continuation else 0.048)
        ok = (
            (not has_vowel_drone)
            and not clipped_end
            and (clip_frac <= 0.035)
            and (max_gap_s <= max_allowed_gap)
        )
        if tlen >= 24 and not (3.0 <= cps <= 25.0):
            ok = False

        score = (
            -tail_rms * 40.0
            - clip_frac * 50.0
            - max(0.0, max_gap_s - 0.9) * 5.0
            - (25.0 if has_vowel_drone else 0.0)
            - (2.0 if clipped_end else 0.0)
        )
        if tlen >= 24:
            score -= max(0.0, cps - 19.0) * 0.8 + max(0.0, 7.0 - cps) * 0.8
        return ok, score, clipped_end

    @staticmethod
    def _apply_high_shelf(wav: np.ndarray, sample_rate: int = 24000, freq: float = 2400.0, gain_db: float = 2.5) -> np.ndarray:
        """Applies a gentle presence/treble high-shelf to offset Qwen3-TTS 12Hz codec roll-off."""
        if wav.size < 32 or abs(gain_db) < 0.05:
            return wav
        try:
            from scipy.signal import sosfilt
            k = np.tan(np.pi * float(freq) / float(sample_rate))
            h = 10.0 ** (float(gain_db) / 20.0)
            m = np.sqrt(h)
            q = 0.70710678
            a = np.array([1.0 + k / q + k * k, 2.0 * (k * k - 1.0), 1.0 - k / q + k * k])
            b = np.array([h + k * m / q + k * k, 2.0 * (k * k - h), h - k * m / q + k * k])
            sos = (np.concatenate((b, a)) / a[0]).reshape(1, 6)
            return sosfilt(sos, wav).astype(np.float32)
        except Exception:
            return wav

    def _clean_generated_chunk(self, audio_tensor, sample_rate=24000, pretrimmed=False,
                               pause_s: float = 0.26, voice=None):
        """Level only the selected take, then fade and add the configured pause."""
        wav = np.asarray(audio_tensor, dtype=np.float32) if pretrimmed else self._trim_raw_chunk(audio_tensor, sample_rate)
        if wav.size == 0:
            return wav
        if self.tts_engine == "qwen3":
            wav = self._apply_high_shelf(wav, sample_rate=sample_rate, freq=2400.0, gain_db=2.5)
        wav = level_speech(wav, sample_rate, getattr(self, "_dialogue_levels", None), voice)

        fade_len = min(int(0.003 * sample_rate), wav.size // 4)
        if fade_len > 1:
            wav = wav.copy()
            wav[:fade_len] *= np.linspace(0.0, 1.0, fade_len, dtype=np.float32)
            wav[-fade_len:] *= np.linspace(1.0, 0.0, fade_len, dtype=np.float32)

        pad = np.zeros(max(0, int(pause_s * sample_rate)), dtype=np.float32)
        return np.concatenate([wav, pad])

    def _get_diffusion_step_counts(self) -> tuple[int, int]:
        """Returns (first_or_short_steps, continuation_steps) tuned to the compute profile."""
        if getattr(self, "low_vram", False) or getattr(self, "device", "cpu") == "cpu":
            return 16, 18
        return 20, 26

    def _synthesize_chunk(self, text_chunk, voice_id, ref_lang, ref_audio, ref_text, lang, category,
                          num_step=20, is_paragraph_end: bool = False, *, continuation=False):
        """
        Synthesizes a single sentence/chunk using either Qwen3-TTS (audio.cpp / PyTorch)
        with per-dialogue ICL prompt chaining, or OmniVoice natural speed prediction,
        guarded by a sub-ms CPU acoustic envelope & vowel-drone check with 1 fast fallback retry.
        """
        if self.tts_engine == "qwen3" and self.qwen_backend is not None:
            prompt, _ = self._get_voice_prompt_and_duration(voice_id, ref_lang, ref_audio, ref_text)
            speed = self._speech_settings[0] if self._speech_settings else self._get_speed_factor()
            eff_speed = max(0.55, min(1.85, float(speed)))

            chain_key = (ref_lang, voice_id)
            anchors = getattr(self, "_dialogue_chain_anchors", None)
            use_chain = (
                continuation
                and anchors is not None
                and chain_key in anchors
                and isinstance(prompt, dict)
                and "voice_key" in prompt
            )
            synth_prompt = anchors[chain_key] if use_chain else prompt

            base_seed = int(hashlib.md5(f"{voice_id}".encode("utf-8")).hexdigest()[:8], 16) % 100000
            best_trimmed = None
            best_score = -1e9
            for attempt, cur_seed in enumerate((base_seed, base_seed + 137)):
                if attempt > 0 and self._active_stop_event.is_set():
                    break
                raw_wav = self.qwen_backend.synthesize(
                    text=text_chunk,
                    voice_handle=synth_prompt,
                    lang=lang,
                    speed=eff_speed,
                    seed=cur_seed,
                )
                trimmed = self._trim_raw_chunk(raw_wav, sample_rate=24000)
                ok, sc, _ = self._evaluate_chunk_envelope(
                    trimmed, text_chunk, sample_rate=24000, continuation=continuation
                )
                if ok or sc > best_score:
                    best_score = sc
                    best_trimmed = trimmed
                if ok:
                    break

            if (
                anchors is not None
                and chain_key not in anchors
                and isinstance(prompt, dict)
                and "voice_key" in prompt
                and best_trimmed is not None
            ):
                dur_s = float(best_trimmed.size) / 24000.0
                if 3.0 <= dur_s <= 11.0:
                    try:
                        chain_dir = getattr(self.qwen_backend, "voice_dir", self.base_dir / "cache" / "audiocpp_voices")
                        chain_dir.mkdir(parents=True, exist_ok=True)
                        chain_sig = hashlib.md5(f"{time.monotonic_ns()}_{voice_id}_{text_chunk}".encode("utf-8")).hexdigest()[:8]
                        chain_wav = chain_dir / f"_chain_{os.getpid()}_{chain_sig}_{voice_id}.wav"
                        anchor_audio = self._apply_high_shelf(best_trimmed, sample_rate=24000, freq=3000.0, gain_db=2.5)
                        pk = float(np.max(np.abs(anchor_audio))) if anchor_audio.size else 0.0
                        if pk > 0.92:
                            anchor_audio = (anchor_audio * np.float32(0.92 / pk)).astype(np.float32)
                        sf.write(str(chain_wav), anchor_audio, 24000, subtype="PCM_16")
                        anchors[chain_key] = {
                            "voice_ref": chain_wav,
                            "wav_path": chain_wav,
                            "ref_text": " ".join((text_chunk or "").strip().split()),
                            "ref_lang": lang,
                        }
                    except Exception:
                        pass

            if (speed >= 0.95 and category not in ("ent", "dead")
                    and not re.search(r"\.\.\.|…|[—–]", text_chunk)):
                best_trimmed = self._shorten_internal_pauses(best_trimmed)

            if is_paragraph_end:
                pause_s = self._speech_settings[1] if self._speech_settings else self._get_paragraph_pause_sec()
            else:
                stripped_end = (text_chunk or "").strip().rstrip("\"'»”’)")
                pause_s = 0.24 if stripped_end.endswith((".", "!", "?", "…")) else 0.04
            return self._clean_generated_chunk(best_trimmed, sample_rate=24000, pretrimmed=True, pause_s=pause_s,
                                               voice=(ref_lang, voice_id))

        prompt, ref_dur = self._get_voice_prompt_and_duration(voice_id, ref_lang, ref_audio, ref_text)
        base_speed = self._pacing_speed(text_chunk, prompt, ref_text, ref_dur, category)
        speed = self._speech_settings[0] if self._speech_settings else self._get_speed_factor()
        eff_speed = max(0.65, min(1.85, base_speed * speed))
        guidance = 2.0

        best_trimmed = None
        best_score = -1e9
        attempt_speed = eff_speed
        with torch.inference_mode():
            for attempt, cur_steps in enumerate((num_step, num_step + 4)):
                if attempt > 0 and self._active_stop_event.is_set():
                    break
                res = self.model.generate(
                    text=text_chunk,
                    voice_clone_prompt=prompt,
                    language=lang,
                    duration=None,
                    speed=attempt_speed,
                    num_step=cur_steps,
                    t_shift=0.10,
                    guidance_scale=guidance,
                    fade_duration=0.0,
                    pad_duration=0.0,
                    postprocess_output=False,
                )
                trimmed = self._trim_raw_chunk(res[0], sample_rate=24000)
                ok, sc, clipped_end = self._evaluate_chunk_envelope(
                    trimmed, text_chunk, sample_rate=24000, continuation=continuation
                )
                if clipped_end:
                    attempt_speed = max(0.60, eff_speed * 0.92)
                else:
                    attempt_speed = min(1.85, eff_speed * 1.04)
                if ok or sc > best_score:
                    best_score = sc
                    best_trimmed = trimmed
                if ok:
                    break

        # Only after retry scoring, before the user-configured paragraph pause.
        if (len(text_chunk) >= 24 and category not in ("ent", "dead")
                and speed >= 0.95 and not re.search(r"\.\.\.|…|[!?;:—–].+\w", text_chunk)):
            best_trimmed = self._shorten_internal_pauses(best_trimmed)
            best_trimmed = self._shorten_held_tones(best_trimmed)

        # Deterministic inter-chunk pause: configurable paragraph pause after paragraph breaks,
        # 260ms after complete sentences, 40ms after mid-sentence clause splits
        if is_paragraph_end:
            pause_s = self._speech_settings[1] if self._speech_settings else self._get_paragraph_pause_sec()
        else:
            stripped_end = (text_chunk or "").strip().rstrip("\"'»”’)")
            pause_s = 0.26 if stripped_end.endswith((".", "!", "?", "…")) else 0.04
        return self._clean_generated_chunk(best_trimmed, sample_rate=24000, pretrimmed=True, pause_s=pause_s,
                                           voice=(ref_lang, voice_id))

    def _split_dialogue_chunks(self, text: str, lang: str = "de", max_chars: int = 220) -> list[str]:
        """Returns sentence/clause chunks without paragraph-break flags (backwards-compatible wrapper)."""
        return [chunk for chunk, _ in self._split_dialogue_chunks_with_breaks(text, lang=lang, max_chars=max_chars)]

    def _split_dialogue_chunks_with_breaks(self, text: str, lang: str = "de", max_chars: int = 220) -> list[tuple[str, bool]]:
        """
        Paragraph- and sentence-aware dialogue chunker returning (chunk_text, is_paragraph_end) tuples:
        1. Preserves paragraph breaks so distinct thoughts get a natural paragraph pause.
        2. Never splits inside sentences on commas <= max_chars or ellipses ('...', '…').
        3. Protects honorifics & abbreviations across DE, EN, FR, ES, IT, NL.
        4. Merges only brief one- or two-word fragments with adjacent sentences.
        5. Breaks ultra-long sentences (> max_chars, commas > 260) at clause delimiters for natural phrasing.
        """
        text = (text or "").strip()
        if not text:
            return []

        text = text.replace("\u00a0", " ").replace("\u202f", " ")
        abbrs = [
            "M.", "Mme.", "Mlle.", "Dr.", "Prof.", "etc.", "cf.", "env.", "p.ex.",
            "z.B.", "d.h.", "u.a.", "bzw.", "ca.", "usw.",
            "Mr.", "Mrs.", "Ms.", "e.g.", "i.e.", "vs.",
            "Sr.", "Sra.", "bijv.", "d.w.z.", "t.a.v."
        ]

        paragraphs = [p.strip() for p in re.split(r"\n\s*\n+", text) if p.strip()]
        final_chunks: list[tuple[str, bool]] = []
        for p_idx, para in enumerate(paragraphs):
            protected = para.replace("...", "___ELLIPSIS___").replace("…", "___ELLIPSIS___")
            for ab in abbrs:
                protected = protected.replace(ab, ab.replace(".", "___DOT___"))
            protected = re.sub(r'([.!?])\s+([»”"\x27])', r'\1\2', protected)

            raw_splits = re.split(r'([.!?]+[\x27\x22\u00bb\u201d]*)\s+(?=[A-ZÀ-ÖØ-ß«“"\x27]|$)', protected)
            parts = []
            if len(raw_splits) == 1:
                parts = [raw_splits[0]]
            else:
                for i in range(0, len(raw_splits) - 1, 2):
                    p = (raw_splits[i] + raw_splits[i + 1]).strip()
                    if p:
                        parts.append(p)
                if len(raw_splits) % 2 == 1 and raw_splits[-1].strip():
                    parts.append(raw_splits[-1].strip())

            restored = [p.replace("___ELLIPSIS___", "...").replace("___DOT___", ".").strip() for p in parts if p.strip()]

            expanded = []
            for sent in restored:
                if len(sent) <= max_chars:
                    expanded.append(sent)
                    continue
                clauses = re.split(r'(?<=[;—–])\s+', sent)
                if len(clauses) == 1 and len(sent) > 260:
                    clauses = re.split(r'(?<=,)\s+', sent)
                buf = ""
                for cl in clauses:
                    cl = cl.strip()
                    if not cl:
                        continue
                    if buf and len(buf) >= 90 and (len(buf) + 1 + len(cl)) > (max_chars + 15):
                        expanded.append(buf)
                        buf = cl
                    else:
                        buf = f"{buf} {cl}".strip() if buf else cl
                if buf:
                    expanded.append(buf)

            merged = []
            i = 0
            while i < len(expanded):
                s = expanded[i].strip()
                if not s:
                    i += 1
                    continue
                # Keep complete sentences separate, particularly repeated
                # onsets ("Ich heiße Declan. Ich bin Barde ...").
                is_short = len(s) < 18 and len(s.split()) < 3
                if is_short and (i + 1) < len(expanded) and (len(s) + 1 + len(expanded[i + 1])) <= (max_chars + 30):
                    merged.append(f"{s} {expanded[i + 1].strip()}")
                    i += 2
                elif merged and is_short and (len(merged[-1]) + 1 + len(s)) <= (max_chars + 30):
                    merged[-1] = f"{merged[-1]} {s}"
                    i += 1
                else:
                    merged.append(s)
                    i += 1

            # Group short adjacent follow-up sentences within the same paragraph so they
            # flow naturally. Never merge into the very first chunk (p_idx == 0, idx == 0)
            # to keep startup latency minimal. Qwen3-TTS benefits from cohesive paragraph requests.
            grouped = []
            count = 0
            if getattr(self, "tts_engine", "omnivoice") == "qwen3":
                group_limit = 360 if p_idx > 0 else max(220, max_chars)
                max_group_sents = 4
            else:
                group_limit = min(135, max_chars)
                max_group_sents = 3
            for idx, sentence in enumerate(merged):
                if (
                    idx > 0
                    and (p_idx > 0 or len(grouped) > 1)
                    and count < max_group_sents
                    and (len(grouped[-1]) + 1 + len(sentence)) <= group_limit
                    and merged[idx - 1].split()[0].casefold() != sentence.split()[0].casefold()
                ):
                    grouped[-1] += " " + sentence
                    count += 1
                else:
                    grouped.append(sentence)
                    count = 1
            merged = grouped

            has_next_para = p_idx < (len(paragraphs) - 1)
            for m_idx, chunk in enumerate(merged):
                is_para_end = has_next_para and (m_idx == len(merged) - 1)
                final_chunks.append((chunk, is_para_end))

        return final_chunks

    def _set_audio_duck(self, active: bool):
        """Notifies GUI host (when enabled) to duck or restore LOTRO game audio."""
        if not getattr(self, "emit_duck_events", False):
            return
        state = bool(active)
        with self._duck_lock:
            if state == self._duck_active:
                return
            self._duck_active = state
        print(f"[AUDIO_DUCK:{1 if state else 0}]", flush=True)

    @staticmethod
    def _extract_dict_entries(section) -> dict[str, str]:
        if not isinstance(section, dict):
            return {}
        return {
            str(k).strip(): str(v).strip()
            for k, v in section.items()
            if isinstance(k, str)
            and isinstance(v, str)
            and k.strip()
            and v.strip()
            and not k.startswith("_")
        }

    def _get_compiled_pronunciation(self, lang: str = "de"):
        """
        Loads & compiles pronunciation rules from data/pronunciation.json + data/pronunciation_custom.json,
        reloading automatically when either file's modification time changes.
        """
        lang_key = (lang or "de").lower().strip()
        p_base = getattr(self, "pronunciation_path", self.base_dir / "data" / "pronunciation.json")
        p_custom = getattr(self, "pronunciation_custom_path", self.base_dir / "data" / "pronunciation_custom.json")

        try:
            m_base = p_base.stat().st_mtime_ns if p_base.exists() else None
        except OSError:
            m_base = None
        try:
            m_custom = p_custom.stat().st_mtime_ns if p_custom.exists() else None
        except OSError:
            m_custom = None

        cur_mtimes = (m_base, m_custom)
        with self._pronunciation_lock:
            if cur_mtimes != self._pronunciation_mtimes:
                self._pronunciation_compiled.clear()
                self._pronunciation_mtimes = cur_mtimes

            if lang_key in self._pronunciation_compiled:
                return self._pronunciation_compiled[lang_key]

            merged: dict[str, str] = {}
            for path in (p_base, p_custom):
                if not path.exists():
                    continue
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(raw, dict):
                        continue
                    merged.update(self._extract_dict_entries(raw.get("common")))
                    merged.update(self._extract_dict_entries(raw.get(lang_key)))
                except Exception as e:
                    print(f"[WARNING] Could not load pronunciation dictionary '{path.name}': {e}", file=sys.stderr)

            if not merged:
                self._pronunciation_compiled[lang_key] = None
                return None

            # Longest keys first so multi-word names match before prefixes; optional trailing 's' keeps German genitives intact
            sorted_keys = sorted(merged.keys(), key=len, reverse=True)
            alternation = "|".join(re.escape(k) for k in sorted_keys)
            pattern = re.compile(rf"(?<!\w)(?:{alternation})(?=s?(?!\w))", re.IGNORECASE)
            lower_map = {k.lower(): v for k, v in merged.items()}
            compiled = (pattern, lower_map)
            self._pronunciation_compiled[lang_key] = compiled
            return compiled

    def apply_pronunciation(self, text: str, lang: str = "de") -> str:
        """Applies whole-word pronunciation dictionary substitutions right before TTS synthesis."""
        if not text:
            return text
        compiled = self._get_compiled_pronunciation(lang)
        if not compiled:
            return text
        pattern, lower_map = compiled
        return pattern.sub(lambda m: lower_map.get(m.group(0).lower(), m.group(0)), text)

    def stop(self):
        """
        Immediately halts any active speech synthesis and stops audio playback.
        Signals threads to exit and cuts ongoing Windows / Linux sound output.
        """
        if hasattr(self, "_pending_turn"):
            self._pending_turn.set()
        if hasattr(self, "_active_stop_event") and self._active_stop_event is not None:
            self._active_stop_event.set()
        if hasattr(self, "_is_speaking_event") and self._is_speaking_event is not None:
            self._is_speaking_event.clear()

        # 1. Instantly stop warm audio player (0ms cut)
        if hasattr(self, "_warm_player") and self._warm_player and self._warm_player._active:
            self._warm_player.stop()

        # 2. Stop sounddevice (Cross-platform: Windows, Linux, macOS)
        try:
            import sounddevice as sd
            sd.stop()
        except Exception:
            pass

        # 3. Stop winsound (Windows fallback)
        try:
            import winsound
            winsound.PlaySound(None, 0)
        except Exception:
            pass

        self._set_audio_duck(False)

    def is_speaking(self) -> bool:
        """Returns True if speech synthesis or playback is currently in progress."""
        if hasattr(self, "_warm_player") and self._warm_player and self._warm_player._active:
            if self._warm_player.is_playing():
                return True
        return hasattr(self, "_is_speaking_event") and self._is_speaking_event.is_set()

    def speak(
        self,
        text,
        npc_name_or_category="narrator",
        lang="de",
        output_path=None,
        cache_key=None,
        narrator_mode=None,
        narrator_voice=None,
        wait: bool = False,
        extra_meta: dict | None = None,
        canceled=None,
        triggered_at=None,
    ):
        """
        Synthesizes authentic speech for given NPC / category and text.
        Includes persistent disk cache, pronunciation dictionary substitution,
        and sentence-level streaming for instant playback.
        Supports thread-safe instant interruption via stop() and optional single-narrator mode.
        """
        raw_text = (text or "").strip()
        if not raw_text:
            return None

        with self._turn_lock:
            if canceled and canceled():
                return None
            self.stop()
            turn = threading.Event()
            self._pending_turn = turn

        text = _strip_lotro_markup(raw_text) or raw_text
        text = self.apply_pronunciation(text, lang=lang).strip() or text
        text = _normalize_dialogue_for_tts(text, lang=lang) or text

        use_narrator_mode = self.narrator_mode if narrator_mode is None else bool(narrator_mode)
        active_narrator_voice = (narrator_voice or self.narrator_voice or "man_male_1").strip()

        with self._synthesis_lock:
            with self._turn_lock:
                if turn is not self._pending_turn or turn.is_set() or (canceled and canceled()):
                    return None
                self._active_stop_event = turn
                self._warm_player.cancel = turn
                self._warm_player.first_block_at = None
                self._triggered_at = triggered_at
                self._is_speaking_event.set()
            try:
                # Determine category & NPC info
                preferred_voice_id = None
                npc_details = None
                known_categories = {
                    "elf_female", "elf_male", "man_female", "man_male",
                    "hobbit_female", "hobbit_male", "dwarf_female", "dwarf_male",
                    "orc", "troll", "ent", "dead", "narrator",
                }
                if use_narrator_mode:
                    preferred_voice_id = active_narrator_voice
                    if npc_name_or_category in known_categories:
                        npc_name = npc_name_or_category
                    else:
                        npc_details = self._resolve_npc_details(npc_name_or_category)
                        npc_name = npc_details["name"]

                    # Look up category of active_narrator_voice from index if available
                    ref_l = lang if lang in self.indices and self.indices[lang] else "en"
                    v_info = self.by_voice_id.get(ref_l, {}).get(preferred_voice_id)
                    category = v_info.get("category", "narrator") if v_info else "narrator"
                elif npc_name_or_category in known_categories:
                    category = npc_name_or_category
                    npc_name = category
                else:
                    npc_details = self._resolve_npc_details(npc_name_or_category)
                    npc_name = npc_details["name"]
                    category = npc_details["category"]
                    preferred_voice_id = npc_details["voice_id"]

                voice_id, ref_audio, ref_text, ref_lang = self.select_voice_template(
                    category, lang=lang, seed_key=npc_name, preferred_voice_id=preferred_voice_id
                )

                try:
                    rel_ref_audio = ref_audio.relative_to(self.voices_dir).as_posix()
                except ValueError:
                    rel_ref_audio = ref_audio.name
                meta_payload = {
                    "voice_id": voice_id,
                    "ref_audio": rel_ref_audio,
                    "category": category,
                    "tts_lang": lang,
                    "ref_lang": ref_lang,
                    "narrator_mode": bool(use_narrator_mode),
                    "npc_name": npc_name,
                    "npc_id": npc_details.get("npc_id") if npc_details else None,
                    "db_race": npc_details.get("db_race", "") if npc_details else "",
                    "db_gender": npc_details.get("db_gender", "") if npc_details else "",
                }
                if isinstance(extra_meta, dict):
                    for ek, ev in extra_meta.items():
                        if ev is not None:
                            meta_payload[ek] = ev
                self.last_spoken_meta = meta_payload
                if callable(getattr(self, "voice_meta_callback", None)):
                    try:
                        self.voice_meta_callback(meta_payload)
                    except Exception:
                        pass
                elif getattr(self, "emit_voice_meta", False):
                    print(f"[VOICE_META]{json.dumps(meta_payload, ensure_ascii=False)}", flush=True)

                # 1. AUDIO CACHE CHECK
                cache_dir = self.base_dir / "cache" / "audio"
                cache_dir.mkdir(parents=True, exist_ok=True)

                # Mixed narration: quoted speech -> NPC voice, unquoted stage directions -> narrator voice
                mix_plan = None
                if (
                    getattr(self, "mixed_narration", True)
                    and not use_narrator_mode
                    and category != "narrator"
                ):
                    segments = _split_narration_segments(text)
                    if segments:
                        try:
                            ref_l = lang if lang in self.indices and self.indices[lang] else "en"
                            nv_info = self.by_voice_id.get(ref_l, {}).get(active_narrator_voice)
                            narr_category = nv_info.get("category", "narrator") if nv_info else "narrator"
                            n_voice = self.select_voice_template(
                                narr_category, lang=lang, seed_key="narrator", preferred_voice_id=active_narrator_voice
                            )
                            if n_voice[0] != voice_id:
                                mix_plan = (segments, n_voice, narr_category)
                        except Exception as e:
                            print(f"  Notice: Narrator voice for mixed narration unavailable ({e}); using NPC voice only.")
                if mix_plan:
                    n_ref_audio = mix_plan[1][1]
                    n_mtime = int(n_ref_audio.stat().st_mtime) if n_ref_audio.exists() else 0
                    mix_tag = f"_mix2_{mix_plan[1][0]}_{n_ref_audio.name}_{n_mtime}"
                else:
                    mix_tag = ""

                # Refresh live config before hashing so speed/pause changes immediately affect cache key
                self._dialogue_levels = {}
                self._dialogue_chain_anchors = {} if self.tts_engine == "qwen3" else None
                self._speech_settings = (self._get_speed_factor(), self.paragraph_pause_ms / 1000.0)
                speed_tag = f"_spd{self.speed}" if self.speed != 100 else ""
                para_tag = f"_pp{self.paragraph_pause_ms}" if self.paragraph_pause_ms != 550 else ""

                # Include engine, reference audio mtime & transcription hash so switching engines or voices never collides
                ref_mtime = int(ref_audio.stat().st_mtime) if ref_audio.exists() else 0
                ref_text_hash = hashlib.md5((ref_text or "").encode("utf-8")).hexdigest()[:8]
                if self.tts_engine == "qwen3" and self.qwen_backend is not None:
                    cache_prefix = f"{QWEN_WAV_CACHE_VERSION}_{self.qwen_backend.backend_name}_{self.qwen_backend.model_size}"
                else:
                    cache_prefix = WAV_CACHE_VERSION
                text_hash = hashlib.md5(
                    f"{cache_prefix}_{voice_id}_{ref_audio.name}_{ref_mtime}_{ref_text_hash}_{lang}{speed_tag}{para_tag}{mix_tag}_{text}".encode("utf-8")
                ).hexdigest()
                cached_wav = Path(output_path) if output_path else (cache_dir / f"{text_hash}.wav")

                if not output_path and cached_wav.exists() and cached_wav.stat().st_size > 44:
                    print(f"[{lang.upper()}] [AUDIO CACHE HIT] Playing cached audio instantly for '{npc_name}'...")
                    self._set_audio_duck(True)
                    self.play_audio(cached_wav, wait=wait)
                    return cached_wav

                if use_narrator_mode:
                    print(f"[{lang.upper()}] [NARRATOR MODE] Speaking for '{npc_name}' using narrator voice '{voice_id}'...")
                else:
                    print(f"[{lang.upper()}] Speaking for '{npc_name}' as {category} using template {voice_id}...")
                print(f"  Reference audio: {ref_audio.name}")

                if self._active_stop_event.is_set():
                    return None

                # 2. STREAMING OR DIRECT SYNTHESIS
                if mix_plan:
                    segments, n_voice, narr_category = mix_plan
                    n_voice_id, n_ref_audio, n_ref_text, n_ref_lang = n_voice
                    npc_tuple = (voice_id, ref_lang, ref_audio, ref_text, category)
                    narr_tuple = (n_voice_id, n_ref_lang, n_ref_audio, n_ref_text, narr_category)
                    mix_sentences, mix_voices, mix_para_ends = [], [], []
                    for seg_text, is_narr in segments:
                        parts = self._split_dialogue_chunks_with_breaks(seg_text, lang=lang)
                        for idx, (sent, is_para_end) in enumerate(parts):
                            is_para_end |= idx == len(parts) - 1 and seg_text.endswith("\n\n")
                            mix_sentences.append(sent)
                            mix_voices.append(narr_tuple if is_narr else npc_tuple)
                            mix_para_ends.append(is_para_end)
                    if mix_sentences:
                        n_narr = sum(1 for _, nr in segments if nr)
                        print(f"  Mixed narration: {len(segments) - n_narr} speech + {n_narr} narrator segment(s) (narrator voice: {n_voice_id})")
                        self._stream_speech(
                            mix_sentences, voice_id, ref_lang, ref_audio, ref_text, lang, category, cached_wav,
                            wait=wait, chunk_voices=mix_voices, chunk_paragraph_ends=mix_para_ends, export=bool(output_path),
                        )
                        return cached_wav

                chunks_with_breaks = self._split_dialogue_chunks_with_breaks(text, lang=lang)
                sentences = [c for c, _ in chunks_with_breaks]
                para_ends = [p for _, p in chunks_with_breaks]

                # If short text (1 sentence and < 140 chars), generate directly and play from RAM immediately
                first_steps, _ = self._get_diffusion_step_counts()
                if len(sentences) <= 1 and len(text) < 140:
                    single_text = sentences[0] if sentences else text
                    audio_data = self._synthesize_chunk(
                        single_text, voice_id, ref_lang, ref_audio, ref_text, lang, category, num_step=first_steps
                    )
                    if self._active_stop_event.is_set():
                        return None
                    # Asynchronously write to persistent cache in background daemon thread while playing
                    if not output_path:
                        threading.Thread(
                            target=self._write_wav,
                            args=(str(cached_wav), audio_data, 24000),
                            daemon=True
                        ).start()
                    else:
                        self._write_wav(cached_wav, audio_data, 24000)
                    # Immediate in-memory playback with 0ms disk delay
                    self._set_audio_duck(True)
                    self.play_memory_audio(audio_data, sample_rate=24000, wait=wait)
                    return cached_wav

                # For multi-sentence texts, generate and stream sentence by sentence
                self._stream_speech(
                    sentences, voice_id, ref_lang, ref_audio, ref_text, lang, category, cached_wav,
                    wait=wait, chunk_paragraph_ends=para_ends, export=bool(output_path),
                )
                return cached_wav
            finally:
                self._speech_settings = None
                self._dialogue_levels = None
                anchors = getattr(self, "_dialogue_chain_anchors", None)
                self._dialogue_chain_anchors = None
                if isinstance(anchors, dict):
                    for anc in anchors.values():
                        try:
                            p = anc.get("voice_ref")
                            if p:
                                Path(p).unlink(missing_ok=True)
                        except Exception:
                            pass
                self._is_speaking_event.clear()
                if wait or self._active_stop_event.is_set():
                    self._set_audio_duck(False)
                if self.tts_engine == "qwen3" and self.qwen_backend is not None and self.low_vram:
                    try:
                        self.qwen_backend.clear_vram_cache()
                    except Exception:
                        pass
                elif self.low_vram and self.device == "cuda" and torch is not None:
                    try:
                        torch.cuda.empty_cache()
                    except Exception:
                        pass

    @staticmethod
    def _write_wav(path, audio, rate):
        path = Path(path)
        tmp = path.with_name(f".{path.stem}.{os.getpid()}.{threading.get_ident()}.tmp.wav")
        try:
            sf.write(str(tmp), audio, rate)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    def _stream_speech(self, sentences, voice_id, ref_lang, ref_audio, ref_text, lang, category, final_cached_wav, wait: bool = False, chunk_voices=None, chunk_paragraph_ends=None, export=False):
        """Generates and plays sentences sequentially with zero wait-time between chunks and instant cancellation support.
        Optional chunk_voices: per-sentence (voice_id, ref_lang, ref_audio, ref_text, category) tuples for mixed narration."""
        import queue

        audio_queue = queue.Queue()
        synthesis_done = threading.Event()
        all_chunks = []

        stop_event = self._active_stop_event

        def player_thread():
            import time

            while not stop_event.is_set():
                try:
                    chunk = audio_queue.get(timeout=0.1)
                except queue.Empty:
                    if synthesis_done.is_set():
                        break
                    continue

                if stop_event.is_set():
                    audio_queue.task_done()
                    break

                vol_scale = self._get_volume_scale()

                # 1. Warm persistent stream fast path (0ms latency, zero gap between sentences)
                if hasattr(self, "_warm_player") and self._warm_player and self._warm_player._active:
                    self._warm_player.play(chunk, vol_scale=vol_scale)
                    chunk_dur = len(chunk) / 24000.0
                    t0 = time.time()
                    while (time.time() - t0) < chunk_dur:
                        self._refresh_playback_gain()
                        if stop_event.is_set():
                            self._warm_player.stop()
                            break
                        time.sleep(0.015)
                    audio_queue.task_done()
                    continue

                scaled_chunk = np.clip(chunk * vol_scale, -1.0, 1.0) if vol_scale < 0.999 else chunk
                # 2. Try sounddevice fallback (Cross-platform: Windows, Linux, macOS)
                played = False
                try:
                    import sounddevice as sd
                    sd.play(scaled_chunk, 24000)
                    chunk_dur = len(scaled_chunk) / 24000.0
                    t0 = time.time()
                    while (time.time() - t0) < chunk_dur:
                        if stop_event.is_set():
                            sd.stop()
                            break
                        time.sleep(0.02)
                    played = True
                except Exception:
                    pass

                # 3. Windows fallback via winsound
                if not played and not stop_event.is_set() and sys.platform.startswith("win"):
                    try:
                        import winsound
                        import io
                        import wave

                        int16_data = (np.clip(scaled_chunk, -1.0, 1.0) * 32767.0).astype(np.int16)
                        mem_wav = io.BytesIO()
                        with wave.open(mem_wav, "wb") as wf:
                            wf.setnchannels(1)
                            wf.setsampwidth(2)
                            wf.setframerate(24000)
                            wf.writeframes(int16_data.tobytes())
                        wav_bytes = mem_wav.getvalue()
                        winsound.PlaySound(wav_bytes, winsound.SND_MEMORY)
                        played = True
                    except Exception:
                        pass

                # 4. Linux / macOS CLI player fallback (e.g. if libportaudio2 is not installed)
                if not played and not stop_event.is_set() and (sys.platform.startswith("linux") or sys.platform == "darwin"):
                    import tempfile
                    import subprocess
                    tmp_path = None
                    try:
                        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                            tmp_path = tmp.name
                        sf.write(tmp_path, scaled_chunk, 24000)
                        candidates = [["pw-cat", "-p"], ["paplay"], ["aplay", "-q"]] if sys.platform.startswith("linux") else [["afplay"]]
                        for player in candidates:
                            try:
                                proc = subprocess.Popen(player + [tmp_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                                while proc.poll() is None:
                                    if stop_event.is_set():
                                        proc.terminate()
                                        break
                                    time.sleep(0.02)
                                played = True
                                break
                            except FileNotFoundError:
                                continue
                    except Exception:
                        pass
                    finally:
                        if tmp_path:
                            try:
                                os.unlink(tmp_path)
                            except Exception:
                                pass

                audio_queue.task_done()

        play_t = threading.Thread(target=player_thread, daemon=True)
        play_t.start()

        first_steps, cont_steps = self._get_diffusion_step_counts()
        try:
            for i, sent in enumerate(sentences):
                if self._active_stop_event.is_set():
                    print("  [LOTRO-TTS] Synthesis canceled.")
                    break

                # Standard CUDA uses 20/26 steps; Low-End GPU & CPU use 16/18 for faster response
                step_count = first_steps if i == 0 else cont_steps
                if chunk_voices:
                    c_voice_id, c_ref_lang, c_ref_audio, c_ref_text, c_category = chunk_voices[i]
                else:
                    c_voice_id, c_ref_lang, c_ref_audio, c_ref_text, c_category = voice_id, ref_lang, ref_audio, ref_text, category
                is_para_end = bool(chunk_paragraph_ends[i]) if (chunk_paragraph_ends and i < len(chunk_paragraph_ends)) else False
                chunk = self._synthesize_chunk(
                    sent, c_voice_id, c_ref_lang, c_ref_audio, c_ref_text, lang, c_category,
                    num_step=step_count, is_paragraph_end=is_para_end, continuation=i > 0,
                )
                # Short natural pause whenever the speaker switches between NPC and narrator
                if chunk_voices and i > 0 and not (chunk_paragraph_ends and chunk_paragraph_ends[i - 1]) and chunk_voices[i][0] != chunk_voices[i - 1][0] and chunk is not None:
                    chunk = np.concatenate([np.zeros(int(0.22 * 24000), dtype=np.asarray(chunk).dtype), chunk])
                if self._active_stop_event.is_set():
                    print("  [LOTRO-TTS] Synthesis canceled after chunk.")
                    break

                all_chunks.append(chunk)
                if i == 0:
                    self._set_audio_duck(True)
                    print("  First sentence ready for playback.")
                audio_queue.put(chunk)
        finally:
            synthesis_done.set()
            play_t.join(timeout=0.5 if self._active_stop_event.is_set() else None)
            if wait and hasattr(self, "_warm_player") and self._warm_player and self._warm_player._active:
                while not self._active_stop_event.is_set() and self._warm_player.is_playing():
                    self._refresh_playback_gain()
                    time.sleep(0.025)

        # Write final full dialogue to persistent cache in background thread only if completed without interruption
        if all_chunks and not self._active_stop_event.is_set() and len(all_chunks) == len(sentences):
            full_audio = np.concatenate(all_chunks)
            if export:
                self._write_wav(final_cached_wav, full_audio, 24000)
                return
            threading.Thread(
                target=self._write_wav,
                args=(str(final_cached_wav), full_audio, 24000),
                daemon=True
            ).start()

    def _refresh_playback_gain(self):
        # Log outside the real-time callback. Queue mode includes time spent waiting.
        if self._triggered_at is not None and self._warm_player.first_block_at is not None:
            latency = (self._warm_player.first_block_at - self._triggered_at) * 1000
            self._triggered_at = None
            print(f"[PERF] Trigger to first output block: {latency:.0f} ms")
        # Keep file I/O off the real-time callback and avoid a stat per audio block.
        now = time.monotonic()
        if now >= self._next_volume_poll:
            self._next_volume_poll = now + 0.1
            self._warm_player.gain = self._get_volume_scale()

    def _get_volume_scale(self) -> float:
        """
        Reads volume (0-100) and speech_speed (50-200) from config.json to apply live settings.
        Caches file modification time for instant 0ms lookups.
        """
        config_path = self.base_dir / "config.json"
        if not config_path.exists():
            return self._cached_vol_scale
        try:
            mtime = config_path.stat().st_mtime
            if mtime != self._config_vol_mtime:
                cfg = json.loads(config_path.read_text(encoding="utf-8"))
                vol = cfg.get("volume", self.volume)
                self.volume = max(0, min(100, int(vol)))
                self._cached_vol_scale = max(0.0, min(1.0, float(self.volume) / 100.0))
                if "speech_speed" in cfg:
                    spd = cfg.get("speech_speed", self.speed)
                    self.speed = max(50, min(200, int(spd)))
                    self._cached_speed_factor = max(0.5, min(2.0, float(self.speed) / 100.0))
                if "paragraph_pause_ms" in cfg:
                    pp = cfg.get("paragraph_pause_ms", self.paragraph_pause_ms)
                    self.paragraph_pause_ms = max(0, min(3000, int(pp)))
                self._config_vol_mtime = mtime
            return self._cached_vol_scale
        except Exception:
            return self._cached_vol_scale

    def _get_speed_factor(self) -> float:
        """Returns the cached normalized speech speed multiplier (1.0 = 100%)."""
        self._get_volume_scale()
        return self._cached_speed_factor

    def _get_paragraph_pause_sec(self) -> float:
        """Returns the configured paragraph pause duration in seconds (default: 0.55s)."""
        self._get_volume_scale()
        return max(0.0, min(3.0, float(self.paragraph_pause_ms) / 1000.0))

    def _wait_interruptible(self, duration_sec: float, on_cancel=None, step_sec: float = 0.025):
        """Sleeps up to duration_sec while checking _active_stop_event for immediate cancellation."""
        t0 = time.monotonic()
        while (time.monotonic() - t0) < duration_sec:
            if self._active_stop_event.is_set():
                if on_cancel:
                    try:
                        on_cancel()
                    except Exception:
                        pass
                return
            time.sleep(step_sec)

    def _wait_for_subprocess(self, proc):
        """Waits for an external CLI player process while honoring stop requests."""
        while proc.poll() is None:
            if self._active_stop_event.is_set():
                proc.terminate()
                break
            time.sleep(0.025)

    def play_memory_audio(self, audio_data, sample_rate=24000, wait: bool = False):
        """Plays float32 audio array directly from memory without touching the hard drive."""
        if self._active_stop_event.is_set():
            return
        vol_scale = self._get_volume_scale()
        duration_sec = float(len(audio_data)) / float(sample_rate or 24000)

        # 1. Warm persistent stream fast path (0ms start delay)
        if hasattr(self, "_warm_player") and self._warm_player and self._warm_player._active:
            self._warm_player.play(audio_data, vol_scale=vol_scale)
            if wait:
                while not self._active_stop_event.is_set() and self._warm_player.is_playing():
                    self._refresh_playback_gain()
                    time.sleep(0.025)
            return

        # Apply software audio scaling on all platforms so volume is reliably respected
        if vol_scale < 0.999:
            audio_data = np.clip(audio_data * vol_scale, -1.0, 1.0)

        # 2. Try sounddevice fallback (Cross-platform: Windows, Linux, macOS)
        try:
            import sounddevice as sd
            sd.play(audio_data, sample_rate)
            if wait:
                self._wait_interruptible(duration_sec, on_cancel=sd.stop)
            return
        except Exception:
            pass

        # 3. Try winsound on Windows
        try:
            import winsound
            import io
            import wave

            int16_data = (np.clip(audio_data, -1.0, 1.0) * 32767.0).astype(np.int16)
            mem_wav = io.BytesIO()
            with wave.open(mem_wav, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sample_rate)
                wf.writeframes(int16_data.tobytes())
            winsound.PlaySound(mem_wav.getvalue(), winsound.SND_MEMORY | winsound.SND_ASYNC)
            if wait:
                self._wait_interruptible(duration_sec, on_cancel=lambda: winsound.PlaySound(None, 0))
            return
        except Exception:
            pass

        # 4. Fallback for systems without winsound or sounddevice (Linux / macOS CLI players)
        import tempfile
        import subprocess
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                tmp_path = tmp.name
            sf.write(tmp_path, audio_data, sample_rate)
            candidates = (
                [["pw-cat", "-p"], ["paplay"], ["aplay", "-q"]]
                if sys.platform.startswith("linux")
                else ([["afplay"]] if sys.platform == "darwin" else [])
            )
            for player in candidates:
                try:
                    proc = subprocess.Popen(player + [tmp_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    if wait:
                        self._wait_for_subprocess(proc)
                        try:
                            os.unlink(tmp_path)
                        except Exception:
                            pass
                    return
                except FileNotFoundError:
                    continue
        except Exception:
            pass

    def play_audio(self, audio_file, wait: bool = False):
        """Plays a WAV file asynchronously (or blocks until finished when wait=True)."""
        try:
            data, fs = sf.read(str(audio_file), dtype="float32")
            self.play_memory_audio(data, fs, wait=wait)
            return
        except Exception:
            pass

        # Native system player fallback if soundfile could not decode directly
        try:
            import subprocess
            candidates = (
                [["pw-cat", "-p"], ["paplay"], ["aplay", "-q"]]
                if sys.platform.startswith("linux")
                else ([["afplay"]] if sys.platform == "darwin" else [])
            )
            for player in candidates:
                try:
                    proc = subprocess.Popen(player + [str(audio_file)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    if wait:
                        self._wait_for_subprocess(proc)
                    return
                except FileNotFoundError:
                    continue
        except Exception as e:
            print(f"Could not play audio automatically: {e}", file=sys.stderr)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="LOTRO-TTS Production Speaker")
    parser.add_argument("--text", type=str, required=True, help="Text to speak")
    parser.add_argument("--npc", type=str, default="narrator", help="NPC name (e.g. Galadriel, Lobelia) or category (elf_female, etc.)")
    parser.add_argument("--lang", type=str, choices=["de", "en", "fr", "es", "it", "nl"], default="de", help="Language code")
    parser.add_argument("--output", type=str, default=None, help="Output wav file path")
    parser.add_argument("--volume", type=int, default=80, help="Volume percentage (0-100)")
    parser.add_argument("--speed", type=int, default=100, help="Speech speed percentage (75-135, default: 100)")
    parser.add_argument("--paragraph-pause-ms", type=int, default=550, help="Pause between paragraphs in milliseconds (0-3000, default: 550)")
    parser.add_argument("--device", type=str, choices=["auto", "cuda", "low-gpu", "low_vram", "vulkan", "cpu"], default=None, help="Compute mode (default: auto-detect)")
    parser.add_argument("--tts-engine", type=str, choices=["omnivoice", "qwen3"], default="omnivoice", help="TTS engine: omnivoice (quality) or qwen3 (fast GGUF)")
    parser.add_argument("--qwen-backend", type=str, choices=["auto", "audiocpp", "pytorch"], default="audiocpp", help="Qwen3-TTS backend (default: audiocpp)")
    parser.add_argument("--qwen-model", type=str, choices=["0.6b", "1.7b"], default="0.6b", help="Qwen3-TTS model size (default: 0.6b)")
    parser.add_argument("--emit-voice-meta", action="store_true", help="Emit [VOICE_META] JSON line for GUI report integration")

    args = parser.parse_args()
    # One-shot run: no background voice pre-caching, and wait for playback to finish before exiting
    speaker = LotroSpeaker(
        device=args.device, volume=args.volume, speed=args.speed, paragraph_pause_ms=args.paragraph_pause_ms,
        active_lang=args.lang, background_precache=False, emit_voice_meta=args.emit_voice_meta,
        tts_engine=args.tts_engine, qwen_backend=args.qwen_backend, qwen_model=args.qwen_model,
    )
    try:
        speaker.speak(args.text, npc_name_or_category=args.npc, lang=args.lang, output_path=args.output, wait=True)
    finally:
        speaker.close()
