#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LOTRO-TTS Source XML Updater
Downloads and updates source XML files from the LotroCompanion GitHub repository.
Supports ETags for conditional downloads to save bandwidth and time.
"""

import argparse
from http.client import IncompleteRead
import json
import logging
import tempfile
import sys
import xml.etree.ElementTree as ET
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

# The Windows embedded runtime may omit the script directory.
scripts_dir = str(Path(__file__).resolve().parent)
if scripts_dir not in sys.path:
    sys.path.insert(0, scripts_dir)

from pack_catalog import read_metadata_xml

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%H:%M:%S"
)
logger = logging.getLogger("LOTRO-TTS-Updater")

# GitHub source URLs mapped to local relative file paths
SOURCES = [
    # LOTRO-TTS official NPC metadata & pronunciation data (user *_custom.json files are never touched)
    {
        "name": "npc_races.json",
        "rel_path": Path("npc") / "npc_races.json",
        "url": "https://raw.githubusercontent.com/ElianMoirtide/LOTRO-TTS/main/src/npc/npc_races.json",
    },
    {
        "name": "pronunciation.json",
        "rel_path": Path("data") / "pronunciation.json",
        "root": "base",
        "url": "https://raw.githubusercontent.com/ElianMoirtide/LOTRO-TTS/main/data/pronunciation.json",
        "optional": True,
    },
    # NPC data
    {
        "name": "npc.xml",
        "rel_path": Path("npc") / "npc.xml",
        "url": "https://github.com/LotroCompanion/lotro-data/raw/refs/heads/master/lore/NPCs.xml"
    },
    {
        "name": "npc_de.xml",
        "rel_path": Path("npc") / "npc_de.xml",
        "url": "https://github.com/LotroCompanion/lotro-data/raw/refs/heads/master/lore/labels/de/npc.xml"
    },
    {
        "name": "npc_en.xml",
        "rel_path": Path("npc") / "npc_en.xml",
        "url": "https://github.com/LotroCompanion/lotro-data/raw/refs/heads/master/lore/labels/en/npc.xml"
    },
    {
        "name": "npc_fr.xml",
        "rel_path": Path("npc") / "npc_fr.xml",
        "url": "https://github.com/LotroCompanion/lotro-data/raw/refs/heads/master/lore/labels/fr/npc.xml"
    },
    {
        "name": "npc_es.xml",
        "rel_path": Path("npc") / "npc_es.xml",
        "url": "https://github.com/LotroCompanion/lotro-data/raw/refs/heads/master/lore/labels/es/npc.xml"
    },
    # Quest data
    {
        "name": "quests.xml",
        "rel_path": Path("quests") / "quests.xml",
        "url": "https://github.com/LotroCompanion/lotro-data/raw/refs/heads/master/lore/quests.xml"
    },
    {
        "name": "quests_de.xml",
        "rel_path": Path("quests") / "quests_de.xml",
        "url": "https://github.com/LotroCompanion/lotro-data/raw/refs/heads/master/lore/labels/de/quests.xml"
    },
    {
        "name": "quests_en.xml",
        "rel_path": Path("quests") / "quests_en.xml",
        "url": "https://github.com/LotroCompanion/lotro-data/raw/refs/heads/master/lore/labels/en/quests.xml"
    },
    {
        "name": "quests_fr.xml",
        "rel_path": Path("quests") / "quests_fr.xml",
        "url": "https://github.com/LotroCompanion/lotro-data/raw/refs/heads/master/lore/labels/fr/quests.xml"
    },
    {
        "name": "quests_es.xml",
        "rel_path": Path("quests") / "quests_es.xml",
        "url": "https://github.com/LotroCompanion/lotro-data/raw/refs/heads/master/lore/labels/es/quests.xml"
    },
    # LotroCompanion Pack & Metadata (categories, regions, webStoreItems, dungeons)
    {
        "name": "QuestCategory.xml",
        "rel_path": Path("meta") / "QuestCategory.xml",
        "url": "https://github.com/LotroCompanion/lotro-data/raw/refs/heads/master/lore/enums/QuestCategory.xml"
    },
    {
        "name": "QuestScope.xml",
        "rel_path": Path("meta") / "QuestScope.xml",
        "url": "https://github.com/LotroCompanion/lotro-data/raw/refs/heads/master/lore/enums/QuestScope.xml",
        "optional": True,
    },
    {
        "name": "geoAreas.xml",
        "rel_path": Path("meta") / "geoAreas.xml",
        "url": "https://github.com/LotroCompanion/lotro-data/raw/refs/heads/master/lore/geoAreas.xml"
    },
    {
        "name": "webStoreItems.xml",
        "rel_path": Path("meta") / "webStoreItems.xml",
        "url": "https://github.com/LotroCompanion/lotro-data/raw/refs/heads/master/lore/webStoreItems.xml"
    },
    {
        "name": "dungeons.xml",
        "rel_path": Path("meta") / "dungeons.xml",
        "url": "https://github.com/LotroCompanion/lotro-data/raw/refs/heads/master/lore/dungeons.xml",
        "optional": True,
    },
]

for _lang in ("en", "de", "fr", "es"):
    SOURCES.extend([
        {
            "name": f"labels_{_lang}_geoAreas.xml",
            "rel_path": Path("meta") / f"labels_{_lang}_geoAreas.xml",
            "url": f"https://github.com/LotroCompanion/lotro-data/raw/refs/heads/master/lore/labels/{_lang}/geoAreas.xml",
            "optional": True,
        },
        {
            "name": f"labels_{_lang}_webStoreItems.xml",
            "rel_path": Path("meta") / f"labels_{_lang}_webStoreItems.xml",
            "url": f"https://github.com/LotroCompanion/lotro-data/raw/refs/heads/master/lore/labels/{_lang}/webStoreItems.xml",
            "optional": True,
        },
        {
            "name": f"labels_{_lang}_enum-QuestCategory.xml",
            "rel_path": Path("meta") / f"labels_{_lang}_enum-QuestCategory.xml",
            "url": f"https://github.com/LotroCompanion/lotro-data/raw/refs/heads/master/lore/labels/{_lang}/enum-QuestCategory.xml",
            "optional": True,
        },
    ])


def load_etags(cache_file: Path) -> dict:
    if cache_file.exists():
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_etags(cache_file: Path, etags: dict):
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        with open(cache_file, "w", encoding="utf-8") as f:
            json.dump(etags, f, indent=2)
    except Exception as e:
        logger.warning(f"Could not save ETag cache: {e}")


def format_bytes(num_bytes: int) -> str:
    """Formats bytes to human-readable string (KB, MB)."""
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def download_file(url: str, target_path: Path, cached_etag: str | None, force: bool = False, is_parallel: bool = False, optional: bool = False) -> tuple[bool, str | None]:
    """Retry transient failures without replacing a working local file."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(3):
        try:
            with tempfile.TemporaryDirectory(dir=target_path.parent, prefix=".download-") as work:
                return _download_once(url, target_path, Path(work) / target_path.name,
                                      cached_etag, force, is_parallel)
        except urllib.error.HTTPError as exc:
            if exc.code == 304 and target_path.is_file() and cached_etag and not force:
                return False, cached_etag
            if exc.code == 404 and optional:
                logger.info("Skipping unpublished optional file %s", target_path.name)
                return False, None
            if attempt == 2 or (exc.code < 500 and exc.code not in (408, 429)):
                raise
            logger.warning("Retrying %s after HTTP %d", target_path.name, exc.code)
        except (OSError, ValueError, ET.ParseError, IncompleteRead) as exc:
            if attempt == 2:
                raise
            logger.warning("Retrying %s after %s", target_path.name, exc)
        time.sleep(2 ** attempt)


def _download_once(url, target_path, temp_path, cached_etag, force, is_parallel):
    headers = {
        "User-Agent": "LOTRO-TTS-Updater"
    }

    # Only use conditional request if the local target file actually exists
    if not force and cached_etag and target_path.exists():
        headers["If-None-Match"] = cached_etag

    req = urllib.request.Request(url, headers=headers)

    with urllib.request.urlopen(req, timeout=30) as resp:
        # 200 OK -> New file to download
        etag = resp.headers.get("ETag")
        total_size = resp.headers.get("Content-Length")
        total_bytes = int(total_size) if total_size and total_size.isdigit() else 0

        downloaded_bytes = 0
        chunk_size = 128 * 1024  # 128 KB
        start_time = time.time()
        last_print = start_time

        size_str = format_bytes(total_bytes) if total_bytes else "unknown size"
        if not is_parallel:
            print(f"  Downloading {target_path.name} ({size_str})")
        else:
            logger.info(f"  Downloading {target_path.name} ({size_str})")

        with open(temp_path, "wb") as f_out:
            while True:
                chunk = resp.read(chunk_size)
                if not chunk:
                    break
                f_out.write(chunk)
                downloaded_bytes += len(chunk)

                now = time.time()
                if not is_parallel and total_bytes and (now - last_print >= 0.5 or downloaded_bytes == total_bytes):
                    last_print = now
                    pct = (downloaded_bytes / total_bytes) * 100
                    speed = downloaded_bytes / max(0.001, (now - start_time))
                    speed_str = f"{format_bytes(int(speed))}/s"
                    print(f"\r    [{pct:5.1f}%] {format_bytes(downloaded_bytes)} / {format_bytes(total_bytes)} ({speed_str})", end="", flush=True)

        if not is_parallel and total_bytes:
            print()  # Newline after progress bar

        if not downloaded_bytes or (total_bytes and downloaded_bytes != total_bytes):
            raise ValueError(f"Incomplete download of {target_path.name}")
        if target_path.suffix == ".xml":
            # Validate the entire stream before replacing the cached source.
            if target_path.parent.name == "meta":
                read_metadata_xml(temp_path)
            elif target_path.stem.startswith(("npc_", "quests_")):
                for _ in localized_labels(temp_path, target_path.stem.split("_")[-1]):
                    pass
            else:
                for _, element in ET.iterparse(temp_path):
                    element.clear()
        elif target_path.suffix == ".json":
            with temp_path.open(encoding="utf-8") as source:
                if not isinstance(json.load(source), dict):
                    raise ValueError(f"Expected a JSON object in {target_path.name}")
        temp_path.replace(target_path)

        elapsed = max(0.01, time.time() - start_time)
        avg_speed = format_bytes(int(downloaded_bytes / elapsed))
        logger.info(f"  Saved {target_path.name} ({format_bytes(downloaded_bytes)}) in {elapsed:.1f}s ({avg_speed}/s)")
        return True, etag


def localized_labels(path: Path, language: str):
    """Validate both cached and downloaded translations while streaming the XML."""
    has_labels = False
    for _, element in ET.iterparse(path):
        if element.tag == "label":
            if element.get("value"):
                has_labels = True
            yield element
        elif element.tag == "labels" and element.get("locale") != language:
            raise ValueError(f"Wrong language in {path.name}, expected {language}")
        element.clear()
    if not has_labels:
        raise ValueError(f"No translations in {path.name}")


def update_all(src_dir: Path, force: bool = False, generate_db: bool = False, workers: int = 5,
               app_version: str | None = None, only: set[str] | None = None):
    """Updates all source XML & JSON data files in parallel using a thread pool."""
    start_time = time.time()
    base_dir = src_dir.parent
    logger.info("Updating LOTRO XML and JSON data")
    logger.info(f"Target directory: {src_dir}")
    logger.info(f"Parallel download threads: {workers}")

    cache_file = src_dir / ".etags.json"
    etags = load_etags(cache_file)
    sources = [item for item in SOURCES if only is None or item["name"] in only]
    failures = []
    updated_count = 0
    total_files = len(sources)

    def etag_key_for(item: dict) -> str:
        rel = item["rel_path"]
        return str(rel)

    def get_cached_etag(item: dict) -> str | None:
        key = etag_key_for(item)
        alt_key = key.replace("\\", "/") if "\\" in key else key.replace("/", "\\")
        return etags.get(key) or etags.get(alt_key)

    def process_source(idx: int, item: dict) -> tuple[dict, bool, str | None]:
        name = item["name"]
        target_root = base_dir if item.get("root") == "base" else src_dir
        target = target_root / item["rel_path"]
        url = item["url"]
        cached_etag = get_cached_etag(item)

        logger.info(f"[{idx}/{total_files}] Checking {name}")
        was_updated, new_etag = download_file(
            url, target, cached_etag, force=force, is_parallel=(workers > 1), optional=bool(item.get("optional"))
        )
        return item, was_updated, new_etag

    with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
        future_to_item = {
            executor.submit(process_source, idx, item): item
            for idx, item in enumerate(sources, start=1)
        }
        for future in as_completed(future_to_item):
            try:
                item, was_updated, new_etag = future.result()
                if new_etag:
                    etags[etag_key_for(item)] = new_etag
                if was_updated:
                    updated_count += 1
            except Exception as e:
                item = future_to_item[future]
                if item.get("optional"):
                    logger.warning("Optional file %s unavailable: %s", item["name"], e)
                else:
                    failures.append(item["name"])
                    logger.error("Error updating %s: %s", item["name"], e)

    save_etags(cache_file, etags)
    if failures:
        raise RuntimeError("Could not update required files: " + ", ".join(sorted(failures)))

    elapsed = time.time() - start_time
    logger.info(f"Update completed in {elapsed:.1f}s. {updated_count}/{total_files} file(s) updated.")

    if generate_db:
        logger.info("Automatically regenerating SQLite database")
        import generate_db as gen_module
        # Optional files may be unpublished. Do not retry them a second time in the same setup.
        gen_module.generate_database(src_dir, base_dir / "data" / "lotro.db",
                                     app_version=app_version, download_missing=False)


def main():
    script_dir = Path(__file__).resolve().parent
    default_root = script_dir.parent

    parser = argparse.ArgumentParser(description="Update LOTRO-TTS source XML & JSON data files from GitHub.")
    parser.add_argument(
        "--src",
        type=Path,
        default=default_root / "src",
        help="Path to the 'src' directory containing XML sources (default: src)."
    )
    parser.add_argument(
        "--force",
        "-f",
        action="store_true",
        help="Force download of all files even if unchanged."
    )
    parser.add_argument(
        "--generate-db",
        "-g",
        action="store_true",
        help="Automatically regenerate SQLite database after update."
    )
    parser.add_argument(
        "--app-version",
        type=str,
        default=None,
        help="App version label recorded in lotro.db metadata when regenerating the database."
    )
    parser.add_argument(
        "--workers",
        "-w",
        type=int,
        default=5,
        help="Number of concurrent download threads (default: 5)."
    )

    args = parser.parse_args()
    try:
        update_all(args.src, force=args.force, generate_db=args.generate_db,
                   workers=args.workers, app_version=args.app_version)
    except Exception as exc:
        logger.error("Data update failed: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()

