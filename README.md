# LOTRO-TTS (The Lord of the Rings Online - Text-to-Speech)

LOTRO-TTS reads quests and instance dialogue aloud in **The Lord of the Rings Online**. Choose a single narrator or give NPCs distinct voices based on recordings from the game.

> **Moving from a pre-release to v2.0 requires a one-time clean install.** Close LOTRO-TTS, [download the v2.0 ZIP for your operating system](https://github.com/ElianMoirtide/LOTRO-TTS/releases/tag/v2.0), extract it into a new, empty folder and run [first-time setup](#first-time-setup) again. Skip the in-app updater for this upgrade. Keep your previous folder until the new installation works. You can use the built-in updater again for later versions.

The app supports **English, German and French** game clients, plus **Spanish** through [LOTRO en Español](https://lotroenespanol.com/). Depending on your setup, you can listen in those languages or in **Italian or Dutch**. Setup and initial model downloads require internet access.

[Hardware and download sizes](#hardware-and-download-sizes) · [First-time setup](#first-time-setup) · [In-game controls](#in-game-controls)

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

- **Local playback**: No cloud subscription is required. All speech synthesis runs locally on your hardware.
- **Windows and Linux.** The desktop app sets up speech and screen reading, installs the in-game plugin and builds the quest database. It checks for updates on startup and lets you opt into pre-releases.
- **Full quest text.** The app checks the quest title, visible dialogue and selected NPC. If several entries match, it can still read the full text when they all agree. Otherwise it reads only the visible lines. Select the quest giver and try again if the dialogue is cut off.
- **Speaker selection.** If the speaker is unclear, the app uses an NPC voice only when every matching entry shares that voice. Otherwise the narrator reads the dialogue.
- **NPC voices.** Voice cloning uses 569 verified voice profiles across German, English and French. Over 2,000 named NPCs have a matching in-game voice. Other NPCs get a consistent voice based on race and gender. You can [customize individual NPCs](#custom-npc-overrides) or choose a single voice in **Narrator Mode**.
- **Language options.** Read quests from the English, German, French or community-translated Spanish client. Choose the spoken language separately. Italian and Dutch use local translation where supported.
- **Playback controls.** Adjust volume, reading speed and paragraph pauses. Queue dialogues, replay the last one or lower the game volume while someone is speaking.
- **Streaming and replay.** Playback can start while the app generates later sentences. Completed dialogues are saved locally for reuse. You can also generate a zone's dialogue in advance. Replay skips the screen scan and quest lookup.

---

## Hardware and download sizes

You need **64-bit Windows 10/11 or x86-64 Linux**, audio output and a supported LOTRO client. If you have an older PC without a dedicated graphics card, start with the **CPU narrator**. Cloning voices on an older CPU can take minutes per sentence.

Use this table to choose **TTS Engine** during setup. These are **planning estimates** for a fresh installation including first use. They exclude the release archive, LOTRO, optional translations and generated audio.

| Engine | Voice options | Suggested hardware alongside LOTRO | Download | Free disk space |
| --- | --- | --- | ---: | ---: |
| Piper | CPU narrator (DE, EN, FR, ES) | Quad-core CPU, 8 GB RAM, no dedicated GPU needed | 0.2–0.4 GB | 2 GB |
| Qwen3 0.6B | Voice cloning | CUDA or Vulkan GPU, 4 GB VRAM, 16 GB RAM | 2–4 GB | 8 GB |
| Qwen3 1.7B | Voice cloning | CUDA or Vulkan GPU, 6 GB VRAM, 16 GB RAM | 3–5 GB | 9 GB |
| OmniVoice | Voice cloning | CUDA or compatible ROCm GPU, 8 GB VRAM, 16 GB RAM | 3–10 GB | 20 GB |

- **NVIDIA GPU (recommended for voice cloning).** Setup selects CUDA 12.6 for GeForce GTX 1600 and RTX 2000 / 3000 / 4000 series cards, and CUDA 13.0 for RTX 5000 series cards (Blackwell).
- **AMD GPU.** ROCm support depends on the exact GPU, driver and operating system. Check compatibility for Radeon RX 7000 / 9000 series cards (RDNA 3/4) and Ryzen 700M / 800M integrated graphics. If ROCm cannot detect the GPU or the startup test fails, speech generation falls back to the CPU. If setup fails, select **CPU Mode**.

When using GPU acceleration, LOTRO and the speech engine share video memory. Performance depends on your hardware, drivers and game settings. No minimum CPU generation has been verified for smooth in-game playback.

### Storage and removal

- **Application folder.** Removing this folder deletes the bundled runtime, locally stored models, quest database, settings and generated audio. Back up any custom files you want to keep.
- **Game plugin.** To remove the in-game button, delete the `Plugins/TTS` folder inside your LOTRO documents folder.
- **Shared caches.** Some speech and translation models use the shared Hugging Face cache. Setup disables pip's download cache for its own installation and leaves existing files in `%LOCALAPPDATA%\pip\Cache` untouched. Other applications may still use these files.

### Linux requirements

LOTRO-TTS works with Steam/Proton, Lutris and Wine, including on Steam Deck. Setup downloads a portable Python runtime and installs the Python packages for screen reading and the selected speech engine. It checks for several system dependencies and prints installation hints. Use your distribution's package manager if any of the following are missing.

- **First-time setup** needs a C compiler (`gcc` or `clang`) and kernel headers for hotkeys and mouse input. Install `kernel-headers` on Fedora, `linux-libc-dev` on Debian/Ubuntu or `linux-api-headers` on Arch/SteamOS.
- **Audio and window detection** use `libportaudio2` or `portaudio`, `pipewire-pulse` or `pulseaudio-utils`, and `wmctrl` or `xdotool`.
- **Wayland** needs a screenshot tool such as `spectacle` on KDE Plasma, `grim` on compatible desktops, or the desktop screenshot portal (`xdg-desktop-portal`). You may be prompted for permission. X11 needs no additional screenshot tool.
- **Steam/Proton** stores the game log and plugins inside the Proton prefix, typically in `~/.steam/steam/steamapps/compatdata/212500/pfx/drive_c/users/steamuser/Documents/The Lord of the Rings Online`. If automatic detection fails, specify the folder with [`--docs-dir`](#cli-arguments-for-scriptslotro_servicepy).

---

## 🚀 Getting Started

### First-time setup

1. On Windows, double-click `LOTRO-TTS.exe`. On Linux, run `./LOTRO-TTS` from the application folder.
2. Set **Game Client Language** to the language you see in LOTRO. Choose the language you want to hear under **Spoken TTS Voice Language**.
3. Choose a [speech engine](#hardware-and-download-sizes) and click **START LOTRO-TTS**. Review the download and storage estimates before selecting your hardware. Setup installs the plugin, downloads quest and NPC data along with category, region and store metadata, then builds the database. Keep your internet connection active until **Quest Database** shows **Ready**.
4. Enable the plugin in LOTRO's **Plugin Manager** at character selection, or use the chat commands below. If you installed the plugin while the game was running, refresh the plugin list first.

| Game client | Refresh plugin list | Load plugin |
| --- | --- | --- |
| English or LOTRO en Español | `/plugins refresh` | `/plugins load TTS` |
| German | `/zusatzmodule aktualisieren` | `/zusatzmodule laden TTS` |
| French | `/extensions rafraîchir` | `/extensions charger TTS` |

**Playing in Spanish.** Follow the [LOTRO en Español installation guide](https://lotroenespanol.com/download.html) to install the community translation on the English client. Keep the launcher set to English and select **es — Español (LOTRO en Español)** under **Game Client Language** in LOTRO-TTS. The plugin may still say **Read aloud**. To hear Spanish while playing in another language, change only **Spoken TTS Voice Language**.

**Test Voice Output** lets you check speech generation on its own. Try a quest the app hasn't read before to include screen recognition and generation time.

**CPU narrator.** Choose **CPU Mode** during setup. The app downloads one voice for the selected language. To add another, change the spoken language and run **Setup TTS (GPU/CPU)** again. If the spoken language differs from the client language, the narrator uses the localized quest text when available and reads the original text otherwise.

---

## In-game controls

Keep LOTRO-TTS running in the background. Open a quest or instance dialogue and use either trigger.

- **Plugin button.** Target an NPC and click **Read aloud**, **Vorlesen** or **Lire à haute voix**. The plugin passes the target name to the app to help it select the speaker. Hold `Ctrl` and drag the button to move it.
- **Middle mouse button.** Click to read the open dialogue. While speech is playing, click again to stop it. With **Queue Mode** enabled, clicking adds the current dialogue to the queue.

| Default key | Action |
| --- | --- |
| `Pause / Break` | Stop playback and clear the queue. |
| `Scroll Lock` | Replay the last dialogue without scanning the screen again. |
| `End` | Skip to the next dialogue in Queue Mode. |

You can also use **Replay Last** and **Skip / Next** in the app. Change the shortcuts in settings or edit `stop_hotkey`, `replay_hotkey` and `skip_hotkey` in `config.json`.

**Queue Mode** plays captured dialogues in order, even after you close their windows. **Audio Ducking** lowers the game volume during speech and restores it afterwards. Volume changes apply immediately. Reading speed and paragraph pauses apply to the next dialogue.

### Performance and updates

**Screen recognition.** On CPU, the app first looks for a quest window and checks its title and opening lines. Repeat scans start at the last verified window position. If the match is uncertain, the app scans a larger area or the full screen. A title in the quest tracker alone cannot confirm a match.

**Timing.** The console lists screen text recognition (OCR), quest lookup, other scan work and total scan time, including retries. The total excludes screen capture, queue time, translation and speech. A lookup for another language is logged separately. The time from trigger to first audio block includes queue time and excludes audio device latency.

**Windows updates after v2.0.** The updater checks the downloaded version and verifies the installed executable before restarting. If an update fails, check `update.log` in the application folder. The downloaded files remain in `_update_temp` until the next attempt.

**Database updates.** If the setup window opens after an update, choose **Setup / Fix & Start**. The app builds and checks a new copy before replacing the old one. Allow enough disk space for both copies during the rebuild.

**Build Quest DB** reuses local XML files and downloads missing ones. **Update Data & DB** also checks for newer versions. If required data is unavailable or invalid, the app keeps your existing database. If a category or region translation is missing, the app uses an English name or a numeric label.

## 🗣️ Pronunciation Dictionary

To change how the app pronounces names such as *Círdan* or *Khazad-dûm*, add replacements to `data/pronunciation_custom.json`. Use `data/pronunciation.json` as a reference. Put shared rules under `common` or use a language key (`de`, `en`, `fr`, `es`, `it` or `nl`).

The app applies your rules before speech generation and preserves them across updates. They leave the quest text and screen recognition unchanged.

---

## Custom NPC overrides

When using NPC voices, edit `src/npc/npc_races_custom.json` to correct a character's race or gender or assign a particular voice. You can identify a character by English name, localized name or numeric ID.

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

| Field | Accepted values |
| --- | --- |
| `race` | `Man`, `Elf`, `Dwarf`, `Hobbit`, `Orc`, `Ent`, `Troll`, `Dead`, etc. |
| `gender` | `Male` or `Female` |
| `voice_id` | Optional profile ID from `data/voices/`, such as `hobbit_female_9`. |

Click **Build Quest DB** or run `scripts/generate_db.py` to apply changes. Custom entries take precedence over the built-in assignments and survive updates.

---

## How dialogue playback works

1. **Find the dialogue.** The app captures the game window when you request speech. It checks the title, dialogue controls and opening lines.
2. **Look up the text.** The app checks the quest and dialogue stage against `data/lotro.db`. If the title is unclear, it also searches for phrases from the dialogue. A verified match provides the full text and NPC. Otherwise, the app reads the visible text and logs a warning.
3. **Choose the speaker.** In NPC voice mode, the app uses the quest NPC or the last target reported by the plugin. If neither is available, it uses the narrator.
4. **Play the audio.** The app reuses a saved recording when available. For new dialogue, it starts playback as soon as the first audio is ready and generates the rest in the background.

---

## Command-line tools

Run the scripts from the application folder. Each release ZIP includes only the scripts for your platform. Look in `scripts/bat/` on Windows or `scripts/sh/` on Linux.

| Task | Windows | Linux |
| --- | --- | --- |
| Set up speech and screen recognition | `setup_tts.bat` | `setup_tts.sh` |
| Start the background service | `start_lotro_tts.bat` | `start_lotro_tts.sh` |
| Build the quest database and fetch missing XML files | `run_generate_db.bat` | `run_generate_db.sh` |
| Update quest data, NPCs and metadata and rebuild the database | `run_update_sources.bat` | `run_update_sources.sh` |
| Fill in missing NPC details from LOTRO Wiki | `run_scrape_races.bat` | `run_scrape_races.sh` |
| Generate voice cloning samples in `audio_samples/` | `test_speech.bat` | `test_speech.sh` |
| Generate speech for a zone in advance | `run_pregenerate_zone.bat` | No shell wrapper |

### CLI Arguments for `scripts/lotro_service.py`

```cmd
python\win64\python.exe scripts\lotro_service.py [OPTIONS]
```

| Option | Default | Description |
| :--- | :--- | :--- |
| `--client-lang` | `config.json` | Language shown in the game (`de`, `en`, `fr` or `es` for LOTRO en Español). |
| `--tts-lang` | `config.json` | Spoken language (`de`, `en`, `fr`, `es`, `it` or `nl`, depending on the engine). |
| `--tts-engine` | `config.json` | `omnivoice`, `qwen3` or `piper` (CPU only). |
| `--mode` | `auto` | `auto`, `cuda`, `low-gpu`, `vulkan` (Qwen3) or `cpu`. |
| `--docs-dir` | *Auto* | Path to LOTRO user documents directory (auto-detected via Registry / Steam / Wine). |
| `--no-mouse` | *disabled* | Disables the global middle mouse button trigger (in-game button only). |
| `--narrator-mode` | *disabled* | Replaces NPC race/gender voices with a single unified narrator voice. |
| `--narrator-voice` | `man_male_1` | Voice ID from `data/voices` to use when Narrator Mode is active. |
| `--stop-hotkey` | `pause` | Global hotkey to force-stop active dialogue playback (`Mouse 3` also cancels when Queue Mode is off). |
| `--replay-hotkey` | `scroll_lock` | Global hotkey to replay the last dialogue (`none` to disable). |
| `--skip-hotkey` | `end` | Global hotkey to skip the active dialogue in Queue Mode (`none` to disable). |
| `--queue-mode` | *disabled* | Queue triggered dialogues sequentially instead of interrupting. |
| `--volume` | `80` | TTS speech playback volume percentage (`0`-`100`). |
| `--config` | *disabled* | Forces interactive language configuration in console mode. |

---

## 📁 Application folder

The layout below covers both platforms and includes files created during setup. Each ZIP contains one launcher.

```
LOTRO-TTS/
├── LOTRO-TTS.exe             # Windows launcher
├── LOTRO-TTS                 # Linux launcher
├── README.md                 # Project documentation
├── data/
│   ├── lotro.db              # Generated quest database
│   ├── pronunciation.json    # Built-in Middle-earth pronunciation rules (+ pronunciation_custom.json)
│   └── voices/               # 569 reference recordings
│       ├── de/               # 190 German recordings and voice_index.json
│       ├── en/               # 189 English recordings and voice_index.json
│       └── fr/               # 190 French recordings and voice_index.json
├── python/
│   ├── win64/                # Bundled runtime for Windows
│   └── linux64/              # Runtime downloaded during Linux setup
├── scripts/
│   ├── lotro_service.py      # Background service and game window capture
│   ├── screen_reader.py      # Dialogue detection, text recognition and quest lookup
│   ├── tts_speaker.py        # Shared playback, voice selection and streaming
│   ├── translator.py         # Local dialogue translation
│   ├── generate_db.py        # Quest database builder
│   ├── assign_voices.py      # NPC voice assignment
│   ├── update_sources.py     # Downloads quest data, NPCs and metadata
│   ├── scrape_npc_races.py   # Race metadata scraper for lotro-wiki.com
│   ├── setup_tts.py          # Speech and screen recognition setup
│   ├── bat/                  # Windows command-line tools
│   └── sh/                   # Linux command-line tools
└── src/
    ├── meta/                 # Category, region and store XML files downloaded during setup
    ├── npc/                  # Bundled NPC settings and NPC XML files downloaded during setup
    ├── quests/               # Quest XML files downloaded during setup
    └── plugins/TTS/          # Lua Plugin for the LOTRO client (in-game UI button)
```

---

## Building from source

To build the desktop app, clone the [source repository](https://github.com/ElianMoirtide/LOTRO-TTS) and install the .NET 10 SDK. From the repository root, run `scripts\bat\build_gui.bat` on Windows or `bash scripts/sh/build_gui.sh` on Linux. The desktop source code and build scripts are available only in the repository. Release ZIPs include the compiled app.

---

## 🙏 Credits & Acknowledgments

- **Inspiration.** [Khazad-Voice-TTS](https://github.com/Khazad-Voice-TTS), *LOTROToSpeech* and *Project Questa* inspired this project.
- **Game data.** Quest and NPC data come from [LotroCompanion lotro-data](https://github.com/LotroCompanion/lotro-data).
- **Spanish quest translations.** Thanks to the [LOTRO en Español](https://lotroenespanol.com/) community.
- **Voice profiles.** NPC voice profiles use recordings from *The Lord of the Rings Online*.
- **Optional CPU narrator.** [Piper](https://pypi.org/project/piper-tts/1.9.3/) is licensed under GPL-3.0-or-later. The [voice models](https://huggingface.co/rhasspy/piper-voices/tree/b35e8d70c72a6e090b48d2886a80bce91d8a9593) have individual terms. Setup saves the selected voice's model card in `models/piper`.
