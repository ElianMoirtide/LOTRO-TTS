#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LOTRO-TTS offline audio generation for zones and quest packs
================================================================================
Pre-synthesizes quest dialogues directly from `data/lotro.db` (no quests.xml or
GitHub downloads required) into LOTRO-TTS's native `cache/audio/<md5>.ogg` (Opus,
with automatic WAV fallback) and exact sentence timing sidecars `cache/subtitles/<md5>.json`.

Key features:
- 100% cache-key parity with live playback via LotroSpeaker.prepare_dialogue_plan()
  (supports OmniVoice, Qwen3-TTS 0.6B/1.7B, Mixed Narration, speech_speed, paragraph_pause_ms).
- Multi-alt optimization:
  - Dialogues without character placeholders (~72%) are synthesized once and shared across all alts.
  - Dialogues with placeholders (${PLAYER}, ${RACE}, ${CLASS}) cache individual pre-pause
    sentence clips in `cache/sentence_chunks/`, so extra alts only synthesize changed sentences.
- Direct SQLite zone/category/pack queries localized in EN/DE/FR/ES with JSON output for GUI.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import soundfile as sf

SCRIPTS_DIR = Path(__file__).resolve().parent
BASE_DIR = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

# Prevent unexpected HuggingFace hub re-downloads when OmniVoice is already cached locally
if "--online" not in sys.argv:
    _hf_cached = Path.home() / ".cache" / "huggingface" / "hub" / "models--k2-fsa--OmniVoice"
    if _hf_cached.exists():
        os.environ.setdefault("HF_HUB_OFFLINE", "1")

from screen_reader import LotroScreenReader, PlayerInfo
from tts_speaker import (
    LotroSpeaker,
    normalize_engine,
    OPUS_CACHE_SUPPORTED,
    _ref_file_fingerprint,
    _write_audio_cache,
    _write_subtitle_timings,
    cleanup_cache,
    get_cache_stats,
)


def load_config(base_dir: Path) -> dict:
    cfg_path = base_dir / "config.json"
    if cfg_path.exists():
        try:
            return json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _lang_col(prefix: str, lang: str) -> str:
    l = (lang or "en").lower().strip()
    if l in ("en", "de", "fr", "es"):
        return f"{prefix}_{l}"
    return f"{prefix}_en"


def parse_character_spec(spec: str) -> PlayerInfo:
    parts = [p.strip() for p in spec.split(":")]
    if len(parts) < 1 or not parts[0]:
        raise ValueError(f"Invalid character spec '{spec}'. Expected 'Name:Race:Gender:Class'.")
    name = parts[0]
    race = parts[1] if len(parts) > 1 else ""
    gender_raw = (parts[2] if len(parts) > 2 else "").upper()
    gender = "F" if gender_raw.startswith("F") else ("M" if gender_raw.startswith("M") else "")
    player_class = parts[3] if len(parts) > 3 else ""
    return PlayerInfo(name=name, race=race, gender=gender, player_class=player_class)


def load_characters(args, base_dir: Path, cfg: Optional[dict] = None) -> List[Tuple[str, PlayerInfo]]:
    profiles: List[Tuple[str, PlayerInfo]] = []

    if args.characters:
        for spec in args.characters:
            if not spec or not spec.strip():
                continue
            p = parse_character_spec(spec)
            profiles.append((p.name, p))
    elif args.characters_file:
        cfg_file = Path(args.characters_file)
        if cfg_file.exists():
            raw = json.loads(cfg_file.read_text(encoding="utf-8"))
            for item in raw:
                p = PlayerInfo(
                    name=str(item.get("name", "")).strip(),
                    race=str(item.get("race", "")).strip(),
                    gender=("F" if str(item.get("gender", "M")).strip().upper().startswith("F") else "M"),
                    player_class=str(item.get("class", item.get("player_class", ""))).strip(),
                )
                if p.name:
                    profiles.append((p.name, p))
    else:
        default_chars = base_dir / "characters.json"
        if default_chars.exists():
            try:
                raw = json.loads(default_chars.read_text(encoding="utf-8"))
                for item in raw:
                    p = PlayerInfo(
                        name=str(item.get("name", "")).strip(),
                        race=str(item.get("race", "")).strip(),
                        gender=("F" if str(item.get("gender", "M")).strip().upper().startswith("F") else "M"),
                        player_class=str(item.get("class", item.get("player_class", ""))).strip(),
                    )
                    if p.name:
                        profiles.append((p.name, p))
            except Exception:
                pass
        if not profiles and isinstance(cfg, dict):
            fb_name = str(cfg.get("player_name") or "").strip()
            fb_race = str(cfg.get("player_race") or "").strip()
            fb_gender_raw = str(cfg.get("player_gender") or "").strip().upper()
            fb_gender = "F" if fb_gender_raw.startswith("F") else ("M" if fb_gender_raw.startswith("M") else "")
            fb_class = str(cfg.get("player_class") or "").strip()
            if fb_name or fb_race or fb_class:
                profiles.append((fb_name or "fallback", PlayerInfo(name=fb_name, race=fb_race, gender=fb_gender, player_class=fb_class)))

    # Only include generic 'friend' fallback when explicitly requested OR when no character was provided
    if args.include_default_friend or not profiles:
        profiles.append(("default(friend)", PlayerInfo()))

    return profiles


def create_lightweight_speaker(
    base_dir: Path,
    db_path: Path,
    lang: str,
    speed: int,
    paragraph_pause_ms: int,
    narrator_mode: bool,
    narrator_voice: str,
    tts_engine: str,
    qwen_backend: str,
    qwen_model: str,
    device: str = "auto",
) -> LotroSpeaker:
    """Initializes LotroSpeaker metadata, voice indexes, and cache-key logic without loading any ML model."""
    sp = LotroSpeaker.__new__(LotroSpeaker)
    sp.base_dir = base_dir
    sp.tts_engine = normalize_engine(tts_engine)
    sp.qwen_backend_choice = (qwen_backend or "audiocpp").strip().lower()
    sp.qwen_model_size = "1.7b" if "1.7" in str(qwen_model or "") else "0.6b"
    sp.qwen_backend = None
    sp.model = None
    sp.voices_dir = base_dir / "data" / "voices"
    sp.db_path = db_path
    sp.narrator_mode = bool(narrator_mode)
    sp.narrator_voice = str(narrator_voice or "man_male_1").strip()
    sp.mixed_narration = True
    sp.volume = 80
    sp.speed = max(50, min(200, int(speed)))
    sp.paragraph_pause_ms = max(0, min(3000, int(paragraph_pause_ms)))
    sp.active_lang = lang
    sp._cached_vol_scale = 0.8
    sp._cached_speed_factor = float(sp.speed) / 100.0
    sp._config_vol_mtime = None
    sp._db_local = threading.local()
    req_dev = "cpu" if sp.tts_engine == "piper" else (device or "auto").strip().lower()
    sp.device = "cpu" if req_dev == "cpu" else ("vulkan" if req_dev == "vulkan" else "cuda")
    sp.low_vram = req_dev in ("low-gpu", "low_gpu", "low-vram", "low_vram", "low-end", "low_end")
    sp.emit_duck_events = False
    sp.emit_voice_meta = False
    sp._duck_active = False
    sp._duck_lock = threading.Lock()
    sp._synthesis_lock = threading.Lock()
    sp._live_priority_event = threading.Event()
    sp._active_stop_event = threading.Event()
    sp._turn_lock = threading.Lock()
    sp._speech_settings = None
    sp.subtitle_callback = None
    sp.pronunciation_path = base_dir / "data" / "pronunciation.json"
    sp.pronunciation_custom_path = base_dir / "data" / "pronunciation_custom.json"
    sp._pronunciation_lock = threading.Lock()
    sp._pronunciation_mtimes = None
    sp._pronunciation_compiled = {}
    sp.indices = {}
    sp.by_voice_id = {}
    sp.by_npc_name = {}
    from tts_speaker import _norm_npc_key

    for l in ("de", "en", "fr"):
        idx_file = sp.voices_dir / l / "voice_index.json"
        if idx_file.exists():
            items = json.loads(idx_file.read_text(encoding="utf-8"))
            for it in items:
                if isinstance(it.get("audio_file"), str):
                    it["audio_file"] = it["audio_file"].replace("\\", "/")
            sp.indices[l] = items
            sp.by_voice_id[l] = {it["voice_id"]: it for it in items}
            name_map = {}
            for it in items:
                for nname in ([it.get("npc_name")] + list(it.get("verified_npc_names", []))):
                    if nname:
                        k = _norm_npc_key(nname)
                        if k and k not in name_map:
                            name_map[k] = it
            sp.by_npc_name[l] = name_map
        else:
            sp.indices[l] = []
            sp.by_voice_id[l] = {}
            sp.by_npc_name[l] = {}
    sp.custom_races_path = base_dir / "src" / "npc" / "npc_races_custom.json"
    sp._custom_races_mtime = 0
    sp._custom_races_cache = {}
    return sp


def query_zones_and_packs(
    db_path: Path,
    lang: str,
    text_types: List[str],
    zone_filter: Optional[str] = None,
    cat_filter: Optional[set] = None,
    pack_filter: Optional[str] = None,
) -> dict:
    """Queries zones (Quest categories) and Quest Packs directly from data/lotro.db."""
    conn = sqlite3.connect(str(db_path))
    try:
        cat_col = _lang_col("category_name", lang)
        reg_col = _lang_col("region_name", lang)
        pack_name_col = "name_de" if (lang or "en").lower().startswith("de") else "name_en"
        placeholders = ",".join("?" for _ in text_types)

        zone_rows = conn.execute(
            f"""
            SELECT
                q.category_id,
                COALESCE(NULLIF(q.{cat_col}, ''), q.category_name_en, 'Category ' || q.category_id) AS zone_name,
                COALESCE(NULLIF(q.category_name_en, ''), 'Category ' || q.category_id) AS zone_name_en,
                COALESCE(NULLIF(q.{reg_col}, ''), q.region_name_en, '') AS region_name,
                COALESCE(q.pack_id, '') AS pack_id,
                COUNT(DISTINCT q.id) AS quest_count,
                COUNT(qt.id) AS line_count,
                MIN(CASE WHEN q.level > 0 THEN q.level END) AS min_lvl,
                MAX(CASE WHEN q.level > 0 THEN q.level END) AS max_lvl
            FROM Quests q
            JOIN Quest_Texts qt ON qt.quest_id = q.id
            WHERE qt.text_type IN ({placeholders})
            GROUP BY q.category_id
            ORDER BY line_count DESC, zone_name ASC
            """,
            text_types,
        ).fetchall()

        zones = []
        for cid, zname, zname_en, rname, pid, qcnt, lcnt, min_l, max_l in zone_rows:
            cid_str = str(cid)
            if cat_filter and cid_str not in cat_filter:
                continue
            if pack_filter and pack_filter.lower() != (pid or "").lower():
                continue
            if zone_filter:
                zf = zone_filter.lower()
                if zf not in (zname or "").lower() and zf not in (zname_en or "").lower() and zf not in (rname or "").lower():
                    continue
            zones.append(
                {
                    "category_id": int(cid),
                    "zone_name": zname or f"Category {cid}",
                    "zone_name_en": zname_en or f"Category {cid}",
                    "region_name": rname or "",
                    "pack_id": pid or "",
                    "quests": int(qcnt),
                    "lines": int(lcnt),
                    "min_level": int(min_l) if min_l is not None else None,
                    "max_level": int(max_l) if max_l is not None else None,
                }
            )

        pack_rows = conn.execute(
            f"""
            SELECT
                p.pack_id,
                COALESCE(NULLIF(p.{pack_name_col}, ''), p.name_en, p.pack_id) AS pack_name,
                COALESCE(p.level_range, '') AS level_range,
                COUNT(DISTINCT q.id) AS quest_count,
                COUNT(qt.id) AS line_count
            FROM Packs p
            LEFT JOIN Quests q ON q.pack_id = p.pack_id
            LEFT JOIN Quest_Texts qt ON qt.quest_id = q.id AND qt.text_type IN ({placeholders})
            GROUP BY p.pack_id
            ORDER BY p.sort_order ASC, p.pack_id ASC
            """,
            text_types,
        ).fetchall()

        packs = []
        for pid, pname, lrange, qcnt, lcnt in pack_rows:
            if not lcnt:
                continue
            packs.append(
                {
                    "pack_id": pid,
                    "name": pname,
                    "level_range": lrange,
                    "quests": int(qcnt),
                    "lines": int(lcnt),
                }
            )

        return {"zones": zones, "packs": packs}
    finally:
        conn.close()


def fetch_zone_rows(
    db_path: Path,
    lang: str,
    text_types: List[str],
    zone_filter: Optional[str] = None,
    cat_filter: Optional[set] = None,
    pack_filter: Optional[str] = None,
    min_level: Optional[int] = None,
    max_level: Optional[int] = None,
) -> List[Tuple[int, str, str, str, Optional[int], str]]:
    """Fetches matching (quest_id, title, text_type, zone_name, npc_id, raw_text) rows directly from lotro.db."""
    conn = sqlite3.connect(str(db_path))
    try:
        text_col = _lang_col("text", lang)
        title_col = _lang_col("title", lang)
        cat_col = _lang_col("category_name", lang)
        placeholders = ",".join("?" for _ in text_types)

        where_clauses = [f"qt.text_type IN ({placeholders})"]
        params: list = list(text_types)

        if cat_filter:
            c_ints = [int(c) for c in cat_filter if str(c).isdigit()]
            if not c_ints:
                return []
            c_ph = ",".join("?" for _ in c_ints)
            where_clauses.append(f"q.category_id IN ({c_ph})")
            params.extend(c_ints)

        if pack_filter:
            where_clauses.append("LOWER(q.pack_id) = LOWER(?)")
            params.append(pack_filter.strip())

        if zone_filter:
            zf = f"%{zone_filter.strip()}%"
            where_clauses.append(
                "(q.category_name_en LIKE ? OR q.category_name_de LIKE ? "
                "OR q.category_name_fr LIKE ? OR q.category_name_es LIKE ? "
                "OR q.region_name_en LIKE ? OR q.region_name_de LIKE ?)"
            )
            params.extend([zf, zf, zf, zf, zf, zf])

        if min_level is not None:
            where_clauses.append("q.level >= ?")
            params.append(int(min_level))
        if max_level is not None:
            where_clauses.append("q.level <= ?")
            params.append(int(max_level))

        sql = f"""
            SELECT
                qt.quest_id,
                COALESCE(NULLIF(q.{title_col}, ''), q.title_en, 'Quest ' || qt.quest_id) AS q_title,
                qt.text_type,
                COALESCE(NULLIF(q.{cat_col}, ''), q.category_name_en, 'Category ' || q.category_id) AS z_name,
                qt.npc_id,
                COALESCE(NULLIF(qt.{text_col}, ''), qt.text_en) AS raw_text
            FROM Quest_Texts qt
            JOIN Quests q ON q.id = qt.quest_id
            WHERE {' AND '.join(where_clauses)}
            ORDER BY qt.quest_id ASC, qt.order_index ASC
        """
        rows = conn.execute(sql, params).fetchall()
        selected = []
        for qid, qtitle, ttype, zname, npc_id, raw_text in rows:
            if raw_text and raw_text.strip():
                selected.append((int(qid), str(qtitle or ""), str(ttype), str(zname or ""), npc_id, raw_text.strip()))
        return selected
    finally:
        conn.close()


def compute_sentence_cache_key(
    cache_prefix: str,
    voice_id: str,
    ref_audio: Path,
    ref_text: str,
    lang: str,
    speed: int,
    step_count: int,
    continuation: bool,
    chunk_text: str,
) -> str:
    speed_tag = f"_spd{speed}" if speed != 100 else ""
    ref_sig = _ref_file_fingerprint(ref_audio)
    ref_text_hash = hashlib.md5((ref_text or "").encode("utf-8")).hexdigest()[:8]
    cont_tag = "_c1" if continuation else "_c0"
    digest = hashlib.md5(
        f"{cache_prefix}_{voice_id}_{ref_audio.name}_{ref_sig}_{ref_text_hash}_{lang}{speed_tag}_step{step_count}{cont_tag}_{chunk_text}".encode("utf-8")
    ).hexdigest()
    return f"{cache_prefix}_{digest}"


def _emit_gui_progress(enabled: bool, payload: dict):
    if enabled:
        print(f"[PREGEN_PROGRESS]{json.dumps(payload, ensure_ascii=False)}", flush=True)


def _start_cancel_listener(cancel_event: threading.Event):
    def _loop():
        try:
            for raw in sys.stdin:
                cmd = (raw or "").strip().upper()
                if cmd in ("CANCEL", "STOP", "QUIT", "EXIT"):
                    cancel_event.set()
                    return
        except Exception:
            pass
        cancel_event.set()

    threading.Thread(target=_loop, daemon=True).start()


def main():
    cfg = load_config(BASE_DIR)

    parser = argparse.ArgumentParser(description="Pre-generate LOTRO-TTS zone audio (OGG/Opus) & karaoke subtitles.")
    parser.add_argument("--list-zones", action="store_true", help="List available zones/categories and quest packs from lotro.db.")
    parser.add_argument("--cache-stats", action="store_true", help="Print current vs outdated audio/subtitle cache size.")
    parser.add_argument("--clean-cache", type=str, choices=["outdated", "all"], default=None, help="Clean outdated or all generated cache files.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output for --list-zones, --dry-run, or cache commands.")
    parser.add_argument("--db", type=str, default=None, help="Optional override path to lotro.db.")
    parser.add_argument("--zone", type=str, default=None, help="Substring match on localized/English zone or region name.")
    parser.add_argument("--category", nargs="+", default=None, help="One or more numeric QuestCategory IDs (e.g. --category 28 19).")
    parser.add_argument("--pack", type=str, default=None, help="Quest Pack ID from lotro.db (e.g. 01_eriador_soa).")
    parser.add_argument("--min-level", type=int, default=None, help="Minimum quest level.")
    parser.add_argument("--max-level", type=int, default=None, help="Maximum quest level.")
    parser.add_argument("--text-types", type=str, default="bestower,dialog", help="Comma-separated Quest_Texts types (default: bestower,dialog).")
    parser.add_argument("--characters", nargs="*", default=None, help="Character specs as 'Name:Race:Gender:Class', e.g. 'Thorin:Dwarf:M:Guardian'.")
    parser.add_argument("--characters-file", type=str, default=None, help="JSON file of characters (optional).")
    parser.add_argument("--include-default-friend", action="store_true", default=False, help="Also render generic 'friend' fallback when characters are specified.")
    parser.add_argument("--lang", type=str, default=cfg.get("tts_lang", "en"), help="TTS language code (default from config.json).")
    parser.add_argument("--speed", type=int, default=int(cfg.get("speech_speed", 100)), help="Speech speed percentage (default from config.json).")
    parser.add_argument("--paragraph-pause-ms", type=int, default=int(cfg.get("paragraph_pause_ms", 550)), help="Paragraph pause in ms (default from config.json).")
    parser.add_argument("--narrator-mode", action="store_true", default=bool(cfg.get("narrator_mode", False)), help="Use narrator_voice for all dialogues.")
    parser.add_argument("--narrator-voice", type=str, default=cfg.get("narrator_voice", "man_male_1"), help="Narrator voice ID.")
    parser.add_argument("--tts-engine", type=str, choices=["omnivoice", "qwen3", "piper"], default=str(cfg.get("tts_engine", "omnivoice")).lower().strip(), help="TTS engine.")
    parser.add_argument("--qwen-backend", type=str, choices=["auto", "audiocpp", "pytorch"], default="audiocpp", help="Qwen3 backend.")
    parser.add_argument("--qwen-model", type=str, choices=["0.6b", "1.7b"], default=str(cfg.get("qwen_model", "0.6b")).lower().strip(), help="Qwen3 model size.")
    parser.add_argument("--device", type=str, default=str(cfg.get("compute_mode", "auto")).lower().strip(), help="Compute device: auto, cuda, low-gpu, vulkan, or cpu.")
    parser.add_argument("--online", action="store_true", help="Allow HuggingFace Hub online checks.")
    parser.add_argument("--dry-run", action="store_true", help="Analyze cache hits and sentence reuse without running synthesis.")
    parser.add_argument("--gui-progress", action="store_true", help="Emit [PREGEN_PROGRESS] JSON events and listen for stdin CANCEL.")
    parser.add_argument("--limit", type=int, default=None, help="Max dialogue jobs to process.")
    args = parser.parse_args()

    if args.clean_cache:
        res = cleanup_cache(BASE_DIR, mode=args.clean_cache)
        res["stats"] = get_cache_stats(BASE_DIR)
        if args.json:
            print(json.dumps(res, ensure_ascii=False))
        else:
            print(
                f"Cleaned {res['removed_files']} file(s) ({res['removed_mb']:.1f} MB freed, mode={args.clean_cache}). "
                f"Remaining cache: {res['stats']['total_mb']:.1f} MB."
            )
        return

    if args.cache_stats:
        st = get_cache_stats(BASE_DIR)
        if args.json:
            print(json.dumps(st, ensure_ascii=False))
        else:
            print(
                f"Cache: {st['total_mb']:.1f} MB ({st['audio_files']} audio, {st['chunk_files']} chunks, "
                f"{st['subtitle_files']} subtitles, {st['prompt_files']} prompts) | "
                f"Outdated: {st['outdated_mb']:.1f} MB ({st['outdated_files']} files)"
            )
        return

    db_path = Path(args.db) if args.db else (BASE_DIR / "data" / "lotro.db")
    if not db_path.exists():
        msg = f"lotro.db not found at {db_path}. Run Build Quest DB first."
        if args.json:
            print(json.dumps({"error": msg}, ensure_ascii=False))
        else:
            print(f"[ERROR] {msg}")
        sys.exit(1)

    # Keep previews and explicitly supplied databases read-only.
    if not args.db and not args.list_zones and not args.dry_run:
        from generate_db import upgrade_quest_database
        upgrade_quest_database(db_path, BASE_DIR, validate_content=True)

    text_types = [t.strip() for t in args.text_types.split(",") if t.strip()]
    cat_set = None
    if args.category:
        cat_set = {part.strip() for token in args.category for part in token.split(",") if part.strip()}

    lang = args.lang.lower().strip()

    if args.list_zones:
        listing = query_zones_and_packs(db_path, lang, text_types, args.zone, cat_set, args.pack)
        if args.json:
            print(json.dumps(listing, ensure_ascii=False))
            return
        print(f"{'Cat':>5}  {'Quests':>6}  {'Lines':>6}  {'Levels':>9}  {'Region':<22}  Zone / Category Name")
        print("-" * 92)
        for z in listing["zones"]:
            lvl_str = f"{z['min_level']}-{z['max_level']}" if z["min_level"] is not None else "-"
            print(f"{z['category_id']:>5}  {z['quests']:>6}  {z['lines']:>6}  {lvl_str:>9}  {z['region_name'][:22]:<22}  {z['zone_name']}")
        if listing["packs"]:
            print("\nQuest Packs:")
            for p in listing["packs"]:
                print(f"  {p['pack_id']:<28}  [{p['level_range']:<8}]  {p['quests']:>4} quests / {p['lines']:>5} lines  {p['name']}")
        return

    if args.tts_engine == "piper" and lang not in ("de", "en", "fr", "es"):
        parser.error("Piper supports DE, EN, FR and ES. Choose a matching --lang.")

    if not args.zone and not cat_set and not args.pack:
        print("[ERROR] Use --zone with a name, --category with one or more IDs, or --pack with a pack ID. Use --list-zones to browse.")
        sys.exit(1)

    profiles = load_characters(args, BASE_DIR, cfg=cfg)
    rows = fetch_zone_rows(db_path, lang, text_types, args.zone, cat_set, args.pack, args.min_level, args.max_level)
    if not rows:
        if args.json:
            print(json.dumps({"matched_quests": 0, "matched_rows": 0, "total_dialogues": 0, "pending_dialogues": 0}, ensure_ascii=False))
        else:
            print("No matching quests/texts found for that filter.")
        return

    cancel_event = threading.Event()
    if args.gui_progress:
        _start_cancel_listener(cancel_event)

    translator = None
    if lang in ("it", "nl"):
        try:
            from translator import LotroTranslator
            translator = LotroTranslator(cache_db_path=BASE_DIR / "data" / "translation_cache.db")
        except Exception as e:
            print(f"[WARN] Could not initialize translator for '{lang}' ({e}); using English text.")

    if args.dry_run:
        speaker = create_lightweight_speaker(
            BASE_DIR, db_path, lang, args.speed, args.paragraph_pause_ms,
            args.narrator_mode, args.narrator_voice, args.tts_engine, args.qwen_backend, args.qwen_model, args.device,
        )
    else:
        speaker = LotroSpeaker(
            db_path=str(db_path),
            device=args.device,
            narrator_mode=args.narrator_mode,
            narrator_voice=args.narrator_voice,
            volume=int(cfg.get("volume", 80)),
            speed=args.speed,
            paragraph_pause_ms=args.paragraph_pause_ms,
            active_lang=lang,
            background_precache=False,
            tts_engine=args.tts_engine,
            qwen_backend=args.qwen_backend,
            qwen_model=args.qwen_model,
        )
        if getattr(speaker, "_warm_player", None):
            speaker._warm_player.close()

    try:
        cache_dir = BASE_DIR / "cache" / "audio"
        sub_dir = BASE_DIR / "cache" / "subtitles"
        sent_cache_dir = BASE_DIR / "cache" / "sentence_chunks"
        cache_dir.mkdir(parents=True, exist_ok=True)
        sub_dir.mkdir(parents=True, exist_ok=True)
        sent_cache_dir.mkdir(parents=True, exist_ok=True)

        audio_ext = ".ogg" if OPUS_CACHE_SUPPORTED else ".wav"
        first_steps, cont_steps = speaker._get_diffusion_step_counts()

        jobs: List[dict] = []
        seen_hashes = set()
        shared_rows = 0
        placeholder_rows = 0
        matched_quests = len({r[0] for r in rows})

        for qid, qtitle, ttype, zname, npc_id, raw_text in rows:
            has_placeholder = "${" in raw_text
            if has_placeholder:
                placeholder_rows += 1
                active_profiles = profiles
            else:
                shared_rows += 1
                active_profiles = [profiles[0]]

            npc_arg = str(npc_id) if npc_id is not None else "narrator"

            for label, pinfo in active_profiles:
                src_lang = lang if lang in ("en", "de", "fr", "es") else "en"
                formatted = LotroScreenReader._format_player_placeholders(raw_text, src_lang, player_info=pinfo)
                if not formatted:
                    continue
                if translator is not None and not args.dry_run:
                    try:
                        formatted = translator.translate(formatted, src_lang="en", target_lang=lang)
                    except Exception:
                        pass

                plan = speaker.prepare_dialogue_plan(
                    formatted,
                    npc_name_or_category=npc_arg,
                    lang=lang,
                    narrator_mode=args.narrator_mode,
                    narrator_voice=args.narrator_voice,
                    refresh_config=False,
                )
                if not plan:
                    continue
                if plan["text_hash"] in seen_hashes:
                    continue
                seen_hashes.add(plan["text_hash"])
                jobs.append(
                    {
                        "quest_id": qid,
                        "quest_title": qtitle,
                        "zone_name": zname,
                        "type": ttype,
                        "label": label,
                        "has_placeholder": has_placeholder,
                        "plan": plan,
                    }
                )

        if args.limit is not None:
            jobs = jobs[: args.limit]

        already_cached = sum(1 for j in jobs if j["plan"]["hit_file"] is not None)
        pending = [j for j in jobs if j["plan"]["hit_file"] is None]

        planned_sent_keys = set()
        total_chunks_needed = 0
        reused_from_disk = 0
        reused_across_alts = 0

        for j in pending:
            plan = j["plan"]
            sentences = plan["tts_sentences"]
            chunk_voices = plan["chunk_voices"]
            single_fast = (not chunk_voices) and len(sentences) <= 1 and len(plan["full_tts_text"]) < 140
            for idx, sent in enumerate(sentences):
                total_chunks_needed += 1
                step_count = first_steps if (idx == 0 or single_fast) else cont_steps
                is_cont = (idx > 0) and (not single_fast)
                if chunk_voices:
                    c_vid, _, c_ref_audio, c_ref_text, _ = chunk_voices[idx]
                else:
                    c_vid, c_ref_audio, c_ref_text = plan["voice_id"], plan["ref_audio"], plan["ref_text"]

                if j["has_placeholder"]:
                    s_key = compute_sentence_cache_key(
                        plan["cache_prefix"], c_vid, c_ref_audio, c_ref_text, lang, speaker.speed, step_count, is_cont, sent
                    )
                    s_path_ogg = sent_cache_dir / f"{s_key}.ogg"
                    s_path_wav = sent_cache_dir / f"{s_key}.wav"
                    if (s_path_ogg.exists() and s_path_ogg.stat().st_size > 64) or (s_path_wav.exists() and s_path_wav.stat().st_size > 44):
                        reused_from_disk += 1
                    elif s_key in planned_sent_keys:
                        reused_across_alts += 1
                    else:
                        planned_sent_keys.add(s_key)
                else:
                    planned_sent_keys.add(("shared", id(j), idx))

        unique_new_sentences = len(planned_sent_keys)
        # Rough size estimate: ~95 KB per OGG/Opus dialogue, ~900 KB per WAV dialogue
        est_kb_per_dialogue = 95.0 if OPUS_CACHE_SUPPORTED else 900.0
        est_size_mb = round((len(pending) * est_kb_per_dialogue) / 1024.0, 1)

        summary = {
            "engine": speaker.tts_engine,
            "qwen_model": speaker.qwen_model_size if speaker.tts_engine == "qwen3" else None,
            "format": "OGG/Opus" if OPUS_CACHE_SUPPORTED else "WAV",
            "lang": lang,
            "characters": [lbl for lbl, _ in profiles],
            "matched_quests": matched_quests,
            "matched_rows": len(rows),
            "shared_rows": shared_rows,
            "placeholder_rows": placeholder_rows,
            "total_dialogues": len(jobs),
            "already_cached": already_cached,
            "pending_dialogues": len(pending),
            "total_chunks": total_chunks_needed,
            "reused_from_disk": reused_from_disk,
            "reused_across_alts": reused_across_alts,
            "unique_syntheses": unique_new_sentences,
            "est_size_mb": est_size_mb,
        }

        if args.dry_run:
            if args.json:
                print(json.dumps(summary, ensure_ascii=False))
            else:
                eng_desc = f"Qwen3-TTS {speaker.qwen_model_size}" if speaker.tts_engine == "qwen3" else ("Piper" if speaker.tts_engine == "piper" else "OmniVoice")
                print(
                    f"\nPlan summary ({eng_desc} | {summary['format']} | lang={lang.upper()}):\n"
                    f"  Matched quests / rows         : {matched_quests} quests / {len(rows)} rows\n"
                    f"  Characters                    : {summary['characters']}\n"
                    f"  Shared rows (no placeholders) : {shared_rows}\n"
                    f"  Placeholder rows (alt-aware)  : {placeholder_rows}\n"
                    f"  Unique dialogues total        : {len(jobs)} ({already_cached} cached, {len(pending)} pending)\n"
                    f"  Sentence chunks across pending: {total_chunks_needed} total\n"
                    f"    -> Reused from sentence cache: {reused_from_disk}\n"
                    f"    -> Reused across alts        : {reused_across_alts}\n"
                    f"    -> Unique syntheses needed   : {unique_new_sentences}\n"
                    f"  Estimated additional disk use : ~{est_size_mb} MB"
                )
            return

        if not pending:
            _emit_gui_progress(args.gui_progress, {
                "state": "done", "done": len(jobs), "total": len(jobs),
                "already_cached": already_cached, "generated": 0, "elapsed_s": 0.0,
            })
            print(f"All {len(jobs)} dialogues are already cached! Nothing to synthesize.")
            return

        print(
            f"Pre-generating {len(pending)} dialogues ({already_cached} already cached) "
            f"[Engine={speaker.tts_engine}, Format={summary['format']}, Lang={lang.upper()}]"
        )
        t_start = time.time()
        synthesized_sentences = 0
        reused_sentences = 0
        generated_dialogues = 0

        _emit_gui_progress(args.gui_progress, {
            "state": "running", "done": 0, "total": len(pending),
            "already_cached": already_cached, "generated": 0, "elapsed_s": 0.0,
            "quest_title": "", "npc_name": "",
        })

        for idx, j in enumerate(pending, 1):
            if cancel_event.is_set():
                print("\n[CANCELLED] Pre-generation stopped cleanly by user.")
                _emit_gui_progress(args.gui_progress, {
                    "state": "canceled", "done": generated_dialogues, "total": len(pending),
                    "already_cached": already_cached, "generated": generated_dialogues,
                    "elapsed_s": round(time.time() - t_start, 1),
                })
                return

            plan = j["plan"]
            sentences = plan["tts_sentences"]
            disp_sentences = plan["display_sentences"]
            chunk_voices = plan["chunk_voices"]
            para_ends = plan["para_ends"]
            narr_flags = plan["narr_flags"]
            single_fast = (not chunk_voices) and len(sentences) <= 1 and len(plan["full_tts_text"]) < 140

            speaker._dialogue_levels = {}
            speaker._dialogue_chain_anchors = {} if speaker.tts_engine == "qwen3" else None
            speaker._speech_settings = (speaker._get_speed_factor(), speaker.paragraph_pause_ms / 1000.0)

            audio_parts: List[np.ndarray] = []
            timings: List[dict] = []
            t_off = 0.0
            aborted_job = False

            try:
                for c_idx, sent in enumerate(sentences):
                    if cancel_event.is_set():
                        aborted_job = True
                        break
                    step_count = first_steps if (c_idx == 0 or single_fast) else cont_steps
                    is_cont = (c_idx > 0) and (not single_fast)
                    is_para_end = bool(para_ends[c_idx]) if c_idx < len(para_ends) else False
                    if chunk_voices:
                        c_vid, c_ref_lang, c_ref_audio, c_ref_text, c_cat = chunk_voices[c_idx]
                    else:
                        c_vid = plan["voice_id"]
                        c_ref_lang = plan["ref_lang"]
                        c_ref_audio = plan["ref_audio"]
                        c_ref_text = plan["ref_text"]
                        c_cat = plan["category"]

                    pause_s = speaker._chunk_pause_sec(sent, is_paragraph_end=is_para_end)

                    if j["has_placeholder"]:
                        s_key = compute_sentence_cache_key(
                            plan["cache_prefix"], c_vid, c_ref_audio, c_ref_text, lang, speaker.speed, step_count, is_cont, sent
                        )
                        s_path_ogg = sent_cache_dir / f"{s_key}.ogg"
                        s_path_wav = sent_cache_dir / f"{s_key}.wav"
                        hit_s = s_path_ogg if (s_path_ogg.exists() and s_path_ogg.stat().st_size > 64) else (
                            s_path_wav if (s_path_wav.exists() and s_path_wav.stat().st_size > 44) else None
                        )
                        if hit_s is not None:
                            speech_wav, _ = sf.read(str(hit_s), dtype="float32")
                            if speech_wav.ndim > 1:
                                speech_wav = speech_wav.mean(axis=1)
                            reused_sentences += 1
                        else:
                            speech_wav = speaker._synthesize_chunk(
                                sent, c_vid, c_ref_lang, c_ref_audio, c_ref_text, lang, c_cat,
                                num_step=step_count, is_paragraph_end=is_para_end, continuation=is_cont,
                                cancel_event=cancel_event, append_pause=False,
                            )
                            if cancel_event.is_set() or speech_wav is None:
                                aborted_job = True
                                break
                            _write_audio_cache(sent_cache_dir / f"{s_key}{audio_ext}", speech_wav, 24000)
                            synthesized_sentences += 1
                        pad = np.zeros(max(0, int(pause_s * 24000)), dtype=np.float32) if pause_s > 0.0 else np.empty(0, dtype=np.float32)
                        chunk_wav = np.concatenate([speech_wav, pad]) if pad.size else speech_wav
                    else:
                        chunk_wav = speaker._synthesize_chunk(
                            sent, c_vid, c_ref_lang, c_ref_audio, c_ref_text, lang, c_cat,
                            num_step=step_count, is_paragraph_end=is_para_end, continuation=is_cont,
                            cancel_event=cancel_event, append_pause=True,
                        )
                        if cancel_event.is_set() or chunk_wav is None:
                            aborted_job = True
                            break
                        synthesized_sentences += 1

                    lead_pad_s = 0.0
                    if (
                        chunk_voices
                        and c_idx > 0
                        and not (para_ends and para_ends[c_idx - 1])
                        and chunk_voices[c_idx][0] != chunk_voices[c_idx - 1][0]
                    ):
                        lead_pad_s = 0.22
                        chunk_wav = np.concatenate([np.zeros(int(lead_pad_s * 24000), dtype=np.float32), chunk_wav])

                    total_c_s = len(chunk_wav) / 24000.0
                    speech_dur_s = max(0.15, total_c_s - lead_pad_s - pause_s)
                    timings.append({
                        "t": round(t_off + lead_pad_s, 3),
                        "d": round(speech_dur_s, 3),
                        "text": disp_sentences[c_idx],
                        "narr": bool(narr_flags[c_idx]) if c_idx < len(narr_flags) else False,
                    })
                    t_off += total_c_s
                    audio_parts.append(chunk_wav)
            finally:
                speaker._cleanup_chain_anchors(speaker._dialogue_chain_anchors)
                speaker._dialogue_chain_anchors = None
                speaker._dialogue_levels = None
                speaker._speech_settings = None

            if aborted_job or not audio_parts or len(audio_parts) != len(sentences):
                print("\n[CANCELLED] Pre-generation stopped cleanly by user.")
                _emit_gui_progress(args.gui_progress, {
                    "state": "canceled", "done": generated_dialogues, "total": len(pending),
                    "already_cached": already_cached, "generated": generated_dialogues,
                    "elapsed_s": round(time.time() - t_start, 1),
                })
                return

            full_audio = np.concatenate(audio_parts) if len(audio_parts) > 1 else audio_parts[0]
            _write_audio_cache(plan["target_audio"], full_audio, 24000)
            _write_subtitle_timings(plan["sub_file"], timings)
            generated_dialogues += 1

            elapsed = time.time() - t_start
            audio_sec = len(full_audio) / 24000.0
            eta_s = (elapsed / generated_dialogues) * (len(pending) - generated_dialogues) if generated_dialogues > 0 else 0.0
            print(
                f"[{idx}/{len(pending)}] q={j['quest_id']} '{j['quest_title']}' ({j['type']}, {j['label']}) "
                f"npc={plan['npc_name']} [{plan['voice_id']}] -> {audio_sec:.1f}s "
                f"(synth={synthesized_sentences}, reused={reused_sentences}, elapsed={elapsed:.1f}s)",
                flush=True,
            )
            _emit_gui_progress(args.gui_progress, {
                "state": "running",
                "done": generated_dialogues,
                "total": len(pending),
                "already_cached": already_cached,
                "generated": generated_dialogues,
                "synthesized_chunks": synthesized_sentences,
                "reused_chunks": reused_sentences,
                "elapsed_s": round(elapsed, 1),
                "eta_s": round(eta_s, 1),
                "quest_title": j["quest_title"],
                "npc_name": plan["npc_name"],
            })

        total_elapsed = time.time() - t_start
        _emit_gui_progress(args.gui_progress, {
            "state": "done",
            "done": generated_dialogues,
            "total": len(pending),
            "already_cached": already_cached,
            "generated": generated_dialogues,
            "synthesized_chunks": synthesized_sentences,
            "reused_chunks": reused_sentences,
            "elapsed_s": round(total_elapsed, 1),
            "eta_s": 0.0,
        })
        print(
            f"\nDone! Pre-generated {generated_dialogues} dialogues ({summary['format']}) + subtitles in {total_elapsed:.1f}s "
            f"({synthesized_sentences} chunk syntheses, {reused_sentences} sentence cache hits)."
        )
    finally:
        if hasattr(speaker, "close"):
            try:
                speaker.close()
            except Exception:
                pass


if __name__ == "__main__":
    main()
