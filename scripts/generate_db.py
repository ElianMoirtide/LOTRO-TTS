#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LOTRO-TTS Database Generator
Generates a portable SQLite database (NPCs, Quests, Quest_Texts)
from the game's extracted XML data files.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
import re
import sqlite3
import sys
import time
import tempfile
from contextlib import closing
import xml.etree.ElementTree as ET
from pathlib import Path

# Bump whenever database schema or voice assignment semantics break compatibility with older DB builds
# v4 stores every quest giver's dialogue and indexes their localized openings.
DB_SCHEMA_VERSION = 4
DEFAULT_APP_VERSION = "v2.0"
LANGUAGES = ("en", "de", "fr", "es")

# Add scripts directory to sys.path for embedded Python
scripts_dir = Path(__file__).resolve().parent
if str(scripts_dir) not in sys.path:
    sys.path.insert(0, str(scripts_dir))

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%H:%M:%S"
)
logger = logging.getLogger("LOTRO-TTS-DB")


_BARE_PLAYER_RE = re.compile(r"\$\{(?:PLAYER|PLAYERNAME|PLAYER_NAME)\}")
_ZERO_WIDTH_PLAYERNAME_RE = re.compile(r"(?<!['\"«„])\$\{PLAYERNAME\}(?=['\"\w])")
_PRECEDING_BARE_TOKEN_RE = re.compile(r"\$\{(?:PLAYER|PLAYERNAME|PLAYER_NAME|RACE|CLASS)\}$")
_FOLLOWING_BARE_TOKEN_RE = re.compile(r"^,\s*\$\{(?:PLAYER|PLAYERNAME|PLAYER_NAME|RACE|CLASS)\}")

_GAP_COMMA_PUNCT_RE = re.compile(r"(?<=,)([ \t]+)(?=[.,!?;\u00a0](?!\.\.))")
_GAP_STRICT_FR_RE = re.compile(
    r"(?<=,)([ \t]+)(?=[.,!?;\u00a0](?!\.\.))"
    r"|(?<=[\w\}])([ \t]+)(?=,)"
    r"|(?<=[\w\}])([ \t]+)(?=\.(?!\.\.))"
    r"|(?<=[\w\}])([ \t]+)(?=\u00a0[!?])"
)
_GAP_STRICT_OTHER_RE = re.compile(
    r"(?<=,)([ \t]+)(?=[.,!?;\u00a0](?!\.\.))"
    r"|(?<=[\w\}])([ \t]+)(?=,)"
    r"|(?<=[\w\}])([ \t]+)(?=\.(?!\.\.))"
    r"|(?<=[\w\}])([ \t]+)(?=[!?])"
)
_GAP_QUOTE_INITIAL_RE = re.compile(r"(?:^|\n)'(?=[,!?\u00a0])")


def _count_player_tokens(text: str) -> int:
    """Counts visible player-name placeholders, ignoring zero-width ${PLAYERNAME} grammar anchors."""
    cleaned = _ZERO_WIDTH_PLAYERNAME_RE.sub("", text)
    return len(_BARE_PLAYER_RE.findall(cleaned))


def _find_placeholder_gaps(
    text: str, lang: str, *, include_quote_initial: bool = False, vocative_only: bool = False
) -> list[tuple[int, int]]:
    """Returns (start, end) spans where LotroCompanion stripped a placeholder to an empty string."""
    spans: list[tuple[int, int]] = []
    if vocative_only:
        regexes = [_GAP_COMMA_PUNCT_RE]
    else:
        regexes = [_GAP_STRICT_FR_RE if lang == "fr" else _GAP_STRICT_OTHER_RE]
    if include_quote_initial:
        regexes.append(_GAP_QUOTE_INITIAL_RE)

    seen_ends: set[int] = set()
    for pat in regexes:
        for m in pat.finditer(text):
            s, e = m.span()
            if e in seen_ends:
                continue
            # Skip ", \xa0..." unless it is French punctuation (", \xa0!" / ", \xa0?")
            if s > 0 and text[s - 1] == "," and text[e : e + 1] == "\u00a0":
                if not re.match(r"\u00a0[!?]", text[e:]):
                    continue
            if _PRECEDING_BARE_TOKEN_RE.search(text[:s]):
                continue
            if _FOLLOWING_BARE_TOKEN_RE.match(text[e:]):
                continue
            seen_ends.add(e)
            spans.append((s, e))

    spans.sort()
    return spans


def _insert_token_at_gaps(text: str, spans: list[tuple[int, int]], token: str) -> str:
    result = text
    for _, e in reversed(spans):
        result = result[:e] + token + result[e:]
    return result


def _repair_dropped_placeholders(quest_texts_dict: dict[str, tuple]) -> int:
    """
    Repairs ${PLAYER}/${RACE}/${CLASS} placeholders that upstream LotroCompanion XML exports
    stripped to empty strings (e.g. French "'Bonjour ! Vous êtes , n'est-ce pas ?").
    Uses text_en placeholder counts as ground truth and only fills high-precision structural gaps.
    """
    repaired_total = 0
    for row_id, row in list(quest_texts_dict.items()):
        t_en, t_de, t_fr, t_es = row[4], row[5], row[6], row[7]
        texts = {"en": t_en, "de": t_de, "fr": t_fr, "es": t_es}
        changed = False

        if t_en:
            en_p = _count_player_tokens(t_en)
            en_r = t_en.count("${RACE}")
            en_c = t_en.count("${CLASS}")

            for lang in ("de", "fr", "es"):
                loc = texts[lang]
                if not loc:
                    continue
                dp = max(0, en_p - _count_player_tokens(loc))
                dr = max(0, en_r - loc.count("${RACE}"))
                dc = max(0, en_c - loc.count("${CLASS}"))
                if dp == 0 and dr == 0 and dc == 0:
                    continue

                if dp > 0 and dr == 0 and dc == 0:
                    gaps = _find_placeholder_gaps(loc, lang, include_quote_initial=True)
                    if 0 < len(gaps) <= dp:
                        texts[lang] = _insert_token_at_gaps(loc, gaps, "${PLAYER}")
                        repaired_total += len(gaps)
                        changed = True
                elif dp == 0 and dr > 0 and dc == 0:
                    gaps = _find_placeholder_gaps(loc, lang, include_quote_initial=False)
                    if 0 < len(gaps) <= dr:
                        texts[lang] = _insert_token_at_gaps(loc, gaps, "${RACE}")
                        repaired_total += len(gaps)
                        changed = True
                elif dp == 0 and dr == 0 and dc > 0:
                    gaps = _find_placeholder_gaps(loc, lang, include_quote_initial=False)
                    if 0 < len(gaps) <= dc:
                        texts[lang] = _insert_token_at_gaps(loc, gaps, "${CLASS}")
                        repaired_total += len(gaps)
                        changed = True
                elif dp > 0:
                    voc_gaps = _find_placeholder_gaps(
                        loc, lang, include_quote_initial=True, vocative_only=True
                    )
                    if 0 < len(voc_gaps) <= dp:
                        texts[lang] = _insert_token_at_gaps(loc, voc_gaps, "${PLAYER}")
                        repaired_total += len(voc_gaps)
                        changed = True

        # Repair vocative comma gaps (", ?" / ", !" / ", ." / ", ,") dropped across all languages
        for lang in LANGUAGES:
            loc = texts[lang]
            if not loc:
                continue
            voc_gaps = _find_placeholder_gaps(loc, lang, vocative_only=True)
            if voc_gaps:
                texts[lang] = _insert_token_at_gaps(loc, voc_gaps, "${PLAYER}")
                repaired_total += len(voc_gaps)
                changed = True

        if changed:
            quest_texts_dict[row_id] = (
                row[0], row[1], row[2], row[3],
                texts["en"], texts["de"], texts["fr"], texts["es"],
                row[8], row[9],
            )
    return repaired_total


def clean_text(text: str | None) -> str | None:
    """Cleans LOTRO text markup (e.g. \\q for quotes) and normalizes whitespace."""
    if text is None:
        return None
    # \q is the LOTRO XML escape sequence for double quotes
    return text.replace(r"\q", '"').strip()


def strip_key_prefix(key_str: str | None) -> str | None:
    """Strips the 'key:' prefix if present."""
    if key_str and key_str.startswith("key:"):
        return key_str[4:]
    return key_str


def find_dir_case_insensitive(parent: Path, name: str) -> Path:
    """Finds a child directory case-insensitively, falling back to direct path."""
    target = parent / name
    if target.exists():
        return target
    if parent.exists():
        for child in parent.iterdir():
            if child.is_dir() and child.name.lower() == name.lower():
                return child
    return target


def find_file_case_insensitive(parent: Path, filename: str) -> Path:
    """Finds a child file case-insensitively, falling back to direct path."""
    target = parent / filename
    if target.exists():
        return target
    if parent.exists():
        for child in parent.iterdir():
            if child.is_file() and child.name.lower() == filename.lower():
                return child
    return target


def ensure_sources_available(src_dir: Path, *, download_missing: bool = True):
    """Use the updater's file list for both setup and standalone builds."""
    import update_sources

    def missing():
        for item in update_sources.SOURCES:
            rel = item["rel_path"]
            if rel.suffix != ".xml":
                continue
            folder = find_dir_case_insensitive(src_dir, rel.parent.name)
            path = folder / rel.name if rel.parent.name == "meta" else find_file_case_insensitive(folder, rel.name)
            if not path.is_file():
                yield item

    if download_missing:
        needed = {item["name"] for item in missing()}
        if needed:
            update_sources.update_all(src_dir, only=needed)
    remaining = sorted(item["name"] for item in missing() if not item.get("optional"))
    if remaining:
        raise RuntimeError(f"Missing required sources: {', '.join(remaining)}")


def missing_languages(conn: sqlite3.Connection) -> list[str]:
    """Stop at the first usable row per column, including on startup."""
    missing = []
    for lang in LANGUAGES:
        for table, field in (("NPCs", "name"), ("Quests", "title"), ("Quest_Texts", "text")):
            if not conn.execute(
                f"SELECT 1 FROM {table} WHERE trim({field}_{lang}) <> '' LIMIT 1"
            ).fetchone():
                missing.append(f"{table} ({lang})")
    return missing


def create_schema(conn: sqlite3.Connection):
    """Creates the SQLite tables and foreign keys."""
    cur = conn.cursor()
    cur.execute("PRAGMA foreign_keys = OFF;")

    cur.execute("DROP TABLE IF EXISTS Meta;")
    cur.execute("DROP TABLE IF EXISTS Quest_Texts;")
    cur.execute("DROP TABLE IF EXISTS Quests;")
    cur.execute("DROP TABLE IF EXISTS NPCs;")
    cur.execute("DROP TABLE IF EXISTS Packs;")

    cur.execute("""
    CREATE TABLE Meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """)

    cur.execute("""
    CREATE TABLE Packs (
        pack_id TEXT PRIMARY KEY,
        sort_order INTEGER,
        tier TEXT,
        name_de TEXT,
        name_en TEXT,
        level_range TEXT,
        description TEXT
    );
    """)

    cur.execute("""
    CREATE TABLE NPCs (
        id INTEGER PRIMARY KEY,
        name_en TEXT,
        name_de TEXT,
        name_fr TEXT,
        name_es TEXT,
        gender TEXT,
        race TEXT,
        url TEXT,
        voice_id TEXT
    );
    """)

    cur.execute("""
    CREATE TABLE Quests (
        id INTEGER PRIMARY KEY,
        title_en TEXT,
        title_de TEXT,
        title_fr TEXT,
        title_es TEXT,
        level INTEGER,
        category_id INTEGER,
        category_name_en TEXT,
        category_name_de TEXT,
        category_name_fr TEXT,
        category_name_es TEXT,
        region_id INTEGER,
        region_name_en TEXT,
        region_name_de TEXT,
        region_name_fr TEXT,
        region_name_es TEXT,
        web_store_id INTEGER,
        web_store_name TEXT,
        scope INTEGER,
        repeatable INTEGER,
        instanced INTEGER,
        pack_id TEXT,
        FOREIGN KEY (pack_id) REFERENCES Packs(pack_id)
    );
    """)

    cur.execute("""
    CREATE TABLE Quest_Texts (
        id TEXT PRIMARY KEY,
        quest_id INTEGER,
        text_type TEXT,
        npc_id INTEGER,
        text_en TEXT,
        text_de TEXT,
        text_fr TEXT,
        text_es TEXT,
        order_index INTEGER,
        objective_index INTEGER,
        FOREIGN KEY (quest_id) REFERENCES Quests(id),
        FOREIGN KEY (npc_id) REFERENCES NPCs(id)
    );
    """)

    conn.commit()


def create_indexes(conn: sqlite3.Connection):
    """Creates indexes for fast lookup during TTS queries."""
    cur = conn.cursor()
    cur.execute("CREATE INDEX IF NOT EXISTS idx_npcs_name_de ON NPCs(name_de);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_npcs_name_en ON NPCs(name_en);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_npcs_name_fr ON NPCs(name_fr);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_npcs_name_es ON NPCs(name_es);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_npcs_name_de_lower ON NPCs(LOWER(name_de));")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_npcs_name_en_lower ON NPCs(LOWER(name_en));")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_npcs_name_fr_lower ON NPCs(LOWER(name_fr));")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_npcs_name_es_lower ON NPCs(LOWER(name_es));")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_npcs_voice_id ON NPCs(voice_id);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_quests_pack_id ON Quests(pack_id);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_quests_category_id ON Quests(category_id);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_quest_texts_npc_id ON Quest_Texts(npc_id);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_quest_texts_quest_id ON Quest_Texts(quest_id);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_quest_texts_type ON Quest_Texts(text_type);")
    conn.commit()


def create_opening_index(conn: sqlite3.Connection):
    # Index compact opening phrases. Verify actual text after lookup to handle collisions.
    from screen_reader import opening_keys
    conn.execute("CREATE TABLE Openings (phrase INTEGER, text_row INTEGER, PRIMARY KEY (phrase, text_row)) WITHOUT ROWID")
    rows = conn.execute("SELECT rowid, text_en, text_de, text_fr, text_es FROM Quest_Texts "
                        "WHERE text_type IN ('bestower', 'dialog', 'description')")
    conn.executemany("INSERT OR IGNORE INTO Openings VALUES (?, ?)",
                     ((key, row[0]) for row in rows for text in row[1:] if text
                      for key in opening_keys(text)))


def resolve_app_version(base_dir: Path, explicit_version: str | None = None) -> str:
    """Resolves the current application version string from CLI arg or MainWindow.cs."""
    if explicit_version and explicit_version.strip():
        return explicit_version.strip()
    main_window = base_dir / "src" / "LotroTtsGui" / "MainWindow.cs"
    if main_window.exists():
        try:
            text = main_window.read_text(encoding="utf-8", errors="ignore")
            m = re.search(r'AppVersion\s*=\s*"([^"]+)"', text)
            if m and m.group(1).strip():
                return m.group(1).strip()
        except OSError:
            pass
    return DEFAULT_APP_VERSION


def _sha256_file_full(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _sha256_file_edges(path: Path, sample_bytes: int = 65536) -> str:
    """Fast deterministic fingerprint (size + first/last 64KB) for large XMLs."""
    size = path.stat().st_size
    h = hashlib.sha256()
    h.update(f"{size}:".encode("utf-8"))
    with path.open("rb") as f:
        h.update(f.read(sample_bytes))
        if size > sample_bytes:
            f.seek(max(0, size - sample_bytes))
            h.update(f.read(sample_bytes))
    return h.hexdigest()


def compute_db_sources_info(src_dir: Path, voices_dir: Path, base_dir: Path) -> dict[str, str]:
    """
    Computes deterministic SHA256 fingerprints over DB generator scripts, voice indexes,
    NPC race/custom data, metadata XMLs, and (if present locally) quest XMLs.
    """
    core_hasher = hashlib.sha256()

    core_candidates: list[Path] = [
        base_dir / "scripts" / "generate_db.py",
        base_dir / "scripts" / "assign_voices.py",
        base_dir / "scripts" / "pack_catalog.py",
    ]
    if voices_dir.exists():
        core_candidates.extend(sorted(voices_dir.glob("*/voice_index.json")))

    npc_dir = find_dir_case_insensitive(src_dir, "npc")
    if npc_dir.exists():
        core_candidates.extend(sorted(npc_dir.glob("*.xml")))
        for json_name in ("npc_races.json", "npc_races_custom.json"):
            jf = find_file_case_insensitive(npc_dir, json_name)
            if jf.exists():
                core_candidates.append(jf)

    meta_dir = find_dir_case_insensitive(src_dir, "meta")
    if meta_dir.exists():
        core_candidates.extend(sorted(meta_dir.glob("*.xml")))

    seen_core: set[Path] = set()
    for p in sorted(core_candidates, key=lambda x: x.as_posix().lower()):
        if not p.is_file():
            continue
        rp = p.resolve()
        if rp in seen_core:
            continue
        seen_core.add(rp)
        rel = p.relative_to(base_dir).as_posix() if p.is_relative_to(base_dir) else p.name
        try:
            digest = _sha256_file_full(p)
            core_hasher.update(f"{rel}={digest}\n".encode("utf-8"))
        except OSError:
            continue

    quests_dir = find_dir_case_insensitive(src_dir, "quests")
    quests_fp = ""
    if quests_dir.exists():
        quest_xmls = sorted(quests_dir.glob("*.xml"), key=lambda x: x.name.lower())
        if quest_xmls:
            qh = hashlib.sha256()
            for qf in quest_xmls:
                if not qf.is_file():
                    continue
                rel = qf.relative_to(base_dir).as_posix() if qf.is_relative_to(base_dir) else qf.name
                try:
                    qh.update(f"{rel}={_sha256_file_edges(qf)}\n".encode("utf-8"))
                except OSError:
                    continue
            quests_fp = qh.hexdigest()

    return {
        "core_fingerprint": core_hasher.hexdigest(),
        "quests_fingerprint": quests_fp,
    }


def check_database_status(
    db_path: Path,
    src_dir: Path | None = None,
    base_dir: Path | None = None,
    app_version: str | None = None,
    *,
    validate_content: bool = True,
) -> dict:
    """
    Inspects data/lotro.db version metadata and source fingerprints to determine
    whether the database is missing, legacy (pre-v2.0-rc5), schema-incompatible,
    outdated compared to source files, or ready.
    """
    base_dir = base_dir or Path(__file__).resolve().parent.parent
    src_dir = src_dir or (base_dir / "src")
    voices_dir = base_dir / "data" / "voices"
    current_app_version = resolve_app_version(base_dir, app_version)

    result = {
        "exists": False,
        "ready": False,
        "status": "missing",
        "needs_rebuild": True,
        "update_recommended": True,
        "size_mb": 0,
        "schema_version": None,
        "required_schema_version": DB_SCHEMA_VERSION,
        "built_app_version": "",
        "current_app_version": current_app_version,
        "built_at_utc": "",
        "reason": "Database file does not exist.",
    }

    if not db_path.exists():
        return result

    try:
        size_bytes = db_path.stat().st_size
    except OSError:
        return result

    result["exists"] = True
    result["size_mb"] = int(size_bytes // (1024 * 1024))
    if size_bytes <= 5 * 1024 * 1024:
        result["reason"] = "Database file is incomplete or too small."
        return result

    result["ready"] = True
    conn = None
    user_version = 0
    meta: dict[str, str] = {}
    has_meta_table = False

    try:
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.0)
        except sqlite3.Error:
            conn = sqlite3.connect(str(db_path), timeout=1.0)
        cur = conn.cursor()
        row = cur.execute("PRAGMA user_version;").fetchone()
        if row and row[0] is not None:
            user_version = int(row[0])
        tbl = cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='Meta';").fetchone()
        if tbl:
            has_meta_table = True
            for k, v in cur.execute("SELECT key, value FROM Meta;").fetchall():
                meta[str(k)] = str(v)
            if validate_content and user_version == DB_SCHEMA_VERSION:
                missing = missing_languages(conn)
                if missing:
                    result.update(ready=False, status="incomplete",
                                  reason="Missing language data: " + ", ".join(missing))
                    return result
    except Exception as e:
        result["status"] = "schema_outdated"
        result["needs_rebuild"] = True
        result["update_recommended"] = True
        result["ready"] = False
        result["reason"] = f"Could not read database metadata: {e}"
        return result
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    if not has_meta_table or user_version == 0:
        result["status"] = "legacy"
        result["needs_rebuild"] = True
        result["update_recommended"] = True
        result["schema_version"] = user_version
        result["built_app_version"] = "Pre-v2.0-rc5"
        result["reason"] = "Built before v2.0-rc5 (missing version metadata)."
        return result

    try:
        db_schema = int(meta.get("schema_version") or user_version)
    except ValueError:
        db_schema = user_version

    built_app = meta.get("built_app_version", "") or "unknown"
    result["schema_version"] = db_schema
    result["built_app_version"] = built_app
    result["built_at_utc"] = meta.get("built_at_utc", "")

    if db_schema != DB_SCHEMA_VERSION or user_version != DB_SCHEMA_VERSION:
        result["status"] = "schema_outdated"
        result["needs_rebuild"] = True
        result["update_recommended"] = True
        result["reason"] = f"Database schema v{db_schema} differs from required v{DB_SCHEMA_VERSION}."
        return result

    cur_fp = compute_db_sources_info(src_dir, voices_dir, base_dir)
    if meta.get("core_fingerprint") != cur_fp["core_fingerprint"]:
        result["status"] = "sources_updated"
        result["needs_rebuild"] = False
        result["update_recommended"] = True
        result["reason"] = "Updated voice index, NPC race metadata, custom overrides, or DB generator detected."
        return result

    if cur_fp["quests_fingerprint"] and meta.get("quests_fingerprint") and meta["quests_fingerprint"] != cur_fp["quests_fingerprint"]:
        result["status"] = "sources_updated"
        result["needs_rebuild"] = False
        result["update_recommended"] = True
        result["reason"] = "Updated Quest XML files detected."
        return result

    result["status"] = "ready"
    result["needs_rebuild"] = False
    result["update_recommended"] = False
    result["reason"] = f"Up to date (built with {built_app}, schema v{db_schema})."
    return result


def upgrade_quest_database(db_path: Path, base_dir: Path, *, validate_content: bool = False) -> dict:
    """Migrate the schema. Runtime readers also request repair of missing languages."""
    status = check_database_status(db_path, base_dir=base_dir, validate_content=validate_content)
    if status["status"] in ("legacy", "incomplete") or (
        status["status"] == "schema_outdated" and status["schema_version"] is not None
        and status["schema_version"] < DB_SCHEMA_VERSION
    ):
        logger.info("Rebuilding quest database with schema v%d", DB_SCHEMA_VERSION)
        generate_database(base_dir / "src", db_path, app_version=status["current_app_version"])
        status = check_database_status(db_path, base_dir=base_dir, validate_content=validate_content)
        if status["needs_rebuild"]:
            raise RuntimeError(status["reason"])
    return status


def generate_database(src_dir: Path, output_db: Path, app_version: str | None = None, *,
                      download_missing: bool = True):
    """Main generation logic."""
    from pack_catalog import load_lotro_metadata
    ensure_sources_available(src_dir, download_missing=download_missing)
    meta = load_lotro_metadata(find_dir_case_insensitive(src_dir, "meta"))
    logger.info(
        f"Loaded LotroCompanion metadata: {len(meta['categories'])} categories, "
        f"{len(meta['regions'])} regions, {len(meta['webstore'])} store items"
    )
    output_db.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output_db.parent, prefix=".lotro-build-") as work:
        staging = Path(work) / output_db.name
        with closing(sqlite3.connect(staging)) as conn:
            _build_database(conn, src_dir, staging, app_version, meta)
            if conn.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise RuntimeError("New quest database failed integrity check")
        if staging.stat().st_size <= 5 * 1024 * 1024:
            raise RuntimeError("New quest database is too small to use")
        # Never attach an old uncheckpointed WAL to a new database.
        if output_db.exists() and Path(str(output_db) + "-wal").exists():
            with closing(sqlite3.connect(output_db, timeout=1)) as old:
                if old.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                    raise RuntimeError("Quest database busy. Stop the service and retry.")
        os.replace(staging, output_db)


def _backfill_missing_npc_metadata(
    npcs_dict: dict[int, tuple],
    custom_overrides: dict[str, dict],
    voice_pools: dict,
    default_narrator: str,
) -> int:
    """
    Propagates unambiguous gender (and matching voice_id) to NPC IDs whose gender is missing
    (e.g. instanced/mission companion variants referenced only in quests.xml) when all known
    entries sharing the same name_en (and matching race) unanimously agree on one gender.
    """
    from assign_voices import get_deterministic_voice_id

    donors_by_name: dict[str, list[tuple]] = {}
    for row in npcs_dict.values():
        name_en = row[1]
        gender = (row[5] or "").strip().upper()
        if name_en and gender in ("MALE", "FEMALE"):
            donors_by_name.setdefault(name_en, []).append(row)

    updated = 0
    for nid, row in list(npcs_dict.items()):
        _, name_en, name_de, name_fr, name_es, gender, race, url, voice_id = row
        if not name_en or (gender or "").strip():
            continue

        donors = donors_by_name.get(name_en)
        if not donors:
            continue

        if race:
            race_low = race.strip().lower()
            matching_donors = [d for d in donors if not d[6] or d[6].strip().lower() == race_low]
        else:
            matching_donors = donors

        if not matching_donors:
            continue

        distinct_genders = {(d[5] or "").strip().upper() for d in matching_donors if (d[5] or "").strip()}
        if len(distinct_genders) != 1:
            continue

        inferred_gender = next(iter(distinct_genders))
        inferred_race = race
        if not inferred_race:
            distinct_races = {d[6].strip() for d in matching_donors if d[6] and d[6].strip()}
            if len(distinct_races) == 1:
                inferred_race = next(iter(distinct_races))

        clean_name = name_en.strip("'\"` \t\r\n")
        custom = next(
            (
                custom_overrides[k]
                for name in (str(nid), name_en, clean_name, name_de, name_fr, name_es)
                if name
                for k in (name, name.lower())
                if k in custom_overrides
            ),
            {},
        )
        if custom.get("voice_id"):
            inferred_voice = custom["voice_id"]
        else:
            distinct_voices = {d[8] for d in matching_donors if d[8]}
            if len(distinct_voices) == 1:
                inferred_voice = next(iter(distinct_voices))
            else:
                inferred_voice = get_deterministic_voice_id(
                    nid, inferred_gender, inferred_race, voice_pools, default_narrator, name_en=name_en
                )

        npcs_dict[nid] = (nid, name_en, name_de, name_fr, name_es, inferred_gender, inferred_race, url, inferred_voice)
        updated += 1

    return updated


def _build_database(conn, src_dir, output_db, app_version, meta):
    from update_sources import localized_labels
    from assign_voices import load_voice_pools, get_deterministic_voice_id
    from pack_catalog import PACK_DEFINITIONS, classify_quest_pack

    start_time = time.time()
    logger.info("Starting LOTRO-TTS SQLite database generation")
    # Performance tuning for fast bulk insert
    conn.execute("PRAGMA synchronous = OFF;")
    conn.execute("PRAGMA journal_mode = MEMORY;")

    create_schema(conn)

    npc_dir = find_dir_case_insensitive(src_dir, "npc")
    quests_dir = find_dir_case_insensitive(src_dir, "quests")

    if not npc_dir.exists():
        logger.error(f"NPC directory not found at: {npc_dir}")
        sys.exit(1)
    if not quests_dir.exists():
        logger.error(f"Quests directory not found at: {quests_dir}")
        sys.exit(1)

    # -------------------------------------------------------------
    # 1. Parse localized NPC XML files (npc_de.xml, npc_en.xml, npc_fr.xml, npc_es.xml)
    # -------------------------------------------------------------
    logger.info("Parsing localized NPC files (en, de, fr, es)")
    t0 = time.time()
    npc_localized_names: dict[str, dict[int, str]] = {"en": {}, "de": {}, "fr": {}, "es": {}}

    for lang in LANGUAGES:
        lang_file = find_file_case_insensitive(npc_dir, f"npc_{lang}.xml")

        count = 0
        for elem in localized_labels(lang_file, lang):
            key = elem.attrib.get("key", "")
            # Only purely numeric keys are NPC IDs; keys with colons are titles
            if key.isdigit():
                npc_localized_names[lang][int(key)] = clean_text(elem.attrib.get("value"))
                count += 1
        logger.info(f"  Loaded {count} NPC names for '{lang}' from {lang_file.name}")

    logger.info(f"Localized NPC names loaded in {time.time() - t0:.2f}s")

    # -------------------------------------------------------------
    # 2. Parse NPC.xml and prepare NPCs table rows
    # -------------------------------------------------------------
    logger.info("Parsing NPC.xml")
    t0 = time.time()
    npc_file = find_file_case_insensitive(npc_dir, "npc.xml")
    if not npc_file.exists():
        logger.error(f"NPC.xml not found at: {npc_file}")
        sys.exit(1)

    # Load scraped races cache if available
    json_cache = npc_dir / "npc_races.json"
    cached_races: dict[str, dict] = {}
    if json_cache.exists():
        try:
            with open(json_cache, "r", encoding="utf-8") as f:
                data = json.load(f)
                for k, v in data.items():
                    if v.get("race"):
                        cached_races[k] = v
            logger.info(f"Loaded {len(cached_races)} cached races from {json_cache.name}")
        except Exception as e:
            logger.warning(f"Could not load races cache from {json_cache}: {e}")

    # Load custom user NPC overrides if available (src/npc/npc_races_custom.json)
    custom_cache = npc_dir / "npc_races_custom.json"
    custom_overrides: dict[str, dict] = {}
    if custom_cache.exists():
        try:
            with open(custom_cache, "r", encoding="utf-8") as f:
                cdata = json.load(f)
                for k, v in cdata.items():
                    if str(k).startswith("_"):
                        continue
                    clean_k = str(k).strip().strip("'\"`")
                    if isinstance(v, str):
                        custom_overrides[clean_k] = {"race": v}
                        custom_overrides[clean_k.lower()] = {"race": v}
                    elif isinstance(v, dict):
                        custom_overrides[clean_k] = v
                        custom_overrides[clean_k.lower()] = v
            if custom_overrides:
                logger.info(f"Loaded {len(custom_overrides)} custom NPC overrides from {custom_cache.name}")
        except Exception as e:
            logger.warning(f"Could not load custom overrides from {custom_cache}: {e}")

    # Load voice profile pools directly from curated voices library
    voices_base_dir = Path(__file__).resolve().parent.parent / "data" / "voices"
    voice_pools, default_narrator = load_voice_pools(voices_base_dir)

    npcs_dict: dict[int, tuple] = {}
    custom_applied_count = 0
    for _, elem in ET.iterparse(npc_file, events=("end",)):
        if elem.tag == "NPC":
            nid_str = elem.attrib.get("id")
            if nid_str and nid_str.isdigit():
                nid = int(nid_str)
                name_en = npc_localized_names["en"].get(nid) or clean_text(elem.attrib.get("name"))
                name_de = npc_localized_names["de"].get(nid)
                name_fr = npc_localized_names["fr"].get(nid)
                name_es = npc_localized_names["es"].get(nid)
                clean_name = name_en.strip("'\"` \t\r\n") if name_en else ""
                race_info = (cached_races.get(clean_name) or cached_races.get(name_en) or {}) if name_en else {}
                # Verified gender overrides in npc_races.json take precedence over noisy NPC.xml defaults
                gender = race_info.get("gender") or elem.attrib.get("gender")
                race = elem.attrib.get("race") or race_info.get("race")
                url = elem.attrib.get("url") or race_info.get("url")

                # Match custom overrides by ID (str or int) or any localized/clean name
                custom = (
                    custom_overrides.get(nid_str)
                    or custom_overrides.get(str(nid))
                    or (clean_name and (custom_overrides.get(clean_name) or custom_overrides.get(clean_name.lower())))
                    or (name_en and (custom_overrides.get(name_en) or custom_overrides.get(name_en.lower())))
                    or (name_de and (custom_overrides.get(name_de) or custom_overrides.get(name_de.lower())))
                    or (name_fr and (custom_overrides.get(name_fr) or custom_overrides.get(name_fr.lower())))
                    or (name_es and (custom_overrides.get(name_es) or custom_overrides.get(name_es.lower())))
                    or {}
                )
                if custom:
                    custom_applied_count += 1
                    if custom.get("race"):
                        race = custom["race"]
                    if custom.get("gender"):
                        gender = custom["gender"]
                    if custom.get("url"):
                        url = custom["url"]

                custom_voice_id = custom.get("voice_id")
                if custom_voice_id:
                    voice_id = custom_voice_id
                else:
                    voice_id = get_deterministic_voice_id(nid, gender, race, voice_pools, default_narrator, name_en=name_en)

                npcs_dict[nid] = (nid, name_en, name_de, name_fr, name_es, gender, race, url, voice_id)
        elem.clear()

    if custom_applied_count > 0:
        logger.info(f"Applied {custom_applied_count} custom NPC overrides from {custom_cache.name}")

    logger.info(f"Loaded {len(npcs_dict)} NPCs from NPC.xml in {time.time() - t0:.2f}s")

    # -------------------------------------------------------------
    # 3. Parse localized Quests XML files (quests_de.xml, quests_en.xml, quests_fr.xml, quests_es.xml)
    # -------------------------------------------------------------
    logger.info("Parsing localized Quest files (en, de, fr, es)")
    t0 = time.time()
    quest_labels: dict[str, dict[str, str]] = {"en": {}, "de": {}, "fr": {}, "es": {}}

    for lang in LANGUAGES:
        lang_file = find_file_case_insensitive(quests_dir, f"quests_{lang}.xml")

        count = 0
        for elem in localized_labels(lang_file, lang):
            k = elem.attrib.get("key", "")
            v = clean_text(elem.attrib.get("value"))
            stripped_k = strip_key_prefix(k)
            if stripped_k:
                quest_labels[lang][stripped_k] = v
                count += 1
        logger.info(f"  Loaded {count} labels for '{lang}' from {lang_file.name}")

    logger.info(f"Localized Quest labels loaded in {time.time() - t0:.2f}s")

    # -------------------------------------------------------------
    # 4. Parse quests.xml and build Quests, Packs and Quest_Texts
    # -------------------------------------------------------------
    logger.info("Parsing quests.xml")
    t0 = time.time()
    quests_file = find_file_case_insensitive(quests_dir, "quests.xml")
    if not quests_file.exists():
        logger.error(f"quests.xml not found at: {quests_file}")
        sys.exit(1)

    quests_rows: list[tuple] = []
    quest_texts_dict: dict[str, tuple] = {}
    extra_referenced_npcs: dict[int, str] = {}

    for _, quest_elem in ET.iterparse(quests_file, events=("end",)):
        if quest_elem.tag == "quest":
            qid_str = quest_elem.attrib.get("id")
            if not qid_str or not qid_str.isdigit():
                quest_elem.clear()
                continue

            qid = int(qid_str)
            qname = clean_text(quest_elem.attrib.get("name"))
            title_en = quest_labels["en"].get(str(qid)) or qname
            title_de = quest_labels["de"].get(str(qid))
            title_fr = quest_labels["fr"].get(str(qid))
            title_es = quest_labels["es"].get(str(qid))

            cat_str = quest_elem.attrib.get("category", "")
            cat_id = int(cat_str) if cat_str.isdigit() else None
            cat_info = meta["categories"].get(cat_id, {}) if cat_id is not None else {}
            cat_en = cat_info.get("en", f"Category {cat_id}" if cat_id is not None else "")
            cat_de = cat_info.get("de", cat_en)
            cat_fr = cat_info.get("fr", cat_en)
            cat_es = cat_info.get("es", cat_en)

            lv_str = quest_elem.attrib.get("level", "")
            lv = int(lv_str) if lv_str.lstrip("-").isdigit() else None

            reg_id = None
            for map_el in quest_elem.findall("map"):
                r_s = map_el.attrib.get("region", "")
                if r_s.isdigit():
                    reg_id = int(r_s)
                    break
            reg_info = meta["regions"].get(reg_id, {}) if reg_id is not None else {}
            reg_en = reg_info.get("en", "")
            reg_de = reg_info.get("de", reg_en)
            reg_fr = reg_info.get("fr", reg_en)
            reg_es = reg_info.get("es", reg_en)

            ws_str = quest_elem.attrib.get("webStoreItemID", "")
            ws_id = int(ws_str) if ws_str.isdigit() else None
            ws_name = meta["webstore"].get(ws_id, "") if ws_id is not None else ""

            sc_str = quest_elem.attrib.get("scope", "")
            scope = int(sc_str) if sc_str.isdigit() else None
            repeatable = 1 if quest_elem.attrib.get("repeatable") else 0
            instanced = 1 if quest_elem.attrib.get("instanced") else 0

            pack_id = classify_quest_pack(
                category_id=cat_id,
                cat_name_en=cat_en,
                level=lv,
                region_id=reg_id,
                web_store_name=ws_name,
            )

            quests_rows.append((
                qid, title_en, title_de, title_fr, title_es,
                lv, cat_id, cat_en, cat_de, cat_fr, cat_es,
                reg_id, reg_en, reg_de, reg_fr, reg_es,
                ws_id, ws_name, scope, repeatable, instanced, pack_id,
            ))

            order_idx = 1

            # 4a. Description
            desc_key = quest_elem.attrib.get("description")
            if desc_key:
                tid = strip_key_prefix(desc_key)
                quest_texts_dict[tid] = (
                    tid,
                    qid,
                    "description",
                    None,
                    quest_labels["en"].get(tid),
                    quest_labels["de"].get(tid),
                    quest_labels["fr"].get(tid),
                    quest_labels["es"].get(tid),
                    order_idx,
                    None
                )
                order_idx += 1

            # 4b. Each quest giver can have a different localized introduction.
            for bestower in quest_elem.findall("bestower"):
                b_text = bestower.attrib.get("text")
                b_npc_str = bestower.attrib.get("npcId")
                b_npc_id = int(b_npc_str) if b_npc_str and b_npc_str.isdigit() else None
                if b_npc_id and b_npc_id not in npcs_dict:
                    extra_referenced_npcs[b_npc_id] = clean_text(bestower.attrib.get("npcName"))
                if b_text:
                    tid = strip_key_prefix(b_text)
                    # Two quests can share a localization key (Practice Makes Perfect).
                    # Keep separate dialogue IDs while reading the same translated label.
                    row_id = tid if tid not in quest_texts_dict else f"{tid}@{qid}:{order_idx}"
                    quest_texts_dict[row_id] = (
                        row_id,
                        qid,
                        "bestower",
                        b_npc_id,
                        quest_labels["en"].get(tid),
                        quest_labels["de"].get(tid),
                        quest_labels["fr"].get(tid),
                        quest_labels["es"].get(tid),
                        order_idx,
                        None
                    )
                    order_idx += 1

            # 4c. Objectives and Objective Dialogs
            objectives = quest_elem.find("objectives")
            if objectives is not None:
                for obj in objectives.findall("objective"):
                    obj_idx_str = obj.attrib.get("index")
                    obj_idx = int(obj_idx_str) if obj_idx_str and obj_idx_str.isdigit() else None

                    # Objective text
                    obj_text = obj.attrib.get("text")
                    if obj_text:
                        tid = strip_key_prefix(obj_text)
                        quest_texts_dict[tid] = (
                            tid,
                            qid,
                            "objective",
                            None,
                            quest_labels["en"].get(tid),
                            quest_labels["de"].get(tid),
                            quest_labels["fr"].get(tid),
                            quest_labels["es"].get(tid),
                            order_idx,
                            obj_idx
                        )
                        order_idx += 1

                    # Dialogs inside objective
                    for dlg in obj.findall("dialog"):
                        dlg_text = dlg.attrib.get("text")
                        dlg_npc_str = dlg.attrib.get("npcId")
                        dlg_npc_id = int(dlg_npc_str) if dlg_npc_str and dlg_npc_str.isdigit() else None
                        if dlg_npc_id and dlg_npc_id not in npcs_dict:
                            extra_referenced_npcs[dlg_npc_id] = clean_text(dlg.attrib.get("npcName"))
                        if dlg_text:
                            tid = strip_key_prefix(dlg_text)
                            quest_texts_dict[tid] = (
                                tid,
                                qid,
                                "dialog",
                                dlg_npc_id,
                                quest_labels["en"].get(tid),
                                quest_labels["de"].get(tid),
                                quest_labels["fr"].get(tid),
                                quest_labels["es"].get(tid),
                                order_idx,
                                obj_idx
                            )
                            order_idx += 1

            # 4d. EndDialog
            end_dlg = quest_elem.find("endDialog")
            if end_dlg is not None:
                ed_text = end_dlg.attrib.get("text")
                ed_npc_str = end_dlg.attrib.get("npcId")
                ed_npc_id = int(ed_npc_str) if ed_npc_str and ed_npc_str.isdigit() else None
                if ed_npc_id and ed_npc_id not in npcs_dict:
                    extra_referenced_npcs[ed_npc_id] = clean_text(end_dlg.attrib.get("npcName"))
                if ed_text:
                    tid = strip_key_prefix(ed_text)
                    quest_texts_dict[tid] = (
                        tid,
                        qid,
                        "dialog",
                        ed_npc_id,
                        quest_labels["en"].get(tid),
                        quest_labels["de"].get(tid),
                        quest_labels["fr"].get(tid),
                        quest_labels["es"].get(tid),
                        order_idx,
                        None
                    )
                    order_idx += 1

            # 4e. CompletionComment
            comp_comment = quest_elem.find("completionComment")
            if comp_comment is not None:
                cc_npc = comp_comment.find("npc")
                cc_npc_id = None
                if cc_npc is not None:
                    cc_npc_str = cc_npc.attrib.get("npcId")
                    cc_npc_id = int(cc_npc_str) if cc_npc_str and cc_npc_str.isdigit() else None
                    if cc_npc_id and cc_npc_id not in npcs_dict:
                        extra_referenced_npcs[cc_npc_id] = clean_text(cc_npc.attrib.get("npcName"))
                for cc_text in comp_comment.findall("text"):
                    t_val = cc_text.attrib.get("text")
                    if t_val:
                        tid = strip_key_prefix(t_val)
                        quest_texts_dict[tid] = (
                            tid,
                            qid,
                            "dialog",
                            cc_npc_id,
                            quest_labels["en"].get(tid),
                            quest_labels["de"].get(tid),
                            quest_labels["fr"].get(tid),
                            quest_labels["es"].get(tid),
                            order_idx,
                            None
                        )
                        order_idx += 1

            quest_elem.clear()

    repaired_placeholders = _repair_dropped_placeholders(quest_texts_dict)
    if repaired_placeholders:
        logger.info(f"Repaired {repaired_placeholders} dropped upstream player/race/class placeholders")

    logger.info(f"Parsed {len(quests_rows)} quests and {len(quest_texts_dict)} texts in {time.time() - t0:.2f}s")

    # Add any referenced quest-giving entities/objects to NPCs to preserve foreign key integrity
    # Only inherit translations from one unambiguous source with matching race.
    # Identity, gender and voice cannot be inferred safely from a shared name.
    by_name = {}
    for row in npcs_dict.values():
        key = row[1]
        by_name[key] = row if key not in by_name else None
    for nid, name_en in extra_referenced_npcs.items():
        if nid not in npcs_dict:
            clean_name = name_en.strip("'\"` \t\r\n") if name_en else ""
            race_info = (cached_races.get(clean_name) or cached_races.get(name_en) or {}) if name_en else {}
            donor = by_name.get(name_en) if name_en else None
            if donor and (not race_info.get("race") or donor[6] != race_info["race"] or any(
                    npc_localized_names[lang].get(nid) not in (None, donor[i])
                    for i, lang in enumerate(("de", "fr", "es"), start=2))):
                donor = None
            names = [npc_localized_names[lang].get(nid) or (donor[i] if donor else None)
                     for i, lang in enumerate(("de", "fr", "es"), start=2)]
            custom = next((custom_overrides[k] for name in (str(nid), name_en, clean_name, *names)
                           if name for k in (name, name.lower()) if k in custom_overrides), {})
            race = custom.get("race") or race_info.get("race")
            gender = custom.get("gender") or race_info.get("gender")
            voice_id = custom.get("voice_id") or get_deterministic_voice_id(
                nid, gender, race, voice_pools, default_narrator, name_en=name_en)
            npcs_dict[nid] = (nid, name_en, *names, gender, race,
                               custom.get("url") or race_info.get("url"), voice_id)
    backfilled = _backfill_missing_npc_metadata(npcs_dict, custom_overrides, voice_pools, default_narrator)
    if backfilled:
        logger.info(f"Backfilled unambiguous gender/voice for {backfilled} duplicate-name NPC IDs")
    logger.info(f"Total NPCs (including quest interactables): {len(npcs_dict)}")

    # -------------------------------------------------------------
    # 5. Insert rows into SQLite
    # -------------------------------------------------------------
    logger.info("Writing data to SQLite database")
    t0 = time.time()
    cur = conn.cursor()
    cur.executemany(
        "INSERT INTO Packs VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (
                p["pack_id"],
                p["sort_order"],
                p["tier"],
                p["name_de"],
                p["name_en"],
                p["level_range"],
                p["description"],
            )
            for p in PACK_DEFINITIONS
        ],
    )
    cur.executemany("INSERT INTO NPCs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", npcs_dict.values())
    cur.executemany("INSERT INTO Quests VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", quests_rows)
    cur.executemany("INSERT INTO Quest_Texts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", quest_texts_dict.values())
    missing = missing_languages(conn)
    if missing:
        raise RuntimeError("Missing language data: " + ", ".join(missing))
    conn.commit()
    logger.info(f"Database insertion completed in {time.time() - t0:.2f}s")

    # -------------------------------------------------------------
    # 6. Verify Foreign Key constraints
    # -------------------------------------------------------------
    logger.info("Validating Foreign Key constraints")
    cur.execute("PRAGMA foreign_key_check;")
    fk_violations = cur.fetchall()
    if fk_violations:
        raise RuntimeError(f"Found {len(fk_violations)} foreign key violations: {fk_violations[:5]}")
    else:
        logger.info("Foreign key check passed: 0 violations.")

    # -------------------------------------------------------------
    # 7. Store version metadata, create indexes & finalize SQLite settings
    # -------------------------------------------------------------
    base_dir = Path(__file__).resolve().parent.parent
    resolved_app_version = resolve_app_version(base_dir, app_version)
    fp_info = compute_db_sources_info(src_dir, voices_base_dir, base_dir)
    built_at_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    meta_rows = [
        ("schema_version", str(DB_SCHEMA_VERSION)),
        ("built_app_version", resolved_app_version),
        ("built_at_utc", built_at_utc),
        ("core_fingerprint", fp_info["core_fingerprint"]),
        ("quests_fingerprint", fp_info["quests_fingerprint"]),
        ("npc_count", str(len(npcs_dict))),
        ("quest_count", str(len(quests_rows))),
    ]
    cur.executemany("INSERT OR REPLACE INTO Meta (key, value) VALUES (?, ?)", meta_rows)
    conn.execute(f"PRAGMA user_version = {DB_SCHEMA_VERSION};")

    logger.info("Creating database indexes")
    t0 = time.time()
    create_indexes(conn)
    create_opening_index(conn)
    conn.commit()
    logger.info(f"Indexes created in {time.time() - t0:.2f}s")

    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA journal_mode = DELETE;")
    conn.commit()

    db_size_mb = output_db.stat().st_size / (1024 * 1024)
    total_time = time.time() - start_time
    logger.info(
        f"Database generated successfully: {output_db} ({db_size_mb:.2f} MB | "
        f"Version: {resolved_app_version} | Schema: v{DB_SCHEMA_VERSION})"
    )
    logger.info(f"Completed in {total_time:.2f} seconds.")


def main():
    # Automatically locate project root based on scripts folder location
    script_dir = Path(__file__).resolve().parent
    default_root = script_dir.parent

    parser = argparse.ArgumentParser(description="Generate LOTRO-TTS SQLite database from XML sources.")
    parser.add_argument(
        "--src",
        type=Path,
        default=default_root / "src",
        help="Path to the 'src' directory containing 'npc' and 'quests' subfolders."
    )
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=default_root / "data" / "lotro.db",
        help="Path to the target SQLite database file (default: data/lotro.db)."
    )
    parser.add_argument(
        "--app-version",
        type=str,
        default=None,
        help="Application version tag recorded in the Meta table."
    )
    parser.add_argument(
        "--check-status",
        action="store_true",
        help="Check database metadata & source freshness without modifying the database."
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output --check-status results as JSON."
    )
    parser.add_argument(
        "--quiet",
        "-q",
        action="store_true",
        help="Run silently, showing only warnings and errors."
    )

    args = parser.parse_args()

    if args.check_status:
        status = check_database_status(args.output, src_dir=args.src, base_dir=default_root, app_version=args.app_version)
        if args.json:
            print(json.dumps(status, ensure_ascii=False))
        else:
            print(
                f"Status: {status['status']} | Built: {status['built_app_version'] or 'n/a'} | "
                f"Schema: {status['schema_version']} | {status['reason']}"
            )
        return

    if args.quiet:
        logger.setLevel(logging.WARNING)

    try:
        generate_database(args.src, args.output, app_version=args.app_version)
    except Exception as exc:
        logger.error("Database build failed: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
