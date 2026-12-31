# -*- coding: utf-8 -*-
"""
Expansion & Content Pack Taxonomy for LOTRO-TTS VoicePacks.
Maps all LOTRO QuestCategory IDs, webStoreItemIDs, geographic regions, and quest levels
into clean, modular Expansion Packs and Auxiliary Packs.
"""

import logging
import xml.etree.ElementTree as ET
from pathlib import Path

PACK_DEFINITIONS = [
    {
        "pack_id": "01_eriador_soa",
        "sort_order": 1,
        "tier": "story",
        "name_de": "Schatten von Angmar & Eriador (inkl. Vor dem Schatten, Wildwald, Ferne Auen)",
        "name_en": "Shadows of Angmar & Eriador (incl. Before the Shadow, Wildwood, Yondershire)",
        "level_range": "1-50",
        "description": "Includes: Shadows of Angmar (Eriador), Before the Shadow (Swanfleet & Cardolan), Yondershire, Wildwood, Angle of Mitheithel, The Ballad of Bingo Boffin; Ered Luin, The Shire, Bree-land, Lone-lands, North Downs, Evendim, Trollshaws, Misty Mountains, Angmar, Forochel, Epic Vol. I",
    },
    {
        "pack_id": "02_moria_lothlorien",
        "sort_order": 2,
        "tier": "story",
        "name_de": "Die Minen von Moria & Lothlórien (inkl. Eregion)",
        "name_en": "Mines of Moria & Lothlórien (incl. Eregion)",
        "level_range": "50-60",
        "description": "Includes: Mines of Moria (Expansion), Eregion, Lothlórien, Dungeons of Moria & Lothlórien, Epic Vol. II (Prologue – Book 8)",
    },
    {
        "pack_id": "03_mirkwood_enedwaith",
        "sort_order": 3,
        "tier": "story",
        "name_de": "Die Belagerung des Düsterwalds & Enedwaith",
        "name_en": "Siege of Mirkwood & Enedwaith",
        "level_range": "60-65",
        "description": "Includes: Siege of Mirkwood (Southern Mirkwood, Dol Guldur), Enedwaith, Epic Vol. II Book 9 & Vol. III Prologue – Book 3",
    },
    {
        "pack_id": "04_isengard_great_river",
        "sort_order": 4,
        "tier": "story",
        "name_de": "Der Aufstieg Isengarts & Der Große Fluss (inkl. Dunland)",
        "name_en": "Rise of Isengard & The Great River (incl. Dunland)",
        "level_range": "65-75",
        "description": "Includes: Rise of Isengard (Dunland, Gap of Rohan, Nan Curunír), The Great River (Thinglad, Brown Lands, Limlight Gorge, Parth Celebrant), In Their Absence, Epic Vol. III Books 4–6",
    },
    {
        "pack_id": "05_rohan_helms_deep",
        "sort_order": 5,
        "tier": "story",
        "name_de": "Reiter von Rohan & Helms Klamm (inkl. Wildermark)",
        "name_en": "Riders of Rohan & Helm's Deep (incl. Wildermore)",
        "level_range": "75-95",
        "description": "Includes: Riders of Rohan (East Rohan, Hytbold, Fangorn), Wildermore, Helm's Deep (West Rohan, Edoras, Epic Battles), Epic Vol. III Books 7–14",
    },
    {
        "pack_id": "06_gondor",
        "sort_order": 6,
        "tier": "story",
        "name_de": "Gondor, Alt-Anórien, Minas Tirith & Das Ödland (Pelennor)",
        "name_en": "Gondor, Old/Far Anórien, Minas Tirith & The Wastes (Pelennor)",
        "level_range": "95-105",
        "description": "Includes: West, Central & Eastern Gondor (Dol Amroth, Pelargir, Osgiliath), Old & Far Anórien (Minas Tirith, Battle of Pelennor Fields), North Ithilien (Mountains of Shadow), The Wastes, Epic Vol. IV",
    },
    {
        "pack_id": "07_mordor_northern_kingdoms",
        "sort_order": 7,
        "tier": "story",
        "name_de": "Mordor, Nördl. Düsterwald, Ered Mithrin & Täler des Anduin",
        "name_en": "Mordor, Northern Mirkwood, Ered Mithrin & Vales of Anduin",
        "level_range": "105-120",
        "description": "Includes: Mordor (Plateau of Gorgoroth & The Black Book of Mordor), Northern Mirkwood (Eryn Lasgalen, Dale-lands, Erebor), Ered Mithrin (The Dwarf-holds: Iron Hills & Grey Mountains), Vales of Anduin",
    },
    {
        "pack_id": "08_minas_morgul_three_peaks",
        "sort_order": 8,
        "tier": "story",
        "name_de": "Minas Morgul, Nebel des Wildlands & Krieg der Drei Gipfel",
        "name_en": "Minas Morgul, Mists of Wilderland & War of Three Peaks",
        "level_range": "120-130",
        "description": "Includes: Minas Morgul (Imlad Morgul & Mordor Besieged), Mists of Wilderland / Wells of Langflood, War of Three Peaks (Elderslade), The Blood of Azog (Azanulbizar), Epic Vol. V",
    },
    {
        "pack_id": "09_gundabad_kings_gondor",
        "sort_order": 9,
        "tier": "story",
        "name_de": "Schicksal von Gundabad, Rückkehr nach Carn Dûm & Königreich Gondor",
        "name_en": "Fate of Gundabad, Return to Carn Dûm & Gondor Renewed",
        "level_range": "130-141",
        "description": "Includes: Fate of Gundabad, Return to Carn Dûm (Resurgent Angmar), King's Gondor / Gondor Renewed (Upper/Lower Lebennin, Lossarnach)",
    },
    {
        "pack_id": "10_umbar_harad_morgoth",
        "sort_order": 10,
        "tier": "story",
        "name_de": "Korsaren von Umbar, Morgoth, Harad & Die Wölfe von Mordor",
        "name_en": "Corsairs of Umbar, Legacy of Morgoth, Kingdoms of Harad & Wolves of Mordor",
        "level_range": "141-160+",
        "description": "Includes: King's Gondor West / Outer Gondor, Corsairs of Umbar (The Shield Isles, Cape of Umbar, Umbar Baharbêl, Umbar-môkh), Legacy of Morgoth (Ikorbân Valley, A Glorious Hunt, Crown of Hamât), Kingdoms of Harad (Mûr Ghala), Wolves of Mordor (Draugardh, ...And The Verses of Victory) & The Song of Waves and Wind",
    },
    {
        "pack_id": "90_tasks_crafting_misc",
        "sort_order": 90,
        "tier": "auxiliary",
        "name_de": "Aufträge (Tasks), Handwerk, Scharmützel, PvMP, Nachbarn & Sonstiges",
        "name_en": "Tasks, Crafting, Skirmishes, PvMP, Neighbours & Miscellaneous",
        "level_range": "1-160",
        "description": "Includes: Task Boards, Crafting Guilds & Events (incl. Draugardh Crafting), The Ettenmoors (PvMP), Skirmishes, Legendary Servers, Neighbours, Reputation, Hobby & Class/Level-Up Quests",
    },
    {
        "pack_id": "91_missions",
        "sort_order": 91,
        "tier": "auxiliary",
        "name_de": "Missionen (Vor dem Schatten bis Draugardh / Wölfe von Mordor)",
        "name_en": "Missions (Before the Shadow through Draugardh / Wolves of Mordor)",
        "level_range": "20-160",
        "description": "Includes all repeatable Missions: Before the Shadow, Wildwood, War of Three Peaks, Azanulbizar, Gundabad, Umbar, Ikorbân Valley, Crown of Hamât, A Glorious Hunt, Mûr Ghala, Draugardh (Wolves of Mordor) & The Further Adventures of Bilbo Baggins",
    },
    {
        "pack_id": "92_festivals",
        "sort_order": 92,
        "tier": "auxiliary",
        "name_de": "Feste & Saisonale Events (Frühling, Mittsommer, Ernte, Frostfels)",
        "name_en": "Festivals & Seasonal Events (Spring, Midsummer, Harvest, Yule)",
        "level_range": "1-160",
        "description": "Includes: Spring Festival, Farmers Faire, Midsummer, Harvestmath, Yule Festival (Frostbluff), Anniversary Event, Hobnanigans & Bounder's Bounty",
    },
]

# Explicit QuestCategory ID -> pack_id overrides for total precision
CATEGORY_TO_PACK: dict[int, str] = {}

def _bind(pack_id: str, cat_ids: list[int]):
    for cid in cat_ids:
        CATEGORY_TO_PACK[cid] = pack_id

# 91_missions
_bind("91_missions", [350, 354, 361, 364, 365, 370, 397, 435, 449, 469, 470, 477, 487])

# 92_festivals
_bind("92_festivals", [55, 59, 65, 100, 114, 195, 198, 289, 296, 347, 353, 468])

# 90_tasks_crafting_misc (Tasks, Level Up, Crafting, Ettenmoors PvMP, Skirmish, Delving, Neighbours, Legendary Servers)
_bind("90_tasks_crafting_misc", [
    112, 15, 25, 60, 62, 69, 102, 312, 396,
    2, 9, 10, 20, 23, 26, 27, 42, 412,
    88, 89, 90, 91, 92, 93, 94, 340, 446, 460, 461, 492,
    306, 307, 308, 309, 310, 313, 324, 325,
    490, 491,
])

# 01_eriador_soa
_bind("01_eriador_soa", [
    1, 3, 4, 5, 6, 7, 8, 11, 13, 14, 17, 18, 19, 22, 28, 29, 31, 32, 33, 34, 35, 37, 38,
    39, 40, 41, 43, 44, 45, 46, 47, 48, 49, 50, 51, 53, 54, 56, 57, 58, 61, 63, 64, 70,
    71, 78, 79, 81, 83, 85, 116, 152, 214, 219, 278, 334, 359,
    # Newer Eriador low/mid regions (Before the Shadow, Wildwood, Yondershire, Angle)
    360, 362, 363, 382, 383, 385, 386, 388, 389, 390, 391, 392, 393, 394, 395, 406, 420,
])

# 02_moria_lothlorien
_bind("02_moria_lothlorien", [
    52, 72, 73, 74, 75, 76, 77, 82, 84, 87, 98, 99, 103, 106, 107,
    120, 121, 122, 123, 124, 125, 126, 127, 128, 129,
])

# 03_mirkwood_enedwaith
_bind("03_mirkwood_enedwaith", [101, 104, 105, 108, 109, 110, 111, 115])

# 04_isengard_great_river
_bind("04_isengard_great_river", [
    113, 117, 118, 130, 131, 132, 133, 134, 135, 136, 137, 138, 139, 140,
    141, 142, 143, 144, 145, 146, 147, 148, 150,
])

# 05_rohan_helms_deep
_bind("05_rohan_helms_deep", [
    153, 154, 155, 156, 157, 158, 159, 168, 169, 170, 171, 172, 175, 176, 177, 178,
    179, 180, 181, 182, 183, 185, 186, 187, 188, 189, 190, 191, 192, 193, 194, 196,
    197, 199, 200, 201, 344, 345,
])

# 06_gondor
_bind("06_gondor", [
    202, 203, 204, 205, 206, 207, 208, 209, 210, 211, 212, 213, 215, 216, 217, 218,
    220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 232, 233, 234, 235, 236, 237,
    241, 242, 243, 245, 246, 247, 248, 251, 252, 254, 257, 258, 259, 264, 265, 266,
    267, 268, 269, 277,
])

# 07_mordor_northern_kingdoms
_bind("07_mordor_northern_kingdoms", [
    149, 260, 261, 262, 263, 270, 271, 272, 274, 275, 276, 279, 280, 281, 282, 283,
    284, 285, 286, 287, 288,
    290, 291, 292, 293, 294, 295, 297, 298, 300, 301, 302, 303, 304, 305, 311,
    315, 316, 317, 318, 319, 320, 321, 322, 323, 348,
])

# 08_minas_morgul_three_peaks
_bind("08_minas_morgul_three_peaks", [
    326, 327, 328, 329, 330, 331, 332, 333, 335, 336, 337, 338, 339,
    341, 342, 343, 349, 351, 352, 355, 356, 357, 358, 366, 367, 368, 369,
])

# 09_gundabad_kings_gondor
_bind("09_gundabad_kings_gondor", [
    346, 371, 372, 373, 374, 375, 376, 377, 378, 379, 380, 381, 384,
    400, 401, 402, 403, 404, 405,
    408, 410, 411,
])

# 10_umbar_harad_morgoth
_bind("10_umbar_harad_morgoth", [
    407, 413, 414, 415, 416, 417, 418, 419,
    425, 426, 429, 431, 433, 434, 437, 438, 439, 440, 441, 442, 443, 444, 445, 447, 448,
    450, 451, 452, 453, 454, 465, 466, 467,
    471, 472, 474, 475, 476, 478, 479, 480, 481, 482, 483, 484, 485, 488, 489,
])


def _clean_label(text: str | None) -> str:
    return text.replace(r"\q", '"').strip() if text else ""


def read_metadata_xml(path: Path) -> ET.Element:
    """Check the file type and required fields before using or caching metadata."""
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise ValueError(f"Invalid XML in {path.name}: {exc}") from exc

    if path.stem.startswith("labels_"):
        locale = path.stem.split("_")[1]
        if root.tag != "labels" or root.get("locale") != locale or not any(
            el.get("key") and _clean_label(el.get("value")) for el in root.iterfind("label")
        ):
            raise ValueError(f"Missing or invalid {locale} translations in {path.name}")
        return root

    if path.stem in ("QuestCategory", "QuestScope"):
        if root.tag != "enum" or root.get("name") != path.stem:
            raise ValueError(f"Expected {path.stem} in {path.name}")
        tag, fields = "entry", ("code",)
    else:
        if root.tag != path.stem:
            raise ValueError(f"Unexpected root element in {path.name}")
        tag, fields = {
            "geoAreas": ("region", ("id", "code")),
            "webStoreItems": ("webStoreItem", ("id",)),
            "dungeons": ("dungeon", ("id",)),
        }[path.stem]
    rows = root.findall(tag)
    if not rows or any(
        not _clean_label(row.get("name")) or not all(row.get(key, "").isdecimal() for key in fields)
        for row in rows
    ):
        raise ValueError(f"Missing or invalid {tag} data in {path.name}")
    return root


def _optional_labels(path: Path) -> dict[str, str]:
    try:
        root = read_metadata_xml(path)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logging.warning("Ignoring optional translations in %s: %s", path.name, exc)
        return {}
    return {el.get("key"): _clean_label(el.get("value")) for el in root.iterfind("label") if el.get("key")}


def load_lotro_metadata(meta_dir: Path) -> dict:
    """Require the base catalogues. Missing translations fall back per entry."""
    categories = read_metadata_xml(meta_dir / "QuestCategory.xml")
    areas = read_metadata_xml(meta_dir / "geoAreas.xml")
    store = read_metadata_xml(meta_dir / "webStoreItems.xml")
    languages = ("en", "de", "fr", "es")
    cat_labels = {
        lang: _optional_labels(meta_dir / f"labels_{lang}_enum-QuestCategory.xml")
        for lang in languages
    }
    geo_labels = {
        lang: _optional_labels(meta_dir / f"labels_{lang}_geoAreas.xml")
        for lang in languages
    }

    def localized(labels, key, fallback):
        english = labels["en"].get(key) or fallback
        return {lang: labels[lang].get(key) or english for lang in languages}

    return {
        "categories": {
            int(el.attrib["code"]): localized(cat_labels, el.attrib["name"], f"Category {el.attrib['code']}")
            for el in categories.iterfind("entry")
        },
        "regions": {
            int(el.attrib["code"]): localized(geo_labels, el.attrib["id"], _clean_label(el.get("name")))
            for el in areas.iterfind("region")
        },
        "webstore": {
            int(el.attrib["id"]): _clean_label(el.get("name"))
            for el in store.iterfind("webStoreItem")
        },
    }


def classify_quest_pack(
    category_id: int | None,
    cat_name_en: str = "",
    level: int | None = None,
    region_id: int | None = None,
    web_store_name: str = "",
) -> str:
    """Assigns a quest cleanly to one of the PACK_DEFINITIONS pack_ids."""
    if category_id is not None and category_id in CATEGORY_TO_PACK:
        return CATEGORY_TO_PACK[category_id]

    cname = (cat_name_en or "").lower()
    wname = (web_store_name or "").lower()

    # Keyword heuristics for newly added future LotroCompanion categories
    if cname.startswith("mission"):
        return "91_missions"
    if any(k in cname for k in ("festival", "midsummer", "anniversary", "frostbluff", "farmers faire", "hobnanigans")):
        return "92_festivals"
    if cname.startswith(("task", "craft", "legendary ", "skirmish")) or cname in ("reputation", "neighbour", "neighbours", "delving"):
        return "90_tasks_crafting_misc"

    if any(k in wname for k in ("harad", "morgoth", "umbar", "wolves of mordor", "verses of victory", "hamât", "glorious hunt")):
        return "10_umbar_harad_morgoth"
    if any(k in wname for k in ("gundabad", "carn dûm", "gondor renewed")):
        return "09_gundabad_kings_gondor"
    if any(k in wname for k in ("morgul", "mordor besieged", "three peaks", "elderslade", "azanulbizar", "wilderland")):
        return "08_minas_morgul_three_peaks"
    if any(k in wname for k in ("gorgoroth", "black book", "mirkwood", "dwarf-holds", "vales of anduin")):
        return "07_mordor_northern_kingdoms"
    if any(k in wname for k in ("gondor", "anórien", "wastes", "mountains of shadow")):
        return "06_gondor"

    # Level / Region fallback for completely new landscape categories
    lv = level if (level is not None and level > 0) else 0
    if lv >= 142 or region_id in (5, 6):
        return "10_umbar_harad_morgoth"
    if lv >= 131:
        return "09_gundabad_kings_gondor"
    if lv >= 121:
        return "08_minas_morgul_three_peaks"
    if lv >= 106:
        return "07_mordor_northern_kingdoms"
    if lv >= 96 or region_id in (3, 4):
        return "06_gondor"
    if lv >= 76:
        return "05_rohan_helms_deep"
    if lv >= 66:
        return "04_isengard_great_river"
    if lv >= 61:
        return "03_mirkwood_enedwaith"
    if lv >= 51:
        return "02_moria_lothlorien"
    return "01_eriador_soa"
