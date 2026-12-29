# mộc — Local Music Player & Mini Audio Producer Studio

A lightweight, offline-first macOS desktop music player (**mộc**) paired with an isolated Python **Audio Producer CLI** for downloading, analyzing, editing, time-stretching, stem-separating (Apple Silicon MPS), and mastering local audio tracks.

---

## Architecture

The repository is split into two cleanly decoupled layers:

| Layer | Stack | Purpose |
| :--- | :--- | :--- |
| **mộc Desktop Player** (`src/`, `src-tauri/`) | Tauri 2, Rust (`rodio` + `Symphonia`), React 19, TypeScript, Vite | Native offline music player styled in classic **iTunes Silver** (with system Dark Mode & Always-on-Top Mini Player) reading directly from `file_mp3/`. |
| **Audio Producer Studio** (`scripts/producer/`) | Python 3.11 (`.producer-venv/`), Demucs (`htdemucs` on MPS), Spotify `pedalboard`, `matchering`, `pyloudnorm`, `librosa`, `ffmpeg` (`rubberband`, `alimiter`) | Studio CLI for downloading, technical diagnostics, beat/zero-crossing single edits, sample-locked gapless loops, BPM conversion, and mastering straight into `file_mp3/Downloads/`. |

---

## Key Features

### 1. mộc Local Music Player
- **Zero-idle background footprint:**
  - Scans `file_mp3/` once on startup, on drag-and-drop / file import, or on manual **Refresh (`⌘R`)** — no periodic recursive filesystem polling.
  - Revision-checked catalog updates: skips IPC serialization when the track list is unchanged.
  - **Lazy per-track artwork loading (`track_artwork`):** cover art is never serialized inside the catalog payload; only the currently active track's cover is loaded on demand.
  - **Zero periodic disk writes:** playback position is not written to SQLite every 2 seconds; only user preferences (`volume`, `shuffle`, `repeat`, window mode) are persisted when modified (with `400ms` volume debounce).
  - **Battery-friendly CoreAudio idle sleep:** automatically releases the macOS `OutputStream` after 15 seconds of pause (while retaining in-RAM resume position for the current session) and blocks with `0` thread wakeups/sec when idle.
  - **Event-driven UI (`moc:changed`):** stops React polling completely while paused, updates reactively on hardware media keys / scan completion / track transitions, and memoizes track filtering and table rendering (`useMemo` + `React.memo`).
  - **Smart Discord Rich Presence:** skips IPC probes when paused and backs off exponentially (`5s → 60s`) when Discord is closed.
- **Audio Engine & Formats:** Rust `rodio 0.21.1` + `Symphonia` supporting `MP3`, `FLAC`, `WAV`, `OGG`, `M4A`, `AAC`, `AIFF`, and `MP4` with reliable seeking across long VBR mixes (`65+` minutes).
- **Shortcuts:** `Space` (play/pause), `← / →` (`-15s / +15s`), `⌘O` (open files), `⇧⌘O` (add folder), `⌘R` (refresh library).

### 2. Audio Producer Studio CLI (`./scripts/producer/producer`)
- **Zero-temp-disk MP3 encoding:** streams 32-bit float PCM directly to `ffmpeg` (`libmp3lame` CBR `320 kbps`, `44.1 kHz`, Xing gapless header) while preserving ID3 tags and embedded `APIC` cover art.
- **4x-oversampled True Peak limiting:** pairs Spotify `pedalboard` with `ffmpeg alimiter` at `176.4 kHz` for exact LUFS targets and `0` digital clipping.
- **Apple Silicon GPU acceleration:** runs Meta's `demucs` (`htdemucs` / `htdemucs_ft`) directly on PyTorch `mps` with automatic CPU fallback.
- **Non-destructive by default:** never overwrites or deletes previous renders unless `--overwrite` is explicitly passed.

| Command | Description |
| :--- | :--- |
| `download <url>` | Download from YouTube / SoundCloud (`yt-dlp` + Node JS runtime) as 320 kbps MP3 with cover art & metadata directly into `file_mp3/Downloads/`, followed by automatic analysis. |
| `analyze <file>` | Full diagnostics: BPM, Key + Camelot code, Integrated LUFS, True Peak, LRA, Crest Factor, clipping count, per-band stereo correlation (`L/R r`, `Side - Mid`), effective bandwidth, band balance, and section map (`INTRO / DROP / BREAKDOWN / OUTRO`). |
| `single-edit <file>` | Beat-snapped & zero-crossing cut with raised-cosine fades, clipping cleanup, and 320 kbps CBR MP3 export preserving cover art. |
| `seamless-loop <file>` | Finds sample-accurate stereo phase-matched loop points (`r` maximization), applies linear in-phase crossfade without volume dip, and verifies `0`-sample gapless MP3 decode delta. |
| `speed-up <file>` | High-precision tempo change via `ffmpeg rubberband` (`transients=crisp`, `detector=percussive`, `phase=laminar`, `formant=preserved`) or classic CDJ pitch-up (`soxr`). |
| `stem-master <file>` | 4-stem AI separation (`vocals / drums / bass / other`) via Demucs on MPS with per-stem EQ/compression (clean vocals, mono-centered sub `<140 Hz`, crisp hi-hats, optional phase-safe room space for mono sources). |
| `ref-master <file>` | Reference-matched mastering via `matchering` + `pedalboard` finishing pass with dry/wet parallel blend. |

---

## Quick Start

### Prerequisites (macOS Apple Silicon)
- **Node.js** (`>= 20`) & **Rust** toolchain (for building **mộc**)
- **FFmpeg** with `rubberband`, `alimiter`, `loudnorm` (`brew install ffmpeg`)
- **uv** (`curl -LsSf https://astral.sh/uv/install.sh | sh`) & **Python 3.11** (for the **Audio Producer CLI**)

### 1. Run or Build the Desktop Player
```bash
npm install

# Run in development mode
npm run app

# Build standalone macOS .app bundle
npm run tauri -- build --bundles app
# Output: src-tauri/target/release/bundle/macos/mộc.app
```

Drop audio files into `file_mp3/` (subfolders supported), then press **`⌘R`** inside **mộc** to refresh.

### 2. Set Up & Use the Audio Producer CLI
```bash
# Create isolated Python 3.11 environment
uv venv .producer-venv --python 3.11
uv pip install --python .producer-venv/bin/python -r scripts/producer/requirements.txt

# Examples
./scripts/producer/producer download "https://soundcloud.com/..."
./scripts/producer/producer analyze "file_mp3/Downloads/track.mp3"
./scripts/producer/producer single-edit "file_mp3/Downloads/set.mp3" --start 35:00 --end 38:35
./scripts/producer/producer seamless-loop "file_mp3/Downloads/track.mp3" --start 0:16 --end 3:20 --crossfade 2.0
./scripts/producer/producer speed-up "file_mp3/Downloads/track.mp3" --target-bpm 143
./scripts/producer/producer stem-master "file_mp3/Downloads/track.mp3" --target-lufs -8.5
./scripts/producer/producer ref-master "file_mp3/Downloads/track.mp3" --ref "path/to/reference.mp3"
```

---

## Project Structure

```text
.
├── src/                        # React 19 + TypeScript UI (iTunes Silver theme)
│   ├── main.tsx
│   └── style.css
├── src-tauri/                  # Tauri 2 + Rust native backend
│   ├── src/
│   │   ├── main.rs             # Tauri commands, media keys, Discord RPC, window mode
│   │   ├── audio.rs            # Rodio/Symphonia worker, CoreAudio idle sleep, prefs
│   │   ├── library.rs          # On-demand scanner, lazy artwork reader, revision tracking
│   │   └── store.rs            # SQLite settings & track metadata cache
│   ├── Cargo.toml
│   └── tauri.conf.json
├── scripts/
│   ├── producer/               # Standalone Python Audio Producer CLI
│   │   ├── producer            # Executable CLI launcher
│   │   ├── cli.py              # Argument parser & command router
│   │   ├── common.py           # Zero-disk ffmpeg pipe I/O, 4x TP limiter, ID3 helpers
│   │   ├── analyze.py          # BPM, Key, LUFS, stereo, spectrum & structure diagnostics
│   │   ├── download.py         # yt-dlp wrapper for YouTube / SoundCloud
│   │   ├── edit.py             # single-edit, seamless-loop, speed-up
│   │   ├── master.py           # Demucs MPS stem-master & matchering ref-master
│   │   └── requirements.txt
│   └── *.mjs / make-icon.py    # Build, Cargo, Tauri & fixture helpers
├── file_mp3/                   # Local music library (gitignored)
├── .agents/skills/             # AI Agent skill definition for studio workflows
└── AGENTS.md                   # Workspace guide for AI coding assistants
```

---

## Testing & Verification

```bash
# TypeScript & Vite production build check
npm run build

# Rust type check & unit tests (library sync, revision stability, 65-min VBR seeking)
npm run check:rust
npm test

# Optional: real macOS audio device integration test
node scripts/cargo.mjs test real_output -- --ignored --nocapture
```

---

## License

Personal project — feel free to learn from or adapt for your own local audio workflow.
