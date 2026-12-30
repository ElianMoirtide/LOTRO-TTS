# -*- coding: utf-8 -*-
"""
Production LOTRO-TTS Speaker Engine
Supports OmniVoice and Qwen3 voice cloning, or a single Piper CPU narrator.
"""
import os
import re
import sys
import json
import math
import time
import hashlib
import shutil
import sqlite3
import argparse
import random
import unicodedata
import threading
from pathlib import Path
from dataclasses import dataclass
import warnings
import numpy as np
import soundfile as sf

# Piper must also work in a shared installation with an incompatible torch build.
torch = None


def _load_torch():
    global torch
    if torch is None:
        try:
            import torch
        except ImportError:
            pass
    return torch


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

try:
    from omnivoice_audiocpp import (
        OmniVoiceAudioCppBackend,
        can_use_omnivoice_audiocpp,
    )
except ImportError:
    OmniVoiceAudioCppBackend = None
    can_use_omnivoice_audiocpp = lambda base_dir, device: False

# Voice prompts are reusable across changes to the waveform trimming rules.
SPEAKER_ENGINE_VERSION = "v8"
WAV_CACHE_VERSION = "v18"
QWEN_ENGINE_VERSION = "qwen3_v2"
PIPER_WAV_CACHE_VERSION = "piper_v1"
QWEN_WAV_CACHE_VERSION = "qwen3_v11"

_REF_HASH_CACHE: dict[tuple[str, int, int], str] = {}
_REF_HASH_LOCK = threading.Lock()
_CACHE_MANAGED_NAME_RE = re.compile(r"^(?:v\d+_|qwen3_v\d+_|piper_v\d+_|[0-9a-f]{32}\.)", re.IGNORECASE)


def _ref_file_fingerprint(path: Path) -> str:
    """
    Returns a stable 10-char MD5 content hash of a reference audio file, memoized by (path, mtime_ns, size).
    Unlike raw st_mtime, content hashes survive auto-updates (ZIP extract / robocopy) whenever bytes are unchanged,
    while immediately invalidating the cache if a voice clip is genuinely replaced.
    """
    try:
        p = Path(path)
        st = p.stat()
        key = (str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        return "missing"
    with _REF_HASH_LOCK:
        cached = _REF_HASH_CACHE.get(key)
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
    with _REF_HASH_LOCK:
        if len(_REF_HASH_CACHE) > 2048:
            _REF_HASH_CACHE.clear()
        _REF_HASH_CACHE[key] = sig
    return sig


def get_cache_stats(base_dir: Path) -> dict:
    """Inspects cache/audio, cache/subtitles, cache/sentence_chunks, and cache/prompts for current vs outdated size."""
    base_dir = Path(base_dir)
    active_audio_prefixes = (f"{WAV_CACHE_VERSION}_", f"{QWEN_WAV_CACHE_VERSION}_", f"{PIPER_WAV_CACHE_VERSION}_")
    active_prompt_prefixes = (f"{SPEAKER_ENGINE_VERSION}_", f"{QWEN_ENGINE_VERSION}_")

    stats = {
        "audio_files": 0,
        "subtitle_files": 0,
        "chunk_files": 0,
        "prompt_files": 0,
        "total_bytes": 0,
        "outdated_files": 0,
        "outdated_bytes": 0,
    }

    checks = (
        ("audio", "audio_files", active_audio_prefixes),
        ("subtitles", "subtitle_files", active_audio_prefixes),
        ("sentence_chunks", "chunk_files", active_audio_prefixes),
        ("prompts", "prompt_files", active_prompt_prefixes),
    )
    for sub, count_key, valid_prefixes in checks:
        d = base_dir / "cache" / sub
        if not d.is_dir():
            continue
        try:
            for entry in d.iterdir():
                if not entry.is_file():
                    continue
                try:
                    sz = entry.stat().st_size
                except OSError:
                    continue
                stats[count_key] += 1
                stats["total_bytes"] += sz
                name = entry.name
                if _CACHE_MANAGED_NAME_RE.match(name) and not name.startswith(valid_prefixes):
                    stats["outdated_files"] += 1
                    stats["outdated_bytes"] += sz
        except OSError:
            pass

    stats["total_mb"] = round(stats["total_bytes"] / (1024.0 * 1024.0), 1)
    stats["outdated_mb"] = round(stats["outdated_bytes"] / (1024.0 * 1024.0), 1)
    return stats


def cleanup_cache(base_dir: Path, mode: str = "outdated") -> dict:
    """
    Removes either outdated cache versions ('outdated') or all generated audio/subtitle/chunk caches ('all').
    Never touches unrelated user files or portraits.
    """
    base_dir = Path(base_dir)
    mode = (mode or "outdated").strip().lower()
    active_audio_prefixes = (f"{WAV_CACHE_VERSION}_", f"{QWEN_WAV_CACHE_VERSION}_", f"{PIPER_WAV_CACHE_VERSION}_")
    active_prompt_prefixes = (f"{SPEAKER_ENGINE_VERSION}_", f"{QWEN_ENGINE_VERSION}_")

    removed_files = 0
    removed_bytes = 0

    targets = [
        (base_dir / "cache" / "audio", active_audio_prefixes, True),
        (base_dir / "cache" / "subtitles", active_audio_prefixes, True),
        (base_dir / "cache" / "sentence_chunks", active_audio_prefixes, True),
        (base_dir / "cache" / "prompts", active_prompt_prefixes, False),
    ]
    for d, valid_prefixes, include_in_all in targets:
        if not d.is_dir():
            continue
        try:
            for entry in list(d.iterdir()):
                if not entry.is_file():
                    continue
                name = entry.name
                if not _CACHE_MANAGED_NAME_RE.match(name):
                    continue
                should_delete = False
                if mode == "all":
                    should_delete = include_in_all or (not name.startswith(valid_prefixes))
                else:
                    should_delete = not name.startswith(valid_prefixes)
                if not should_delete:
                    continue
                try:
                    sz = entry.stat().st_size
                    entry.unlink()
                    removed_files += 1
                    removed_bytes += sz
                except OSError:
                    pass
        except OSError:
            pass

    return {
        "mode": mode,
        "removed_files": removed_files,
        "removed_bytes": removed_bytes,
        "removed_mb": round(removed_bytes / (1024.0 * 1024.0), 1),
    }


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


def _detect_opus_support() -> bool:
    """Returns True if libsndfile supports encoding OGG/Opus natively."""
    try:
        return bool(sf.check_format("OGG", "OPUS"))
    except Exception:
        return False


OPUS_CACHE_SUPPORTED = _detect_opus_support()


def _write_audio_cache(path: Path, audio_data: np.ndarray, sample_rate: int = 24000):
    """Writes audio atomically to disk, encoding .ogg as Opus (when supported) or WAV."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    is_ogg = path.suffix.lower() == ".ogg" and OPUS_CACHE_SUPPORTED
    tmp_suffix = ".tmp.ogg" if is_ogg else ".tmp.wav"
    tmp_path = path.with_name(f".{path.stem}.{os.getpid()}.{threading.get_ident()}{tmp_suffix}")
    try:
        if is_ogg:
            sf.write(str(tmp_path), audio_data, sample_rate, format="OGG", subtype="OPUS")
        else:
            sf.write(str(tmp_path), audio_data, sample_rate, format="WAV")
        os.replace(str(tmp_path), str(path))
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass


def _write_subtitle_timings(path: Path, entries: list[dict]):
    """Writes sentence-level subtitle timing sidecar atomically to disk (preserving t, d, text, narr)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = []
    for e in entries:
        txt = str(e.get("text", "")).strip()
        if not txt:
            continue
        item = {"t": round(float(e.get("t", 0.0)), 3), "text": txt}
        if "d" in e and e["d"] is not None:
            item["d"] = round(max(0.15, float(e["d"])), 3)
        if e.get("narr"):
            item["narr"] = True
        payload.append(item)
    tmp_path = path.with_name(f".{path.stem}.{os.getpid()}.{threading.get_ident()}.tmp.json")
    try:
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(str(tmp_path), str(path))
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass


def _estimate_proportional_subtitles(sentences: list[str], total_dur: float, narr_flags: list[bool] | None = None) -> list[dict]:
    """Estimates per-sentence start timestamps and durations proportionally when no timing sidecar exists."""
    pairs = []
    for idx, s in enumerate(sentences):
        clean_s = (s or "").strip()
        if clean_s:
            is_n = bool(narr_flags[idx]) if (narr_flags and idx < len(narr_flags)) else False
            pairs.append((clean_s, is_n))
    if not pairs:
        return []
    weights = [max(len(s), 1) for s, _ in pairs]
    total_w = float(sum(weights))
    dur = max(float(total_dur), 0.1)
    entries = []
    t = 0.0
    for (s, is_n), w in zip(pairs, weights):
        chunk_dur = dur * (w / total_w)
        entry = {"t": round(t, 3), "d": round(max(0.15, chunk_dur), 3), "text": s}
        if is_n:
            entry["narr"] = True
        entries.append(entry)
        t += chunk_dur
    return entries


def _get_windows_default_audio_output() -> str | None:
    """Returns the current Windows default WaveOut device name (truncated to 31 chars), or None."""
    if not sys.platform.startswith("win"):
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class WAVEOUTCAPSW(ctypes.Structure):
            _fields_ = [
                ("wMid", wintypes.WORD),
                ("wPid", wintypes.WORD),
                ("vDriverVersion", wintypes.UINT),
                ("szPname", wintypes.WCHAR * 32),
                ("dwFormats", wintypes.DWORD),
                ("wChannels", wintypes.WORD),
                ("wReserved1", wintypes.WORD),
                ("dwSupport", wintypes.DWORD),
            ]

        winmm = ctypes.WinDLL("winmm")
        caps = WAVEOUTCAPSW()
        if winmm.waveOutGetDevCapsW(0, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
            return caps.szPname.strip()
    except Exception:
        pass
    return None


class WarmAudioPlayer:
    """
    Persistent real-time audio stream player. Keeps an active WASAPI/ALSA/PulseAudio
    OutputStream streaming continuous silence when idle, eliminating the 15-40ms stream
    negotiation/open latency when speech chunks arrive. Supports instantaneous thread-safe
    cancellation and deadlock-free Windows default audio output device switching.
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
        self._queued_samples = 0
        self._lock = threading.Lock()
        self._reinit_lock = threading.Lock()
        self._device_name = _get_windows_default_audio_output()
        self._last_dev_check = 0.0
        self._open_stream()

    def _open_stream(self):
        try:
            import sounddevice as sd
            stream = sd.OutputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="float32",
                callback=self._callback
            )
            stream.start()
            with self._lock:
                self.stream = stream
                self._active = True
        except Exception:
            with self._lock:
                self.stream = None
                self._active = False

    def _ensure_current_output_device(self, force: bool = False):
        """Reinitializes PortAudio and reopens OutputStream if Windows default audio output changed."""
        if not sys.platform.startswith("win"):
            return
        with self._reinit_lock:
            now = time.monotonic()
            with self._lock:
                cur_stream = self.stream
                stream_ok = self._active and cur_stream is not None and getattr(cur_stream, "active", False)
            if not force and stream_ok and (now - self._last_dev_check) < 0.5:
                return
            self._last_dev_check = now
            cur_dev = _get_windows_default_audio_output()
            changed = bool(cur_dev and self._device_name and cur_dev != self._device_name)
            if stream_ok and not changed:
                return

            # Detach stream & clear playback buffers under _lock, then stop/reinit OUTSIDE _lock
            # so PortAudio's callback thread can never deadlock against stream.stop().
            with self._lock:
                while not self.queue.empty():
                    try:
                        self.queue.get_nowait()
                    except Exception:
                        break
                self._current_chunk = None
                self._current_offset = 0
                self._queued_samples = 0
                old_stream = self.stream
                self.stream = None
                self._active = False

            if old_stream is not None:
                try:
                    old_stream.stop()
                    old_stream.close()
                except Exception:
                    pass

            try:
                import sounddevice as sd
                sd._terminate()
                sd._initialize()
            except Exception:
                pass

            self._open_stream()
            if cur_dev:
                self._device_name = cur_dev
            if self._active and changed:
                print(f"[Audio] Default output device switched -> '{cur_dev}'", flush=True)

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
                self._queued_samples = max(0, self._queued_samples - take)
                if offset >= len(chunk):
                    self._current_chunk = None
                    self._current_offset = 0
                else:
                    self._current_offset = offset

    def play(self, data, vol_scale=1.0):
        self._ensure_current_output_device()
        data = np.asarray(data, dtype=np.float32)
        if data.ndim > 1:
            data = data.mean(axis=1)
        with self._lock:
            if self.cancel is not None and self.cancel.is_set():
                return
            self.gain = vol_scale
            self._queued_samples += int(len(data))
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
            self._queued_samples = 0

    def queued_seconds(self) -> float:
        with self._lock:
            return float(self._queued_samples) / float(self.sample_rate)

    def is_playing(self):
        with self._lock:
            return not self.queue.empty() or (self._current_chunk is not None)

    def close(self):
        with self._lock:
            old_stream = self.stream
            self.stream = None
            self._active = False
        if old_stream is not None:
            try:
                old_stream.stop()
                old_stream.close()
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


def normalize_engine(engine):
    name = (engine or "").strip().lower()
    if name.startswith("qwen"):
        return "qwen3"
    return "piper" if name == "piper" else "omnivoice"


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

    if _load_torch() is not None and torch.cuda.is_available():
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


def _probe_cpu_bf16_faster() -> bool:
    """
    Runs a quick (~30 ms) RAM-streaming GEMM benchmark to decide whether bfloat16 is genuinely
    faster than float32 on this CPU (true on modern AVX-512 BF16 / AMX / oneDNN CPUs where 2x
    lower memory bandwidth wins; false on older CPUs that emulate bf16 in software).
    """
    if torch is None:
        return False
    override = (os.environ.get("LOTRO_CPU_BF16") or "auto").strip().lower()
    if override in ("1", "true", "on", "yes"):
        return True
    if override in ("0", "false", "off", "no"):
        return False
    try:
        with torch.inference_mode():
            # 8 distinct (1024, 3072) weight slabs = ~96 MB FP32 vs ~48 MB BF16 (exceeds L3 cache,
            # accurately reflecting multi-layer transformer memory-bandwidth behavior).
            x_f = torch.randn(192, 1024, dtype=torch.float32)
            ws_f = [torch.randn(1024, 3072, dtype=torch.float32) for _ in range(8)]
            x_b = x_f.to(torch.bfloat16)
            ws_b = [w.to(torch.bfloat16) for w in ws_f]
            # Warmup
            _ = x_f @ ws_f[0]
            _ = x_b @ ws_b[0]
            t0 = time.perf_counter()
            for w in ws_f:
                _ = x_f @ w
            t_fp32 = time.perf_counter() - t0
            t0 = time.perf_counter()
            for w in ws_b:
                _ = x_b @ w
            t_bf16 = time.perf_counter() - t0
            return t_bf16 < t_fp32 * 0.96
    except Exception:
        return False


def _fuse_omnivoice_qwen3_layers(model) -> list | None:
    """
    Losslessly packs Q/K/V and Gate/Up linear weights inside OmniVoice's Qwen3 backbone on GPU,
    cutting cuBLAS GEMM launches and freeing duplicate weight storage.
    """
    try:
        import torch.nn as nn

        llm = getattr(model, "llm", None)
        layers = getattr(llm, "layers", None)
        cfg = getattr(llm, "config", None)
        if llm is None or not layers or cfg is None or not hasattr(llm, "rotary_emb"):
            return None
        num_heads = cfg.num_attention_heads
        num_kv_heads = cfg.num_key_value_heads
        head_dim = getattr(cfg, "head_dim", cfg.hidden_size // num_heads)
        q_dim = num_heads * head_dim
        kv_dim = num_kv_heads * head_dim
        scale = head_dim ** -0.5

        fused = []
        for layer in layers:
            attn = layer.self_attn
            mlp = layer.mlp
            qkv_w = torch.cat(
                [attn.q_proj.weight.data, attn.k_proj.weight.data, attn.v_proj.weight.data], dim=0
            ).contiguous()
            qkv_b = None
            if attn.q_proj.bias is not None:
                qkv_b = torch.cat(
                    [attn.q_proj.bias.data, attn.k_proj.bias.data, attn.v_proj.bias.data], dim=0
                ).contiguous()
            gu_w = torch.cat([mlp.gate_proj.weight.data, mlp.up_proj.weight.data], dim=0).contiguous()
            inter_dim = mlp.gate_proj.weight.shape[0]
            fused.append({
                "in_norm": layer.input_layernorm,
                "post_norm": layer.post_attention_layernorm,
                "q_norm": getattr(attn, "q_norm", None),
                "k_norm": getattr(attn, "k_norm", None),
                "qkv_w": qkv_w,
                "qkv_b": qkv_b,
                "o_w": attn.o_proj.weight.data.contiguous(),
                "o_b": attn.o_proj.bias.data.contiguous() if attn.o_proj.bias is not None else None,
                "gu_w": gu_w,
                "down_w": mlp.down_proj.weight.data.contiguous(),
                "inter_dim": inter_dim,
                "num_heads": num_heads,
                "num_kv_heads": num_kv_heads,
                "head_dim": head_dim,
                "q_dim": q_dim,
                "kv_dim": kv_dim,
                "scale": scale,
                "gqa_repeat": num_heads // num_kv_heads,
            })
            # Rebind original module params to views of the packed tensor so VRAM does not double
            attn.q_proj.weight = nn.Parameter(qkv_w[:q_dim], requires_grad=False)
            attn.k_proj.weight = nn.Parameter(qkv_w[q_dim : q_dim + kv_dim], requires_grad=False)
            attn.v_proj.weight = nn.Parameter(qkv_w[q_dim + kv_dim :], requires_grad=False)
            mlp.gate_proj.weight = nn.Parameter(gu_w[:inter_dim], requires_grad=False)
            mlp.up_proj.weight = nn.Parameter(gu_w[inter_dim:], requires_grad=False)
        return fused
    except Exception:
        return None


def _install_fast_omnivoice_decoder(model, device_str: str) -> str:
    """
    Installs a 100% mathematically equivalent accelerated iterative decoder on a loaded OmniVoice model:
      - Eliminates unconditional CFG padding (runs c_len + t_len tokens instead of 2 * c_len).
      - Caches unchanging prefix embeddings (style + text + ref_audio) once before the N-step loop.
      - Slices hidden states to ONLY the 2 * t_len target positions before audio_heads (~70% less head GEMM).
      - On CUDA/ROCm: additionally fuses QKV & Gate/Up projections and runs split unmasked bidirectional SDPA
        with precomputed RoPE (eliminating 48% cross-attention ops and 4D mask overhead).
      - On CPU: preserves native nn.Linear modules for oneDNN prepacked weight cache speed.
    """
    try:
        import torch.nn.functional as F
        from omnivoice.models.omnivoice import _get_time_steps, _gumbel_sample
    except Exception:
        return "stock"

    orig_fn = getattr(model, "_generate_iterative", None)
    if orig_fn is None:
        return "stock"
    model._orig_generate_iterative = orig_fn

    use_gpu_fused = str(device_str).startswith("cuda")
    fused_layers = _fuse_omnivoice_qwen3_layers(model) if use_gpu_fused else None

    def _apply_rotary(x, cos, sin):
        half = x.shape[-1] // 2
        return (x * cos) + (torch.cat((-x[..., half:], x[..., :half]), dim=-1) * sin)

    def _fast_generate_iterative(task, gen_config):
        if task.batch_size != 1:
            return model._orig_generate_iterative(task, gen_config)

        inp = model._prepare_inference_inputs(
            task.texts[0],
            task.target_lens[0],
            task.ref_texts[0],
            task.ref_audio_tokens[0],
            task.langs[0],
            task.instructs[0],
            gen_config.denoise,
        )
        c_input_ids = inp["input_ids"]
        c_audio_mask = inp["audio_mask"]
        c_len = c_input_ids.size(2)
        t_len = task.target_lens[0]
        prefix_len = c_len - t_len
        total_len = c_len + t_len
        dev = model.device
        C = model.config.num_audio_codebook
        vocab_size = model.config.audio_vocab_size
        offsets = model.codebook_layer_offsets.view(1, -1, 1)

        prefix_embeds = model._prepare_embed_inputs(
            c_input_ids[:, :, :prefix_len], c_audio_mask[:, :prefix_len]
        )
        packed_embeds = torch.empty(
            (1, total_len, prefix_embeds.size(-1)), dtype=prefix_embeds.dtype, device=dev
        )
        packed_embeds[:, :prefix_len, :] = prefix_embeds

        if fused_layers is not None:
            pos_c = torch.arange(c_len, device=dev).unsqueeze(0)
            cos_c, sin_c = model.llm.rotary_emb(packed_embeds[:, :c_len, :], pos_c)
            cos_c = cos_c.unsqueeze(1)
            sin_c = sin_c.unsqueeze(1)
            cos_u = cos_c[:, :, :t_len, :]
            sin_u = sin_c[:, :, :t_len, :]
            final_norm = model.llm.norm
            audio_heads_w = model.audio_heads.weight
        else:
            packed_mask = torch.zeros((1, 1, total_len, total_len), dtype=torch.bool, device=dev)
            packed_mask[0, 0, :c_len, :c_len] = True
            packed_mask[0, 0, c_len:, c_len:] = True
            pos_ids = torch.cat([
                torch.arange(c_len, device=dev),
                torch.arange(t_len, device=dev),
            ]).unsqueeze(0)

        tokens = torch.full((1, C, t_len), model.config.audio_mask_id, dtype=torch.long, device=dev)
        timesteps = _get_time_steps(
            t_start=0.0, t_end=1.0, num_step=gen_config.num_step, t_shift=gen_config.t_shift
        ).tolist()
        total_mask = t_len * C
        rem = total_mask
        sched = []
        for step in range(gen_config.num_step):
            num = (
                rem
                if step == gen_config.num_step - 1
                else min(math.ceil(total_mask * (timesteps[step + 1] - timesteps[step])), rem)
            )
            sched.append(int(num))
            rem -= int(num)
        layer_ids = torch.arange(C, device=dev).view(1, -1, 1)

        for step in range(gen_config.num_step):
            k = sched[step]
            if k <= 0:
                continue
            tgt_embeds = model.audio_embeddings(tokens + offsets).sum(dim=1)
            packed_embeds[:, prefix_len:c_len, :] = tgt_embeds
            packed_embeds[:, c_len:, :] = tgt_embeds

            if fused_layers is not None:
                h = packed_embeds
                for fl in fused_layers:
                    residual = h
                    xn = fl["in_norm"](h)
                    qkv = F.linear(xn, fl["qkv_w"], fl["qkv_b"])
                    q_dim, kv_dim = fl["q_dim"], fl["kv_dim"]
                    nh, nkv, hd = fl["num_heads"], fl["num_kv_heads"], fl["head_dim"]
                    q, kv_k, v = qkv.split((q_dim, kv_dim, kv_dim), dim=-1)
                    q = q.view(1, total_len, nh, hd)
                    kv_k = kv_k.view(1, total_len, nkv, hd)
                    v = v.view(1, total_len, nkv, hd)
                    if fl["q_norm"] is not None:
                        q = fl["q_norm"](q)
                    if fl["k_norm"] is not None:
                        kv_k = fl["k_norm"](kv_k)
                    q = q.transpose(1, 2)
                    kv_k = kv_k.transpose(1, 2)
                    v = v.transpose(1, 2)

                    qc = _apply_rotary(q[:, :, :c_len, :], cos_c, sin_c)
                    kc = _apply_rotary(kv_k[:, :, :c_len, :], cos_c, sin_c)
                    vc = v[:, :, :c_len, :]
                    qu = _apply_rotary(q[:, :, c_len:, :], cos_u, sin_u)
                    ku = _apply_rotary(kv_k[:, :, c_len:, :], cos_u, sin_u)
                    vu = v[:, :, c_len:, :]

                    if fl["gqa_repeat"] > 1:
                        ac = F.scaled_dot_product_attention(qc, kc, vc, is_causal=False, scale=fl["scale"], enable_gqa=True)
                        au = F.scaled_dot_product_attention(qu, ku, vu, is_causal=False, scale=fl["scale"], enable_gqa=True)
                    else:
                        ac = F.scaled_dot_product_attention(qc, kc, vc, is_causal=False, scale=fl["scale"])
                        au = F.scaled_dot_product_attention(qu, ku, vu, is_causal=False, scale=fl["scale"])

                    attn_out = torch.cat((ac, au), dim=2).transpose(1, 2).reshape(1, total_len, q_dim)
                    h = residual + F.linear(attn_out, fl["o_w"], fl["o_b"])

                    residual = h
                    mn = fl["post_norm"](h)
                    gu = F.linear(mn, fl["gu_w"])
                    gate, up = gu.split(fl["inter_dim"], dim=-1)
                    h = residual + F.linear(F.silu(gate) * up, fl["down_w"])

                target_hidden = final_norm(h[:, prefix_len:, :])
                logits_flat = F.linear(target_hidden, audio_heads_w).to(torch.float32)
            else:
                hidden = model.llm(
                    inputs_embeds=packed_embeds,
                    attention_mask=packed_mask,
                    position_ids=pos_ids,
                    return_dict=True,
                )[0]
                target_hidden = hidden[:, prefix_len:, :]
                logits_flat = model.audio_heads(target_hidden).to(torch.float32)

            logits_all = logits_flat.view(1, 2 * t_len, C, vocab_size).permute(0, 2, 1, 3)
            c_logits = logits_all[:, :, :t_len, :]
            u_logits = logits_all[:, :, t_len:, :]

            pred_tokens, scores = model._predict_tokens_with_scoring(c_logits, u_logits, gen_config)
            scores = scores - (layer_ids * gen_config.layer_penalty_factor)
            if gen_config.position_temperature > 0.0:
                scores = _gumbel_sample(scores, gen_config.position_temperature)
            scores.masked_fill_(tokens != model.config.audio_mask_id, -float("inf"))
            _, topk_idx = torch.topk(scores.flatten(), k)
            flat_tokens = tokens.flatten()
            flat_tokens[topk_idx] = pred_tokens.flatten()[topk_idx]
            tokens.copy_(flat_tokens.view_as(tokens))

        return [tokens[0]]

    model._generate_iterative = _fast_generate_iterative
    return "fused-split-sdpa" if fused_layers is not None else "packed-cfg"


@dataclass(frozen=True)
class SharedVoice:
    """A verified template shared by several speakers, without an NPC identity."""
    lang: str
    category: str
    template: tuple[str, Path, str, str]

    def __str__(self):
        return f"Shared voice ({self.template[0]})"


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
        self.tts_engine = normalize_engine(tts_engine)
        self.qwen_backend_choice = normalize_backend_choice(qwen_backend)
        self.qwen_model_size = normalize_model_size(qwen_model)
        self.qwen_backend = None
        self.omnivoice_acpp = None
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

        resolved_device, detected_low_vram, profile_desc = resolve_compute_profile("cpu" if self.tts_engine == "piper" else device)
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

        if self.tts_engine == "piper":
            from piper_backend import PiperBackend
            self.piper_backend = PiperBackend(self.base_dir, self.active_lang or "de")
            print(f"Piper CPU narrator ready: {self.piper_backend.name}")
        elif self.tts_engine == "qwen3":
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
            # Fast-path: on CUDA / Low-End GPU / Vulkan, use audio.cpp C++/GGML OmniVoice accelerator
            # when audiocpp_server and local OmniVoice weights are present (3x-4.2x faster, 1.32-1.87 GB VRAM).
            if OmniVoiceAudioCppBackend is not None and can_use_omnivoice_audiocpp(self.base_dir, self.device):
                try:
                    print(f"Initializing LOTRO-TTS OmniVoice (audio.cpp GPU) on [{self.device}] ({profile_desc})...")
                    self.omnivoice_acpp = OmniVoiceAudioCppBackend(
                        base_dir=self.base_dir,
                        requested_device=self.device,
                        low_vram=self.low_vram,
                    )
                    first_steps, cont_steps = self._get_diffusion_step_counts()
                    print(
                        f"OmniVoice audio.cpp GPU backend ready: {self.omnivoice_acpp.device_label} "
                        f"| steps: {first_steps}/{cont_steps}"
                    )
                except Exception as acpp_err:
                    print(f"[OmniVoice] audio.cpp GPU accelerator unavailable ({acpp_err}); falling back to PyTorch.")
                    self.omnivoice_acpp = None

            if self.omnivoice_acpp is None:
                if _load_torch() is None:
                    raise RuntimeError("PyTorch is not installed. Run 'Setup AI Environment' for OmniVoice or switch to Qwen3-TTS.")
                try:
                    from omnivoice import OmniVoice
                except ImportError as exc:
                    raise RuntimeError("omnivoice is not installed. Run 'Setup AI Environment' for OmniVoice.") from exc

                print(f"Initializing LOTRO-TTS OmniVoice Engine on [{self.device}] ({profile_desc})...")

                if self.device == "cuda":
                    # On AMD ROCm, route convolutions through PyTorch's own kernels instead of MIOpen.
                    if getattr(torch.version, "hip", None):
                        torch.backends.cudnn.enabled = False
                        print("ROCm detected: MIOpen convolution backend disabled (avoids per-shape solver searches).")
                    try:
                        torch.backends.cuda.matmul.allow_tf32 = True
                        torch.backends.cudnn.allow_tf32 = True
                    except Exception:
                        pass
                    model_dtype = torch.float16
                else:
                    torch.set_flush_denormal(True)
                    model_dtype = torch.bfloat16 if _probe_cpu_bf16_faster() else torch.float32

                # Load OmniVoice model once
                self.model = OmniVoice.from_pretrained("k2-fsa/OmniVoice", torch_dtype=model_dtype)

                # Keep audio_tokenizer strictly FP32 (FP16 overflows to NaN).
                # Peak VRAM with FP16 LLM + FP32 audio_tokenizer on GPU is only ~2.06 GB, so 4-6 GB Low-End GPUs
                # get 20x faster GPU decoding (~15ms vs ~300ms CPU); only offload to CPU when VRAM < 3.8 GB.
                offload_tok_cpu = False
                if self.device == "cuda" and self.low_vram:
                    try:
                        total_vram = int(getattr(torch.cuda.get_device_properties(0), "total_memory", 0) or 0)
                        offload_tok_cpu = 0 < total_vram < int(3.8 * (1024 ** 3))
                    except Exception:
                        offload_tok_cpu = False

                if self.device == "cuda" and offload_tok_cpu and getattr(self.model, "audio_tokenizer", None) is not None:
                    audio_tok = self.model.audio_tokenizer.float()
                    del self.model.audio_tokenizer
                    self.model = self.model.to(self.device)
                    self.model.audio_tokenizer = audio_tok
                else:
                    self.model = self.model.to(self.device)
                    if getattr(self.model, "audio_tokenizer", None) is not None and model_dtype != torch.float32:
                        self.model.audio_tokenizer = self.model.audio_tokenizer.to(self.device, dtype=torch.float32)

                accel_tag = _install_fast_omnivoice_decoder(self.model, self.device)
                tok_note = " | audio_tokenizer: cpu" if offload_tok_cpu else ""
                first_steps, cont_steps = self._get_diffusion_step_counts()
                step_note = f" | steps: {first_steps}/{cont_steps}" if (self.low_vram or self.device == "cpu") else ""
                print(
                    f"OmniVoice model loaded successfully (dtype: {model_dtype} | decoder: {accel_tag}{tok_note}{step_note})!"
                )

        # Cache of pre-encoded VoiceClonePrompt objects & reference audio durations
        self._prompt_cache = {}
        self._ref_duration_cache = {}

        # Thread synchronization & playback control
        self._synthesis_lock = threading.Lock()
        self._live_priority_event = threading.Event()
        self._active_stop_event = threading.Event()
        self._turn_lock = threading.Lock()
        self._speech_settings = None
        self._next_volume_poll = 0.0
        self._triggered_at = None
        self._is_speaking_event = threading.Event()
        self.emit_duck_events = bool(emit_duck_events)
        self._duck_active = False
        self._duck_lock = threading.Lock()
        self.subtitle_callback = None

        # Pronunciation dictionary (hot-reloaded from data/pronunciation*.json via mtime)
        self.pronunciation_path = self.base_dir / "data" / "pronunciation.json"
        self.pronunciation_custom_path = self.base_dir / "data" / "pronunciation_custom.json"
        self._pronunciation_lock = threading.Lock()
        self._pronunciation_mtimes = None
        self._pronunciation_compiled = {}

        # Piper has a fixed narrator and needs no NPC reference voice indexes.
        self.indices = {}
        self.by_voice_id = {}
        self.by_npc_name = {}
        self.by_primary_npc_name = {}
        for lang in (() if self.tts_engine == "piper" else ("de", "en", "fr")):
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
                primary_name_map = {}
                for it in items:
                    if it.get("npc_name"):
                        k = _norm_npc_key(it["npc_name"])
                        if k:
                            name_map[k] = it
                            primary_name_map[k] = it
                    for nname in it.get("verified_npc_names", []):
                        k = _norm_npc_key(nname)
                        if k and k not in name_map:
                            name_map[k] = it
                self.by_npc_name[lang] = name_map
                self.by_primary_npc_name[lang] = primary_name_map
            else:
                self.indices[lang] = []
                self.by_voice_id[lang] = {}
                self.by_npc_name[lang] = {}
                self.by_primary_npc_name[lang] = {}

        # Custom NPC overrides (src/npc/npc_races_custom.json)
        self.custom_races_path = self.base_dir / "src" / "npc" / "npc_races_custom.json"
        self._custom_races_mtime = 0
        self._custom_races_cache = {}

        # Clean up any outdated cache files left over from older WAV_CACHE_VERSION / SPEAKER_ENGINE_VERSION builds
        try:
            cleaned = cleanup_cache(self.base_dir, mode="outdated")
            if cleaned["removed_files"] > 0:
                print(
                    f"[Cache] Cleaned {cleaned['removed_files']} outdated cache file(s) "
                    f"({cleaned['removed_mb']:.1f} MB freed)."
                )
        except Exception:
            pass

        # Warm up OmniVoice with a silent mini-generation to initialize CUDA kernels & VRAM allocations,
        # and pre-cache default narrator voice prompts so quest dialogues start with 0ms prompt latency.
        if self.tts_engine != "piper":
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
        """Closes warm audio player, Qwen3 / OmniVoice audio.cpp backend (if active), and cached SQLite connection."""
        if hasattr(self, "_warm_player") and self._warm_player:
            self._warm_player.close()
        if getattr(self, "qwen_backend", None) is not None:
            try:
                self.qwen_backend.close()
            except Exception:
                pass
        if getattr(self, "omnivoice_acpp", None) is not None:
            try:
                self.omnivoice_acpp.close()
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

            if getattr(self, "tts_engine", "omnivoice") == "qwen3" and getattr(self, "qwen_backend", None) is not None:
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

            if getattr(self, "omnivoice_acpp", None) is not None:
                print(f"Pre-warming OmniVoice GPU engine ({self.omnivoice_acpp.device_label})...")
                warmed = False
                for l, narr_id in narrator_defaults:
                    if l in active_libs and l in self.indices and narr_id in self.by_voice_id.get(l, {}):
                        cand = self.by_voice_id[l][narr_id]
                        p_path = self.voices_dir / cand["audio_file"]
                        if p_path.exists():
                            ref_l = "fr" if (l == "fr" and cand.get("is_native_french", True)) else ("en" if l != "de" else "de")
                            handle, _ = self._get_voice_prompt_and_duration(narr_id, ref_l, p_path, cand["text"])
                            if not warmed:
                                _ = self.omnivoice_acpp.synthesize(
                                    "Hallo." if l == "de" else "Hello.", handle, lang=l, speed=1.0, num_step=16
                                )
                                warmed = True
                if not warmed:
                    _ = self.omnivoice_acpp.synthesize("Greetings.", None, lang="en", speed=1.0, num_step=16)
                print("OmniVoice GPU engine pre-warmed and narrator voices ready for instant playback!")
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

    def _get_known_npc_races(self) -> dict:
        """Lazy-loads src/npc/npc_races.json once for instanced/mob NPCs missing from NPC.xml."""
        cached = getattr(self, "_known_races_cache", None)
        if cached is not None:
            return cached
        parsed = {}
        races_path = self.base_dir / "src" / "npc" / "npc_races.json"
        if races_path.exists():
            try:
                with open(races_path, "r", encoding="utf-8") as f:
                    rdata = json.load(f)
                for k, v in rdata.items():
                    if not isinstance(v, dict) or str(k).startswith("_"):
                        continue
                    if not v.get("race") and not v.get("gender"):
                        continue
                    clean_k = str(k).strip().strip("'\"`")
                    norm_k = _norm_npc_key(clean_k)
                    parsed[clean_k] = v
                    parsed[clean_k.lower()] = v
                    if norm_k:
                        parsed[norm_k] = v
            except Exception as e:
                print(f"[WARN] Could not load fallback NPC races from {races_path}: {e}")
        self._known_races_cache = parsed
        return parsed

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

            is_custom_voice = bool(custom and custom.get("voice_id"))
            if is_custom_voice:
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
                "is_custom_voice": is_custom_voice,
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
                "is_custom_voice": bool(voice_id),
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

        # Fallback via src/npc/npc_races.json for instanced/mob NPCs omitted from NPC.xml (e.g. Mazog, Malendol)
        known_races = self._get_known_npc_races()
        race_entry = (
            known_races.get(raw_key)
            or known_races.get(raw_key.lower())
            or (norm_key and known_races.get(norm_key))
        )
        if race_entry and (race_entry.get("race") or race_entry.get("gender")):
            race = race_entry.get("race")
            gender = race_entry.get("gender")
            category, g = self._map_race_gender_to_category(race, gender)
            return {
                "npc_id": None,
                "name": raw_key,
                "db_race": race or "",
                "db_gender": gender or g,
                "category": category,
                "gender": g,
                "voice_id": None,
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

    def resolve_shared_voice(self, npc_ids, lang):
        """Check effective localized templates, including user overrides, before reusing a voice."""
        if not npc_ids or self.narrator_mode or self.tts_engine == "piper":
            return "narrator"
        shared = None
        try:
            for npc_id in npc_ids:
                info = self._resolve_npc_details(npc_id)
                if not npc_id or info["npc_id"] != npc_id or not info["name"]:
                    return "narrator"
                template = self.select_voice_template(
                    info["category"], lang=lang, seed_key=info["name"],
                    preferred_voice_id=info["voice_id"], is_custom_voice=info.get("is_custom_voice", False)
                )
                current = SharedVoice(lang, info["category"], template)
                if shared is not None and current != shared:
                    return "narrator"
                shared = current
            if shared and shared.template[1].is_file():
                return shared
        except (OSError, sqlite3.Error, KeyError, ValueError) as exc:
            print(f"[WARN] Could not verify a shared voice: {exc}")
        return "narrator"

    def get_npc_info(self, npc_name_or_id):
        """Looks up NPC race, gender, and assigned voice_id from custom overrides and data/lotro.db."""
        info = self._resolve_npc_details(npc_name_or_id)
        return info["name"], info["category"], info["gender"], info["voice_id"]

    def select_voice_template(self, category, lang="de", seed_key=None, preferred_voice_id=None, is_custom_voice=False):
        """Selects reference audio and sidecar transcript for cloning (prioritizing 1:1 NPC voice when available)."""
        if self.tts_engine == "piper":
            from piper_backend import voice_template
            return voice_template(self.base_dir, lang)
        # For languages without authentic LOTRO audio samples (e.g. Spanish 'es', Italian 'it', Dutch 'nl'),
        # use the authentic English reference audio pool for cross-lingual zero-shot cloning.
        ref_lang = lang if lang in self.indices and self.indices[lang] else "en"
        lang_items = self.indices.get(ref_lang, [])
        voice_map = self.by_voice_id.get(ref_lang, {})
        npc_map = self.by_npc_name.get(ref_lang, {})
        primary_npc_map = self.by_primary_npc_name.get(ref_lang, {})

        # 1. Fixed narrator voice for inanimate objects & untargeted narrator texts
        # In French, man_male_15 (Athelward: "Bienvenue à Cléving, ami venu de loin.") is used
        # to ensure a calm, welcoming storyteller voice and avoid Horn's distressed delivery.
        if category == "narrator" and not preferred_voice_id:
            if lang == "fr":
                preferred_voice_id = "man_male_15"
            else:
                preferred_voice_id = "man_male_1"

        # 1b. Language-accurate primary NPC voice resolution:
        # lotro.db stores a single voice_id assigned from de/voice_index.json, where iconic NPCs
        # can have different numeric IDs across languages (e.g. Gimli is dwarf_male_25 in DE,
        # but dwarf_male_28 in EN/FR while EN dwarf_male_25 is Spalvi Stout-heart) or later-expansion
        # NPC IDs may point to another dwarf cluster. Unless overridden by user custom config or
        # Narrator Mode, always resolve named primary NPCs to their own primary voice in ref_lang.
        if not is_custom_voice and category != "narrator" and seed_key:
            norm_seed = _norm_npc_key(seed_key)
            primary_cand = primary_npc_map.get(norm_seed)
            if primary_cand and primary_cand.get("category") == category:
                pref_entry = voice_map.get(preferred_voice_id) if preferred_voice_id else None
                pref_matches_primary = bool(
                    pref_entry and _norm_npc_key(pref_entry.get("npc_name", "")) == norm_seed
                )
                if not pref_matches_primary:
                    cand_path = self.voices_dir / primary_cand["audio_file"]
                    if cand_path.exists():
                        c_lang = "en" if primary_cand.get("is_native_french") is False else ref_lang
                        return primary_cand["voice_id"], cand_path, primary_cand["text"], c_lang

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
        if getattr(self, "tts_engine", "omnivoice") == "qwen3" and getattr(self, "qwen_backend", None) is not None:
            cache_key = ("qwen3", ref_lang, voice_id, str(ref_audio_path), ref_text)
            if cache_key not in self._prompt_cache:
                handle, dur = self.qwen_backend.prepare_voice(voice_id, ref_lang, Path(ref_audio_path), ref_text)
                self._prompt_cache[cache_key] = handle
                self._ref_duration_cache[cache_key] = float(dur)
            return self._prompt_cache[cache_key], self._ref_duration_cache[cache_key]

        if getattr(self, "omnivoice_acpp", None) is not None:
            cache_key = ("omnivoice_acpp", ref_lang, voice_id, str(ref_audio_path), ref_text)
            if cache_key not in self._prompt_cache:
                handle, dur = self.omnivoice_acpp.prepare_voice(voice_id, ref_lang, Path(ref_audio_path), ref_text)
                self._prompt_cache[cache_key] = handle
                self._ref_duration_cache[cache_key] = float(dur)
            return self._prompt_cache[cache_key], self._ref_duration_cache[cache_key]

        cache_key = (ref_lang, voice_id, str(ref_audio_path), ref_text)
        if cache_key not in self._prompt_cache:
            from omnivoice import VoiceClonePrompt
            info = sf.info(str(ref_audio_path))
            self._ref_duration_cache[cache_key] = float(info.duration)

            prompt_dir = self.base_dir / "cache" / "prompts"
            ref_sig = _ref_file_fingerprint(ref_audio_path)
            text_sig = hashlib.md5((ref_text or "").encode("utf-8")).hexdigest()[:8]
            prompt_file = prompt_dir / f"{SPEAKER_ENGINE_VERSION}_{ref_lang}_{voice_id}_{ref_sig}_{text_sig}.pt"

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
    def _high_shelf_sos(sample_rate: int = 24000, freq: float = 2400.0, gain_db: float = 2.5) -> np.ndarray:
        k = np.tan(np.pi * float(freq) / float(sample_rate))
        h = 10.0 ** (float(gain_db) / 20.0)
        m = np.sqrt(h)
        q = 0.70710678
        a = np.array([1.0 + k / q + k * k, 2.0 * (k * k - 1.0), 1.0 - k / q + k * k])
        b = np.array([h + k * m / q + k * k, 2.0 * (k * k - h), h - k * m / q + k * k])
        return (np.concatenate((b, a)) / a[0]).reshape(1, 6)

    @staticmethod
    def _apply_high_shelf(wav: np.ndarray, sample_rate: int = 24000, freq: float = 2400.0, gain_db: float = 2.5) -> np.ndarray:
        """Applies a gentle presence/treble high-shelf to offset Qwen3-TTS 12Hz codec roll-off."""
        if wav.size < 32 or abs(gain_db) < 0.05:
            return wav
        try:
            from scipy.signal import sosfilt
            sos = LotroSpeaker._high_shelf_sos(sample_rate=sample_rate, freq=freq, gain_db=gain_db)
            return sosfilt(sos, wav).astype(np.float32)
        except Exception:
            return wav

    def _clean_generated_chunk(self, audio_tensor, sample_rate=24000, pretrimmed=False,
                               pause_s: float = 0.26, voice=None, append_pause: bool = True):
        """Level only the selected take, then fade and optionally append the configured pause."""
        wav = np.asarray(audio_tensor, dtype=np.float32) if pretrimmed else self._trim_raw_chunk(audio_tensor, sample_rate)
        if wav.size == 0:
            return wav
        if getattr(self, "tts_engine", "omnivoice") == "qwen3":
            wav = self._apply_high_shelf(wav, sample_rate=sample_rate, freq=2400.0, gain_db=2.5)
        wav = level_speech(wav, sample_rate, getattr(self, "_dialogue_levels", None), voice)

        fade_len = min(int(0.003 * sample_rate), wav.size // 4)
        if fade_len > 1:
            wav = wav.copy()
            wav[:fade_len] *= np.linspace(0.0, 1.0, fade_len, dtype=np.float32)
            wav[-fade_len:] *= np.linspace(1.0, 0.0, fade_len, dtype=np.float32)

        if not append_pause or pause_s <= 0.0:
            return wav
        pad = np.zeros(max(0, int(pause_s * sample_rate)), dtype=np.float32)
        return np.concatenate([wav, pad])

    def _chunk_pause_sec(self, text_chunk: str, is_paragraph_end: bool = False) -> float:
        """Returns deterministic trailing silence duration in seconds for a synthesized chunk."""
        if is_paragraph_end:
            return self._speech_settings[1] if self._speech_settings else self._get_paragraph_pause_sec()
        stripped_end = (text_chunk or "").strip().rstrip("\"'»”’)")
        if stripped_end.endswith((".", "!", "?", "…")):
            return 0.24 if self.tts_engine == "qwen3" else 0.26
        return 0.04

    def _get_diffusion_step_counts(self) -> tuple[int, int]:
        """Returns (first_or_short_steps, continuation_steps) tuned to the compute profile."""
        if getattr(self, "omnivoice_acpp", None) is not None:
            # audio.cpp GPU is 3x-4x faster than PyTorch: use full studio-grade steps (28/32 CUDA,
            # 24/28 Low-End GPU/Vulkan) to prevent 16/20-step unmasking stutters while staying ~2x faster.
            if getattr(self, "low_vram", False) or getattr(self, "device", "cpu") == "vulkan":
                return 24, 28
            return 28, 32
        if getattr(self, "device", "cpu") == "cpu":
            return 16, 18
        if getattr(self, "low_vram", False):
            return 18, 22
        return 24, 28

    def _synthesize_chunk(self, text_chunk, voice_id, ref_lang, ref_audio, ref_text, lang, category,
                          num_step=20, is_paragraph_end: bool = False, *, continuation=False,
                          cancel_event=None, append_pause: bool = True):
        """
        Synthesizes a single sentence/chunk using either Qwen3-TTS (audio.cpp / PyTorch)
        with per-dialogue ICL prompt chaining, or OmniVoice natural speed prediction,
        guarded by a sub-ms CPU acoustic envelope & vowel-drone check with 1 fast fallback retry.
        """
        stop_ev = cancel_event if cancel_event is not None else self._active_stop_event
        if getattr(self, "tts_engine", "") == "piper":
            if lang != self.piper_backend.lang:
                raise ValueError(f"Restart the service with the Piper {lang.upper()} voice.")
            speed = self._speech_settings[0] if self._speech_settings else self._get_speed_factor()
            wav = self.piper_backend.synthesize(text_chunk, speed, stop_ev)
            return self._clean_generated_chunk(
                wav, pause_s=self._chunk_pause_sec(text_chunk, is_paragraph_end),
                voice=voice_id, append_pause=append_pause,
            )
        if getattr(self, "tts_engine", "omnivoice") == "qwen3" and getattr(self, "qwen_backend", None) is not None:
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
                if attempt > 0 and stop_ev.is_set():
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

            pause_s = self._chunk_pause_sec(text_chunk, is_paragraph_end=is_paragraph_end)
            return self._clean_generated_chunk(best_trimmed, sample_rate=24000, pretrimmed=True, pause_s=pause_s,
                                               voice=(ref_lang, voice_id), append_pause=append_pause)

        prompt, ref_dur = self._get_voice_prompt_and_duration(voice_id, ref_lang, ref_audio, ref_text)
        base_speed = self._pacing_speed(text_chunk, prompt, ref_text, ref_dur, category)
        speed = self._speech_settings[0] if self._speech_settings else self._get_speed_factor()
        eff_speed = max(0.65, min(1.85, base_speed * speed))
        guidance = 2.0

        best_trimmed = None
        best_score = -1e9
        attempt_speed = eff_speed
        if getattr(self, "omnivoice_acpp", None) is not None:
            for attempt, cur_steps in enumerate((num_step, num_step + 4)):
                if attempt > 0 and stop_ev.is_set():
                    break
                raw_wav = self.omnivoice_acpp.synthesize(
                    text=text_chunk,
                    voice_handle=prompt,
                    lang=lang,
                    speed=attempt_speed,
                    num_step=cur_steps,
                    t_shift=0.10,
                    guidance_scale=guidance,
                )
                trimmed = self._trim_raw_chunk(raw_wav, sample_rate=24000)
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
        else:
            with _load_torch().inference_mode():
                for attempt, cur_steps in enumerate((num_step, num_step + 4)):
                    if attempt > 0 and stop_ev.is_set():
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

        pause_s = self._chunk_pause_sec(text_chunk, is_paragraph_end=is_paragraph_end)
        return self._clean_generated_chunk(best_trimmed, sample_rate=24000, pretrimmed=True, pause_s=pause_s,
                                           voice=(ref_lang, voice_id), append_pause=append_pause)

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

    def _emit_subtitle(self, event_type: str, payload=None):
        """Safely notifies optional subtitle UI callback ('stream_sentence', 'schedule', 'text', or 'clear')."""
        cb = getattr(self, "subtitle_callback", None)
        if callable(cb):
            try:
                cb(event_type, payload)
            except Exception:
                pass

    def _get_cache_prefix(self) -> str:
        """Returns canonical engine cache prefix shared by live playback and zone pre-generation."""
        if getattr(self, "tts_engine", "omnivoice") == "qwen3":
            if self.qwen_backend is not None:
                bname = self.qwen_backend.backend_name
                msize = self.qwen_backend.model_size
            else:
                bname = getattr(self, "qwen_backend_choice", "audiocpp")
                if bname == "auto":
                    bname = "audiocpp"
                msize = getattr(self, "qwen_model_size", "0.6b")
            return f"{QWEN_WAV_CACHE_VERSION}_{bname}_{msize}"
        if getattr(self, "tts_engine", "") == "piper":
            return PIPER_WAV_CACHE_VERSION
        return WAV_CACHE_VERSION

    @staticmethod
    def _strip_single_outer_quotes(s: str) -> str:
        """Strips a single spanning outer quotation pair while preserving internal quotes."""
        s = (s or "").strip()
        if (
            len(s) > 2
            and s[0] in _QUOTE_PAIRS
            and _is_valid_closer(s, len(s) - 1, s[0])
            and not any(_is_valid_closer(s, i, s[0]) for i in range(1, len(s) - 1))
        ):
            return s[1:-1].strip()
        return s

    def _normalize_chunk_for_tts(self, display_chunk: str, lang: str) -> str:
        """Applies pronunciation overrides & cadence normalization to a single display chunk."""
        t = self.apply_pronunciation(display_chunk, lang=lang).strip() or display_chunk
        return _normalize_dialogue_for_tts(t, lang=lang) or t

    def prepare_dialogue_plan(
        self,
        raw_text: str,
        npc_name_or_category="narrator",
        lang: str = "de",
        narrator_mode: bool | None = None,
        narrator_voice: str | None = None,
        output_path: str | Path | None = None,
        refresh_config: bool = True,
    ) -> dict | None:
        """
        Builds a deterministic voice, cache-key, and display/TTS chunk plan for a dialogue.
        Shared identically by live speak(), offline pregenerate_zone.py, and idle background pre-gen.
        """
        raw_text = (raw_text or "").strip()
        if not raw_text:
            return None

        display_text = _strip_lotro_markup(raw_text) or raw_text
        full_tts_text = self._normalize_chunk_for_tts(display_text, lang=lang)

        use_narrator_mode = self.narrator_mode if narrator_mode is None else bool(narrator_mode)
        active_narrator_voice = (narrator_voice or self.narrator_voice or "man_male_1").strip()
        shared = None
        if isinstance(npc_name_or_category, SharedVoice):
            if not use_narrator_mode and npc_name_or_category.lang == lang and self.tts_engine != "piper":
                shared = npc_name_or_category
            npc_name_or_category = "narrator"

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

        is_custom_voice = bool(use_narrator_mode or (npc_details and npc_details.get("is_custom_voice")))
        if shared:
            category, npc_name = shared.category, str(shared)
            voice_id, ref_audio, ref_text, ref_lang = shared.template
        else:
            voice_id, ref_audio, ref_text, ref_lang = self.select_voice_template(
                category, lang=lang, seed_key=npc_name, preferred_voice_id=preferred_voice_id,
                is_custom_voice=is_custom_voice
            )

        # Mixed narration: detect on clean display_text so display & TTS chunks always stay 1:1 aligned
        mix_plan = None
        if (
            getattr(self, "tts_engine", "") != "piper"
            and getattr(self, "mixed_narration", True)
            and not use_narrator_mode
            and category != "narrator"
        ):
            segments = _split_narration_segments(display_text)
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
            n_sig = _ref_file_fingerprint(n_ref_audio)
            mix_tag = f"_mix2_{mix_plan[1][0]}_{n_ref_audio.name}_{n_sig}"
        else:
            mix_tag = ""

        if refresh_config:
            self._get_volume_scale()
        speed_tag = f"_spd{self.speed}" if self.speed != 100 else ""
        para_tag = f"_pp{self.paragraph_pause_ms}" if self.paragraph_pause_ms != 550 else ""

        ref_sig = _ref_file_fingerprint(ref_audio)
        ref_text_hash = hashlib.md5((ref_text or "").encode("utf-8")).hexdigest()[:8]
        cache_prefix = self._get_cache_prefix()
        text_hash = hashlib.md5(
            f"{cache_prefix}_{voice_id}_{ref_audio.name}_{ref_sig}_{ref_text_hash}_{lang}{speed_tag}{para_tag}{mix_tag}_{full_tts_text}".encode("utf-8")
        ).hexdigest()

        cache_dir = self.base_dir / "cache" / "audio"
        sub_dir = self.base_dir / "cache" / "subtitles"
        stem = f"{cache_prefix}_{text_hash}"
        cached_ogg = cache_dir / f"{stem}.ogg"
        cached_wav = cache_dir / f"{stem}.wav"
        legacy_ogg = cache_dir / f"{text_hash}.ogg"
        legacy_wav = cache_dir / f"{text_hash}.wav"
        sub_file = sub_dir / f"{stem}.json"
        legacy_sub_file = sub_dir / f"{text_hash}.json"

        if output_path:
            target_audio = Path(output_path)
            hit_file = None
        else:
            target_audio = cached_ogg if OPUS_CACHE_SUPPORTED else cached_wav
            hit_file = None
            if cached_ogg.exists() and cached_ogg.stat().st_size > 64:
                hit_file = cached_ogg
            elif cached_wav.exists() and cached_wav.stat().st_size > 44:
                hit_file = cached_wav
            elif legacy_ogg.exists() and legacy_ogg.stat().st_size > 64:
                hit_file = legacy_ogg
                if not sub_file.exists() and legacy_sub_file.exists():
                    sub_file = legacy_sub_file
            elif legacy_wav.exists() and legacy_wav.stat().st_size > 44:
                hit_file = legacy_wav
                if not sub_file.exists() and legacy_sub_file.exists():
                    sub_file = legacy_sub_file

        # Build aligned display + TTS chunk list
        npc_tuple = (voice_id, ref_lang, ref_audio, ref_text, category)
        tts_sentences: list[str] = []
        display_sentences: list[str] = []
        chunk_voices: list[tuple] | None = None
        para_ends: list[bool] = []
        narr_flags: list[bool] = []

        if mix_plan:
            segments, n_voice, narr_category = mix_plan
            n_voice_id, n_ref_audio, n_ref_text, n_ref_lang = n_voice
            narr_tuple = (n_voice_id, n_ref_lang, n_ref_audio, n_ref_text, narr_category)
            chunk_voices = []
            for seg_text, is_narr in segments:
                parts = self._split_dialogue_chunks_with_breaks(seg_text, lang=lang)
                for idx, (disp_sent, is_para_end) in enumerate(parts):
                    is_para_end |= idx == len(parts) - 1 and seg_text.endswith("\n\n")
                    display_sentences.append(disp_sent)
                    tts_sentences.append(self._normalize_chunk_for_tts(disp_sent, lang=lang))
                    chunk_voices.append(narr_tuple if is_narr else npc_tuple)
                    para_ends.append(is_para_end)
                    narr_flags.append(bool(is_narr))
        else:
            split_src = self._strip_single_outer_quotes(display_text) or display_text
            parts = self._split_dialogue_chunks_with_breaks(split_src, lang=lang)
            for disp_sent, is_para_end in parts:
                display_sentences.append(disp_sent)
                tts_sentences.append(self._normalize_chunk_for_tts(disp_sent, lang=lang))
                para_ends.append(is_para_end)
                narr_flags.append(False)

        if not tts_sentences:
            display_sentences = [self._strip_single_outer_quotes(display_text) or display_text]
            tts_sentences = [full_tts_text]
            para_ends = [False]
            narr_flags = [False]
            chunk_voices = None

        return {
            "display_text": display_text,
            "full_tts_text": full_tts_text,
            "use_narrator_mode": use_narrator_mode,
            "npc_details": npc_details,
            "npc_name": npc_name,
            "category": category,
            "voice_id": voice_id,
            "ref_audio": ref_audio,
            "ref_text": ref_text,
            "ref_lang": ref_lang,
            "mix_plan": mix_plan,
            "cache_prefix": cache_prefix,
            "text_hash": text_hash,
            "cache_dir": cache_dir,
            "target_audio": target_audio,
            "hit_file": hit_file,
            "sub_file": sub_file,
            "tts_sentences": tts_sentences,
            "display_sentences": display_sentences,
            "chunk_voices": chunk_voices,
            "para_ends": para_ends,
            "narr_flags": narr_flags,
        }

    def _cleanup_chain_anchors(self, anchors):
        if isinstance(anchors, dict):
            for anc in anchors.values():
                try:
                    p = anc.get("voice_ref")
                    if p:
                        Path(p).unlink(missing_ok=True)
                except Exception:
                    pass

    def synthesize_to_cache(
        self,
        raw_text: str,
        npc_name_or_category="narrator",
        lang: str = "de",
        cancel_event: threading.Event | None = None,
        narrator_mode: bool | None = None,
        narrator_voice: str | None = None,
    ) -> tuple[str, Path | None]:
        """
        Pre-synthesizes a dialogue directly into cache/audio/<hash>.ogg (or .wav) and
        cache/subtitles/<hash>.json without touching audio playback or subtitle callbacks.
        Acquires _synthesis_lock per chunk so live user triggers preempt immediately.
        Returns (status, path) where status is 'cached', 'generated', 'canceled', or 'empty'.
        """
        plan = self.prepare_dialogue_plan(
            raw_text,
            npc_name_or_category=npc_name_or_category,
            lang=lang,
            narrator_mode=narrator_mode,
            narrator_voice=narrator_voice,
            refresh_config=True,
        )
        if not plan:
            return "empty", None
        if plan["hit_file"] is not None:
            return "cached", plan["hit_file"]

        stop_ev = cancel_event or threading.Event()
        sentences = plan["tts_sentences"]
        disp_sentences = plan["display_sentences"]
        chunk_voices = plan["chunk_voices"]
        para_ends = plan["para_ends"]
        narr_flags = plan["narr_flags"]
        first_steps, cont_steps = self._get_diffusion_step_counts()
        single_fast = (not chunk_voices) and len(sentences) <= 1 and len(plan["full_tts_text"]) < 140

        local_levels: dict = {}
        # Skip throwaway per-dialogue chain WAVs during pre-generation: avoids ~950ms CPU voice re-encode
        # per quest and prevents evicting reusable NPC voices from audio.cpp's voice_prompt_cache.
        local_anchors: dict | None = None
        local_settings = (self._get_speed_factor(), self.paragraph_pause_ms / 1000.0)
        audio_parts: list[np.ndarray] = []
        timings: list[dict] = []
        t_offset = 0.0

        try:
            for i, sent in enumerate(sentences):
                if stop_ev.is_set() or self._live_priority_event.is_set():
                    return "canceled", None

                step_count = first_steps if (i == 0 or single_fast) else cont_steps
                if chunk_voices:
                    c_voice_id, c_ref_lang, c_ref_audio, c_ref_text, c_category = chunk_voices[i]
                else:
                    c_voice_id = plan["voice_id"]
                    c_ref_lang = plan["ref_lang"]
                    c_ref_audio = plan["ref_audio"]
                    c_ref_text = plan["ref_text"]
                    c_category = plan["category"]
                is_para_end = bool(para_ends[i]) if i < len(para_ends) else False

                with self._synthesis_lock:
                    if stop_ev.is_set() or self._live_priority_event.is_set():
                        return "canceled", None
                    prev_levels = getattr(self, "_dialogue_levels", None)
                    prev_anchors = getattr(self, "_dialogue_chain_anchors", None)
                    prev_settings = getattr(self, "_speech_settings", None)
                    self._dialogue_levels = local_levels
                    self._dialogue_chain_anchors = local_anchors
                    self._speech_settings = local_settings
                    try:
                        pause_s = self._chunk_pause_sec(sent, is_paragraph_end=is_para_end)
                        chunk = self._synthesize_chunk(
                            sent, c_voice_id, c_ref_lang, c_ref_audio, c_ref_text, lang, c_category,
                            num_step=step_count, is_paragraph_end=is_para_end, continuation=(i > 0 and not single_fast),
                            cancel_event=stop_ev,
                        )
                    finally:
                        self._dialogue_levels = prev_levels
                        self._dialogue_chain_anchors = prev_anchors
                        self._speech_settings = prev_settings

                if stop_ev.is_set() or self._live_priority_event.is_set() or chunk is None:
                    return "canceled", None

                lead_pad_s = 0.0
                if (
                    chunk_voices
                    and i > 0
                    and not (para_ends and para_ends[i - 1])
                    and chunk_voices[i][0] != chunk_voices[i - 1][0]
                ):
                    lead_pad_s = 0.22
                    chunk = np.concatenate([np.zeros(int(lead_pad_s * 24000), dtype=np.asarray(chunk).dtype), chunk])

                total_chunk_s = len(chunk) / 24000.0
                speech_dur_s = max(0.15, total_chunk_s - lead_pad_s - pause_s)
                timings.append({
                    "t": round(t_offset + lead_pad_s, 3),
                    "d": round(speech_dur_s, 3),
                    "text": disp_sentences[i],
                    "narr": bool(narr_flags[i]) if i < len(narr_flags) else False,
                })
                t_offset += total_chunk_s
                audio_parts.append(chunk)

            if stop_ev.is_set() or self._live_priority_event.is_set() or len(audio_parts) != len(sentences):
                return "canceled", None

            full_audio = np.concatenate(audio_parts) if len(audio_parts) > 1 else audio_parts[0]
            _write_audio_cache(plan["target_audio"], full_audio, 24000)
            _write_subtitle_timings(plan["sub_file"], timings)
            return "generated", plan["target_audio"]
        finally:
            self._cleanup_chain_anchors(local_anchors)
            if self.low_vram:
                if getattr(self, "tts_engine", "omnivoice") == "qwen3" and getattr(self, "qwen_backend", None) is not None:
                    try:
                        self.qwen_backend.clear_vram_cache()
                    except Exception:
                        pass
                elif self.device == "cuda" and torch is not None:
                    try:
                        torch.cuda.empty_cache()
                    except Exception:
                        pass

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
        self._emit_subtitle("clear", None)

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
            self._live_priority_event.set()

        try:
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
                    plan = self.prepare_dialogue_plan(
                        raw_text,
                        npc_name_or_category=npc_name_or_category,
                        lang=lang,
                        narrator_mode=narrator_mode,
                        narrator_voice=narrator_voice,
                        output_path=output_path,
                        refresh_config=True,
                    )
                    if not plan:
                        return None

                    use_narrator_mode = plan["use_narrator_mode"]
                    npc_details = plan["npc_details"]
                    npc_name = plan["npc_name"]
                    category = plan["category"]
                    voice_id = plan["voice_id"]
                    ref_audio = plan["ref_audio"]
                    ref_text = plan["ref_text"]
                    ref_lang = plan["ref_lang"]
                    mix_plan = plan["mix_plan"]
                    display_text = plan["display_text"]
                    text = plan["full_tts_text"]
                    cached_audio = plan["target_audio"]
                    hit_file = plan["hit_file"]
                    sub_file = plan["sub_file"]

                    try:
                        rel_ref_audio = "" if self.tts_engine == "piper" else ref_audio.relative_to(self.voices_dir).as_posix()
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

                    plan["cache_dir"].mkdir(parents=True, exist_ok=True)
                    self._dialogue_levels = {}
                    # Only use throwaway chain anchors on high-VRAM CUDA live playback; on CPU/Low-End GPU
                    # re-encoding a temp WAV adds ~950ms on chunk 2 and evicts reusable NPC voice prompts.
                    self._dialogue_chain_anchors = (
                        {} if (self.tts_engine == "qwen3" and self.device == "cuda" and not self.low_vram) else None
                    )
                    self._speech_settings = (self._get_speed_factor(), self.paragraph_pause_ms / 1000.0)

                    # 1. AUDIO CACHE HIT
                    if hit_file is not None:
                        print(f"[{lang.upper()}] [AUDIO CACHE HIT] Playing cached audio instantly for '{npc_name}'...")
                        timings = None
                        if sub_file.exists():
                            try:
                                loaded = json.loads(sub_file.read_text(encoding="utf-8"))
                                if isinstance(loaded, list) and loaded:
                                    timings = loaded
                            except Exception:
                                timings = None
                        total_dur = None
                        try:
                            total_dur = float(sf.info(str(hit_file)).duration)
                        except Exception:
                            total_dur = None
                        if not timings:
                            if total_dur is not None:
                                timings = _estimate_proportional_subtitles(
                                    plan["display_sentences"] or [display_text],
                                    total_dur,
                                    narr_flags=plan["narr_flags"],
                                )
                            else:
                                timings = [{"t": 0.0, "d": max(1.0, len(display_text) / 14.0), "text": display_text}]
                        else:
                            for idx, item in enumerate(timings):
                                if "d" not in item or item["d"] is None:
                                    t_cur = float(item.get("t", 0.0))
                                    if idx + 1 < len(timings):
                                        d_est = float(timings[idx + 1].get("t", t_cur)) - t_cur
                                    elif total_dur is not None:
                                        d_est = total_dur - t_cur
                                    else:
                                        d_est = len(str(item.get("text", ""))) / 14.0
                                    item["d"] = round(max(0.2, d_est), 3)
                        self._emit_subtitle("schedule", timings)
                        self._set_audio_duck(True)
                        self.play_audio(hit_file, wait=wait)
                        return hit_file

                    if use_narrator_mode:
                        print(f"[{lang.upper()}] [NARRATOR MODE] Speaking for '{npc_name}' using narrator voice '{voice_id}'...")
                    else:
                        print(f"[{lang.upper()}] Speaking for '{npc_name}' as {category} using template {voice_id}...")
                    print(f"  Piper voice: {voice_id}" if self.tts_engine == "piper" else f"  Reference audio: {ref_audio.name}")

                    if self._active_stop_event.is_set():
                        return None

                    sentences = plan["tts_sentences"]
                    display_sentences = plan["display_sentences"]
                    chunk_voices = plan["chunk_voices"]
                    para_ends = plan["para_ends"]
                    narr_flags = plan["narr_flags"]

                    # 2. STREAMING OR DIRECT SYNTHESIS
                    if mix_plan and chunk_voices:
                        segments = mix_plan[0]
                        n_narr = sum(1 for _, nr in segments if nr)
                        print(f"  Mixed narration: {len(segments) - n_narr} speech + {n_narr} narrator segment(s) (narrator voice: {mix_plan[1][0]})")
                        self._stream_speech(
                            sentences, voice_id, ref_lang, ref_audio, ref_text, lang, category, cached_audio,
                            wait=wait, chunk_voices=chunk_voices, chunk_paragraph_ends=para_ends,
                            export=bool(output_path), display_sentences=display_sentences,
                            chunk_narr_flags=narr_flags, sub_file=None if output_path else sub_file,
                        )
                        return cached_audio

                    first_steps, _ = self._get_diffusion_step_counts()
                    qwen_can_stream = (
                        self.tts_engine == "qwen3"
                        and self.qwen_backend is not None
                        and getattr(self.qwen_backend, "supports_streaming", False)
                        and not output_path
                    )
                    if len(sentences) <= 1 and len(text) < 140 and not qwen_can_stream:
                        single_text = sentences[0] if sentences else text
                        single_display = display_sentences[0] if display_sentences else display_text
                        pause_s = self._chunk_pause_sec(single_text, is_paragraph_end=False)
                        audio_data = self._synthesize_chunk(
                            single_text, voice_id, ref_lang, ref_audio, ref_text, lang, category, num_step=first_steps
                        )
                        if self._active_stop_event.is_set():
                            return None
                        speech_dur = round(max(0.15, len(audio_data) / 24000.0 - pause_s), 3)
                        single_timing = [{"t": 0.0, "d": speech_dur, "text": single_display}]
                        if not output_path:
                            threading.Thread(
                                target=_write_audio_cache,
                                args=(cached_audio, audio_data, 24000),
                                daemon=True
                            ).start()
                            threading.Thread(
                                target=_write_subtitle_timings,
                                args=(sub_file, single_timing),
                                daemon=True
                            ).start()
                        else:
                            _write_audio_cache(cached_audio, audio_data, 24000)
                        self._emit_subtitle("schedule", single_timing)
                        self._set_audio_duck(True)
                        self.play_memory_audio(audio_data, sample_rate=24000, wait=wait)
                        return cached_audio

                    self._stream_speech(
                        sentences, voice_id, ref_lang, ref_audio, ref_text, lang, category, cached_audio,
                        wait=wait, chunk_paragraph_ends=para_ends, export=bool(output_path),
                        display_sentences=display_sentences, chunk_narr_flags=narr_flags,
                        sub_file=None if output_path else sub_file,
                    )
                    return cached_audio
                finally:
                    self._speech_settings = None
                    self._dialogue_levels = None
                    anchors = getattr(self, "_dialogue_chain_anchors", None)
                    self._dialogue_chain_anchors = None
                    self._cleanup_chain_anchors(anchors)
                    self._is_speaking_event.clear()
                    if wait or self._active_stop_event.is_set():
                        self._set_audio_duck(False)
                        self._emit_subtitle("clear", None)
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
        finally:
            with self._turn_lock:
                if turn is self._pending_turn:
                    self._live_priority_event.clear()

    @staticmethod
    def _write_wav(path, audio, rate):
        _write_audio_cache(Path(path), audio, rate)

    def _stream_qwen_chunk(
        self,
        chunk_idx: int,
        text_chunk: str,
        disp_text: str,
        next_disp: str,
        disp_list: list[str],
        narr_list: list[bool],
        is_narr: bool,
        voice_id: str,
        ref_lang: str,
        ref_audio,
        ref_text: str,
        lang: str,
        category: str,
        pause_s: float,
        lead_pad_s: float,
        audio_queue,
        stop_event: threading.Event,
    ):
        """
        Sub-sentence SSE streaming synthesis & playback for Qwen3-TTS (audio.cpp) across all chunks.
        Streams PCM deltas directly into WarmAudioPlayer with stateful high-shelf EQ (zero clicks),
        K-weighted loudness matching (speech_levels parity), adaptive zero-stutter prebuffering
        (~50-100ms TTFA on GPU; ~2.8-3.2s on CPU instead of 8-15s, and ~1s inter-chunk gap on CPU
        instead of 7-10s), and exact subtitle synchronization via audio_queue.
        Returns (cached_chunk_wav, speech_dur_s) or None on fallback/cancel.
        """
        if not (hasattr(self, "_warm_player") and self._warm_player):
            return None
        if not self._warm_player._active:
            self._warm_player._ensure_current_output_device()
        if not self._warm_player._active:
            return None

        speed = self._speech_settings[0] if self._speech_settings else self._get_speed_factor()
        if abs(float(speed) - 1.0) >= 0.025 or len((text_chunk or "").strip()) < 18:
            return None

        prompt, _ = self._get_voice_prompt_and_duration(voice_id, ref_lang, ref_audio, ref_text)
        base_seed = int(hashlib.md5(f"{voice_id}".encode("utf-8")).hexdigest()[:8], 16) % 100000
        sr = 24000
        est_dur_s = max(1.2, len(text_chunk.strip()) / 14.5)
        is_gpu = getattr(self.qwen_backend, "hw_backend", "cpu") in ("cuda", "vulkan")
        queued_secs_fn = getattr(self._warm_player, "queued_seconds", None)

        try:
            from scipy.signal import sosfilt
            from speech_levels import _k_weighting, _loudness
            sos = self._high_shelf_sos(sample_rate=sr, freq=2400.0, gain_db=2.5)
            zi = np.zeros((1, 2), dtype=np.float64)
            use_eq = True
        except Exception:
            sos = None
            zi = None
            use_eq = False

        raw_deltas: list[np.ndarray] = []
        prebuf_eq: list[np.ndarray] = []
        prebuf_samples = 0
        started = False
        streamed_samples = 0
        stream_gain = 1.0
        prev_delta_at: float | None = None
        ema_rtf: float | None = None
        delta_count = 0
        done_event = threading.Event()
        total_dur_box = [est_dur_s]
        speech_dur_box = [est_dur_s]

        def _apply_gain_and_soft_limit(blk: np.ndarray, gain_lin: float) -> np.ndarray:
            out = (blk * np.float32(gain_lin)).astype(np.float32, copy=False)
            hot = np.abs(out) > 0.85
            if hot.any():
                out = out.copy()
                peaks = out[hot]
                out[hot] = np.sign(peaks) * (0.85 + 0.10 * np.tanh((np.abs(peaks) - 0.85) / 0.10))
            return out

        def _calibrate_gain(buf: np.ndarray) -> tuple[float, float | None, float | None]:
            levels = getattr(self, "_dialogue_levels", None)
            if isinstance(levels, dict) and (ref_lang, voice_id) in levels:
                g_db, lvl = levels[(ref_lang, voice_id)]
                return float(10.0 ** (float(g_db) / 20.0)), float(g_db), float(lvl)
            try:
                power = sosfilt(_k_weighting(sr), buf) ** 2
                hop = max(1, round(0.1 * sr))
                win = min(4 * hop, buf.size)
                if buf.size >= win:
                    sums = np.cumsum(np.r_[0.0, power])
                    blocks = (sums[win::hop] - sums[:-win:hop]) / win
                    active = blocks[blocks > 1e-5]
                    if active.size:
                        active = active[active >= active.mean() * 0.1]
                        lvl = _loudness(active.mean())
                        gain_db = float(np.clip(-21.0 - lvl, -6.0, 4.5))
                        return float(10.0 ** (gain_db / 20.0)), gain_db, lvl
            except Exception:
                pass
            return 1.35, 2.6, -23.6

        def _flush_prebuffer(is_complete: bool = False):
            nonlocal started, streamed_samples, stream_gain
            if not prebuf_eq:
                return
            buf = np.concatenate(prebuf_eq) if len(prebuf_eq) > 1 else prebuf_eq[0]
            prebuf_eq.clear()

            # Trim leading dead silence before first speech attack
            act = np.flatnonzero(np.abs(buf) > 0.005)
            if act.size > 0:
                s0 = max(0, int(act[0]) - int(0.035 * sr))
                buf = buf[s0:]
            if is_complete and act.size > 0:
                act2 = np.flatnonzero(np.abs(buf) > 0.005)
                if act2.size > 0:
                    e1 = min(buf.size, int(act2[-1]) + int(0.110 * sr))
                    buf = buf[:e1]
            if buf.size == 0:
                return

            stream_gain, g_db, lvl = _calibrate_gain(buf)
            if isinstance(getattr(self, "_dialogue_levels", None), dict) and g_db is not None and lvl is not None:
                self._dialogue_levels.setdefault((ref_lang, voice_id), (g_db, lvl))

            blk = _apply_gain_and_soft_limit(buf, stream_gain)
            fade_n = min(int(0.003 * sr), blk.size // 4)
            if fade_n > 1:
                blk = blk.copy()
                blk[:fade_n] *= np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
            if is_complete and fade_n > 1:
                blk[-fade_n:] *= np.linspace(1.0, 0.0, fade_n, dtype=np.float32)

            if lead_pad_s > 0.0:
                blk = np.concatenate([np.zeros(int(lead_pad_s * sr), dtype=np.float32), blk])

            ahead_s = float(queued_secs_fn()) if callable(queued_secs_fn) else 0.0
            vol_scale = self._get_volume_scale()
            if chunk_idx == 0:
                self._set_audio_duck(True)
            play_started_at = time.monotonic() + ahead_s
            self._warm_player.play(blk, vol_scale=vol_scale)
            streamed_samples += blk.size
            started = True
            if is_complete:
                speech_dur_box[0] = max(0.15, (blk.size / float(sr)) - lead_pad_s)
            audio_queue.put((
                "__stream_sub__",
                play_started_at,
                done_event,
                total_dur_box,
                chunk_idx,
                disp_text,
                next_disp,
                speech_dur_box,
                is_narr,
                lead_pad_s,
            ))
            if chunk_idx == 0:
                print("  First sentence streaming live.")

        try:
            for raw_delta in self.qwen_backend.synthesize_stream(
                text=text_chunk,
                voice_handle=prompt,
                lang=lang,
                seed=base_seed,
                cancel_event=stop_event,
            ):
                if stop_event.is_set():
                    self._warm_player.stop()
                    return None
                raw_deltas.append(raw_delta)
                delta_count += 1
                now = time.monotonic()
                delta_s = raw_delta.size / float(sr)
                if prev_delta_at is not None and delta_s >= 0.25:
                    inst_rtf = max(0.1, (now - prev_delta_at) / delta_s)
                    ema_rtf = inst_rtf if ema_rtf is None else (0.55 * inst_rtf + 0.45 * ema_rtf)
                prev_delta_at = now

                if use_eq:
                    eq_blk, zi = sosfilt(sos, raw_delta, zi=zi)
                    eq_blk = eq_blk.astype(np.float32)
                else:
                    eq_blk = raw_delta

                if not started:
                    prebuf_eq.append(eq_blk)
                    prebuf_samples += eq_blk.size
                    buf_s = prebuf_samples / float(sr)
                    if is_gpu:
                        if buf_s >= 0.24:
                            _flush_prebuffer(is_complete=False)
                    else:
                        # Measure steady-state incremental RTF (deltas >= 0.25s) so slow CPUs
                        # auto-buffer without stuttering while fast CPUs flush around ~2.8-3.1s.
                        if delta_count >= 3 and buf_s >= 0.50:
                            eff_rtf = max(1.0, (ema_rtf if ema_rtf is not None else 1.25) + 0.06)
                            rem_est = max(0.0, est_dur_s - buf_s)
                            ahead_s = float(queued_secs_fn()) if callable(queued_secs_fn) else 0.0
                            need_buf = min(
                                est_dur_s * 0.78,
                                max(0.55, rem_est * max(0.0, eff_rtf - 1.0) + 0.35 - ahead_s),
                            )
                            if buf_s >= need_buf:
                                _flush_prebuffer(is_complete=False)
                else:
                    blk = _apply_gain_and_soft_limit(eq_blk, stream_gain)
                    self._warm_player.play(blk, vol_scale=self._get_volume_scale())
                    streamed_samples += blk.size
                    self._refresh_playback_gain()
        except Exception as e:
            if not started:
                print(f"[Qwen3-TTS] Streaming fallback to offline synthesis ({e})")
                return None
            print(f"[Qwen3-TTS] Stream interrupted: {e}")
        finally:
            if started:
                # Append anti-click tail ramp + inter-sentence/paragraph pause before signaling completion
                if not stop_event.is_set() and raw_deltas:
                    tail_val = float(raw_deltas[-1][-1]) * stream_gain if raw_deltas[-1].size else 0.0
                    tail_val = max(-0.95, min(0.95, tail_val))
                    ramp_n = int(0.004 * sr)
                    tail_parts = []
                    if abs(tail_val) > 1e-4:
                        tail_parts.append(np.linspace(tail_val, 0.0, ramp_n, dtype=np.float32))
                    if pause_s > 0.0:
                        tail_parts.append(np.zeros(max(0, int(pause_s * sr)), dtype=np.float32))
                    if tail_parts:
                        tail_blk = np.concatenate(tail_parts) if len(tail_parts) > 1 else tail_parts[0]
                        self._warm_player.play(tail_blk, vol_scale=self._get_volume_scale())
                        streamed_samples += tail_blk.size
                total_dur_box[0] = streamed_samples / float(sr)
                done_event.set()

        if stop_event.is_set() or not raw_deltas:
            return None

        if not started:
            _flush_prebuffer(is_complete=True)
            if started:
                if pause_s > 0.0:
                    self._warm_player.play(np.zeros(max(0, int(pause_s * sr)), dtype=np.float32), vol_scale=self._get_volume_scale())
                    streamed_samples += int(pause_s * sr)
                total_dur_box[0] = streamed_samples / float(sr)
                done_event.set()
        if not started:
            return None

        # Build clean, identically leveled waveform for disk cache (.ogg) & exact timing sidecar
        full_raw = np.concatenate(raw_deltas) if len(raw_deltas) > 1 else raw_deltas[0]
        trimmed = self._trim_raw_chunk(full_raw, sample_rate=sr)
        if (speed >= 0.95 and category not in ("ent", "dead")
                and not re.search(r"\.\.\.|…|[—–]", text_chunk)):
            trimmed = self._shorten_internal_pauses(trimmed)
        cached_chunk = self._clean_generated_chunk(
            trimmed, sample_rate=sr, pretrimmed=True, pause_s=pause_s,
            voice=(ref_lang, voice_id), append_pause=True,
        )
        if lead_pad_s > 0.0:
            cached_chunk = np.concatenate([np.zeros(int(lead_pad_s * sr), dtype=cached_chunk.dtype), cached_chunk])
        speech_dur_s = max(0.15, (cached_chunk.size / float(sr)) - lead_pad_s - pause_s)
        return cached_chunk, speech_dur_s

    def _stream_speech(
        self,
        sentences,
        voice_id,
        ref_lang,
        ref_audio,
        ref_text,
        lang,
        category,
        final_cached_wav,
        wait: bool = False,
        chunk_voices=None,
        chunk_paragraph_ends=None,
        export=False,
        display_sentences=None,
        chunk_narr_flags=None,
        sub_file: Path | None = None,
    ):
        """Generates and plays sentences sequentially with zero wait-time between chunks and instant cancellation support.
        Optional chunk_voices: per-sentence (voice_id, ref_lang, ref_audio, ref_text, category) tuples for mixed narration."""
        import queue

        audio_queue = queue.Queue()
        synthesis_done = threading.Event()
        all_chunks = []
        chunk_timings_meta: list[tuple[float, float, str, bool]] = []
        disp_list = display_sentences if (display_sentences and len(display_sentences) == len(sentences)) else list(sentences)
        narr_list = [bool(chunk_narr_flags[i]) if (chunk_narr_flags and i < len(chunk_narr_flags)) else False for i in range(len(sentences))]

        stop_event = self._active_stop_event

        def player_thread():
            import time

            while not stop_event.is_set():
                try:
                    item = audio_queue.get(timeout=0.1)
                except queue.Empty:
                    if synthesis_done.is_set():
                        break
                    continue

                if stop_event.is_set():
                    audio_queue.task_done()
                    break

                # Synchronization & subtitle sentinel for chunks streamed directly into WarmAudioPlayer
                if isinstance(item[0], str) and item[0] == "__stream_sub__":
                    (
                        _,
                        start_mono,
                        done_ev,
                        total_dur_box,
                        s_idx,
                        disp_text,
                        next_disp,
                        speech_dur_box,
                        is_narr,
                        lead_pad_s,
                    ) = item
                    while time.monotonic() < start_mono:
                        self._refresh_playback_gain()
                        if stop_event.is_set():
                            if hasattr(self, "_warm_player") and self._warm_player:
                                self._warm_player.stop()
                            break
                        time.sleep(0.015)
                    if not stop_event.is_set():
                        self._emit_subtitle("stream_sentence", {
                            "index": s_idx,
                            "text": disp_text,
                            "d": round(float(speech_dur_box[0]), 3),
                            "lead_pad": round(float(lead_pad_s), 3),
                            "next_text": next_disp,
                            "all_sentences": disp_list,
                            "narr": is_narr,
                            "all_narr": narr_list,
                        })
                        while not stop_event.is_set():
                            self._refresh_playback_gain()
                            if done_ev.is_set() and time.monotonic() >= (start_mono + float(total_dur_box[0])):
                                break
                            time.sleep(0.015)
                        if stop_event.is_set() and hasattr(self, "_warm_player") and self._warm_player:
                            self._warm_player.stop()
                    audio_queue.task_done()
                    continue

                chunk, s_idx, disp_text, next_disp, speech_dur, is_narr, lead_pad_s = item
                vol_scale = self._get_volume_scale()

                # 1. Warm persistent stream fast path (0ms latency, zero gap between sentences, auto device switch)
                if hasattr(self, "_warm_player") and self._warm_player:
                    if not self._warm_player._active:
                        self._warm_player._ensure_current_output_device()
                    if self._warm_player._active:
                        self._warm_player.play(chunk, vol_scale=vol_scale)
                        self._emit_subtitle("stream_sentence", {
                            "index": s_idx,
                            "text": disp_text,
                            "d": round(speech_dur, 3),
                            "lead_pad": round(lead_pad_s, 3),
                            "next_text": next_disp,
                            "all_sentences": disp_list,
                            "narr": is_narr,
                            "all_narr": narr_list,
                        })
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

                self._emit_subtitle("stream_sentence", {
                    "index": s_idx,
                    "text": disp_text,
                    "d": round(speech_dur, 3),
                    "lead_pad": round(lead_pad_s, 3),
                    "next_text": next_disp,
                    "all_sentences": disp_list,
                    "narr": is_narr,
                    "all_narr": narr_list,
                })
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
                pause_s = self._chunk_pause_sec(sent, is_paragraph_end=is_para_end)
                next_disp = disp_list[i + 1] if (i + 1) < len(disp_list) else ""

                lead_pad_s = 0.0
                if (
                    chunk_voices
                    and i > 0
                    and not (chunk_paragraph_ends and chunk_paragraph_ends[i - 1])
                    and chunk_voices[i][0] != chunk_voices[i - 1][0]
                ):
                    lead_pad_s = 0.22

                # Sub-sentence SSE streaming for all chunks on Qwen3-TTS (audio.cpp):
                # cuts TTFA by 3x-25x and eliminates 7-10s offline inter-sentence walls on CPU!
                if (
                    not export
                    and self.tts_engine == "qwen3"
                    and self.qwen_backend is not None
                    and getattr(self.qwen_backend, "supports_streaming", False)
                ):
                    streamed = self._stream_qwen_chunk(
                        chunk_idx=i,
                        text_chunk=sent,
                        disp_text=disp_list[i],
                        next_disp=next_disp,
                        disp_list=disp_list,
                        narr_list=narr_list,
                        is_narr=narr_list[i],
                        voice_id=c_voice_id,
                        ref_lang=c_ref_lang,
                        ref_audio=c_ref_audio,
                        ref_text=c_ref_text,
                        lang=lang,
                        category=c_category,
                        pause_s=pause_s,
                        lead_pad_s=lead_pad_s,
                        audio_queue=audio_queue,
                        stop_event=self._active_stop_event,
                    )
                    if self._active_stop_event.is_set():
                        print("  [LOTRO-TTS] Synthesis canceled during streaming.")
                        break
                    if streamed is not None:
                        cached_c, speech_dur = streamed
                        all_chunks.append(cached_c)
                        chunk_timings_meta.append((lead_pad_s, speech_dur, disp_list[i], narr_list[i]))
                        continue

                chunk = self._synthesize_chunk(
                    sent, c_voice_id, c_ref_lang, c_ref_audio, c_ref_text, lang, c_category,
                    num_step=step_count, is_paragraph_end=is_para_end, continuation=i > 0,
                )
                # Short natural pause whenever the speaker switches between NPC and narrator
                if lead_pad_s > 0.0 and chunk is not None:
                    chunk = np.concatenate([np.zeros(int(lead_pad_s * 24000), dtype=np.asarray(chunk).dtype), chunk])
                if self._active_stop_event.is_set():
                    print("  [LOTRO-TTS] Synthesis canceled after chunk.")
                    break

                total_chunk_s = len(chunk) / 24000.0
                speech_dur = max(0.15, total_chunk_s - lead_pad_s - pause_s)
                all_chunks.append(chunk)
                chunk_timings_meta.append((lead_pad_s, speech_dur, disp_list[i], narr_list[i]))
                if i == 0:
                    self._set_audio_duck(True)
                    print("  First sentence ready for playback.")
                audio_queue.put((chunk, i, disp_list[i], next_disp, speech_dur, narr_list[i], lead_pad_s))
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
                _write_audio_cache(final_cached_wav, full_audio, 24000)
                return
            threading.Thread(
                target=_write_audio_cache,
                args=(final_cached_wav, full_audio, 24000),
                daemon=True
            ).start()
            if sub_file is not None:
                timings = []
                t_offset = 0.0
                for c_wav, (lead_s, sp_dur, d_txt, is_n) in zip(all_chunks, chunk_timings_meta):
                    timings.append({
                        "t": round(t_offset + lead_s, 3),
                        "d": round(sp_dur, 3),
                        "text": d_txt,
                        "narr": is_n,
                    })
                    t_offset += len(c_wav) / 24000.0
                threading.Thread(
                    target=_write_subtitle_timings,
                    args=(sub_file, timings),
                    daemon=True,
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

        # 1. Warm persistent stream fast path (0ms start delay + auto device switch)
        if hasattr(self, "_warm_player") and self._warm_player:
            if not self._warm_player._active:
                self._warm_player._ensure_current_output_device()
            if self._warm_player._active:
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
    parser.add_argument("--tts-engine", type=str, choices=["omnivoice", "qwen3", "piper"], default="omnivoice", help="TTS engine: piper (CPU narrator), omnivoice (quality) or qwen3 (fast GGUF)")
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
