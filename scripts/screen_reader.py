#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LOTRO-TTS Screen Reader & OCR Pipeline (OS-Independent)
Extracts quest titles and dialogue texts from LOTRO windows.
Supports both Standard Quest windows and Instance / Dialogue windows.
"""

import os
import re
import sys
import sqlite3
import threading
import time
from functools import lru_cache, wraps
import unicodedata
import zlib
from array import array
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path
from dataclasses import dataclass
from typing import Optional, Tuple, Dict, Any, List, Set


def _words(text):
    folded = unicodedata.normalize("NFKD", text.casefold())
    return re.findall(r"\w+", re.sub(r"[\u0300-\u036f]", "", folded))


def opening_keys(text, *, scanning=False):
    """Index spaced four-word phrases, probe every offset to tolerate missing words.

    Only the lookup keys lose accents. Skip placeholders entirely so a character
    name or a gender variant cannot shift every subsequent phrase out of reach.
    """
    head = re.sub(r"\$\{[^}]*\}", " ", text[:512])
    words = _words(head)
    for i in range(0, min(len(words) - 3, 40 if scanning else 24), 1 if scanning else 4):
        yield zlib.crc32(" ".join(words[i:i + 4]).encode())


def normalize_text_for_matching(text: str) -> str:
    """Normalizes umlauts, ligatures and accents to simplified ASCII lowercase for robust fuzzy matching."""
    if not text:
        return ""
    text = text.lower()
    text = text.replace("ß", "ss").replace("æ", "ae").replace("œ", "oe")
    # Decompose unicode characters (ä->a, ö->o, ü->u, ê->e, é->e, ñ->n, etc.)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    # Remove all non-alphanumeric characters
    text = re.sub(r"[^a-z0-9]", "", text)
    return text


# Normalized prefixes for HUD notifications that must never be mistaken for an open dialog window
HUD_ALERT_PREFIXES = (
    "questavailable",
    "availablequest",
    "availablequests",
    "pendingquest",
    "pendingquests",
    "aufgabeverfugbar",
    "verfugbareaufgabe",
    "verfugbareaufgaben",
    "quetedisponible",
    "quetesdisponibles",
    "quetesenattente",
    "misiondisponible",
    "misionesdisponibles",
    "misionespendientes",
    "misioncompletada",
    "hazanacompletada",
    "questcompleted",
    "aufgabeabgeschlossen",
    "queteterminee",
    "deedcompleted",
    "tatabgeschlossen",
    "newtitle",
)

# Normalized prefixes/tokens for Quest metadata lines right below the dialog title bar
LEVEL_META_PREFIXES = (
    "questlevel",
    "aufgabenstufe",
    "niveaudequete",
    "niveldemision",
    "niveldelamision",
    "nivelmision",
    "tiposolo",
    "tipoensolitario",
    "tipocomunidad",
    "typesolo",
    "typsolo",
    "typefellowship",
    "typgefahrten",
    "typesmallfellowship",
    "typeraid",
    "typepetitecommunaute",
    "typecommunaute",
    "type",
    "tyti",
    "repeatable",
    "wiederholbar",
    "repetable",
)

# Normalized prefixes that belong to Item Tooltips / character level bars (never Quest Level headers)
NON_QUEST_LEVEL_PREFIXES = (
    "niveauobjet",
    "niveaudobjet",
    "niveaumin",
    "niveaurequis",
    "niveaudutilisation",
    "itemlevel",
    "minimumlevel",
    "minlevel",
    "gegenstandsstufe",
    "mindeststufe",
    "niveldeobjeto",
    "nivelminimo",
)

# Normalized headers for the right-hand Objectives / Rewards column inside LOTRO Quest & Instance dialogs
OBJECTIVE_HEADERS = (
    "nextobjective",
    "currentobjective",
    "objectives",
    "nachstesziel",
    "aktuellesziel",
    "ziele",
    "prochainobjectif",
    "prochainsobjectifs",
    "prochain",
    "objectifsuivant",
    "objectifactuel",
    "objectifs",
    "siguienteobjetivo",
    "proximoobjetivo",
    "objetivosiguiente",
    "objetivoactual",
    "objetivos",
    "recompensas",
    "rewards",
    "belohnungen",
    "recompenses",
)

# Normalized action buttons at the bottom of LOTRO Quest & Instance dialogs
DIALOG_BUTTON_TOKENS = {
    "accept",
    "acceptquest",
    "decline",
    "declinequest",
    "continue",
    "continuequest",
    "finish",
    "finishquest",
    "complete",
    "cancel",
    "cancelquest",
    "later",
    "close",
    "travelnow",
    "travellater",
    "finishnow",
    "finishlater",
    "completequest",
    "completelater",
    "enter",
    "enternow",
    "enterlater",
    "launch",
    "annehmen",
    "aufgabeannehmen",
    "jetztannehmen",
    "spaterannehmen",
    "ablehnen",
    "fortsetzen",
    "jetztfortsetzen",
    "spaterfortsetzen",
    "weiter",
    "beenden",
    "aufgabebeenden",
    "jetztbeenden",
    "spaterbeenden",
    "abschliessen",
    "abbrechen",
    "schliessen",
    "betreten",
    "jetztbetreten",
    "spaterbetreten",
    "starten",
    "jetztreisen",
    "spaterreisen",
    "jetztabschliessen",
    "spaterabschliessen",
    "aufgabeabschliessen",
    "accepter",
    "accepterlaquete",
    "refuser",
    "refuserlaquete",
    "continuer",
    "continuerlaquete",
    "terminer",
    "terminermaintenant",
    "terminerplustard",
    "terminerlaquete",
    "finirmaintenant",
    "finirplustard",
    "annuler",
    "annulerlaquete",
    "fermer",
    "plustard",
    "voyagermaintenant",
    "voyagerplustard",
    "aceptar",
    "aceptarmision",
    "aceptarlamision",
    "rechazar",
    "rechazarlamision",
    "continuar",
    "terminar",
    "terminarahora",
    "terminarmastarde",
    "terminarlamision",
    "completarlamision",
    "finalizarlamision",
    "finalizar",
    "finalizarahora",
    "finalizarmastarde",
    "completar",
    "cancelar",
    "cerrar",
    "mastarde",
    "viajarahora",
    "viajarmastarde",
}

CHAT_LINE_RE = re.compile(
    r"^(\[(World|LFF|Trade|Kinship|General|Regional|OOC|Fellowship|Raid|Officer|Advice|Glff|"
    r"Welt|SNG|Handel|Sippe|Allgemein|Gefahrten|Gefährten|Schlachtzug|Beratung|"
    r"Monde|Confrerie|Confrérie|Commerce|Conseil|"
    r"Mundo|Comercio|Hermandad|Comunidad|Banda|Consejo)\]|"
    r"(To\s+\w+\s*:|Say\s*:|Screenshot\s*\[)|\d+\s*FPS\b)",
    re.IGNORECASE,
)

INSTANCE_TITLE_RE = re.compile(r"^(?:INSTANZ|INSTANCE|INSTANCIA)\b", re.IGNORECASE)

RADAR_COORD_RE = re.compile(
    r"\b\d{1,3}[.,]\d+\s*[NS]\b.*?\b\d{1,3}[.,]\d+\s*[EWO]\b|"
    r"^\s*\d{1,3}[.,]\d+\s*[NS]\s*[,;]?\s*\d{1,3}[.,]\d+\s*[EWO]\s*$",
    re.IGNORECASE,
)

# Unmistakable LOTRO Item Tooltip stat / metadata lines (EN / DE / FR / ES)
ITEM_TOOLTIP_LINE_RE = re.compile(
    r"^\s*("
    r"(?:item\s*level|minimum\s*level|gegenstandsstufe|mindeststufe|"
    r"niveau\s*d['’]?objet|niveau\s*objet|niveau\s*minimum|niveau\s*requis|"
    r"nivel\s*de\s*objeto|nivel\s*m[ií]nimo)\s*[:;\d]|"
    r"(?:bind\s+on\s+(?:acquire|equip)|bound\s+to\b|"
    r"beim\s+(?:aufheben|anlegen)\s+gebunden|gebunden\s+an\b|"
    r"li[eé]e?\s+[aà]\s+l['’]?(?:obtention|[eé]quipement)|li[eé]e?\s+[aà]\s+\S+|"
    r"se\s+liga\s+al\b|ligado\s+a\b)|"
    r"(?:equipped|ausger[uü]stet|[eé]quip[eé]\(?e?\)?|equipado)\s*$|"
    r"(?:damage|schaden|d[eé]g[aâ]ts|da[nñ]o)\s*[:;]|"
    r"(?:armour|armor|r[uü]stung|armure|armadura)\s*[:;]\s*\d+|"
    r"(?:durability|haltbarkeit|durabilit[eé]|durabilidad)\s*[:;]|"
    r"(?:worth|wert|valeur|valor)\s*[:;]|"
    r"(?:on\s+equip|beim\s+anlegen|port[eé])\s*[:;]|"
    r"\d+(?:[.,]\d+)?\s*(?:dps|sps)\b|"
    r"[+-]\d+(?:[.,]\d+)?%?\s+\w+"
    r")",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PlayerInfo:
    name: str = ""
    race: str = ""
    gender: str = ""
    player_class: str = ""


@dataclass(frozen=True)
class _QuestDialogue:
    quest_id: int
    title: str
    text_id: str
    kind: str
    npc_id: Optional[int]
    text: str
    names: Tuple[str, ...]


_OFFER_BUTTONS = {
    "en": ({"accept", "acceptquest"}, {"decline", "declinequest"}),
    "de": ({"annehmen", "aufgabeannehmen"}, {"ablehnen"}),
    "fr": ({"accepter", "accepterlaquete"}, {"refuser", "refuserlaquete"}),
    "es": ({"aceptar", "aceptarmision", "aceptarlamision"}, {"rechazar", "rechazarlamision"}),
}


def _is_offer(buttons, lang):
    """Only a pair of clear, adjacent controls identifies an offer."""
    accept, decline = _OFFER_BUTTONS.get(lang.lower(), ((), ()))
    controls = [b for b in buttons if b["text"].strip() != "Aa"]
    if len(controls) != 2 or any(b.get("conf", 0) < .85 for b in controls):
        return False
    a, b = sorted(controls, key=lambda c: c["x_min"])
    height = max(a["h"], b["h"])
    return (a["norm"] in accept and b["norm"] in decline
            and abs(a["center_y"] - b["center_y"]) <= height * .6
            and 0 <= b["x_min"] - a["x_max"] <= height * 8)


def _near_prefix(visible, words, i=0, j=0, edits=2):
    """Bounded word distance. Unseen trailing words never count as edits."""
    n, m = len(visible), len(words)
    if n - i > m - j + edits:
        return False
    while i < n and j < m and visible[i] == words[j]:
        i += 1
        j += 1
    if i == n or j == m:
        return n - i <= edits
    return edits > 0 and (
        _near_prefix(visible, words, i+1, j+1, edits-1)
        or _near_prefix(visible, words, i+1, j, edits-1)
        or _near_prefix(visible, words, i, j+1, edits-1)
    )


def _possible_prefix(visible, words, joined):
    """Keep rivals within two word edits or one hidden span, including a scrolled start."""
    n, m = len(visible), len(words)
    if _near_prefix(visible, words):
        return "near"
    if n > m:
        return None
    i = 0
    while i < n and visible[i] == words[i]:
        i += 1
    # Word boundaries prevent substring matches inside a longer word.
    if joined.find(" " + " ".join(visible[i:]) + " ", i + sum(map(len, words[:i]))) >= 0:
        return "gap"
    return None


def _visible_end(img, lines, objectives, buttons, height):
    """Confirm space after a complete line, never infer a speaker from whitespace."""
    if not lines or not objectives or not buttons or any(b.get("conf", 0) < .85 for b in lines):
        return False
    last = max(b["y_max"] for b in lines)
    footer = min(b["y_min"] for b in buttons)
    left = max(0, int(min(b["x_min"] for b in lines)))
    right = int(min(b["x_min"] for b in objectives) - height)
    top, bottom = int(last + height * .35), int(footer - height * 1.5)
    if right - left < height * 6 or bottom - top < height * 3 or footer >= img.shape[0]:
        return False
    # Reject glyphs missed by the recognizer, a bright scroll thumb or an overlay.
    strip = img[top:bottom, left:right]
    return bool(strip.size and int(strip.max()) - int(strip.min()) < 95)


@lru_cache(maxsize=4096)
def _dialogue_words(text):
    words = tuple(_words(text))
    return words, " " + " ".join(words) + " "


def _timed_scan_step(field):
    """Accumulate all attempts, including title rescue and fallback passes."""
    def decorate(method):
        @wraps(method)
        def timed(self, *args, **kwargs):
            start = time.perf_counter()
            try:
                return method(self, *args, **kwargs)
            finally:
                self.scan_ms[field] += (time.perf_counter() - start) * 1000
        return timed
    return decorate


class LotroScreenReader:
    def __init__(self, db_path: Optional[str] = None, eager_init: bool = True, use_gpu_ocr: bool = True):
        if db_path is None:
            base_dir = Path(__file__).resolve().parent.parent
            self.db_path = base_dir / "data" / "lotro.db"
        else:
            self.db_path = Path(db_path)

        self.scan_ms = {"ocr": 0.0, "lookup": 0.0}
        self.ocr_engine = None
        self.use_gpu_ocr = bool(use_gpu_ocr)
        self._ocr_on_cuda = False
        self.cached_window_box: Optional[Tuple[int, int, int, int]] = None
        self.cached_title_strip: Optional[Tuple[int, int, int, int]] = None
        self._last_crop_ocr = None
        self._db_local = threading.local()
        self._db_sig: Optional[Tuple[int, int]] = None

        # Pre-indexed quest titles in RAM for O(1) sub-millisecond matching
        self._quest_index_loaded = False
        self._dialogues = {}
        self._exact_titles: Dict[str, Dict[str, List[Tuple[int, str]]]] = {
            "de": defaultdict(list),
            "en": defaultdict(list),
            "fr": defaultdict(list),
            "es": defaultdict(list),
        }
        self._all_titles = {lang: [] for lang in self._exact_titles}
        self._postings = {lang: defaultdict(lambda: array("I")) for lang in self._exact_titles}
        self._frame_shape = None

        if self.db_path.exists():
            self._init_quest_index()
        if eager_init:
            self._init_ocr()

    def _get_db_conn(self) -> Optional[sqlite3.Connection]:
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
        """Closes cached thread-local SQLite connection if open."""
        conn = getattr(self._db_local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self._db_local.conn = None

    @staticmethod
    def _trigrams(s: str) -> Set[str]:
        if len(s) < 3:
            return {s} if s else set()
        return {s[i : i + 3] for i in range(len(s) - 2)}

    def _init_quest_index(self):
        """One compact array of title offsets per distinct trigram, shared across titles."""
        if self._quest_index_loaded or not self.db_path.exists():
            return
        try:
            conn = self._get_db_conn()
            if conn is None:
                return
            rows = conn.execute("SELECT id, title_de, title_en, title_fr, title_es FROM Quests")
            for row in rows:
                for lang, raw in zip(self._exact_titles, row[1:]):
                    norm = normalize_text_for_matching(raw)
                    if not norm:
                        continue
                    self._exact_titles[lang][norm].append((row[0], raw))
                    titles = self._all_titles[lang]
                    idx = len(titles)
                    titles.append((norm, row[0], raw))
                    postings = self._postings[lang]
                    for gram in self._trigrams(norm):
                        postings[gram].append(idx)
            st = self.db_path.stat()
            self._db_sig = (st.st_mtime_ns, st.st_size)
            self._quest_index_loaded = True
        except Exception as e:
            self._reset_index()
            print(f"[LotroScreenReader] Quest index preload notice: {e}", file=sys.stderr)

    def _reset_index(self):
        self._dialogues.clear()
        self._last_crop_ocr = None
        for index in (self._all_titles, self._exact_titles, self._postings):
            for entries in index.values():
                entries.clear()
        self._quest_index_loaded = False
        self._db_sig = None

    def _check_index(self):
        try:
            st = self.db_path.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        if self._db_sig != sig:
            self._reset_index()
            self.cached_window_box = self.cached_title_strip = None
            self._init_quest_index()

    def _substring_matches(self, query, languages):
        # Every substring covering >= 75% of a query of length >= 6 contains
        # its middle trigram. Longer titles containing the query do too.
        size = len(query)
        mid = (size - 3) // 2
        gram = query[mid:mid + 3]
        for lang in languages:
            best, matches, prefix_matches = 0, [], []
            titles = self._all_titles[lang]
            for idx in self._postings[lang].get(gram, ()):
                norm, qid, raw = titles[idx]
                n = len(norm)
                if n < 6:
                    continue
                if n >= best and 4 * min(n, size) >= 3 * max(n, size) and (query in norm or norm in query):
                    if n > best:
                        best = n
                        matches.clear()
                    matches.append((qid, raw))
                elif size >= 20 and norm.startswith(query):
                    # Long LOTRO quest titles are truncated with '...' on screen (often <75% of full DB length)
                    prefix_matches.append((qid, raw))
            if matches:
                return matches
            if prefix_matches:
                return prefix_matches
        return []

    def _init_ocr(self):
        """Pre-warms and initializes RapidOCR engine (CUDA HEURISTIC when enabled, else CPU)."""
        if self.ocr_engine is None:
            import numpy as np
            import onnxruntime as ort
            from rapidocr_onnxruntime import RapidOCR

            if self.use_gpu_ocr:
                try:
                    import torch
                    if torch.cuda.is_available():
                        torch_lib = Path(torch.__file__).parent / "lib"
                        if torch_lib.exists():
                            os.environ["PATH"] = str(torch_lib) + os.pathsep + os.environ.get("PATH", "")
                            try:
                                os.add_dll_directory(str(torch_lib))
                            except Exception:
                                pass
                except Exception:
                    pass

            # Disable 180-degree angle classifier and width/height ratio det-bypass bug
            self.ocr_engine = RapidOCR(
                use_angle_cls=False,
                width_height_ratio=-1,
                det_limit_type="max",
                det_limit_side_len=1920,
                det_model_path=None,
            )

            # RapidOCR 1.2.x UpdateParameters ignores rec_use_cuda and uses EXHAUSTIVE cuDNN search;
            # attach CUDAExecutionProvider with HEURISTIC search directly for instant GPU inference.
            if self.use_gpu_ocr and "CUDAExecutionProvider" in ort.get_available_providers():
                try:
                    ep = [
                        (
                            "CUDAExecutionProvider",
                            {
                                "device_id": 0,
                                "cudnn_conv_algo_search": "HEURISTIC",
                            },
                        ),
                        "CPUExecutionProvider",
                    ]
                    so = ort.SessionOptions()
                    so.log_severity_level = 4
                    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

                    det_infer = self.ocr_engine.text_detector.infer
                    det_infer.session = ort.InferenceSession(
                        det_infer.session._model_path, sess_options=so, providers=ep
                    )

                    rec_obj = self.ocr_engine.text_recognizer
                    for attr_val in rec_obj.__dict__.values():
                        if hasattr(attr_val, "session") and hasattr(attr_val.session, "_model_path"):
                            attr_val.session = ort.InferenceSession(
                                attr_val.session._model_path, sess_options=so, providers=ep
                            )
                            break

                    self._ocr_on_cuda = "CUDAExecutionProvider" in det_infer.session.get_providers()
                except Exception as e:
                    print(f"[LotroScreenReader] CUDA OCR provider fallback to CPU: {e}", file=sys.stderr)
                    self._ocr_on_cuda = False
            else:
                self._ocr_on_cuda = False

            # Tune ONNXRuntime CPU threads explicitly: default ORT spawns threads across every
            # logical core (including E-cores / HT), causing 3x-6x thread-sync slowdown on CNN OCR.
            if not self._ocr_on_cuda:
                try:
                    n_logical = os.cpu_count() or 4
                    intra_threads = max(2, min(8, n_logical // 2 if n_logical >= 8 else n_logical))
                    so_cpu = ort.SessionOptions()
                    so_cpu.intra_op_num_threads = intra_threads
                    so_cpu.inter_op_num_threads = 1
                    so_cpu.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
                    so_cpu.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                    so_cpu.log_severity_level = 4

                    det_infer = self.ocr_engine.text_detector.infer
                    det_infer.session = ort.InferenceSession(
                        det_infer.session._model_path, sess_options=so_cpu, providers=["CPUExecutionProvider"]
                    )
                    rec_obj = self.ocr_engine.text_recognizer
                    for attr_val in rec_obj.__dict__.values():
                        if hasattr(attr_val, "session") and hasattr(attr_val.session, "_model_path"):
                            attr_val.session = ort.InferenceSession(
                                attr_val.session._model_path, sess_options=so_cpu, providers=["CPUExecutionProvider"]
                            )
                            break
                except Exception as e:
                    print(f"[LotroScreenReader] CPU OCR thread tuning notice: {e}", file=sys.stderr)

            # Pre-warm detector and recognizer (including full batch=6 shape)
            try:
                dummy_screen = np.zeros((1080, 1920, 3), dtype=np.uint8)
                self.ocr_engine.text_detector(dummy_screen)
                self.ocr_engine.text_recognizer([np.zeros((48, 320, 3), dtype=np.uint8) for _ in range(6)])
            except Exception:
                pass

        return self.ocr_engine

    @staticmethod
    def _is_hud_alert(b: Dict[str, Any]) -> bool:
        n = b["norm"]
        if any(n.startswith(p) for p in HUD_ALERT_PREFIXES):
            return True
        if 10 <= len(n) <= 26:
            return any(SequenceMatcher(None, n[: len(p)], p).ratio() >= 0.85 for p in HUD_ALERT_PREFIXES)
        return False

    @staticmethod
    def _is_level_meta(b: Dict[str, Any]) -> bool:
        n = b["norm"]
        t = b["text"].strip()
        # Never confuse Item Level tooltips ("Niveau objet : 5") or XP bars ("NIVEAU 5 - 16/593") with Quest Level
        if any(n.startswith(p) for p in NON_QUEST_LEVEL_PREFIXES):
            return False
        if re.search(r"\b\d+\s*/\s*\d+\b", t):
            return False
        if n in ("typ", "tipo") or re.match(r"^(?:Typ|Tipo)\s*[:;]", t, re.I) or n.startswith(LEVEL_META_PREFIXES):
            return True
        if n in ("niveau", "nivead", "nivel") or re.match(r"^(?:nivea[ud]|nivel)\s*[:;\d]", t, re.IGNORECASE):
            return True
        if re.search(r"^(qu[ei]stlevel|aufgabenstufe|niveaude?qu|ty[pf]esolo|ty[pf]efellowship|ty[pf]e|tyti)", n):
            return True
        return bool(
            re.search(
                r"\b(QU[EI]ST\s*LEVEL|AUFGABENSTUFE|NIVEAU\s*DE\s*QU|TY[PF]E?\s*[:;])\b",
                t,
                re.IGNORECASE,
            )
        )

    @staticmethod
    def _find_tooltip_rects(boxes: List[Dict[str, Any]]) -> List[Tuple[float, float, float, float]]:
        """
        Detects LOTRO Item Tooltip panels (hover or comparison tooltips) by clustering
        column-aligned item stat/metadata markers (e.g. 'Niveau objet', 'DPS', 'Lié à', 'Valeur:').
        Requires >= 2 markers per column so normal quest prose is never falsely flagged.
        """
        markers = [b for b in boxes if ITEM_TOOLTIP_LINE_RE.search(b["text"] or "")]
        if len(markers) < 2:
            return []

        markers.sort(key=lambda b: (b["x_min"], b["y_min"]))
        clusters: List[List[Dict[str, Any]]] = []
        for m in markers:
            placed = False
            for cl in clusters:
                ref_x = min(c["x_min"] for c in cl)
                med_h = sorted(max(8.0, float(c["h"])) for c in cl)[len(cl) // 2]
                max_y = max(c["y_max"] for c in cl)
                min_y = min(c["y_min"] for c in cl)
                if (
                    abs(m["x_min"] - ref_x) <= max(38.0, med_h * 2.4)
                    and (min_y - max(220.0, med_h * 16.0)) <= m["y_min"] <= (max_y + max(220.0, med_h * 16.0))
                ):
                    cl.append(m)
                    placed = True
                    break
            if not placed:
                clusters.append([m])

        rects: List[Tuple[float, float, float, float]] = []
        for cl in clusters:
            if len(cl) < 2:
                continue
            med_h = sorted(max(8.0, float(c["h"])) for c in cl)[len(cl) // 2]
            x1 = min(c["x_min"] for c in cl) - max(18.0, med_h * 1.2)
            # Item title above the first stat line sits to the right of the 32x32 item icon
            x2 = max(
                max(c["x_max"] for c in cl) + max(16.0, med_h * 1.0),
                x1 + max(150.0, med_h * 11.0),
            )
            y1 = min(c["y_min"] for c in cl) - max(52.0, med_h * 3.6)
            y2 = max(c["y_max"] for c in cl) + max(6.0, med_h * 0.5)
            rects.append((x1, y1, x2, y2))

        # Clamp overlapping horizontal reaches between side-by-side comparison tooltips
        rects.sort(key=lambda r: r[0])
        for i in range(len(rects) - 1):
            x1, y1, x2, y2 = rects[i]
            nx1, ny1, nx2, ny2 = rects[i + 1]
            if y1 < ny2 and ny1 < y2 and x2 > nx1:
                rects[i] = (x1, y1, nx1 - 2.0, y2)
        return rects

    @staticmethod
    def _is_objective_hdr(b: Dict[str, Any]) -> bool:
        n = b["norm"]
        if n in OBJECTIVE_HEADERS or any(n.startswith(p) for p in OBJECTIVE_HEADERS):
            return True
        if 5 <= len(n) <= 24:
            return any(SequenceMatcher(None, n, p).ratio() >= 0.82 for p in OBJECTIVE_HEADERS)
        return False

    @staticmethod
    def _is_dialog_btn(b: Dict[str, Any]) -> bool:
        t = b["text"].strip()
        if t == "Aa":
            return True
        n = b["norm"]
        if len(n) <= 22 and n in DIALOG_BUTTON_TOKENS:
            return True
        if 5 <= len(n) <= 20:
            return any(SequenceMatcher(None, n, tok).ratio() >= 0.82 for tok in DIALOG_BUTTON_TOKENS if len(tok) >= 5)
        return False

    @staticmethod
    def _is_chat_or_hud_noise(b: Dict[str, Any]) -> bool:
        t = b["text"].strip()
        if CHAT_LINE_RE.search(t) or RADAR_COORD_RE.search(t):
            return True
        n = b["norm"]
        if n in ("general", "combat", "ims", "say", "readaloud", "x", "freepeoples", "freievolker", "peupleslibres"):
            return True
        return False

    @classmethod
    def _merge_same_line_fragments(cls, boxes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Merges horizontally split word fragments on the same text line (e.g. wide small-caps titles)."""
        if len(boxes) < 2:
            return boxes

        boxes_by_y = sorted(boxes, key=lambda b: (b["center_y"], b["x_min"]))
        obj_hdrs = [b for b in boxes_by_y if cls._is_objective_hdr(b)]
        used = [False] * len(boxes_by_y)
        merged: List[Dict[str, Any]] = []

        for i, cur in enumerate(boxes_by_y):
            if used[i]:
                continue
            cur = dict(cur)
            used[i] = True

            # Do not merge standalone UI controls/anchors with neighbors
            cur_is_ctrl = (
                cls._is_dialog_btn(cur)
                or cls._is_level_meta(cur)
                or cls._is_objective_hdr(cur)
                or cls._is_hud_alert(cur)
            )
            if not cur_is_ctrl:
                changed = True
                while changed:
                    changed = False
                    for j in range(len(boxes_by_y)):
                        if used[j]:
                            continue
                        nxt = boxes_by_y[j]
                        if (
                            cls._is_dialog_btn(nxt)
                            or cls._is_level_meta(nxt)
                            or cls._is_objective_hdr(nxt)
                            or cls._is_hud_alert(nxt)
                        ):
                            continue
                        # Never merge across the left-dialogue / right-objective column boundary
                        crosses_col_divider = any(
                            oh["y_min"] - 40 <= cur["center_y"] <= oh["y_min"] + 460
                            and min(cur["x_min"], nxt["x_min"]) < (oh["x_min"] - 12 - 20)
                            and max(cur["x_max"], nxt["x_max"]) >= (oh["x_min"] - 12)
                            for oh in obj_hdrs
                        )
                        if crosses_col_divider:
                            continue

                        min_h = min(cur["h"], nxt["h"])
                        max_h = max(cur["h"], nxt["h"])
                        if (min_h / float(max_h)) >= 0.70 and abs(cur["center_y"] - nxt["center_y"]) <= min_h * 0.42:
                            max_gap = min_h * 1.25 if (cur["text"].isupper() and nxt["text"].isupper()) else min_h * 0.95
                            # Merge only tight word gaps on the exact same baseline (never jump across columns)
                            if -min_h * 0.25 <= (nxt["x_min"] - cur["x_max"]) <= max_gap:
                                combined_text = f"{cur['text']} {nxt['text']}".strip()
                            elif -min_h * 0.25 <= (cur["x_min"] - nxt["x_max"]) <= max_gap:
                                combined_text = f"{nxt['text']} {cur['text']}".strip()
                            else:
                                continue

                            x1 = min(cur["x_min"], nxt["x_min"])
                            y1 = min(cur["y_min"], nxt["y_min"])
                            x2 = max(cur["x_max"], nxt["x_max"])
                            y2 = max(cur["y_max"], nxt["y_max"])
                            cur = {
                                "text": combined_text,
                                "norm": normalize_text_for_matching(combined_text),
                                "conf": min(cur["conf"], nxt["conf"]),
                                "x_min": x1,
                                "y_min": y1,
                                "x_max": x2,
                                "y_max": y2,
                                "w": x2 - x1,
                                "h": y2 - y1,
                                "center_x": (x1 + x2) / 2.0,
                                "center_y": (y1 + y2) / 2.0,
                            }
                            used[j] = True
                            changed = True
            merged.append(cur)

        merged.sort(key=lambda b: (b["y_min"], b["x_min"]))
        return merged

    @_timed_scan_step("ocr")
    def _detect_and_recognize(
        self,
        img,
        max_det_width: int = 1920,
        filter_cpu_hud: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Runs fast downscaled text detection + zero-copy native-resolution axis-aligned box cropping
        + batch text recognition. Avoids RapidOCR's slow per-box full-4K cv2.warpPerspective overhead.
        """
        import cv2
        import numpy as np

        img = np.ascontiguousarray(img)
        h, w = img.shape[:2]
        if h < 12 or w < 20:
            return []

        ocr = self._init_ocr()

        if w > max_det_width:
            scale = max_det_width / float(w)
            det_w = max_det_width
            det_h = max(16, int(round(h * scale)))
            det_img = cv2.resize(img, (det_w, det_h), interpolation=cv2.INTER_LINEAR)
            sx = w / float(det_w)
            sy = h / float(det_h)
        else:
            det_img = img
            sx = 1.0
            sy = 1.0

        dt_boxes, _ = ocr.text_detector(det_img)
        if dt_boxes is None or len(dt_boxes) == 0:
            return []

        raw_coords = []
        crops = []
        pad = 2
        for pts in dt_boxes:
            x1 = max(0, int(min(p[0] for p in pts) * sx) - pad)
            y1 = max(0, int(min(p[1] for p in pts) * sy) - pad)
            x2 = min(w, int(max(p[0] for p in pts) * sx) + pad)
            y2 = min(h, int(max(p[1] for p in pts) * sy) + pad)
            bw = x2 - x1
            bh = y2 - y1
            if bh < 8 or bw < 10:
                continue
            # On CPU-only systems, skip obvious bottom-left chat lines during full-screen scan
            if filter_cpu_hud and not self._ocr_on_cuda and len(dt_boxes) > 25:
                if x2 < w * 0.27 and y1 > h * 0.65:
                    continue
            raw_coords.append((x1, y1, x2, y2))
            crops.append(np.ascontiguousarray(img[y1:y2, x1:x2]))

        if not crops:
            return []

        rec_res, _ = ocr.text_recognizer(crops)
        boxes: List[Dict[str, Any]] = []
        for (x1, y1, x2, y2), (text, score) in zip(raw_coords, rec_res):
            conf = float(score)
            t = text.strip()
            if conf < 0.50 or not t:
                continue
            boxes.append(
                {
                    "text": t,
                    "norm": normalize_text_for_matching(t),
                    "conf": conf,
                    "x_min": x1,
                    "y_min": y1,
                    "x_max": x2,
                    "y_max": y2,
                    "w": x2 - x1,
                    "h": y2 - y1,
                    "center_x": (x1 + x2) / 2.0,
                    "center_y": (y1 + y2) / 2.0,
                }
            )

        return self._merge_same_line_fragments(boxes)

    @staticmethod
    def _cpu_dialog_frame(img):
        """Propose one two-column LOTRO frame from long vertical borders, without OCR."""
        import cv2
        import numpy as np

        h, w = img.shape[:2]
        if w < 640 or h < 360:
            return None
        # Work at most at 1080p. Keep the actual OCR crop at native resolution.
        scale = min(1.0, 1920 / w, 1080 / h)
        small = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else img
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY) if small.ndim == 3 else small
        edges = cv2.convertScaleAbs(cv2.Sobel(gray, cv2.CV_16S, 1, 0))
        mask = cv2.threshold(edges, 55, 255, cv2.THRESH_BINARY)[1]
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((80, 1), np.uint8))
        contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
        bars = sorted((cv2.boundingRect(c) for c in contours), key=lambda r: -r[3])[:32]
        for x, y, _, height in bars:
            if height < 135:
                break
            for right, top, _, length in bars:
                width = right - x
                if not 1.22 * height <= width <= 2.05 * height:
                    continue
                if abs(top - y) > height * 0.05 or abs(length - height) > height * 0.12:
                    continue
                # Wide parchments have an off-centre divider and two inset borders.
                # Require all three to avoid treating unrelated HUD edges as a frame.
                wide = width > 1.85 * height
                columns = ((.02, .02), (.63, .035), (.985, .015)) if wide else ((.5, .06),)
                if all(any(abs(cx - x - width * pos) < width * tolerance
                           and y + (height * .05 if wide else 0) <= cy <= y + height * .24
                           and height * .6 <= ch <= height
                           for cx, cy, _, ch in bars) for pos, tolerance in columns):
                    pad = height * 0.08
                    return (max(0, int((x - pad) / scale)), max(0, int((y - pad) / scale)),
                            min(w, int((right + pad) / scale)), min(h, int((y + height + pad) / scale)))
        return None

    def scan_screen_with_cache(
        self, full_screen_img, target_npc: str = "", lang: str = "de", player_info: PlayerInfo = PlayerInfo()
    ) -> Dict[str, Any]:
        """
        Scans the cached title and opening lines of a verified quest
        when the dialog stays open at the same position.
        Otherwise checks the full dialog or falls back to a full-screen anchor scan.
        """
        import numpy as np
        from PIL import Image

        self.scan_ms = {"ocr": 0.0, "lookup": 0.0}
        if isinstance(full_screen_img, Image.Image):
            full_screen_img = np.array(full_screen_img)

        h, w = full_screen_img.shape[:2]
        self._check_index()
        if self._frame_shape is not None and self._frame_shape != (h, w):
            self.cached_window_box = self.cached_title_strip = None
        self._frame_shape = (h, w)

        # 1. Single-pass Fast-Path on cached dialog bounding box
        if self.cached_window_box:
            wx1, wy1, wx2, wy2 = self.cached_window_box
            pad = 25
            cx1, cy1 = max(0, wx1 - pad), max(0, wy1 - pad)
            cx2, cy2 = min(w, wx2 + pad), min(h, wy2 + pad)

            if cx2 - cx1 > 120 and cy2 - cy1 > 80:
                # A cached title alone can also be present in the quest tracker.
                # Only try the short crop for previously verified standard layouts.
                short_end = cy2
                if self.cached_title_strip:
                    strip_bottom = self.cached_title_strip[3]
                    short_end = min(cy2, strip_bottom + max(80, strip_bottom - cy1))
                ends = [short_end, cy2] if cy1 + 100 < short_end < cy2 - 60 else [cy2]
                for end in ends:
                    res = self._scan_array(
                        full_screen_img[cy1:end, cx1:cx2], target_npc=target_npc,
                        lang=lang, require_anchors=False, cropped_fast_path=True,
                        offset=(cx1, cy1), player_info=player_info,
                        short_crop=end < cy2,
                    )
                    if end == cy2 and res.pop("_verified_window", False) and not res.get("db_text"):
                        # The full cached window already contains all visible evidence.
                        self.cached_title_strip = None
                        res.pop("_title_strip", None)
                        return res
                    if res.get("final_text") and (res.get("title") or "").strip() and res.get("db_text"):
                        # Verify that the cropped fast-path actually saw matching dialogue body text.
                        # If the user moved the quest window (e.g., sideways), a stale crop can still
                        # catch the title bar + right-side rewards while missing the left dialogue column,
                        # causing _match_title_in_db_with_npc to fall back to the wrong quest stage.
                        ocr_dialog = (res.get("dialog_text") or "").strip()
                        db_match_score = self._score_dialogue_match(ocr_dialog, res["db_text"]) if ocr_dialog else 0.0
                        if db_match_score >= 0.35:
                            res.pop("_title_strip", None)
                            print(f"[LotroScreenReader] Fast-path cropped dialog scan: '{res['title']}' ({lang.upper()})")
                            return res
                        print(
                            f"[LotroScreenReader] Fast-path dialogue unverified "
                            f"(score={db_match_score:.2f}, title='{res.get('title')}') -> invalidating stale window cache."
                        )
                        break
                    if res.get("_stale"):
                        break

            # Dialog moved, resized, closed, or did not match DB -> invalidate stale cache before full-screen scan
            self.cached_window_box = None
            self.cached_title_strip = None

        # On CPU avoid running the neural detector over the whole HUD. The frame
        # is only a hint: short_crop requires a unique matching title, level metadata,
        # >=60 body characters and a matching DB stage. Never return partial text.
        if self._quest_index_loaded and not self._ocr_on_cuda and (self.ocr_engine is not None or not self.use_gpu_ocr):
            frame = self._cpu_dialog_frame(full_screen_img)
            if frame:
                left, top, right, bottom = frame
                # Keep the footer in wide windows to verify both controls and read
                # the longer left column in one pass, even with multiple quest givers.
                wide = right - left > 1.74 * (bottom - top)
                end = bottom if wide else top + (bottom - top) // 2
                res = self._scan_array(
                    full_screen_img[top:end, left:right], target_npc=target_npc, lang=lang,
                    require_anchors=False, cropped_fast_path=True, short_crop=not wide,
                    offset=(left, top), player_info=player_info,
                )
                verified = res.pop("_verified_window", False) if wide else bool(res.get("db_text"))
                if verified and res.get("final_text"):
                    self.cached_window_box = res["window_box"] if wide else frame
                    res["window_box"] = self.cached_window_box
                    self.cached_title_strip = res.pop("_title_strip")
                    print(f"[LotroScreenReader] Verified CPU dialog crop: {frame}")
                    return res

        # 2. Full-screen anchor-verified scan
        res = self._scan_array(
            full_screen_img,
            target_npc=target_npc,
            lang=lang,
            require_anchors=True,
            offset=(0, 0),
            player_info=player_info,
        )
        if res.get("final_text") and res.get("window_box") and res.get("db_text"):
            ocr_dialog = (res.get("dialog_text") or "").strip()
            if ocr_dialog and self._score_dialogue_match(ocr_dialog, res["db_text"]) >= 0.35:
                self.cached_window_box = res["window_box"]
                self.cached_title_strip = res.pop("_title_strip")
                print(f"[LotroScreenReader] Cached dialog window geometry: {self.cached_window_box}")
            else:
                res.pop("_title_strip", None)
        else:
            res.pop("_title_strip", None)
        return res

    def scan_image(self, image_input, target_npc: str = "", lang: str = "de") -> Dict[str, Any]:
        """
        Scans a window image or file path using RapidOCR.
        Supports PIL.Image, numpy.ndarray, file path str/Path, or bytes.
        """
        import numpy as np
        from PIL import Image

        if isinstance(image_input, (str, Path)):
            img = np.array(Image.open(image_input).convert("RGB"))[:, :, ::-1]
        elif isinstance(image_input, bytes):
            import io
            img = np.array(Image.open(io.BytesIO(image_input)).convert("RGB"))[:, :, ::-1]
        elif isinstance(image_input, Image.Image):
            img = np.array(image_input.convert("RGB"))[:, :, ::-1]
        else:
            img = image_input

        h, w = img.shape[:2]
        # Full 16:9 / ultrawide screens (or >=1800px desktop captures) use anchor verification;
        # standalone pre-cropped dialog panels (~1.44 aspect ratio, <1700px wide) allow relaxed matching.
        self._check_index()
        is_full_desktop = (w >= 1800 and h >= 950) or (w >= 960 and (w / float(max(1, h))) >= 1.68)
        res = self._scan_array(
            img,
            target_npc=target_npc,
            lang=lang,
            require_anchors=is_full_desktop,
            offset=(0, 0),
        )
        res.pop("_title_strip", None)
        return res

    def _scan_array(
        self,
        img,
        target_npc: str = "",
        lang: str = "de",
        require_anchors: bool = True,
        cropped_fast_path: bool = False,
        offset: Tuple[int, int] = (0, 0),
        player_info: PlayerInfo = PlayerInfo(),
        short_crop: bool = False,
    ) -> Dict[str, Any]:
        empty_res = {
            "window_type": "unknown",
            "title": "",
            "dialog_text": "",
            "db_text": None,
            "final_text": "",
            "quest_id": None,
            "window_box": None,
        }

        h, w = img.shape[:2]
        # Keep 4K / ultrawide title bars legible on CUDA; cap CPU full-screen detection at 1920px
        # (verified 3.6x faster on CPU with full 4K button/body recall).
        det_max_w = 2560 if (w >= 3000 and self._ocr_on_cuda) else 1920
        # Reuse only raw OCR boxes for a byte-identical short crop. The player,
        # language, target and DB evidence are evaluated on every trigger.
        cached = self._last_crop_ocr
        self._last_crop_ocr = None
        pixels = None
        if short_crop and cropped_fast_path and img.nbytes <= 4 * 1024 * 1024:
            import numpy as np
            pixels = (img.shape, img.dtype, np.ascontiguousarray(img).tobytes())
        if pixels and cached and cached[0] == pixels:
            boxes = cached[1]
        else:
            boxes = self._detect_and_recognize(img, max_det_width=det_max_w, filter_cpu_hud=require_anchors)
        if not boxes:
            return empty_res

        if cropped_fast_path and any(self._is_hud_alert(b) for b in boxes):
            return empty_res

        # Identify Chat Window bounding region (if 2+ chat lines exist) to prevent wrapped chat continuation lines
        chat_boxes = [b for b in boxes if CHAT_LINE_RE.search(b["text"]) and not re.search(r"\b\d+\s*FPS\b", b["text"], re.IGNORECASE)]
        chat_rect = None
        if require_anchors and len(chat_boxes) >= 2:
            chat_rect = (
                min(cb["x_min"] for cb in chat_boxes) - 15,
                min(cb["y_min"] for cb in chat_boxes) - 35,
                max(cb["x_max"] for cb in chat_boxes) + 40,
                max(cb["y_max"] for cb in chat_boxes) + 35,
            )

        def is_inside_chat(bx: Dict[str, Any]) -> bool:
            if not chat_rect:
                return False
            return chat_rect[0] <= bx["center_x"] <= chat_rect[2] and chat_rect[1] <= bx["center_y"] <= chat_rect[3]

        tooltip_rects = self._find_tooltip_rects(boxes) if require_anchors else []

        def is_inside_tooltip(bx: Dict[str, Any]) -> bool:
            if not tooltip_rects:
                return False
            cx, cy = bx["center_x"], bx["center_y"]
            return any(r[0] <= cx <= r[2] and r[1] <= cy <= r[3] for r in tooltip_rects)

        hud_alerts = [b for b in boxes if self._is_hud_alert(b)]
        level_boxes = [b for b in boxes if self._is_level_meta(b) and not is_inside_chat(b) and not is_inside_tooltip(b)]
        obj_boxes = [b for b in boxes if self._is_objective_hdr(b) and not is_inside_chat(b) and not is_inside_tooltip(b)]
        btn_boxes = [b for b in boxes if self._is_dialog_btn(b) and not is_inside_chat(b)]

        controls = {id(b) for b in hud_alerts + level_boxes + obj_boxes + btn_boxes}
        non_ctrl_boxes = [
            b for b in boxes if id(b) not in controls
            and not self._is_chat_or_hud_noise(b)
            and not is_inside_chat(b)
            and not is_inside_tooltip(b)
        ]
        if cropped_fast_path and not (level_boxes or obj_boxes or btn_boxes):
            # The full scan can still recover anchorless instances and riddles.
            return dict(empty_res, _stale=True)

        has_db = self._quest_index_loaded
        best_candidate = None
        best_score = -1e9

        for b in non_ctrl_boxes:
            if len(b["norm"]) < 3:
                continue

            # Hard-reject ONLY the badge subtitle directly touching a 'QUEST AVAILABLE' HUD ring alert
            is_under_alert = False
            for al in hud_alerts:
                gap_y = b["y_min"] - al["y_max"]
                if -al["h"] * 0.5 <= gap_y <= max(28.0, al["h"] * 1.25) and abs(
                    b["center_x"] - al["center_x"]
                ) <= max(90.0, al["w"] * 0.55):
                    is_under_alert = True
                    break
            if is_under_alert:
                continue

            tx = b["center_x"]
            # Scale horizontal window reach with frame height so 4K doesn't clip dialog corners
            # while ultrawide monitors don't reach across unrelated HUD elements.
            half_w = max(b["w"] * 1.4, min(w * 0.25, h * 0.46)) if require_anchors else w * 0.55
            max_win_h = max(b["h"] * 30.0, h * 0.65) if require_anchors else float(h)

            win_left_est = max(0.0, tx - half_w)
            win_right_est = min(float(w), tx + half_w)

            # A dialog title bar is above the level row. A detached value
            # beside "TYP:" (e.g. "Kleine Gefährtengruppe") isn't a title.
            # Allow the first dialogue line beside NEXT OBJECTIVE.
            has_header_above = any(
                win_left_est <= hdr["center_x"] <= win_right_est
                and -hdr["h"] * 0.45 <= (b["y_min"] - hdr["y_min"]) <= max_win_h * 0.85
                for hdr in level_boxes
            ) or any(
                win_left_est <= hdr["center_x"] <= win_right_est
                and (
                    (b["center_x"] >= hdr["x_min"] - 30 and 0 < (b["y_min"] - hdr["y_min"]) <= max_win_h * 0.85)
                    or (b["center_x"] < hdr["x_min"] - 30 and (b["y_min"] - hdr["y_max"]) > max(45.0, b["h"] * 1.8))
                )
                for hdr in obj_boxes
            )
            if has_header_above:
                continue

            local_levels = [
                a for a in level_boxes
                if win_left_est <= a["center_x"] <= win_right_est
                and 0 <= a["y_min"] - b["y_min"] <= max(130.0, b["h"] * 4.5)
            ]
            # A distant objective can follow a long dialogue with its own level row.
            # Only reject floating HUD text when the actual headers are all far below.
            has_distant_dialog_below = any(
                win_left_est <= hdr["center_x"] <= win_right_est
                and max(240.0, b["h"] * 8.5) < (hdr["y_min"] - b["y_min"]) <= max_win_h
                for hdr in (level_boxes + obj_boxes)
            )
            if require_anchors and has_distant_dialog_below and not local_levels:
                continue

            clean_t = re.sub(r"^[^\w\s]+|[^\w\s]+$", "", b["text"]).strip()
            q_id = None
            db_title = None
            if has_db:
                matched_qid, matched_raw_t = self._quick_match_title(clean_t, lang=lang)
                if matched_qid:
                    q_id = matched_qid
                    db_title = matched_raw_t

            # Detect whether another left-aligned line already sits directly above b (disqualifies Lines 2..N)
            has_line_above = any(
                prev is not b
                and 0 < (b["y_min"] - prev["y_min"]) <= max(48.0, b["h"] * 2.3)
                and abs(prev["x_min"] - b["x_min"]) <= max(45.0, b["h"] * 1.8)
                for prev in non_ctrl_boxes
            )

            max_obj_dy = max(240.0, b["h"] * 8.5) if (local_levels or q_id) else max(115.0, b["h"] * 5.0)
            local_objs_above = [
                a for a in obj_boxes
                if tx - b["w"] * 0.35 <= a["center_x"] <= win_right_est
                and 0 < a["y_min"] - b["y_min"] <= max_obj_dy
            ]
            local_objs_beside = (
                [
                    a for a in obj_boxes
                    if b["x_max"] <= a["x_min"] + 20
                    and (a["x_min"] - b["x_min"]) <= max(540.0, b["w"] * 2.5)
                    and -b["h"] * 1.4 <= (a["y_min"] - b["y_min"]) <= b["h"] * 1.4
                ]
                if not has_line_above
                else []
            )
            local_objs = local_objs_above or local_objs_beside

            has_continuation_below = (
                not b["text"].isupper()
                and any(
                    nxt is not b
                    and not nxt["text"].isupper()
                    and 0 <= (nxt["y_min"] - b["y_max"]) <= max(
                        22.0,
                        b["h"] * (2.6 if b["text"].rstrip().endswith(("'", '"', "»", "”", "’", ".", "!", "?")) else 0.95),
                    )
                    and abs(nxt["x_min"] - b["x_min"]) <= max(28.0, b["h"] * 1.4)
                    for nxt in non_ctrl_boxes
                )
            )
            b_is_body_first_line = bool(
                q_id is None
                and not local_levels
                and (
                    (local_objs and (min(a["y_min"] for a in local_objs) - b["y_min"]) < b["h"] * 1.25)
                    or b["text"].lstrip().startswith(("'", '"', "«", "„", "‘", "“"))
                    or has_continuation_below
                )
            )

            # Associate dialog buttons using asymmetric LOTRO window geometry:
            # - 'Aa' always sits at the bottom-right corner of the dialog (never far to the left of a candidate).
            # - Left-column body lines span rightward across the two-column dialog, never leftward into another UI panel.
            if b_is_body_first_line and require_anchors:
                btn_left_est = b["x_min"] - max(40.0, b["h"] * 2.0)
                btn_right_est = min(float(w), b["x_min"] + max(b["w"] * 2.5, min(w * 0.44, h * 0.78)))
                min_btn_dy = b["h"] * 2.5
            else:
                btn_left_est = max(0.0, tx - min(half_w, max(b["w"] * 0.9, min(w * 0.22, h * 0.40)))) if require_anchors else 0.0
                btn_right_est = win_right_est if require_anchors else float(w)
                min_btn_dy = b["h"] * 4.0

            local_btns = []
            for a in btn_boxes:
                if not (min_btn_dy < a["y_min"] - b["y_min"] <= max_win_h):
                    continue
                if not (btn_left_est <= a["center_x"] <= btn_right_est):
                    continue
                if require_anchors and a["text"].strip() == "Aa":
                    if b_is_body_first_line:
                        if a["x_min"] < b["x_min"]:
                            continue
                    elif a["center_x"] < tx - max(20.0, b["w"] * 0.15):
                        continue
                local_btns.append(a)

            # Determine vertical and horizontal bounds of left-column dialogue text for this candidate
            body_top = (
                (b["y_min"] - 4)
                if b_is_body_first_line
                else max([b["y_max"]] + [a["y_max"] for a in local_levels])
            )
            body_bottom = min([a["y_min"] for a in local_btns]) if local_btns else min(float(h), b["y_min"] + max_win_h * 0.88)
            if local_objs:
                right_split_x = min(a["x_min"] for a in local_objs) - 10.0
            elif b_is_body_first_line and require_anchors:
                right_split_x = b["x_min"] + max(b["w"] * 0.85, min(w * 0.16, h * 0.28))
            else:
                right_split_x = (tx + half_w * 0.18) if require_anchors else (w * 0.58)

            body_left_est = (b["x_min"] - max(35.0, b["h"] * 1.8)) if (b_is_body_first_line and require_anchors) else (win_left_est - 20.0)
            if local_levels and local_objs and not b_is_body_first_line:
                # Large UI scales can put the left margin beyond the screen-based
                # estimate. Use the actual column divider and header font size.
                column_width = max(a["h"] for a in local_levels + local_objs) * 24
                body_left_est = min(body_left_est, max(0, right_split_x - column_width))
            body_lines = [
                ln for ln in non_ctrl_boxes
                if (b_is_body_first_line or ln is not b)
                and ln["y_min"] >= body_top - 4
                and ln["y_max"] <= body_bottom + 4
                and ln["x_min"] >= body_left_est
                and ln["center_x"] < right_split_x
            ]

            # Handle single-line quote-less dark-blue dialogs when title bar vanished
            if (
                not b_is_body_first_line
                and q_id is None
                and not local_levels
                and not body_lines
                and any(a["text"].strip() != "Aa" for a in local_btns)
                and len(b["text"]) >= 22
                and not b["text"].isupper()
                and bool(re.search(r"[a-zäöüßéèêà]{4,}", b["text"]))
            ):
                b_is_body_first_line = True
                body_lines = [b]

            # Prune buttons that sit completely to the left of this candidate's body column
            # (prevents right-side quest tracker entries from stealing a center dialog's buttons).
            if require_anchors and local_btns and body_lines:
                body_left = min(ln["x_min"] for ln in body_lines)
                min_btn_xmax = body_left - max(50.0, b["h"] * 2.5)
                local_btns = [a for a in local_btns if a["x_max"] >= min_btn_xmax]

            is_inst_prefix = bool(INSTANCE_TITLE_RE.match(b["text"]))

            # Check coherent left-aligned paragraph structure (4+ lines aligned on left margin).
            # Exclude lists dominated by ALL-CAPS item rewards (e.g. 'HACHE AFFÛTÉE', 'DAGUE AFFÛTÉE')
            # even when a nearby quest-tracker title + 1-2 objective lines sit above them.
            prose_body_lines = [
                ln for ln in body_lines
                if not (ln["text"].strip().isupper() and any(ch.isalpha() for ch in ln["text"]))
            ]
            is_all_caps_list = (
                (len(body_lines) >= 2 and len(prose_body_lines) == 0)
                or (len(body_lines) >= 3 and len(prose_body_lines) * 3 < len(body_lines))
            )

            align_tol = max(35.0, b["h"] * 1.6)
            has_aligned_paragraph = False
            if not is_all_caps_list and len(body_lines) >= 4:
                x_mins = sorted(ln["x_min"] for ln in body_lines[:6])
                if (x_mins[-1] - x_mins[0]) <= align_tol:
                    has_aligned_paragraph = True
            has_compact_aligned = False
            if not is_all_caps_list and not has_aligned_paragraph and 2 <= len(body_lines) <= 3:
                x_mins = sorted(ln["x_min"] for ln in body_lines)
                if (x_mins[-1] - x_mins[0]) <= max(20.0, b["h"] * 1.1):
                    has_compact_aligned = True

            body_char_count = sum(len((ln["text"] or "").strip()) for ln in body_lines)
            has_strong_prose_block = has_aligned_paragraph and len(prose_body_lines) >= 5 and body_char_count >= 160

            # A tracker entry can perfectly match a DB title AND an objective.
            # Require layout evidence independent of the DB for every cached hit.
            ui_anchor = bool(local_levels or local_objs or local_btns)
            if cropped_fast_path and (not ui_anchor or not body_lines):
                continue
            if require_anchors and not (ui_anchor or is_inst_prefix or has_strong_prose_block
                                        or (q_id and has_aligned_paragraph)):
                continue

            # Score candidate
            score = 0.0
            if has_line_above and q_id is None:
                score -= 120.0
            if b_is_body_first_line:
                score -= 40.0
            if local_levels:
                min_dy = min(a["y_min"] - b["y_max"] for a in local_levels)
                score += 140.0 - max(0.0, min_dy) * 0.5
            if local_objs:
                min_obj_dy = max(0.0, min(a["y_min"] - b["y_max"] for a in local_objs))
                score += 120.0 - min_obj_dy * 0.25
            if local_btns:
                action_btns = [a for a in local_btns if a["text"].strip() != "Aa"]
                has_aa_btn = len(action_btns) < len(local_btns)
                if action_btns:
                    score += 95.0
                    if len(action_btns) >= 2:
                        score += 20.0
                    if has_aa_btn:
                        score += 15.0
                else:
                    score += 75.0
            if is_inst_prefix:
                score += 110.0
            if is_all_caps_list and not local_levels:
                score -= 180.0
            if has_strong_prose_block:
                score += 70.0
            elif has_aligned_paragraph:
                score += 50.0
            elif has_compact_aligned and body_char_count >= 45:
                score += 30.0
            elif len(body_lines) >= 1:
                score += min(18.0, len(body_lines) * 6.0)

            # Penalize if another non-noise box sits between candidate b and the dialog's top anchor
            # (level/objective header when present, otherwise the first dialogue body line, never body_top + 1000).
            if not b_is_body_first_line:
                top_anchors = [a["y_min"] for a in local_levels] + [a["y_min"] for a in local_objs]
                if not top_anchors and body_lines:
                    top_anchors = [min(ln["y_min"] for ln in body_lines)]
                if top_anchors:
                    anchor_top_y = min(top_anchors)
                    intervening = sum(
                        1 for other in boxes
                        if other is not b
                        and b["y_max"] < other["y_min"]
                        and other["y_max"] < anchor_top_y
                        and win_left_est <= other["center_x"] <= win_right_est
                    )
                    score -= intervening * 60.0

            if q_id:
                score += 160.0

            # Never select a window candidate that yields zero or tiny garbage text (e.g. 2-char HUD artifact)
            if not q_id and (not body_lines or body_char_count < 12):
                continue

            # In pre-cropped standalone dialog mode, favor top-center box
            if not require_anchors and b["y_min"] < h * 0.20 and 0.15 * w < tx < 0.85 * w:
                score += 80.0

            if score > best_score:
                best_score = score
                best_candidate = (b, clean_t, local_levels, local_objs, local_btns, body_lines, q_id, db_title, b_is_body_first_line)

        # A low-contrast title may vanish completely. Recover the left column
        # from a level/type row and the objective column, never from a tracker
        # alone. Keep real titles in preference to a layout-only hypothesis.
        if not short_crop and (best_candidate is None or not best_candidate[2]):
            for level in sorted(level_boxes, key=lambda a: a["y_min"]):
                objs = [a for a in obj_boxes if a["x_min"] > level["x_min"]
                        and 0 < a["y_min"] - level["y_min"] < max(100, level["h"] * 5)
                        and a["x_min"] - level["x_min"] < level["h"] * 24]
                if not objs:
                    continue
                obj = min(objs, key=lambda a: a["y_min"])
                split = obj["x_min"]
                left = max(0, split - level["h"] * 24)
                buttons = [a for a in btn_boxes if left < a["center_x"] < split + level["h"] * 12
                           and a["y_min"] > obj["y_max"]]
                bottom = min((a["y_min"] for a in buttons), default=h)
                lines = [a for a in non_ctrl_boxes if left <= a["x_min"] and a["center_x"] < split - 10
                         and obj["y_min"] - level["h"] * 0.5 <= a["y_min"] < bottom]
                if len(lines) < 2:
                    continue
                best_candidate = (level, "", [level], objs, buttons, lines, None, None, False)
                break

        if best_candidate is None:
            return empty_res

        title_box, clean_title, local_levels, local_objs, local_btns, body_lines, q_id, db_title, b_is_body_first_line = best_candidate
        final_title = "" if (b_is_body_first_line and q_id is None) else (db_title or clean_title)
        is_instance = bool(INSTANCE_TITLE_RE.match(final_title))
        window_type = "instance" if is_instance else "quest"

        # Sort and clean left-column OCR dialogue lines, preserving real paragraph breaks (\n\n)
        # while joining wrapped continuation lines within the same paragraph using spaces.
        body_lines.sort(key=lambda ln: ln["y_min"])
        line_heights = sorted(max(1.0, float(ln["h"])) for ln in body_lines)
        median_h = line_heights[len(line_heights) // 2] if line_heights else 20.0

        paragraphs: List[str] = []
        current_para_parts: List[str] = []
        prev_ln = None
        for ln in body_lines:
            t = ln["text"].strip()
            if not t:
                continue
            if lang.lower() == "de":
                t = re.sub(r"^(['\"]?)[TtIil][ce]h\b", r"\1Ich", t)
                t = re.sub(r"\bStraBe\b", "Straße", t)
                t = re.sub(r"\bZahesten\b", "Zähesten", t)

            if prev_ln is not None:
                v_gap = float(ln["y_min"]) - float(prev_ln["y_max"])
                # A blank line between paragraphs has a vertical gap close to or larger than a full line height
                if v_gap >= median_h * 0.85:
                    if current_para_parts:
                        paragraphs.append(" ".join(current_para_parts))
                        current_para_parts = []
            current_para_parts.append(t)
            prev_ln = ln

        if current_para_parts:
            paragraphs.append(" ".join(current_para_parts))

        dialog_text = "\n\n".join(paragraphs)
        if short_crop:
            if len(dialog_text) < 60 or not local_levels or b_is_body_first_line or not has_db:
                return empty_res
            # A clipped scan is useful only for a unique title and verified stage.
            titles = self._exact_titles.get(lang.lower(), {})
            norm = normalize_text_for_matching(clean_title)
            exact = titles.get(norm, ())
            verified_stage = None
            if not exact and not self._ocr_on_cuda and len(norm) >= 10 and lang.lower() in self._exact_titles:
                # Small caps often turn L into I. Require independent confirmation
                # from the opening text and a very close title, never just one.
                qid, title, _, _, verified_stage = self._verify_crop_opening(dialog_text, lang.lower(), player_info)
                candidate = normalize_text_for_matching(title)
                if qid and verified_stage and SequenceMatcher(None, norm, candidate).ratio() >= 0.90:
                    exact = titles.get(candidate, ())
                    final_title = title
            if len(exact) != 1:
                return empty_res
        db_text = None
        q_npc_id = None
        q_text_id = None
        details = {}
        offer = not short_crop and bool(local_levels and local_objs) and _is_offer(local_btns, lang)

        # Authoritative dialogue matching: Match screen dialog text against quest rows in lotro.db
        if has_db:
            matched_qid, matched_title, matched_db_text, matched_npc_id, matched_text_id = (
                self._match_title_in_db_with_npc(
                    final_title, target_npc=target_npc, lang=lang, dialog_text=dialog_text, player_info=player_info,
                    offer=offer, details=details, observed_title=clean_title
                )
            )
            if short_crop and (not matched_db_text or matched_qid != exact[0][0]
                                or (verified_stage and matched_text_id != verified_stage)
                                or self._score_dialogue_match(dialog_text, matched_db_text) < 0.65):
                return empty_res
            if pixels:
                self._last_crop_ocr = (pixels, boxes)
            if matched_db_text or details.get("possible_text_ids"):
                q_id = matched_qid
                final_title = matched_title or final_title
                db_text = matched_db_text
                q_npc_id = matched_npc_id
                q_text_id = matched_text_id

        # Targeted low-contrast title-bar strip rescue (e.g. dark-blue completion / skirmish windows):
        # Only runs when DB lookup failed or produced a low-confidence dialogue mismatch
        # (0ms overhead on normal verified quests).
        needs_title_rescue = (
            not short_crop
            and not details.get("ambiguous")
            and bool(body_lines)
            and (
                not db_text
                or (
                    len(dialog_text.strip()) >= 30
                    and self._score_dialogue_match(dialog_text, db_text) < 0.35
                )
            )
        )
        if needs_title_rescue:
            rescued_title = self._rescue_title_from_strip(
                img,
                title_box=title_box,
                body_lines=body_lines,
                local_btns=local_btns,
                median_h=median_h,
                b_is_body_first_line=b_is_body_first_line,
                lang=lang,
            )
            if rescued_title and len(normalize_text_for_matching(rescued_title)) > len(normalize_text_for_matching(final_title)):
                if has_db:
                    m_qid, m_title, m_db_text, m_npc_id, m_text_id = self._match_title_in_db_with_npc(
                        rescued_title, target_npc=target_npc, lang=lang, dialog_text=dialog_text,
                        player_info=player_info, details=details, offer=offer
                    )
                    if m_db_text or details.get("possible_text_ids"):
                        q_id = m_qid
                        final_title = m_title or rescued_title
                        db_text = m_db_text
                        q_npc_id = m_npc_id
                        q_text_id = m_text_id
                if not db_text and not final_title:
                    final_title = rescued_title
                    if INSTANCE_TITLE_RE.match(final_title):
                        window_type = "instance"

        visible_variant = details.pop("visible_variant", None)
        if (not db_text and visible_variant and offer and not cropped_fast_path
                and _visible_end(img, body_lines, local_objs, local_btns, median_h)):
            # Restore only text already visible, never a hidden continuation.
            # The longer alternatives still constrain voice and translation.
            details["visible_complete"] = True
            dialog_text = visible_variant
        # A complete window can be verified without inferring the dialogue stage.
        # Misread controls (e.g. ACCET) must never be treated as proof of an offer.
        if (cropped_fast_path and not short_crop and local_levels and local_objs and local_btns
                and (details.get("possible_text_ids") or
                     (db_text and self._score_dialogue_match(dialog_text, db_text) >= .65))):
            details["_verified_window"] = True
        if not db_text:
            # A layout-scoring title hint is not a resolved cross-language quest.
            q_id = None
        final_text = db_text if db_text else dialog_text

        # Compute tight dialog window bounding box strictly from THIS dialog's constituent boxes
        dialog_constituents = [title_box] + local_levels + local_objs + local_btns + body_lines
        ox, oy = offset
        win_x1 = int(min(c["x_min"] for c in dialog_constituents)) + ox
        win_y1 = int(min(c["y_min"] for c in dialog_constituents)) + oy
        ref_h = max(title_box["h"], median_h)
        if b_is_body_first_line or not clean_title:
            win_y1 = max(0, win_y1 - int(ref_h * 5.0))
        win_x2 = int(max(c["x_max"] for c in dialog_constituents)) + ox
        win_y2 = int(max(c["y_max"] for c in dialog_constituents)) + oy
        # Ensure horizontal width covers full two-column dialog
        if b_is_body_first_line:
            pad_x = int(ref_h * 1.5)
            min_dialog_w = int(max(title_box["w"] * 2.3, min(w * 0.36, h * 0.65)))
            win_x1 = max(0, win_x1 - pad_x)
            win_x2 = min(w + ox, max(win_x2 + pad_x, win_x1 + min_dialog_w))
        else:
            est_half = int(max((win_x2 - win_x1) * 0.52, title_box["w"] * 1.15, min(w * 0.17, h * 0.30)))
            t_cx = int(title_box["center_x"]) + ox
            win_x1 = max(0, min(win_x1, t_cx - est_half))
            win_x2 = max(win_x2, t_cx + est_half)

        window_box = (win_x1, win_y1, win_x2, win_y2)
        title_strip = (
            max(0, win_x1 - 20),
            max(0, int(title_box["y_min"]) + oy - 25),
            win_x2 + 20,
            int(title_box["y_max"] + title_box["h"] * 3.4) + oy + 20,
        )

        return {
            **details,
            "window_type": window_type,
            "title": final_title,
            "dialog_text": dialog_text,
            "db_text": db_text,
            "final_text": final_text,
            "quest_id": q_id,
            "quest_text_id": q_text_id,
            "npc_id": q_npc_id,
            "window_box": window_box,
            "_title_strip": title_strip if local_levels and db_text else None,
        }

    def _rescue_title_from_strip(
        self,
        img,
        title_box: Dict[str, Any],
        body_lines: List[Dict[str, Any]],
        local_btns: List[Dict[str, Any]],
        median_h: float,
        b_is_body_first_line: bool,
        lang: str = "de",
    ) -> str:
        """
        Re-scans the narrow title-bar band above a detected dialog when the full-screen pass
        missed or truncated a low-contrast header (e.g. dark-blue completion/skirmish windows).
        """
        import cv2
        import numpy as np

        h, w = img.shape[:2]
        ref_h = max(12.0, float(median_h or title_box.get("h") or 18.0))
        constituents = [title_box] + list(local_btns) + list(body_lines)
        pad_x = max(40.0, ref_h * 2.0)
        rx1 = max(0, int(min(c["x_min"] for c in constituents) - pad_x))
        rx2 = min(w, int(max(c["x_max"] for c in constituents) + pad_x))
        if b_is_body_first_line:
            min_w = max(body_lines[0]["w"] * 2.3, min(w * 0.36, h * 0.65))
            if (rx2 - rx1) < min_w:
                rx2 = min(w, int(rx1 + min_w))
            ry1 = max(0, int(body_lines[0]["y_min"] - ref_h * 5.2))
            ry2 = max(ry1 + 16, int(body_lines[0]["y_min"] - ref_h * 0.7))
        else:
            ry1 = max(0, int(title_box["y_min"] - ref_h * 1.4))
            ry2 = min(h, int(title_box["y_max"] + ref_h * 1.4))

        strip_w = rx2 - rx1
        strip_h = ry2 - ry1
        if strip_w < 80 or strip_h < 16:
            return ""

        strip = img[ry1:ry2, rx1:rx2]

        def _extract_best_from_boxes(cands: List[Dict[str, Any]]) -> Tuple[bool, int, float, str]:
            best = (False, 0, 0.0, "")
            for c in cands:
                if (
                    self._is_hud_alert(c)
                    or self._is_level_meta(c)
                    or self._is_objective_hdr(c)
                    or self._is_dialog_btn(c)
                    or self._is_chat_or_hud_noise(c)
                ):
                    continue
                clean = re.sub(r"^[^\w\s]+|[^\w\s]+$", "", c["text"]).strip()
                norm = normalize_text_for_matching(clean)
                if len(norm) < 4:
                    continue
                if not (ref_h * 0.50 <= c["h"] <= ref_h * 2.4):
                    continue
                rel_cx = c["center_x"] / float(max(1, strip_w))
                qid, db_t = self._quick_match_title(clean, lang=lang) if self._quest_index_loaded else (None, None)
                if not qid and not (0.10 <= rel_cx <= 0.90 and c["conf"] >= 0.60):
                    continue
                cand_tuple = (bool(qid), len(norm), float(c["conf"]), db_t or clean)
                if cand_tuple > best:
                    best = cand_tuple
            return best

        try:
            best = _extract_best_from_boxes(self._detect_and_recognize(strip, max_det_width=1920))
            if not best[0] and best[1] < 8 and strip.ndim == 3 and strip.shape[2] >= 3:
                # Fallback for dark-red/gold text on deep-blue header bars:
                # isolate whichever of channel 0/2 is brighter (Blue in BGR or RGB) so text pops clearly.
                ch0 = strip[:, :, 0]
                ch2 = strip[:, :, 2]
                dom = ch0 if float(np.median(ch0)) >= float(np.median(ch2)) else ch2
                dom_bgr = cv2.cvtColor(dom, cv2.COLOR_GRAY2BGR)
                alt = _extract_best_from_boxes(self._detect_and_recognize(dom_bgr, max_det_width=1920))
                if alt > best:
                    best = alt
            return best[3]
        except Exception:
            return ""

    @_timed_scan_step("lookup")
    def _quick_match_title(self, title: str, lang: str = "de") -> Tuple[Optional[int], Optional[str]]:
        """Fast title lookup against in-memory quest index for scoring (~0.05ms)."""
        self._init_quest_index()
        norm_query = normalize_text_for_matching(title)
        if not norm_query or len(norm_query) < 3:
            return None, None

        lang_clean = lang.lower().strip()
        if lang_clean not in ("en", "de", "fr", "es"):
            lang_clean = "en"
        lang_order = [lang_clean] + [l for l in ("en", "de", "fr", "es") if l != lang_clean]

        for l_key in lang_order:
            exact = self._exact_titles.get(l_key, {}).get(norm_query)
            if exact:
                return exact[0]

        if len(norm_query) >= 6:
            matches = self._substring_matches(norm_query, lang_order)
            if matches:
                return matches[0]
        return None, None

    @staticmethod
    @lru_cache(maxsize=256)
    def _score_dialogue_match(
        ocr_dialog_text: str,
        db_raw_text: str,
        target_npc: str = "",
        candidate_npc_names: tuple = (),
        text_type: str = "",
    ) -> float:
        """
        Calculates similarity score (0.0 to 1.5+) between OCR dialogue text and candidate database text.
        Compares opening sentences, key token overlap, and target NPC affiliation.
        """
        if not ocr_dialog_text or not db_raw_text:
            return 0.0

        clean_db = re.sub(r"\$\{[^}]*\}", "", db_raw_text)
        norm_ocr = normalize_text_for_matching(ocr_dialog_text)
        norm_db = normalize_text_for_matching(clean_db)

        if not norm_ocr or not norm_db:
            return 0.0

        # 1. Multi-scale prefix comparison (first 40, 80, 140 normalized characters)
        seq_scores = []
        for length in (40, 80, 140):
            o_sub = norm_ocr[:length]
            d_sub = norm_db[:length]
            if o_sub and d_sub:
                seq_scores.append(SequenceMatcher(None, o_sub, d_sub).ratio())
        avg_seq = sum(seq_scores) / len(seq_scores) if seq_scores else 0.0

        # 2. Key token overlap on opening sentences (filtering short stop-words)
        ocr_tokens = [w for w in re.findall(r"\w+", ocr_dialog_text.lower()) if len(w) >= 3][:15]
        db_tokens = [w for w in re.findall(r"\w+", clean_db.lower()) if len(w) >= 3][:20]
        token_overlap = 0.0
        if ocr_tokens and db_tokens:
            db_tokens_set = set(db_tokens)
            shared = sum(1 for t in ocr_tokens[:8] if t in db_tokens_set)
            token_overlap = shared / float(min(8, len(ocr_tokens)))

        # 3. Target NPC matching bonus/penalty
        npc_bonus = 0.0
        if target_npc:
            target_norm = normalize_text_for_matching(target_npc)
            cand_norms = [normalize_text_for_matching(n) for n in candidate_npc_names if n]
            if any(target_norm in cn or cn in target_norm for cn in cand_norms):
                npc_bonus = 0.15
            elif cand_norms and not any(target_norm in cn or cn in target_norm for cn in cand_norms):
                npc_bonus = -0.15

        # 4. Dialogue stage preference
        type_weight = 0.05 if text_type == "dialog" else (0.02 if text_type == "bestower" else 0.0)

        return (avg_seq * 0.6) + (token_overlap * 0.4) + npc_bonus + type_weight

    @staticmethod
    def _extract_player_name_from_ocr(db_text: str, ocr_text: str) -> str:
        """Attempts to extract the player character name from OCR text by aligning with ${PLAYER...} in DB text."""
        if not db_text or not ocr_text or "${PLAYER" not in db_text:
            return ""
        sentinel = "\x01"
        sanitized = re.sub(r"\$\{(?!(?:PLAYER|PLAYERNAME|PLAYER_NAME)\})[^}]*\}", sentinel, db_text)
        sanitized = re.sub(r"(?<!['\"«„])\$\{PLAYERNAME\}(?=['\"\w])", "", sanitized)
        parts = re.split(r"\$\{(?:PLAYER|PLAYERNAME|PLAYER_NAME)\}", sanitized)
        if len(parts) < 2:
            return ""

        def _compile_fragment(frag: str) -> str:
            frag = re.sub(r"\s+", " ", frag).strip()
            if not frag:
                return ""
            chunks = frag.split(sentinel)
            escaped_chunks = [re.sub(r"\\ ", r"\\s+", re.escape(c)) for c in chunks]
            return r"\S+(?:\s+\S+){0,3}?".join(escaped_chunks)

        # OCR often loses the opening quotation mark on the first line.
        prefix_raw = parts[0].lstrip("'\"«„“‘ ")[-30:].strip()
        suffix_raw = parts[1][:30].strip()
        has_fixed_prefix = bool(prefix_raw.replace(sentinel, "").strip())
        has_fixed_suffix = bool(suffix_raw.replace(sentinel, "").strip())
        if not has_fixed_prefix and not has_fixed_suffix:
            return ""

        prefix_pat = _compile_fragment(prefix_raw) if has_fixed_prefix else ""
        suffix_pat = _compile_fragment(suffix_raw) if has_fixed_suffix else ""
        name_core = r"([A-Za-zÀ-ÖØ-öø-ÿĀ-ž'-]+)"

        if prefix_pat and suffix_pat:
            reg = prefix_pat + r"\s*" + name_core + r"\s*" + suffix_pat
        elif prefix_pat:
            reg = prefix_pat + r"\s*" + name_core
        else:
            reg = r"(?:^|\s)" + name_core + r"\s*" + suffix_pat

        m = re.search(reg, ocr_text, re.IGNORECASE)
        return m.group(1).strip() if m else ""

    @_timed_scan_step("lookup")
    def _verify_crop_opening(self, dialogue, lang, player_info):
        # Legacy databases lack the phrase index. Never run a table scan as a speculative probe.
        conn = self._get_db_conn()
        if conn is None or conn.execute("PRAGMA user_version").fetchone()[0] < 3:
            return (None,) * 5
        return self._match_dialogue_opening(dialogue, lang, player_info)

    def _match_dialogue_opening(self, dialogue, lang, player_info):
        """Recover the quest and stage when the title is absent or misleading."""
        missing = (None, None, None, None, None)
        if not dialogue or len(dialogue.strip()) < 20:
            return missing
        conn = self._get_db_conn()
        if conn is None:
            return missing
        head = normalize_text_for_matching(dialogue[:512])[:180]
        keys = list(set(opening_keys(dialogue, scanning=True)))
        if not keys or len(head) < 16:
            return missing
        try:
            if conn.execute("PRAGMA user_version").fetchone()[0] >= 3:
                slots = ",".join("?" for _ in keys)
                where = f"""qt.rowid IN (
                    SELECT text_row FROM Openings WHERE phrase IN ({slots})
                    GROUP BY text_row ORDER BY count(*) DESC LIMIT 64
                )"""
                params = keys
            else:
                # A CLI user may still have the older exact-phrase index.
                # Include later phrases beyond player names and OCR errors.
                words = re.findall(r"\w+", dialogue[:512])
                params = ["%" + "%".join(words[i:i + 5]) + "%"
                          for i in (0, 2, 4, 9, 15, 20, 25) if len(words) >= i + 5]
                if not params:
                    return missing
                where = " OR ".join(f"qt.text_{lang} LIKE ?" for _ in params)
            rows = conn.execute(f"""
                SELECT q.id, q.title_{lang}, q.title_en, qt.text_{lang}, qt.npc_id, qt.id
                FROM Quest_Texts qt JOIN Quests q ON q.id = qt.quest_id
                WHERE ({where}) AND qt.text_type IN ('bestower', 'dialog', 'description')
                LIMIT 64
            """, params)
            matches = []
            for qid, title, en, body, npc, tid in rows:
                if not body:
                    continue
                # A hash hit is only a candidate. Verify the surrounding prose
                # and reject ambiguous openings shared by different stages.
                normalized = normalize_text_for_matching(re.sub(r"\$\{[^}]*\}", "", body[:1024]))
                sample = normalized[:len(head)]
                matcher = SequenceMatcher(None, head, sample, autojunk=False)
                similarity = matcher.ratio() if matcher.quick_ratio() >= 0.70 else 0.0
                if similarity >= (0.90 if len(head) < 40 else 0.75):
                    matches.append((similarity, qid, title or en, body, npc, tid))
                elif len(head) >= 45 and len(normalized) > len(head):
                    # Recover full quest dialogue when top lines are occluded by a tooltip or scrolled off-screen.
                    full_matcher = SequenceMatcher(None, head, normalized, autojunk=False)
                    blk = full_matcher.find_longest_match(0, len(head), 0, len(normalized))
                    if blk.size >= 24:
                        aligned_start = max(0, blk.b - blk.a)
                        aligned_sample = normalized[aligned_start : aligned_start + len(head)]
                        if len(aligned_sample) >= max(40, int(len(head) * 0.75)):
                            aligned_sim = SequenceMatcher(None, head, aligned_sample, autojunk=False).ratio()
                            if aligned_sim >= 0.85:
                                # Slight tie-break preference (-0.02) for true start-of-dialogue matches
                                matches.append((aligned_sim - 0.02, qid, title or en, body, npc, tid))
            if not matches:
                return missing
            matches.sort(key=lambda r: r[0], reverse=True)
            score, qid, title, body, npc, tid = matches[0]
            if any(score - other[0] < 0.04 and (other[3], other[4]) != (body, npc) for other in matches[1:]):
                return missing
            name = self._extract_player_name_from_ocr(body, dialogue)
            formatted = self._format_player_placeholders(
                body, lang, player_name=name, player_info=player_info, ocr_text=dialogue
            )
            return qid, title, formatted, npc, tid
        except sqlite3.Error as e:
            print(f"[LotroScreenReader] Dialogue fallback error: {e}", file=sys.stderr)
            return missing

    @staticmethod
    @lru_cache(maxsize=4096)
    def _render_candidate(text, lang, player):
        if "${" not in text:
            return text.strip()
        return LotroScreenReader._format_player_placeholders(text, lang, player_info=player)

    def _verified_candidates(self, candidates, dialogue, lang, player, offer, target):
        """Return plausible rows, () for ordinary matching or None to veto a conflicting match."""
        words_seen = tuple(_words(dialogue[:1024]))
        if len(words_seen) < 9:
            # Short entries (including literal "TBD" placeholders) recur under
            # different stages. A stage bonus must never break such a tie.
            if words_seen:
                short = [(c, _dialogue_words(self._render_candidate(c.text, lang, player))[0]) for c in candidates]
                matches = [(c, w) for c, w in short if w[:len(words_seen)] == words_seen]
                if len(matches) > 1 and any(w == words_seen for c, w in matches):
                    if target and len(words_seen) >= 3 and all(w == words_seen for _, w in matches):
                        named = [c for c, _ in matches
                                 if any(normalize_text_for_matching(n) == target for n in c.names)]
                        if len(named) == 1:
                            return named
                    return None
            return ()
        visible = words_seen[:-1]  # final word may be clipped
        prepared = []
        exact = []
        for c in candidates:
            text = self._render_candidate(c.text, lang, player)
            words, joined = _dialogue_words(text)
            if words[:len(visible)] == visible:
                exact.append(c)
            else:
                prepared.append((c, words, joined))
        possible = list(exact)
        near = []
        for c, words, joined in prepared:
            evidence = _possible_prefix(visible, words, joined)
            if evidence:
                possible.append(c)
                if evidence == "near":
                    near.append(c)
        if not exact:
            # Lost lines can rule out a fuzzy winner, never prove a new one.
            if not possible:
                return ()
            if len(visible) < 14 or not near:
                return None
            if len(possible) == 1 and self._choose_quest_dialogue(candidates, dialogue, target) != possible[0]:
                return None
        if offer:
            if not any(c.kind == "bestower" for c in (exact or near)):
                return None
            if exact:
                possible = [c for c in possible if c.kind == "bestower"]
        if target and len(possible) > 1:
            named = [c for c in possible if any(normalize_text_for_matching(n) == target for n in c.names)]
            if len(named) == 1 and named[0] in exact:
                return named
        return possible

    def _choose_quest_dialogue(
        self, candidates: List[_QuestDialogue], dialogue: str, target: str
    ) -> Optional[_QuestDialogue]:
        """Resolve competing givers without using XML order as a tie-breaker."""
        visible = _words(dialogue[:1024])
        complete = []
        openings = []
        for candidate in candidates:
            if len(visible) < 3:
                break
            # A character's name can differ by one OCR glyph. It carries no
            # evidence about the speaker, so count only literal opening words.
            words = _words(
                re.sub(r"\$\{(?:PLAYER|PLAYERNAME|PLAYER_NAME)\}", " playerplaceholder ", candidate.text[:1024])
            )
            matched = literal = 0
            for seen, expected in zip(visible, words):
                if expected != "playerplaceholder":
                    if seen != expected:
                        break
                    literal += 1
                matched += 1
            if literal >= 3 and matched == len(visible):
                complete.append(candidate)
            elif literal >= 4:
                openings.append(candidate)

        if complete or openings:
            candidates = complete or openings
            if len(candidates) == 1:
                return candidates[0]

        # If every visible word matches several rows, their unseen endings
        # cannot distinguish them. A fuzzy score would favor the shortest row.
        if not complete and len(visible) >= 9:
            # Later wording distinguishes common greetings. Compare visible
            # four-word runs too, even beyond the fuzzy scorer's first 140 chars.
            phrases = set(zip(visible, visible[1:], visible[2:], visible[3:]))
            scores = []
            for candidate in candidates:
                body = candidate.text
                words = _words(re.sub(r"\$\{[^}]*\}", " ", body[:1024]))
                overlap = len(phrases.intersection(zip(words, words[1:], words[2:], words[3:])))
                score = self._score_dialogue_match(dialogue, body) + overlap / max(4, len(phrases))
                scores.append((score, candidate))
            best = max(score for score, _ in scores)
            if best >= 0.50:
                candidates = [c for score, c in scores if best - score < 0.08]
                if len(candidates) == 1:
                    return candidates[0]

        # A stale or partial target must not overrule an unambiguous reading.
        # For a title-only scan, prefer the targeted giver to a later stage.
        if target:
            matches = [c for c in candidates if any(normalize_text_for_matching(n) == target for n in c.names)]
            givers = [c for c in matches if c.kind == "bestower"]
            options = givers or matches
            if len(options) == 1:
                return options[0]
        return None

    def _match_title_in_db(
        self, title: str, target_npc: str = "", lang: str = "de", dialog_text: str = ""
    ) -> Tuple[Optional[int], Optional[str], Optional[str]]:
        q_id, db_title, db_text, _, _ = self._match_title_in_db_with_npc(
            title, target_npc=target_npc, lang=lang, dialog_text=dialog_text
        )
        return q_id, db_title, db_text

    @_timed_scan_step("lookup")
    def _match_title_in_db_with_npc(
        self, title: str, target_npc: str = "", lang: str = "de", dialog_text: str = "",
        player_info: PlayerInfo = PlayerInfo(), *, offer: bool = False, details: Optional[dict] = None,
        observed_title: Optional[str] = None,
    ) -> Tuple[Optional[int], Optional[str], Optional[str], Optional[int], Optional[str]]:
        """
        Matches a candidate title against the in-memory quest index (~0.1ms)
        and fetches the exact matching quest dialogue text + associated npc_id from lotro.db (~1ms).
        When dialog_text from OCR is provided, matches the exact dialogue row corresponding
        to the current quest objective rather than defaulting to bestower text.
        Returns (quest_id, matched_db_title, quest_text, npc_id, quest_text_id).
        """
        if not self.db_path.exists():
            return None, None, None, None, None

        self._init_quest_index()
        norm_query = normalize_text_for_matching(title)
        if (not norm_query or len(norm_query) < 3) and (not dialog_text or len(dialog_text.strip()) < 20):
            return None, None, None, None, None

        lang_clean = lang.lower().strip()
        if lang_clean not in ("en", "de", "fr", "es"):
            lang_clean = "en"

        lang_order = [lang_clean] + [l for l in ("en", "de", "fr", "es") if l != lang_clean]
        candidate_matches: List[Tuple[int, str]] = []

        # 1. O(1) Exact normalized match on preferred language, then fallback languages
        if norm_query and len(norm_query) >= 3:
            for l_key in lang_order:
                exact = self._exact_titles.get(l_key, {}).get(norm_query)
                if exact:
                    candidate_matches = list(exact)
                    break

        # 2. Length-guarded substring match (handles slight OCR edge clipping without false-matching short words)
        if not candidate_matches and norm_query and len(norm_query) >= 6:
            candidate_matches = self._substring_matches(norm_query, lang_order)

        # 3. Trigram-filtered fuzzy match (~1.5ms) for small-caps OCR substitutions (e.g. 'YOURSFLF' -> 'YOURSELF')
        if not candidate_matches and norm_query and len(norm_query) >= 6:
            qlen = len(norm_query)
            q_tri = self._trigrams(norm_query)
            min_shared = max(1, int(len(q_tri) * 0.42))
            max_len_diff = max(3, int(qlen * 0.25))
            best_sim = 0.835
            for l_key in lang_order:
                postings = self._postings[l_key]
                counts = Counter(idx for gram in q_tri for idx in postings.get(gram, ()))
                for idx in sorted(i for i, count in counts.items() if count >= min_shared):
                    norm_t, qid, raw_t = self._all_titles[l_key][idx]
                    if abs(len(norm_t) - qlen) > max_len_diff:
                        continue
                    sim = SequenceMatcher(None, norm_query, norm_t).ratio()
                    if sim > best_sim + 1e-6:
                        best_sim = sim
                        candidate_matches = [(qid, raw_t)]
                    elif abs(sim - best_sim) <= 1e-6:
                        candidate_matches.append((qid, raw_t))
                if candidate_matches:
                    break

        # 4. Exact / aligned dialogue-opening match BEFORE fuzzy Target-NPC guessing:
        #    When the title is missing/occluded, a verbatim prose match in Openings is far
        #    more reliable than a loose NPC fallback (which can false-match if a nearby NPC is targeted).
        if not candidate_matches and dialog_text and len(dialog_text.strip()) >= 20:
            recovered = self._match_dialogue_opening(dialog_text, lang_clean, player_info)
            if recovered[0] is not None:
                return recovered

        # 5. Target NPC Fallback (when title is distorted and verbatim opening lookup did not match)
        if not candidate_matches and target_npc:
            try:
                conn = self._get_db_conn()
                if conn is None:
                    return None, None, None, None, None
                cur = conn.cursor()
                text_col = f"text_{lang_clean}"
                cur.execute(
                    f"""
                    SELECT q.id, q.title_{lang_clean}, q.title_en, qt.{text_col}, qt.text_en, qt.npc_id, qt.id, qt.text_type,
                           n.name_de, n.name_en, n.name_fr, n.name_es
                    FROM NPCs n
                    CROSS JOIN Quest_Texts qt ON qt.npc_id = n.id
                    JOIN Quests q ON q.id = qt.quest_id
                    WHERE (
                        LOWER(n.name_de) = LOWER(?) OR
                        LOWER(n.name_en) = LOWER(?) OR
                        LOWER(n.name_fr) = LOWER(?) OR
                        LOWER(n.name_es) = LOWER(?)
                    ) AND qt.text_type IN ('bestower', 'dialog', 'description')
                    """,
                    (target_npc, target_npc, target_npc, target_npc),
                )
                rows = cur.fetchall()

                norm_title_query = normalize_text_for_matching(title)
                best_q = None
                best_score = 0.0

                for qid, q_title, q_title_en, q_text, q_text_en, q_npc_id, q_text_id, q_type, n_de, n_en, n_fr, n_es in rows:
                    raw_t = q_title or q_title_en
                    norm_t = normalize_text_for_matching(raw_t)
                    t_sim = SequenceMatcher(None, norm_title_query, norm_t).ratio()

                    d_score = self._score_dialogue_match(
                        dialog_text,
                        q_text or q_text_en or "",
                        target_npc=target_npc,
                        candidate_npc_names=(n_de, n_en, n_fr, n_es),
                        text_type=q_type,
                    ) if dialog_text else 0.0

                    score = t_sim * 0.35 + d_score * 0.65
                    if (d_score >= 0.40 or t_sim >= 0.60) and score > best_score:
                        best_score = score
                        cand_text = q_text or q_text_en
                        pname = self._extract_player_name_from_ocr(cand_text, dialog_text)
                        matched_text = self._format_player_placeholders(
                            cand_text, lang_clean, player_name=pname, player_info=player_info, ocr_text=dialog_text
                        )
                        best_q = (qid, raw_t, matched_text, q_npc_id, q_text_id)

                if best_q:
                    return best_q
            except Exception as e:
                print(f"[LotroScreenReader] NPC fallback error: {e}", file=sys.stderr)

        if not candidate_matches:
            return self._match_dialogue_opening(dialog_text, lang_clean, player_info)

        # 5. Resolve quest text for candidate_matches
        try:
            conn = self._get_db_conn()
            if conn is None:
                return None, None, None, None, None
            cur = conn.cursor()
            text_col = f"text_{lang_clean}"

            candidates = []
            norm_target = normalize_text_for_matching(target_npc)
            for qid, raw_t in candidate_matches:
                key = (qid, raw_t, lang_clean)
                if key in self._dialogues:
                    candidates.extend(self._dialogues[key])
                    continue
                start = len(candidates)
                cur.execute(
                    f"""
                    SELECT qt.id, qt.text_type, qt.npc_id, qt.{text_col}, qt.text_en,
                           n.name_de, n.name_en, n.name_fr, n.name_es
                    FROM Quest_Texts qt
                    LEFT JOIN NPCs n ON qt.npc_id = n.id
                    WHERE qt.quest_id = ? AND qt.text_type IN ('bestower', 'dialog', 'description')
                    ORDER BY qt.order_index ASC
                    """,
                    (qid,),
                )
                for tid, kind, npc, localized, english, *names in cur:
                    if localized or english:
                        candidates.append(_QuestDialogue(
                            qid, raw_t, tid, kind, npc, localized or english, tuple(n for n in names if n)
                        ))
                if len(self._dialogues) >= 256:
                    self._dialogues.clear()
                self._dialogues[key] = tuple(candidates[start:])

            multiple_givers = sum(c.kind == "bestower" for c in candidates) > 1
            possible = ()
            if (len(candidates) > 1 and norm_query in self._exact_titles[lang_clean]
                    and (observed_title is None or normalize_text_for_matching(observed_title) == norm_query)):
                possible = self._verified_candidates(
                    candidates, dialog_text, lang_clean, player_info, offer, norm_target
                )
                if possible is None:
                    if details is not None:
                        details["ambiguous"] = True
                    return None, None, None, None, None
            if possible or multiple_givers:
                if len(possible) > 1:
                    # Preserve independent evidence for speech, translation and reporting.
                    # Never use the first row as the identity of a shared line.
                    texts = {self._render_candidate(c.text, lang_clean, player_info) for c in possible}
                    npcs = {c.npc_id for c in possible}
                    quests = {c.quest_id for c in possible}
                    if details is not None:
                        details["ambiguous"] = True
                        details["possible_text_ids"] = tuple(c.text_id for c in possible)
                        details["possible_npc_ids"] = tuple(sorted(npcs)) if None not in npcs else ()
                        if offer and len(texts) > 1:
                            seen = " ".join(dialog_text.split()).casefold()
                            for text in texts:
                                if " ".join(text.split()).casefold() == seen:
                                    details["visible_variant"] = text
                                    break
                    return (next(iter(quests)) if len(quests) == 1 else None, title,
                            next(iter(texts)) if len(texts) == 1 else None,
                            next(iter(npcs)) if len(npcs) == 1 else None, None)
                selected = possible[0] if possible else self._choose_quest_dialogue(candidates, dialog_text, norm_target)
                if selected is None or (offer and selected.kind != "bestower"):
                    if details is not None and dialog_text:
                        details["ambiguous"] = True
                    return None, None, None, None, None
            elif candidates:
                ranked = []
                for candidate in candidates:
                    score = self._score_dialogue_match(
                        dialog_text, candidate.text, target_npc=target_npc,
                        candidate_npc_names=candidate.names, text_type=candidate.kind,
                    ) if dialog_text else 0
                    names = [normalize_text_for_matching(n) for n in candidate.names]
                    target = bool(norm_target and any(n and (norm_target in n or n in norm_target) for n in names))
                    priority = {"bestower": 3, "dialog": 2, "description": 1}[candidate.kind]
                    ranked.append((score, target, priority, candidate))

                # Compare ALL quests before applying any NPC or text-type fallback.
                match = max(ranked, key=lambda x: x[:3])
                if match[0] < 0.35:
                    # An unrelated HUD title can look exact. Prefer a verified
                    # dialogue match before guessing the stage from the title.
                    recovered = self._match_dialogue_opening(dialog_text, lang_clean, player_info)
                    if recovered[0] is not None:
                        return recovered
                    if len(candidate_matches) > 1 and len(dialog_text.strip()) >= 40:
                        return None, None, None, None, None
                    match = max(ranked, key=lambda x: x[1:3])
                selected = match[3]
            else:
                return None, None, None, None, None
            text = selected.text
            name = self._extract_player_name_from_ocr(text, dialog_text) if dialog_text else ""
            formatted = self._format_player_placeholders(
                text, lang_clean, player_name=name, player_info=player_info, ocr_text=dialog_text
            )
            return selected.quest_id, selected.title, formatted, selected.npc_id, selected.text_id
        except Exception as e:
            print(f"[LotroScreenReader] DB lookup error: {e}", file=sys.stderr)

        return None, None, None, None, None

    def common_translation(self, ids, lang, player_info):
        """Only use a translation shared by every still-plausible dialogue."""
        if not ids or lang not in self._exact_titles or len(ids) > 500:
            return None
        conn = self._get_db_conn()
        if conn is None:
            return None
        placeholders = ",".join("?" for _ in ids)
        try:
            rows = conn.execute(f"SELECT text_{lang} FROM Quest_Texts WHERE id IN ({placeholders})", ids).fetchall()
        except sqlite3.Error:
            return None
        if len(rows) != len(ids) or not all(row[0] for row in rows):
            return None
        texts = {self._render_candidate(r[0], lang, player_info) for r in rows}
        return texts.pop() if len(texts) == 1 else None

    def get_quest_text_by_id(
        self, quest_id: int, target_npc: str = "", lang: str = "en", quest_text_id: str = "",
        player_info: PlayerInfo = PlayerInfo()
    ) -> Optional[str]:
        """Fetches quest dialogue directly by quest_text_id or quest_id for cross-language native DB lookups."""
        if not self.db_path.exists() or (not quest_id and not quest_text_id):
            return None
        lang_clean = lang.lower().strip()
        if lang_clean not in ("en", "de", "fr", "es"):
            lang_clean = "en"
        text_col = f"text_{lang_clean}"
        try:
            conn = self._get_db_conn()
            if conn is None:
                return None
            cur = conn.cursor()

            # 1. Authoritative: Exact quest_text_id match
            if quest_text_id:
                cur.execute(
                    f"SELECT {text_col}, text_en FROM Quest_Texts WHERE id = ? LIMIT 1",
                    (quest_text_id,),
                )
                row = cur.fetchone()
                if row and (row[0] or row[1]):
                    return self._format_player_placeholders(row[0] or row[1], lang_clean, player_info=player_info)

            # 2. Target NPC lookup for quest_id
            if target_npc:
                cur.execute(
                    f"""
                    SELECT qt.{text_col}, qt.text_en, qt.text_type
                    FROM Quest_Texts qt
                    JOIN NPCs n ON qt.npc_id = n.id
                    WHERE qt.quest_id = ? AND (
                        LOWER(n.name_de) = LOWER(?) OR
                        LOWER(n.name_en) = LOWER(?) OR
                        LOWER(n.name_fr) = LOWER(?) OR
                        LOWER(n.name_es) = LOWER(?)
                    )
                    ORDER BY CASE WHEN qt.text_type = 'bestower' THEN 0 ELSE 1 END, qt.order_index
                    LIMIT 2
                    """,
                    (quest_id, target_npc, target_npc, target_npc, target_npc),
                )
                row = cur.fetchone()
                other = cur.fetchone()
                if other and row[2] == other[2] == "bestower":
                    return None
                if row and (row[0] or row[1]):
                    return self._format_player_placeholders(row[0] or row[1], lang_clean, player_info=player_info)

            # 3. Never translate a title-only match into an arbitrary giver's dialogue.
            cur.execute(
                f"""
                SELECT {text_col}, text_en, text_type FROM Quest_Texts
                WHERE quest_id = ? AND text_type IN ('bestower', 'dialog', 'description')
                ORDER BY CASE text_type
                    WHEN 'bestower' THEN 1
                    WHEN 'dialog' THEN 2
                    ELSE 3 END
                LIMIT 2
                """,
                (quest_id,),
            )
            row = cur.fetchone()
            other = cur.fetchone()
            if other and row[2] == other[2] == "bestower":
                return None
            if row and (row[0] or row[1]):
                return self._format_player_placeholders(row[0] or row[1], lang_clean, player_info=player_info)
        except Exception as e:
            print(f"[LotroScreenReader] DB ID lookup error: {e}", file=sys.stderr)
        return None

    def _lookup_quest_in_db(
        self, title: str, target_npc: str = "", lang: str = "de", dialog_text: str = ""
    ) -> Tuple[Optional[int], Optional[str]]:
        """Queries lotro.db for best matching quest title and fetches dialogue text in requested language."""
        q_id, _, db_text = self._match_title_in_db(title, target_npc=target_npc, lang=lang, dialog_text=dialog_text)
        return q_id, db_text

    @staticmethod
    def _localize_player_term(term: str, lang_clean: str, gender: str, table: Dict[str, Dict[str, Tuple[str, str]]]) -> str:
        if not term:
            return ""
        entry = table.get(term.casefold())
        if not entry:
            return term
        forms = entry.get(lang_clean) or entry.get("en")
        if not forms:
            return term
        return forms[1] if gender == "f" else forms[0]

    @staticmethod
    def _restore_dropped_placeholders_from_ocr(
        formatted_text: str, ocr_text: str, lang_clean: str, candidates: Tuple[str, ...]
    ) -> str:
        """
        Repairs upstream XML placeholder gaps (e.g. 'Vous êtes , n'est-ce pas' where LotroCompanion
        dropped ${PLAYER}/${RACE}/${CLASS}) when the live OCR text confirms the missing term.
        """
        if not formatted_text or not ocr_text:
            return formatted_text

        valid_cands = []
        seen = set()
        for c in candidates:
            c_clean = (c or "").strip()
            c_norm = normalize_text_for_matching(c_clean)
            if c_clean and c_norm and c_norm not in seen:
                seen.add(c_norm)
                valid_cands.append((c_clean, c_norm))
        if not valid_cands:
            return formatted_text

        if lang_clean == "fr":
            gap_re = re.compile(
                r"(?<=,)([ \t]+)(?=[.,!?;\u00a0](?!\.\.))"
                r"|(?<=\w)([ \t]+)(?=,)"
                r"|(?<=\w)([ \t]+)(?=\.(?!\.\.))"
                r"|(?<=\w)([ \t]+)(?=\u00a0[!?])"
                r"|(?:^|\n)'(?=[,!?\u00a0])"
                r"|(?<=[\w:,])([ \t]{2,})(?=[\w\-])"
            )
        else:
            gap_re = re.compile(
                r"(?<=,)([ \t]+)(?=[.,!?;\u00a0](?!\.\.))"
                r"|(?<=\w)([ \t]+)(?=,)"
                r"|(?<=\w)([ \t]+)(?=\.(?!\.\.))"
                r"|(?<=\w)([ \t]+)(?=[!?])"
                r"|(?:^|\n)'(?=[,!?\u00a0])"
                r"|(?<=[\w:,])([ \t]{2,})(?=[\w\-])"
            )

        matches = list(gap_re.finditer(formatted_text))
        if not matches:
            return formatted_text

        ocr_norm = normalize_text_for_matching(ocr_text)
        if not ocr_norm:
            return formatted_text

        result = formatted_text
        for m in reversed(matches):
            s, e = m.span()
            left_ctx = normalize_text_for_matching(result[max(0, s - 28):s])[-14:]
            right_ctx = normalize_text_for_matching(result[e:e + 28])[:14]
            if (len(left_ctx) < 4 and len(right_ctx) < 4) or (len(left_ctx) + len(right_ctx) < 8):
                continue
            if (left_ctx + right_ctx) in ocr_norm:
                continue

            matched_val = None
            for cand_raw, cand_norm in valid_cands:
                start_pos = 0
                while True:
                    idx = ocr_norm.find(cand_norm, start_pos)
                    if idx < 0:
                        break
                    start_pos = idx + 1
                    l_sim = 1.0
                    if len(left_ctx) >= 4:
                        ocr_left = ocr_norm[max(0, idx - len(left_ctx) - 2):idx]
                        ocr_left = ocr_left[-len(left_ctx):]
                        l_sim = SequenceMatcher(None, left_ctx, ocr_left).ratio() if ocr_left else 0.0
                    r_sim = 1.0
                    if len(right_ctx) >= 4:
                        after_idx = idx + len(cand_norm)
                        ocr_right = ocr_norm[after_idx:after_idx + len(right_ctx)]
                        r_sim = SequenceMatcher(None, right_ctx, ocr_right).ratio() if ocr_right else 0.0
                    both_sides = len(left_ctx) >= 4 and len(right_ctx) >= 4
                    if (both_sides and l_sim >= 0.72 and r_sim >= 0.72) or (not both_sides and min(l_sim, r_sim) >= 0.85):
                        matched_val = cand_raw
                        break
                if matched_val:
                    break
            if not matched_val:
                continue

            tok = m.group(0)
            if tok.endswith("'"):
                result = result[:e] + matched_val + result[e:]
            elif len(tok) >= 2 and tok.strip() == "":
                result = result[:s] + " " + matched_val + " " + result[e:]
            else:
                result = result[:e] + matched_val + result[e:]

        return result

    @staticmethod
    def _format_player_placeholders(
        text_candidate: str,
        lang_clean: str,
        player_name: str = "",
        player_info: PlayerInfo = PlayerInfo(),
        ocr_text: str = "",
    ) -> str:
        localized_friend = {"fr": "ami", "es": "amigo", "de": "Freund"}
        name = player_info.name or player_name.strip() or localized_friend.get(lang_clean, "friend")
        gender = player_info.gender.lower()

        race_table = {
            "man":          {"en": ("Man", "Man"),                   "de": ("Mensch", "Mensch"),           "fr": ("Homme", "Femme"),                     "es": ("Hombre", "Mujer")},
            "elf":          {"en": ("Elf", "Elf"),                   "de": ("Elb", "Elbin"),               "fr": ("Elfe", "Elfe"),                       "es": ("Elfo", "Elfa")},
            "dwarf":        {"en": ("Dwarf", "Dwarf"),               "de": ("Zwerg", "Zwergin"),           "fr": ("Nain", "Naine"),                      "es": ("Enano", "Enana")},
            "hobbit":       {"en": ("Hobbit", "Hobbit"),             "de": ("Hobbit", "Hobbit"),           "fr": ("Hobbit", "Hobbite"),                  "es": ("Hobbit", "Hobbit")},
            "beorning":     {"en": ("Beorning", "Beorning"),         "de": ("Beorninger", "Beorningerin"), "fr": ("Béornide", "Béornide"),               "es": ("Beórnida", "Beórnida")},
            "high elf":     {"en": ("High Elf", "High Elf"),         "de": ("Hochelb", "Hochelbin"),       "fr": ("Haut Elfe", "Haute Elfe"),            "es": ("Alto Elfo", "Alta Elfa")},
            "stout-axe":    {"en": ("Stout-axe", "Stout-axe"),       "de": ("Starkaxt", "Starkaxt"),       "fr": ("Hache robuste", "Hache robuste"),     "es": ("Hacha robusta", "Hacha robusta")},
            "river hobbit": {"en": ("River Hobbit", "River Hobbit"), "de": ("Fluss-Hobbit", "Fluss-Hobbit"), "fr": ("Hobbit des rivières", "Hobbite des rivières"), "es": ("Hobbit del río", "Hobbit del río")},
        }
        class_table = {
            "burglar":     {"en": ("Burglar", "Burglar"),         "de": ("Schurke", "Schurkin"),             "fr": ("Cambrioleur", "Cambrioleuse"),       "es": ("Saqueador", "Saqueadora")},
            "captain":     {"en": ("Captain", "Captain"),         "de": ("Hauptmann", "Hauptfrau"),          "fr": ("Capitaine", "Capitaine"),            "es": ("Capitán", "Capitana")},
            "champion":    {"en": ("Champion", "Champion"),       "de": ("Waffenmeister", "Waffenmeisterin"),"fr": ("Champion", "Championne"),            "es": ("Campeón", "Campeona")},
            "guardian":    {"en": ("Guardian", "Guardian"),       "de": ("Wächter", "Wächterin"),            "fr": ("Gardien", "Gardienne"),              "es": ("Guardián", "Guardiana")},
            "hunter":      {"en": ("Hunter", "Hunter"),           "de": ("Jäger", "Jägerin"),                "fr": ("Chasseur", "Chasseuse"),             "es": ("Cazador", "Cazadora")},
            "lore-master": {"en": ("Lore-Master", "Lore-Master"), "de": ("Kundiger", "Kundige"),             "fr": ("Maître du savoir", "Maîtresse du savoir"), "es": ("Maestro del saber", "Maestra del saber")},
            "minstrel":    {"en": ("Minstrel", "Minstrel"),       "de": ("Barde", "Bardin"),                 "fr": ("Ménestrel", "Ménestrel"),            "es": ("Juglar", "Juglar")},
            "rune-keeper": {"en": ("Rune-keeper", "Rune-keeper"), "de": ("Runenbewahrer", "Runenbewahrerin"),"fr": ("Gardien des runes", "Gardienne des runes"), "es": ("Guardián de runas", "Guardiana de runas")},
            "warden":      {"en": ("Warden", "Warden"),           "de": ("Hüter", "Hüterin"),                "fr": ("Sentinelle", "Sentinelle"),          "es": ("Centinela", "Centinela")},
            "beorning":    {"en": ("Beorning", "Beorning"),       "de": ("Beorninger", "Beorningerin"),      "fr": ("Béornide", "Béornide"),              "es": ("Beórnida", "Beórnida")},
            "brawler":     {"en": ("Brawler", "Brawler"),         "de": ("Schläger", "Schlägerin"),          "fr": ("Bagarreur", "Bagarreuse"),           "es": ("Luchador", "Luchadora")},
            "mariner":     {"en": ("Mariner", "Mariner"),         "de": ("Seefahrer", "Seefahrerin"),        "fr": ("Marin", "Marine"),                   "es": ("Marinero", "Marinera")},
        }

        localized_race = LotroScreenReader._localize_player_term(player_info.race, lang_clean, gender, race_table)
        localized_class = LotroScreenReader._localize_player_term(player_info.player_class, lang_clean, gender, class_table)

        def select_variant(match):
            options = match[2].split("|")
            race = {
                "man": "U", "beorning": "B",
                "dwarf": "D", "stout-axe": "D",
                "elf": "L", "high elf": "L",
                "hobbit": "O", "river hobbit": "O",
            }.get(player_info.race.casefold())
            word = localized_class if match[1] == "CLASS" else name
            initial = unicodedata.normalize("NFD", word.casefold())[:1]
            vowel_tag = ("v" if initial in "aeiouy" else "!v") if initial else None
            default = None
            for option in options:
                variant = re.fullmatch(r"(.*?)\[([mf]|!?v|[BUDLO](?:,[BUDLO])*)\]", option, re.DOTALL)
                if not variant:
                    if default is None:
                        default = option
                    continue
                if variant[2] in (gender, vowel_tag) or (race and race in variant[2].split(",")):
                    return variant[1]
            if race == "B":
                for option in options:
                    variant = re.fullmatch(r"(.*?)\[([UDLO](?:,[UDLO])*)\]", option, re.DOTALL)
                    if variant and "U" in variant[2].split(","):
                        return variant[1]
            if default is not None:
                return default
            return options[0].split("[", 1)[0]

        text = re.sub(r"\$\{(PLAYERNAME|PLAYER|PLAYER_NAME|CLASS|RACE|\d+):([^}]+)\}", select_variant, text_candidate)
        # Strip LOTRO zero-width ${PLAYERNAME} grammar anchors glued directly before a quote or letter
        text = re.sub(r"(?<!['\"«„])\$\{PLAYERNAME\}(?=['\"\w])", "", text)
        fallback_term = localized_friend.get(lang_clean, "friend")
        values = {
            "PLAYER": name,
            "PLAYERNAME": name,
            "PLAYER_NAME": name,
            "RACE": localized_race or fallback_term,
            "CLASS": localized_class or fallback_term,
        }
        formatted = re.sub(r"\$\{(PLAYERNAME|PLAYER|PLAYER_NAME|RACE|CLASS)\}", lambda match: values[match[1]], text).strip()
        if ocr_text:
            formatted = LotroScreenReader._restore_dropped_placeholders_from_ocr(
                formatted,
                ocr_text,
                lang_clean,
                (player_info.name, player_name.strip(), localized_race, localized_class),
            )
        return formatted
