# LOTRO-TTS (The Lord of the Rings Online - Text-to-Speech)

A modern, local, and fully offline Text-to-Speech (TTS) system for **The Lord of the Rings Online** (*LOTRO*).

LOTRO-TTS breathes life into quest dialogues and instance scenarios using authentic voice models tailored to each NPC's race, lineage, and gender (Elves, Dwarves, Hobbits, Men, Orcs, Ents, etc.) — supporting **English, German, and French** game clients with spoken TTS output in **English, German, French, Spanish, Italian, and Dutch**.

---

## 💡 Motivation & Personal Vision (**not AI written**)

So basically i was bothered by all those quests without voiceover. So i looked up if there is already any tool and ofc i've found LotroToSpeech, Khazad-Voice-TTS and newly Project Questa.
I've looked up their repositories and tested them, it worked, but i wasn't fully satisfied - especially with german language support. Also i wanted to do some technical changes. My first attempt was by forking Khazad-Voice-TTS and tried to modify it to my needs/wishes, but pretty quick i realized that i'd had to change too much. So i started from scratch and took inspiration of the workflows of those projects and adapted them to my project.
In the end i just wanted the program to be completely "portable" (no installation of external Tools, e.g. without Tesseract OCR in Khazad-Voice-TTS, and everything of the tool stays in its Folder, nowhere else) and structured as i wanted it to be with support primarily for german language. Also i used sound files from the game for the voices. Most are already good, but some are need to be changed or added. Thats a WIP. Thanks for reading.

WIP:
- Performance (specifically delay between pressed button and TTS is playing, e.g. OCR on 4k)
- More unique voices

---
**below is written/documented with AI.... ain't no way i'm writing that whole Thing lol**

## 🌟 Key Features

- **100% Local & Portable**: No cloud subscriptions, no external APIs, and no telemetry. All inference runs directly on your local hardware inside the project folder.
- **All-in-One Cross-Platform GUI (`LOTRO-TTS.exe` / `LOTRO-TTS`)**:
  - Native, modern dark-themed GUI built with **Avalonia UI (.NET 10 LTS)** — available as a single-file, self-contained executable on both **Windows** and **Linux**.
  - One-click first-time setup (installs PyTorch with CUDA 12.6/13.0, ROCm, or CPU, OmniVoice, RapidOCR, portable `ffmpeg`, and dependencies into the embedded Python environment).
  - Automatically installs the in-game Lua plugin (`Plugins\TTS`) into your `The Lord of the Rings Online` user documents folder (supporting Windows Registry, Steam Proton, Lutris, and custom wine prefixes).
  - Automatically builds the local SQLite database (`data/lotro.db`) and pre-warms OCR and TTS GPU kernels on startup.
  - **Integrated Auto-Updater**: Checks for updates on startup, supports one-click automated updates with rollback backups, and includes an optional toggle for **Pre-Releases / Beta Versions**.
- **Multilingual Support (`DE` / `EN` / `FR` / `ES` / `IT` / `NL`)**:
  - **Game Client Languages (OCR & Quest DB)**: **German (`DE`)**, **English (`EN`)**, and **French (`FR`)**.
  - **Spoken TTS Output Languages**: Native LOTRO voice libraries for **German (`DE`)**, **English (`EN`)**, and **French (`FR`)**, plus cross-lingual zero-shot voice cloning for **Spanish (`ES`)** (native database quest texts) and **Italian (`IT`)** / **Dutch (`NL`)** (local MarianMT translation).
- **190 Quest-Verified Authentic Voice Actors per Language (`570` Audio Profiles)**:
  - Extracted, transcribed, and verified 1:1 against the LOTRO Quest Database using neural speaker verification (`WavLM-SV`).
  - Covers `man_male` (50), `man_female` (39), `dwarf_male` (32), `elf_male` (21), `elf_female` (11), `hobbit_male` (9), `hobbit_female` (9), `dead` (6), `orc` (6), `dwarf_female` (5), `ent` (1), and `troll` (1).
  - Over **2,000 named Quest NPCs** (e.g. *Galadriel*, *Gandalf*, *Aragorn*, *Glóin*, *Treebeard*, *Gothmog*, *The Witch-king of Angmar*) are directly linked to their authentic voice actor, while all remaining **18,000+ NPCs** receive a deterministic voice matching their race and gender.
- **Custom NPC Overrides (`src/npc/npc_races_custom.json`)**:
  - Easily define or override race, gender, and specific voice profiles for any NPC by name or ID.
  - Custom overrides take precedence during database generation and are preserved across updates.
- **Narrator Mode & Audio Controls**:
  - Optional global **Narrator Mode** to read all quest dialogues in a chosen storytelling voice.
  - Configurable in-game stop hotkey (default: `Pause`) and master volume slider.
- **Intelligent Quest & Instance Window Detection**:
  - **Direct DWM Window Surface Capture**: Captures the LOTRO client frame directly on demand (even if other windows overlap the game, with zero idle CPU/GPU overhead).
  - **Standard Quests**: Reads the quest title via GPU-accelerated `RapidOCR` and retrieves the **complete, un-truncated original text** from `data/lotro.db` (even if parts are hidden behind in-game scrollbars).
  - **Instances & Dynamic Scenarios**: Reads the dialogue text directly from the screen when no static quest entry exists.
- **Engineered for Speed & Natural Speech**:
  - **Calibrated Speech Cadence** — Separate synthesis for complete sentences helps preserve repeated opening words. The audio trimmer keeps quiet consonants near the end. When speech runs into the generation limit, the engine can retry once with more time.
  - **Sentence-Level Audio Streaming**: Begins speaking on the very first sentence while synthesizing subsequent sentences concurrently in the background.
  - **Persistent Audio Caching**: Repeated dialogues reuse completed audio files. Replay skips OCR and database lookup.

---

## 🛠️ Requirements & System Compatibility

- **Hardware Acceleration (Pick one)**:
  - **NVIDIA GPU (Recommended)**: GeForce RTX (2000 / 3000 / 4000 / 5000 Series, including Blackwell with CUDA 12.6 / 13.0) or GTX 1600 series.
  - **AMD GPU**: Modern Radeon RX 7000 / 9000 Series (RDNA 3/4) & compatible Ryzen 700M / 800M APUs with ROCm (unsupported iGPUs fall back cleanly to CPU mode).
  - **CPU Mode (Universal Compatibility)**: Highly optimized with multi-threading and AVX2/AVX-512 instructions (runs on any Intel Core, AMD Ryzen, or handhelds like Steam Deck).
- **Operating Systems**:
  - **Windows 10 / 11 (64-bit)**
  - **Linux (64-bit / SteamOS / Steam Deck)**: Compatible with Proton, Lutris, and native Wine prefixes. Recommended packages: `libportaudio2` / `portaudio` (for audio output), `pipewire-pulse` / `pulseaudio-utils` (`pactl` for process volume control & `pw-cat`/`paplay`), and `wmctrl` or `xdotool` (for window detection).
    - **Build prerequisites for the first-time setup**: a C compiler (`gcc` or `clang`) and the kernel headers (`kernel-headers` on Fedora, `linux-libc-dev` on Debian/Ubuntu, `linux-api-headers` on Arch/SteamOS). The setup compiles `evdev` (used for the global hotkeys and the mouse trigger) from source.
    - **Wayland sessions**: X11 screen capture is blocked under Wayland, so LOTRO-TTS captures the game with `spectacle` (KDE Plasma), `grim` (Sway, Hyprland and other wlroots compositors) or the desktop's screenshot portal (`xdg-desktop-portal`, e.g. GNOME), whichever is available. Some desktops ask once for permission to take screenshots. X11 sessions need nothing extra.
    - **LOTRO documents folder (Steam/Proton)**: the game writes `Script.log` and loads plugins from the Proton prefix (e.g. `~/.steam/steam/steamapps/compatdata/212500/pfx/drive_c/users/steamuser/Documents/The Lord of the Rings Online`), not from `~/Documents`. LOTRO-TTS detects it automatically; for an unusual location, pass it to the service with `--docs-dir` (see [CLI Arguments](#cli-arguments-for-scriptslotro_servicepy)).
- **The Lord of the Rings Online**: Standard game installation (English, German, or French game client).

---

## 🚀 Getting Started

Simply launch the single-file GUI executable for your platform:
* **Windows**: Double-click **`LOTRO-TTS.exe`** in the root folder.
* **Linux**: Run **`./LOTRO-TTS`** in terminal or double-click it in your desktop file manager.

### First-Time Setup (Automated via GUI)
1. Launch **`LOTRO-TTS.exe`** (Windows) or **`./LOTRO-TTS`** (Linux).
2. Select your **Game Client Language** (`DE`, `EN`, `FR`) and your desired **Spoken TTS Voice Language** (`DE`, `EN`, `FR`, `ES`, `IT`, `NL`).
3. Click **`▶ START LOTRO-TTS`** (or **`⚙ Setup TTS (GPU/CPU)`**):
   - **Step 1 (LOTRO Lua Plugin)**: If not yet installed, LOTRO-TTS automatically copies the Lua plugin into your LOTRO `Plugins/TTS` folder.
   - **Step 2 (TTS Environment)**: Prompts you to choose your compute backend (**NVIDIA GPU**, **AMD GPU**, or **CPU Mode**), and installs PyTorch, OmniVoice, sounddevice, and RapidOCR into `python/win64` (Windows) or `python/linux64` (Linux).
   - **Step 3 (Quest Database)**: Automatically generates `data/lotro.db` (including a searchable index of dialogue openings) and starts the background service!

*In-Game Tip: Enable the plugin in LOTRO via the **Plugin Manager** at character selection or load it via chat (command depends on your LOTRO client language):*
- **EN:** `/plugins load TTS` *(refresh if installed while running: `/plugins refresh`)*
- **DE:** `/zusatzmodule laden TTS` *(refresh: `/zusatzmodule aktualisieren`)*
- **FR:** `/extensions charger TTS` *(refresh: `/extensions rafraîchir`)*

---

## 🎮 In-Game Controls: Starting & Stopping Dialogue

While `LOTRO-TTS.exe` is running in the background, you have full control over starting and stopping speech:

### Starting Dialogue (Trigger)
1. **In-Game Plugin Button ("Read aloud" / "Vorlesen") — *(Recommended Primary Method)***:
   - Targeting an NPC reveals the in-game button **"Read aloud"** (or **"Vorlesen"** in German).
   - Clicking the button writes `TTS|<LANG>|<NPC_NAME>` to `Script.log`, passing the currently targeted NPC directly to LOTRO-TTS so the **exact matching NPC voice** (1:1 character voice or race/gender profile) is selected.
   - Hold `Ctrl` to drag and reposition the button anywhere on your screen.
2. **Middle Mouse Button (Mouse 3) — *(Quick Shortcut)***:
   - Whenever a quest or instance dialogue window is open on screen, press your **Middle Mouse Button (Mouse 3)** to scan and read it aloud.
   - For standard quests in `lotro.db`, LOTRO-TTS automatically resolves the quest's associated NPC from the database; for dynamic instance texts or objects without an NPC, it uses the last logged target or the default narrator voice (`man_male_1`).

### Stopping, Replaying & Queueing Dialogue
- **Instant Stop (`Pause / Break` Key)**: Dedicated global stop hotkey (configurable via `"stop_hotkey"` in `config.json` or `--stop-hotkey`) that halts active playback and clears any queued dialogues immediately.
- **Middle Mouse Button (Mouse 3)**: In default interrupt mode, acts as an intelligent toggle (clicking Mouse 3 while speaking halts playback). When **Queue Mode** is enabled, Mouse 3 captures and queues the newly opened dialogue without cutting off active playback.
- **Replay Last (`Scroll Lock` / `Replay Last` Button)**: Replays the last spoken dialogue directly from cache without re-scanning (configurable via `"replay_hotkey"` in `config.json` or `--replay-hotkey`).
- **Skip / Next (`End` Key / `Skip / Next` Button)**: In **Queue Mode**, skips the currently playing dialogue and immediately starts the next queued quest (configurable via `"skip_hotkey"` in `config.json` or `--skip-hotkey`).
- **Queue Mode (Optional)**: When enabled in the dashboard, triggered quests are played sequentially one after another instead of interrupting, even if you close the quest window immediately after triggering.
- **Audio Ducking (Optional)**: Automatically lowers LOTRO's game audio to your chosen percentage while TTS speaks, and restores the original volume afterward.

---

### Performance and updates

The GUI rebuilds older quest databases for schema v3 on service start. The generator builds and checks a temporary database alongside the current file before replacing it. Keep enough free space for both files during the rebuild.

If a quest title is unreadable, LOTRO-TTS also looks up phrases from the dialogue and verifies the match against the original text. This search tolerates missing accents and player names. A verified match uses the full database text and its NPC. The service logs a warning when only screen text is available.

A repeated scan checks the title and first lines in the previous dialog location. If the match is uncertain, it checks the larger dialog or the full screen. A title in the quest tracker alone cannot confirm a cached dialog. GPU profiles encode diagnostic previews in the background. CPU-only mode finishes the reduced preview before inference.

The console shows the OCR and lookup time. With the persistent audio stream, the service also logs the interval from trigger handling to the first output block. This includes queue waiting time and excludes device latency. Volume changes apply during playback. Speed and paragraph pause changes apply to the next dialogue.

## 🗣️ Pronunciation Dictionary

LOTRO-TTS includes a customizable pronunciation dictionary (`data/pronunciation.json`) applied right before TTS synthesis (without changing `lotro.db` or OCR matching) so Middle-earth names like *Círdan*, *Celebrimbor*, *Cirith Ungol*, *Khazad-dûm*, or abbreviations are spoken cleanly.

* **Custom Overrides**: Add your own word replacements to **`data/pronunciation_custom.json`** under `"common"` or a language key (`"de"`, `"en"`, `"fr"`, `"es"`, `"it"`, `"nl"`).
* **Hot-Reload & Safe Across Updates**: Changes apply immediately on the next spoken line, and `data/pronunciation_custom.json` is preserved automatically across updates.

---

## 🎭 Custom NPC Overrides (Race, Gender & Voice Assignment)

Encountered an NPC whose race or gender in the base lore data is missing or incorrect? Want to assign a specific favorite voice actor to a particular quest giver?

You can easily override or define metadata for any NPC by editing **`src/npc/npc_races_custom.json`**:

```json
{
  "Peony Grubb": {
    "race": "Hobbit",
    "gender": "Female"
  },
  "1879049636": {
    "race": "Hobbit",
    "gender": "Female",
    "voice_id": "hobbit_female_9"
  }
}
```

* **Match by Name or ID**: Use either the NPC's English or localized in-game name (e.g. `"Peony Grubb"`) or their numeric NPC ID (e.g. `"1879049636"`).
* **Supported Fields**:
  * `"race"`: `Man`, `Elf`, `Dwarf`, `Hobbit`, `Orc`, `Ent`, `Troll`, `Dead`, etc.
  * `"gender"`: `Male` or `Female`.
  * `"voice_id"`: (Optional) Directly assign any specific voice profile ID from `data/voices/` (e.g. `hobbit_female_9`, `man_male_1`, `elf_female_3`).
* **Applying Changes**: Click **`Build Quest DB`** in the GUI (or run `scripts/generate_db.py`). The generator immediately applies your custom definitions when compiling `data/lotro.db`.
* **Safe Across Updates**: `src/npc/npc_races_custom.json` is user-managed and will never be overwritten or erased when updating LOTRO-TTS.

---

## ⚙️ How It Works Under the Hood

```
[LOTRO-TTS.exe GUI] ─────────────────────────────┐
  (One-Click Setup, DB Builder & Service Host)   │
                                                 ▼
[In-Game Button / Mouse 3] ───────────> [LOTRO-TTS Pipeline Service]
                                                 │
                                                 ├── 1. Direct Window Capture & CUDA OCR (RapidOCR)
                                                 │      - Captures LOTRO DWM surface (DPI & 4K aware).
                                                 │      - Check cached title, dialog controls and opening lines.
                                                 │
                                                 ├── 2. Text & Speaker Resolution (SQLite: data/lotro.db)
                                                 │      - Quests: Full un-truncated text in DE / EN / FR / ES.
                                                 │      - Instances: Direct OCR text extraction.
                                                 │      - NPC: Maps 2,001 verified Quest NPCs to their 1:1
                                                 │        voice actor & 16,000+ NPCs by race/gender pool.
                                                 │
                                                 ├── 3. Audio Cache Check
                                                 │      - Previously generated line? -> Play cached audio.
                                                 │
                                                 └── 4. Zero-Shot Speech Synthesis (OmniVoice)
                                                        - Calibrated duration & intact word-final syllables.
                                                        - Sentence 1 plays immediately while next sentences
                                                          synthesize concurrently in the background.
```

---

## 🔧 Advanced CLI & Batch Scripts (`scripts/bat/`)

In addition to the GUI launchers (`LOTRO-TTS.exe` on Windows and `LOTRO-TTS` on Linux), standalone scripts and CLI entrypoints are available for Windows (`scripts/bat/`) and Linux (`scripts/sh/`):

### Windows Batch Scripts (`scripts/bat/`)

| Script | Description |
| :--- | :--- |
| `scripts\bat\start_lotro_tts.bat` | Starts `scripts/lotro_service.py` directly in a console window. |
| `scripts\bat\setup_tts.bat` | Runs the interactive Python/CUDA environment installer (`scripts/setup_tts.py`). |
| `scripts\bat\run_generate_db.bat` | Builds `data/lotro.db` from local XML files in `src/` (`scripts/generate_db.py`). |
| `scripts\bat\run_update_sources.bat` | Downloads the latest XML data from LotroCompanion and rebuilds `data/lotro.db`. |
| `scripts\bat\test_speech.bat` | Generates sample `.wav` files in `audio_samples/` to verify voice cloning. |
| `scripts\bat\build_gui.bat` | Compiles the cross-platform Avalonia GUI executable for Windows (`LOTRO-TTS.exe`). |

### Linux Shell Scripts (`scripts/sh/`)

| Script | Description |
| :--- | :--- |
| `scripts/sh/setup_tts.sh` | Auto-downloads standalone portable Python 3.13 into `python/linux64` & installs PyTorch/OmniVoice. |
| `scripts/sh/start_lotro_tts.sh` | Starts `scripts/lotro_service.py` directly in a console window. |
| `scripts/sh/run_generate_db.sh` | Builds `data/lotro.db` on Linux (`scripts/generate_db.py`). |
| `scripts/sh/run_update_sources.sh` | Downloads the latest XML data from LotroCompanion and rebuilds database on Linux. |
| `scripts/sh/run_scrape_races.sh` | Scrapes missing NPC race metadata from lotro-wiki.com on Linux. |
| `scripts/sh/test_speech.sh` | Generates sample `.wav` files in `audio_samples/` to verify voice cloning. |
| `scripts/sh/build_gui.sh` | Compiles the cross-platform Avalonia GUI executable for Linux (`LOTRO-TTS`). |

### CLI Arguments for `scripts/lotro_service.py`

```cmd
python\win64\python.exe scripts\lotro_service.py [OPTIONS]
```

| Option | Default | Description |
| :--- | :--- | :--- |
| `--client-lang` | `config.json` | LOTRO game client language for OCR: `de`, `en`, or `fr`. |
| `--tts-lang` | `config.json` | Spoken TTS voice output language: `de`, `en`, `fr`, `es`, `it`, or `nl`. |
| `--mode` | `auto` | Compute mode: `auto` (auto-detects GPU), `cuda`, or `cpu`. |
| `--docs-dir` | *Auto* | Path to LOTRO user documents directory (auto-detected via Registry / Steam / Wine). |
| `--no-mouse` | *disabled* | Disables the global middle mouse button trigger (in-game button only). |
| `--narrator-mode` | *disabled* | Replaces NPC race/gender voices with a single unified narrator voice. |
| `--narrator-voice` | `man_male_1` | Voice ID from `data/voices` to use when Narrator Mode is active. |
| `--stop-hotkey` | `pause` | Global hotkey to force-stop active dialogue playback (`Mouse 3` also cancels when Queue Mode is off). |
| `--replay-hotkey` | `scroll_lock` | Global hotkey to replay the last dialogue (`none` to disable). |
| `--skip-hotkey` | `end` | Global hotkey to skip the active dialogue in Queue Mode (`none` to disable). |
| `--queue-mode` | *disabled* | Queue triggered dialogues sequentially instead of interrupting. |
| `--volume` | `100` | TTS speech playback volume percentage (`0`-`100`). |
| `--config` | *disabled* | Forces interactive language configuration in console mode. |

---

## 📁 Repository Structure

```
LOTRO-TTS/
├── LOTRO-TTS.exe             # All-in-One GUI Launcher (Windows standalone binary)
├── LOTRO-TTS                 # All-in-One GUI Launcher (Linux standalone binary)
├── README.md                 # Project documentation
├── data/
│   ├── lotro.db              # Generated SQLite quest database
│   ├── pronunciation.json    # Built-in Middle-earth pronunciation rules (+ pronunciation_custom.json)
│   └── voices/               # 190 Quest-Verified Voice Profiles per language (570 .ogg files)
│       ├── de/               # German reference audio profiles & voice_index.json
│       ├── en/               # English reference audio profiles & voice_index.json
│       └── fr/               # French reference audio profiles & voice_index.json
├── python/
│   ├── win64/                # Embedded portable Python 3.13 runtime (Windows)
│   └── linux64/              # Standalone portable Python 3.13 runtime (Linux)
├── scripts/
│   ├── lotro_service.py      # Core service (log watcher, DWM/X11 window capture, pipeline)
│   ├── screen_reader.py      # Screen reader, CUDA RapidOCR & window geometry cache
│   ├── tts_speaker.py        # OmniVoice Zero-Shot engine, sounddevice playback & streaming
│   ├── translator.py         # Local MarianMT neural translator (for Italian 'it' and Dutch 'nl')
│   ├── generate_db.py        # SQLite database generator (auto-downloads missing sources)
│   ├── assign_voices.py      # Deterministic & 1:1 verified NPC voice assignment
│   ├── update_sources.py     # Updater for LotroCompanion NPC/Quest XMLs
│   ├── scrape_npc_races.py   # Race metadata scraper for lotro-wiki.com
│   ├── setup_tts.py          # Automated PyTorch/CUDA & OmniVoice installer (Win & Linux)
│   ├── bat/                  # Windows CLI batch scripts (incl. build_gui.bat)
│   └── sh/                   # Linux CLI shell scripts (incl. build_gui.sh)
└── src/
    ├── LotroTtsGui/          # Cross-Platform Avalonia UI .NET 10 LTS source project
    ├── npc/                  # Extracted LOTRO NPC XMLs, cached races & npc_races_custom.json
    ├── quests/               # Extracted LOTRO Quest XMLs (auto-fetched on first run if missing)
    └── plugins/TTS/          # Lua Plugin for the LOTRO client (in-game UI button)
```

---

## 🙏 Credits & Acknowledgments

- **Idea & Inspiration**: Inspired by the concepts and community efforts of [Khazad-Voice-TTS](https://github.com/Khazad-Voice-TTS), *LOTROToSpeech*, and *Project Questa*.
- **Game Data & Quest Database**: Powered by data and lore extractions from the incredible [LotroCompanion lotro-data](https://github.com/LotroCompanion/lotro-data) repository.
- **Voice Profiles**: Curated and verified using authentic in-game audio assets from *The Lord of the Rings Online* to capture the genuine atmosphere of Middle-earth.
