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
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import Path
from dataclasses import dataclass
from typing import Optional, Tuple, Dict, Any, List, Set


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
    "aufgabeverfugbar",
    "quetedisponible",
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
    "niveau",
    "nivead",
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
    "rewards",
    "belohnungen",
    "recompenses",
)

# Normalized action buttons at the bottom of LOTRO Quest & Instance dialogs
DIALOG_BUTTON_TOKENS = {
    "accept",
    "decline",
    "continue",
    "finish",
    "complete",
    "cancel",
    "later",
    "close",
    "travelnow",
    "enter",
    "launch",
    "annehmen",
    "ablehnen",
    "fortsetzen",
    "weiter",
    "beenden",
    "abbrechen",
    "schliessen",
    "jetztreisen",
    "accepter",
    "refuser",
    "continuer",
    "terminer",
    "annuler",
    "fermer",
}

CHAT_LINE_RE = re.compile(
    r"^(\[(World|LFF|Trade|Kinship|General|Regional|OOC|Fellowship|Raid|Officer|Advice|Glff|"
    r"Welt|SNG|Handel|Sippe|Allgemein|Gefahrten|Gefährten|Schlachtzug|Beratung|"
    r"Monde|Confrerie|Confrérie|Commerce|Conseil)\]|"
    r"(To\s+\w+\s*:|Say\s*:|Screenshot\s*\[)|\d+\s*FPS\b)",
    re.IGNORECASE,
)

RADAR_COORD_RE = re.compile(
    r"\b\d{1,3}[.,]\d+\s*[NS]\b.*?\b\d{1,3}[.,]\d+\s*[EWO]\b|"
    r"^\s*\d{1,3}[.,]\d+\s*[NS]\s*[,;]?\s*\d{1,3}[.,]\d+\s*[EWO]\s*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PlayerInfo:
    name: str = ""
    race: str = ""
    gender: str = ""
    player_class: str = ""


class LotroScreenReader:
    def __init__(self, db_path: Optional[str] = None, eager_init: bool = True, use_gpu_ocr: bool = True):
        if db_path is None:
            base_dir = Path(__file__).resolve().parent.parent
            self.db_path = base_dir / "data" / "lotro.db"
        else:
            self.db_path = Path(db_path)

        self.ocr_engine = None
        self.use_gpu_ocr = bool(use_gpu_ocr)
        self._ocr_on_cuda = False
        self.cached_window_box: Optional[Tuple[int, int, int, int]] = None
        self.cached_title_strip: Optional[Tuple[int, int, int, int]] = None
        self._db_local = threading.local()
        self._db_sig: Optional[Tuple[int, int]] = None

        # Pre-indexed quest titles in RAM for O(1) sub-millisecond matching
        self._quest_index_loaded = False
        self._exact_titles: Dict[str, Dict[str, List[Tuple[int, str]]]] = {
            "de": defaultdict(list),
            "en": defaultdict(list),
            "fr": defaultdict(list),
            "es": defaultdict(list),
        }
        self._all_titles: Dict[str, List[Tuple[str, int, Set[str], int, str]]] = {
            "de": [],
            "en": [],
            "fr": [],
            "es": [],
        }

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
        """Loads and normalizes all quest titles from lotro.db into memory once (~35ms)."""
        if self._quest_index_loaded or not self.db_path.exists():
            return
        try:
            conn = self._get_db_conn()
            if conn is None:
                return
            rows = conn.execute("SELECT id, title_de, title_en, title_fr, title_es FROM Quests").fetchall()

            col_langs = ((1, "de"), (2, "en"), (3, "fr"), (4, "es"))
            for row in rows:
                qid = row[0]
                for col_idx, lang_key in col_langs:
                    raw_t = row[col_idx]
                    if raw_t:
                        norm_t = normalize_text_for_matching(raw_t)
                        if norm_t:
                            self._exact_titles[lang_key][norm_t].append((qid, raw_t))
                            self._all_titles[lang_key].append(
                                (norm_t, len(norm_t), self._trigrams(norm_t), qid, raw_t)
                            )

            self._quest_index_loaded = True
        except Exception as e:
            print(f"[LotroScreenReader] Quest index preload notice: {e}", file=sys.stderr)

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
                            os.environ["PATH"] = str(torch_lib) + ";" + os.environ.get("PATH", "")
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
        if any(n.startswith(p) for p in LEVEL_META_PREFIXES):
            return True
        if re.search(r"^(qu[ei]stlevel|aufgabenstufe|niveaude?qu|nivea[ud]\b|ty[pf]esolo|ty[pf]efellowship|ty[pf]e|tyti)", n):
            return True
        return bool(
            re.search(
                r"\b(QU[EI]ST\s*LEVEL|AUFGABENSTUFE|NIVEAU\s*DE\s*QU|NIVEA[UD]\s*[:;0-9]|TY[PF]E?\s*[:;])\b",
                b["text"],
                re.IGNORECASE,
            )
        )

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
        if len(n) <= 16 and n in DIALOG_BUTTON_TOKENS:
            return True
        if 5 <= len(n) <= 14:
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

    def scan_screen_with_cache(
        self, full_screen_img, target_npc: str = "", lang: str = "de", player_info: PlayerInfo = PlayerInfo()
    ) -> Dict[str, Any]:
        """
        Scans using the cached dialog window bounding box in a single OCR pass (~30ms)
        when the dialog stays open at the same position.
        Automatically detects moved/closed windows and falls back to full-screen anchor scan (~0.20s).
        """
        import numpy as np
        from PIL import Image

        if isinstance(full_screen_img, Image.Image):
            full_screen_img = np.array(full_screen_img)

        h, w = full_screen_img.shape[:2]

        # 1. Single-pass Fast-Path on cached dialog bounding box
        if self.cached_window_box:
            wx1, wy1, wx2, wy2 = self.cached_window_box
            pad = 25
            cx1, cy1 = max(0, wx1 - pad), max(0, wy1 - pad)
            cx2, cy2 = min(w, wx2 + pad), min(h, wy2 + pad)

            if cx2 - cx1 > 120 and cy2 - cy1 > 80:
                win_crop = full_screen_img[cy1:cy2, cx1:cx2]
                res = self._scan_array(
                    win_crop,
                    target_npc=target_npc,
                    lang=lang,
                    require_anchors=False,
                    cropped_fast_path=True,
                    offset=(cx1, cy1),
                    player_info=player_info,
                )
                # Only trust the cropped fast-path if we got a verified DB match with a non-empty title.
                # If the dialog moved, resized, or has a different layout (e.g. object/riddle quests),
                # the stale crop can clip the title bar and misread a body line as the title -> fall back
                # to the anchor-verified full-screen scan so we never return truncated OCR from a stale box.
                if res.get("final_text") and (res.get("title") or "").strip() and res.get("db_text"):
                    print(f"[LotroScreenReader] Fast-path cropped dialog scan: '{res['title']}' ({lang.upper()})")
                    return res

            # Dialog moved, resized, closed, or did not match DB -> invalidate stale cache before full-screen scan
            self.cached_window_box = None
            self.cached_title_strip = None

        # 2. Full-Screen Anchor-Verified Scan (~0.18s - 0.30s on GPU)
        res = self._scan_array(
            full_screen_img,
            target_npc=target_npc,
            lang=lang,
            require_anchors=True,
            offset=(0, 0),
            player_info=player_info,
        )
        if res.get("final_text") and res.get("window_box") and res.get("_title_strip"):
            self.cached_window_box = res["window_box"]
            self.cached_title_strip = res.pop("_title_strip")
            print(f"[LotroScreenReader] Cached dialog window geometry: {self.cached_window_box}")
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
        # Keep 4K / ultrawide title bars and small dialog buttons legible during text detection
        det_max_w = 2560 if w >= 3000 else 1920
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

        hud_alerts = [b for b in boxes if self._is_hud_alert(b)]
        level_boxes = [b for b in boxes if self._is_level_meta(b) and not is_inside_chat(b)]
        obj_boxes = [b for b in boxes if self._is_objective_hdr(b) and not is_inside_chat(b)]
        btn_boxes = [b for b in boxes if self._is_dialog_btn(b) and not is_inside_chat(b)]

        non_ctrl_boxes = [
            bx for bx in boxes
            if not (
                self._is_hud_alert(bx)
                or self._is_level_meta(bx)
                or self._is_objective_hdr(bx)
                or self._is_dialog_btn(bx)
                or self._is_chat_or_hud_noise(bx)
                or is_inside_chat(bx)
            )
        ]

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
            half_w = max(b["w"] * 1.4, min(w * 0.25, 800.0)) if require_anchors else w * 0.55
            max_win_h = max(b["h"] * 30.0, h * 0.65) if require_anchors else float(h)

            win_left_est = max(0.0, tx - half_w)
            win_right_est = min(float(w), tx + half_w)

            # A dialog title bar is ALWAYS at the top of its dialog: reject if a QUEST LEVEL header sits above b,
            # or if a NEXT OBJECTIVE header sits above/left of b (allow Line 1 in the left column beside NEXT OBJECTIVE).
            has_header_above = any(
                win_left_est <= hdr["center_x"] <= win_right_est
                and 0 < (b["y_min"] - hdr["y_min"]) <= max_win_h * 0.85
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

            # Also reject floating HUD/tracker text far above a dialog whose actual headers sit much lower
            has_distant_dialog_below = any(
                win_left_est <= hdr["center_x"] <= win_right_est
                and max(240.0, b["h"] * 8.5) < (hdr["y_min"] - b["y_min"]) <= max_win_h
                for hdr in (level_boxes + obj_boxes)
            )
            if require_anchors and has_distant_dialog_below:
                continue

            clean_t = re.sub(r"^[^\w\s]+|[^\w\s]+$", "", b["text"]).strip()
            q_id = None
            db_title = None
            if self.db_path.exists():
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

            local_levels = [
                a for a in level_boxes
                if win_left_est <= a["center_x"] <= win_right_est
                and 0 <= a["y_min"] - b["y_min"] <= max(130.0, b["h"] * 4.5)
            ]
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
            local_btns = [
                a for a in btn_boxes
                if win_left_est <= a["center_x"] <= win_right_est
                and b["h"] * 4.0 < a["y_min"] - b["y_min"] <= max_win_h
            ]

            has_continuation_below = (
                not b["text"].isupper()
                and any(
                    nxt is not b
                    and 0 <= (nxt["y_min"] - b["y_max"]) <= max(22.0, b["h"] * 0.95)
                    and abs(nxt["x_min"] - b["x_min"]) <= 28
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

            # Determine vertical and horizontal bounds of left-column dialogue text for this candidate
            body_top = (
                (b["y_min"] - 4)
                if b_is_body_first_line
                else max([b["y_max"]] + [a["y_max"] for a in local_levels])
            )
            body_bottom = min([a["y_min"] for a in local_btns]) if local_btns else min(float(h), b["y_min"] + max_win_h * 0.88)
            right_split_x = min([a["x_min"] for a in local_objs]) - 10.0 if local_objs else (tx + half_w * 0.18 if require_anchors else w * 0.58)

            body_lines = [
                ln for ln in non_ctrl_boxes
                if (b_is_body_first_line or ln is not b)
                and ln["y_min"] >= body_top - 4
                and ln["y_max"] <= body_bottom + 4
                and ln["x_min"] >= win_left_est - 20
                and ln["center_x"] < right_split_x
            ]

            is_inst_prefix = bool(re.search(r"^(INSTANZ|INSTANCE)\b", b["text"], re.IGNORECASE))

            # Check coherent left-aligned paragraph structure (4+ lines aligned on left margin)
            has_aligned_paragraph = False
            if len(body_lines) >= 4:
                x_mins = sorted(ln["x_min"] for ln in body_lines[:6])
                if (x_mins[-1] - x_mins[0]) <= 35:
                    has_aligned_paragraph = True

            body_char_count = sum(len((ln["text"] or "").strip()) for ln in body_lines)
            has_strong_prose_block = has_aligned_paragraph and len(body_lines) >= 5 and body_char_count >= 160

            # On full-screen scans, require a LOTRO Dialog UI anchor, a DB-matched quest title,
            # or a clear multi-line left-aligned dialogue prose block (e.g. dark/skirmish dialogs with empty right pane)
            has_dialog_anchor = bool(local_levels or local_objs or local_btns or is_inst_prefix or q_id or has_strong_prose_block)
            if require_anchors and not has_dialog_anchor:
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
                score += 90.0
            if is_inst_prefix:
                score += 110.0
            if has_aligned_paragraph:
                score += 45.0
            elif len(body_lines) >= 1:
                score += min(30.0, len(body_lines) * 8.0)

            # Penalize if another non-noise box sits between candidate b and the dialog's level/objective header
            if not b_is_body_first_line:
                anchor_top_y = min(
                    [a["y_min"] for a in local_levels] + [a["y_min"] for a in local_objs] + [body_top + 1000.0]
                )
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

            # In single-pass fast-path crop mode, require a real dialog anchor or DB quest match
            # so moving a dialog on a dark background immediately invalidates the stale crop cache
            if cropped_fast_path and not (has_dialog_anchor or q_id):
                continue

            # In pre-cropped standalone dialog mode, favor top-center box
            if not require_anchors and b["y_min"] < h * 0.20 and 0.15 * w < tx < 0.85 * w:
                score += 80.0

            if score > best_score:
                best_score = score
                best_candidate = (b, clean_t, local_levels, local_objs, local_btns, body_lines, q_id, db_title, b_is_body_first_line)

        if best_candidate is None:
            return empty_res

        title_box, clean_title, local_levels, local_objs, local_btns, body_lines, q_id, db_title, b_is_body_first_line = best_candidate
        final_title = "" if (b_is_body_first_line and q_id is None) else (db_title or clean_title)
        is_instance = bool(re.search(r"^(INSTANZ|INSTANCE)\b", final_title, re.IGNORECASE))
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
                t = re.sub(r"^['\"]?[TtIil][ce]h\b", "'Ich", t)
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
        db_text = None
        q_npc_id = None
        q_text_id = None

        # Authoritative dialogue matching: Match screen dialog text against quest rows in lotro.db
        if self.db_path.exists():
            matched_qid, matched_title, matched_db_text, matched_npc_id, matched_text_id = (
                self._match_title_in_db_with_npc(
                    final_title, target_npc=target_npc, lang=lang, dialog_text=dialog_text, player_info=player_info
                )
            )
            if matched_db_text:
                q_id = matched_qid
                final_title = matched_title or final_title
                db_text = matched_db_text
                q_npc_id = matched_npc_id
                q_text_id = matched_text_id

        final_text = db_text if db_text else dialog_text

        # Compute tight dialog window bounding box strictly from THIS dialog's constituent boxes
        dialog_constituents = [title_box] + local_levels + local_objs + local_btns + body_lines
        ox, oy = offset
        win_x1 = int(min(c["x_min"] for c in dialog_constituents)) + ox
        win_y1 = int(min(c["y_min"] for c in dialog_constituents)) + oy
        if b_is_body_first_line:
            win_y1 = max(0, win_y1 - int(title_box["h"] * 2.4))
        win_x2 = int(max(c["x_max"] for c in dialog_constituents)) + ox
        win_y2 = int(max(c["y_max"] for c in dialog_constituents)) + oy
        # Ensure horizontal width covers full two-column dialog around centered title
        est_half = int(max((win_x2 - win_x1) * 0.52, title_box["w"] * 1.15, 320))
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
            "window_type": window_type,
            "title": final_title,
            "dialog_text": dialog_text,
            "db_text": db_text,
            "final_text": final_text,
            "quest_id": q_id,
            "quest_text_id": q_text_id,
            "npc_id": q_npc_id,
            "window_box": window_box,
            "_title_strip": title_strip,
        }

    def _quick_match_title(self, title: str, lang: str = "de") -> Tuple[Optional[int], Optional[str]]:
        """Fast title lookup against in-memory quest index for scoring (~0.05ms)."""
        if not self.db_path.exists():
            return None, None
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
            qlen = len(norm_query)
            best_len = 0
            best_match = None
            for l_key in lang_order:
                for norm_t, tlen, _, qid, raw_t in self._all_titles.get(l_key, ()):
                    if tlen < 6:
                        continue
                    ratio = (qlen / float(tlen)) if qlen <= tlen else (tlen / float(qlen))
                    if ratio >= 0.75 and (norm_query in norm_t or norm_t in norm_query):
                        if tlen > best_len:
                            best_len = tlen
                            best_match = (qid, raw_t)
                if best_match:
                    return best_match

        return None, None

    @staticmethod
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
        sanitized = re.sub(r"\$\{(?!PLAYER)[^}]*\}", sentinel, db_text)
        parts = re.split(r"\$\{PLAYER[^}]*\}", sanitized)
        if len(parts) < 2:
            return ""

        def _compile_fragment(frag: str) -> str:
            frag = re.sub(r"\s+", " ", frag).strip()
            if not frag:
                return ""
            chunks = frag.split(sentinel)
            escaped_chunks = [re.sub(r"\\ ", r"\\s+", re.escape(c)) for c in chunks]
            return r"\S+(?:\s+\S+){0,3}?".join(escaped_chunks)

        prefix_raw = parts[0][-30:].strip()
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

    def _match_title_in_db(
        self, title: str, target_npc: str = "", lang: str = "de", dialog_text: str = ""
    ) -> Tuple[Optional[int], Optional[str], Optional[str]]:
        q_id, db_title, db_text, _, _ = self._match_title_in_db_with_npc(
            title, target_npc=target_npc, lang=lang, dialog_text=dialog_text
        )
        return q_id, db_title, db_text

    def _match_title_in_db_with_npc(
        self, title: str, target_npc: str = "", lang: str = "de", dialog_text: str = "",
        player_info: PlayerInfo = PlayerInfo()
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
            qlen = len(norm_query)
            best_len = 0
            for l_key in lang_order:
                for norm_t, tlen, _, qid, raw_t in self._all_titles.get(l_key, ()):
                    if tlen < 6:
                        continue
                    ratio = (qlen / float(tlen)) if qlen <= tlen else (tlen / float(qlen))
                    if ratio >= 0.75 and (norm_query in norm_t or norm_t in norm_query):
                        if tlen > best_len:
                            best_len = tlen
                            candidate_matches = [(qid, raw_t)]
                        elif tlen == best_len:
                            candidate_matches.append((qid, raw_t))
                if candidate_matches:
                    break

        # 3. Trigram-filtered fuzzy match (~1.5ms) for small-caps OCR substitutions (e.g. 'YOURSFLF' -> 'YOURSELF')
        if not candidate_matches and norm_query and len(norm_query) >= 6:
            qlen = len(norm_query)
            q_tri = self._trigrams(norm_query)
            min_shared = max(1, int(len(q_tri) * 0.42))
            max_len_diff = max(3, int(qlen * 0.25))
            best_sim = 0.835
            for l_key in lang_order:
                for norm_t, tlen, t_tri, qid, raw_t in self._all_titles.get(l_key, ()):
                    if abs(tlen - qlen) > max_len_diff:
                        continue
                    if len(q_tri & t_tri) < min_shared:
                        continue
                    sim = SequenceMatcher(None, norm_query, norm_t).ratio()
                    if sim > best_sim + 1e-6:
                        best_sim = sim
                        candidate_matches = [(qid, raw_t)]
                    elif abs(sim - best_sim) <= 1e-6:
                        candidate_matches.append((qid, raw_t))
                if candidate_matches:
                    break

        # 4. Target NPC Fallback (when title is distorted or not found in index)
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
                    FROM Quests q
                    JOIN Quest_Texts qt ON q.id = qt.quest_id
                    JOIN NPCs n ON qt.npc_id = n.id
                    WHERE (
                        LOWER(COALESCE(n.name_de, '')) = LOWER(?) OR
                        LOWER(COALESCE(n.name_en, '')) = LOWER(?) OR
                        LOWER(COALESCE(n.name_fr, '')) = LOWER(?) OR
                        LOWER(COALESCE(n.name_es, '')) = LOWER(?)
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
                        matched_text = self._format_player_placeholders(cand_text, lang_clean, player_name=pname, player_info=player_info)
                        best_q = (qid, raw_t, matched_text, q_npc_id, q_text_id)

                if best_q:
                    return best_q
            except Exception as e:
                print(f"[LotroScreenReader] NPC fallback error: {e}", file=sys.stderr)

        # 4b. Exact Opening-Phrase Fallback (when title bar is illegible or omitted, e.g. dark-blue instance headers)
        # Only matches if the first 5-8 consecutive words appear in exact order in the DB text;
        # otherwise falls back cleanly to reading the full OCR text.
        if not candidate_matches and dialog_text and len(dialog_text.strip()) >= 20:
            try:
                opening_tokens = re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ0-9'-]+", dialog_text)[:20]
                phrases: List[Tuple[str, str]] = []
                if len(opening_tokens) >= 6:
                    phrases.append(("%".join(opening_tokens[:6]), normalize_text_for_matching("".join(opening_tokens[:6]))))
                elif len(opening_tokens) >= 5:
                    phrases.append(("%".join(opening_tokens[:5]), normalize_text_for_matching("".join(opening_tokens[:5]))))
                if len(opening_tokens) >= 8:
                    phrases.append(("%".join(opening_tokens[2:8]), normalize_text_for_matching("".join(opening_tokens[2:8]))))
                # Additional later windows so an OCR typo/umlaut glitch in the first 1-4 words never breaks DB matching
                if len(opening_tokens) >= 10:
                    phrases.append(("%".join(opening_tokens[4:10]), normalize_text_for_matching("".join(opening_tokens[4:10]))))
                if len(opening_tokens) >= 15:
                    phrases.append(("%".join(opening_tokens[9:15]), normalize_text_for_matching("".join(opening_tokens[9:15]))))

                if phrases:
                    conn = self._get_db_conn()
                    if conn is not None:
                        cur = conn.cursor()
                        text_col = f"text_{lang_clean}"
                        rows = []
                        seen_qt_ids: Set[str] = set()
                        for like_pat, _ in phrases:
                            cur.execute(
                                f"""
                                SELECT q.id, q.title_{lang_clean}, q.title_en, qt.{text_col}, qt.text_en,
                                       qt.npc_id, qt.id, qt.text_type,
                                       n.name_de, n.name_en, n.name_fr, n.name_es
                                FROM Quest_Texts qt
                                JOIN Quests q ON q.id = qt.quest_id
                                LEFT JOIN NPCs n ON qt.npc_id = n.id
                                WHERE qt.text_type IN ('bestower', 'dialog', 'description')
                                  AND qt.{text_col} LIKE ?
                                LIMIT 15
                                """,
                                (f"%{like_pat}%",),
                            )
                            for r in cur.fetchall():
                                if r[6] not in seen_qt_ids:
                                    seen_qt_ids.add(r[6])
                                    rows.append(r)

                        norm_ocr_head = normalize_text_for_matching(dialog_text)[:100]
                        best_q = None
                        best_sim = 0.0
                        for qid, q_title, q_title_en, q_text, q_text_en, q_npc_id, q_text_id, q_type, n_de, n_en, n_fr, n_es in rows:
                            cand_text = q_text or q_text_en or ""
                            clean_db = re.sub(r"\$\{[^}]*\}", "", cand_text)
                            norm_db_full = normalize_text_for_matching(clean_db)
                            norm_db_head = norm_db_full[:100]
                            if not norm_ocr_head or not norm_db_head:
                                continue
                            has_exact_opening = any(p_norm and p_norm in norm_db_full[: max(220, len(p_norm) + 120)] for _, p_norm in phrases)
                            sim = SequenceMatcher(None, norm_ocr_head, norm_db_head).ratio()
                            if (has_exact_opening or sim >= 0.78) and sim > best_sim:
                                best_sim = sim
                                raw_t = q_title or q_title_en
                                pname = self._extract_player_name_from_ocr(cand_text, dialog_text)
                                matched_text = self._format_player_placeholders(
                                    cand_text, lang_clean, player_name=pname, player_info=player_info
                                )
                                best_q = (qid, raw_t, matched_text, q_npc_id, q_text_id)
                        if best_q:
                            return best_q
            except Exception as e:
                print(f"[LotroScreenReader] Dialogue fallback error: {e}", file=sys.stderr)

        if not candidate_matches:
            return None, None, None, None, None

        # 5. Resolve quest text for candidate_matches
        try:
            conn = self._get_db_conn()
            if conn is None:
                return None, None, None, None, None
            cur = conn.cursor()
            text_col = f"text_{lang_clean}"

            for qid, raw_t in candidate_matches:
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
                rows = cur.fetchall()
                if not rows:
                    continue

                # 5a. Authoritative: Match against OCR dialogue text from the active window
                if dialog_text and dialog_text.strip():
                    best_row = None
                    best_score = -1.0
                    for r in rows:
                        sc = self._score_dialogue_match(
                            dialog_text,
                            r[3] or r[4],
                            target_npc=target_npc,
                            candidate_npc_names=(r[5], r[6], r[7], r[8]),
                            text_type=r[1],
                        )
                        if sc > best_score:
                            best_score = sc
                            best_row = r

                    if best_row and best_score >= 0.35:
                        cand_raw_text = best_row[3] or best_row[4]
                        extracted_pname = self._extract_player_name_from_ocr(cand_raw_text, dialog_text)
                        matched_text = self._format_player_placeholders(cand_raw_text, lang_clean, player_name=extracted_pname, player_info=player_info)
                        return qid, raw_t, matched_text, best_row[2], best_row[0]

                # 5b. Fallback: Prefer row matching target_npc if known
                if target_npc:
                    norm_target = normalize_text_for_matching(target_npc)
                    for r in rows:
                        cand_norms = [normalize_text_for_matching(n) for n in (r[5], r[6], r[7], r[8]) if n]
                        if any(norm_target in cn or cn in norm_target for cn in cand_norms):
                            matched_text = self._format_player_placeholders(r[3] or r[4], lang_clean, player_info=player_info)
                            return qid, raw_t, matched_text, r[2], r[0]

                # 5c. Fallback: Priority by text_type (bestower -> dialog -> description)
                type_priority = {"bestower": 1, "dialog": 2, "description": 3}
                sorted_rows = sorted(rows, key=lambda r: type_priority.get(r[1], 99))
                top_row = sorted_rows[0]
                matched_text = self._format_player_placeholders(top_row[3] or top_row[4], lang_clean, player_info=player_info)
                return qid, raw_t, matched_text, top_row[2], top_row[0]
        except Exception as e:
            print(f"[LotroScreenReader] DB lookup error: {e}", file=sys.stderr)

        return None, None, None, None, None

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
                    SELECT qt.{text_col}, qt.text_en
                    FROM Quest_Texts qt
                    JOIN NPCs n ON qt.npc_id = n.id
                    WHERE qt.quest_id = ? AND (
                        LOWER(COALESCE(n.name_de, '')) = LOWER(?) OR
                        LOWER(COALESCE(n.name_en, '')) = LOWER(?) OR
                        LOWER(COALESCE(n.name_fr, '')) = LOWER(?) OR
                        LOWER(COALESCE(n.name_es, '')) = LOWER(?)
                    )
                    LIMIT 1
                    """,
                    (quest_id, target_npc, target_npc, target_npc, target_npc),
                )
                row = cur.fetchone()
                if row and (row[0] or row[1]):
                    return self._format_player_placeholders(row[0] or row[1], lang_clean, player_info=player_info)

            # 3. Fallback priority by text_type
            cur.execute(
                f"""
                SELECT {text_col}, text_en FROM Quest_Texts
                WHERE quest_id = ? AND text_type IN ('bestower', 'dialog', 'description')
                ORDER BY CASE text_type
                    WHEN 'bestower' THEN 1
                    WHEN 'dialog' THEN 2
                    ELSE 3 END
                LIMIT 1
                """,
                (quest_id,),
            )
            row = cur.fetchone()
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
    def _format_player_placeholders(
        text_candidate: str, lang_clean: str, player_name: str = "", player_info: PlayerInfo = PlayerInfo()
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
        fallback_term = localized_friend.get(lang_clean, "friend")
        values = {
            "PLAYER": name,
            "PLAYER_NAME": name,
            "RACE": localized_race or fallback_term,
            "CLASS": localized_class or fallback_term,
        }
        return re.sub(r"\$\{(PLAYER|PLAYER_NAME|RACE|CLASS)\}", lambda match: values[match[1]], text).strip()
