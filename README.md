# UltraGet

A modern, multi-connection segmented HTTP & streaming media download manager in Python.

## Features
- **Segmented Engine:** `HEAD` / `Range: bytes=0-0` probing, parallel `HTTP 206` byte-range workers, automatic single-stream fallback, and `rich` CLI progress bar.
- **Resume, Queue & Integrity:** Sidecar `.pydm.json` + `.part` pause/resume with `ETag`/`Last-Modified` validation, token-bucket `--max-speed` throttling, `--sha256` verification, and SQLite-backed `DownloadQueue`.
- **Streaming Media:** HLS (`.m3u8`) master/media playlist parsing, parallel segment fetching, DASH (`.mpd`) support, and `ffmpeg` muxing (`--audio-only` for MP3 extraction).
- **Local IPC & Browser Extension:** `aiohttp` REST daemon (`ultraget serve`) + Manifest V3 Chrome/Edge extension (`extension/`) for media sniffing and download interception with cookies/referer.
- **Modern Desktop GUI & `.exe`:** CustomTkinter dark/light UI (`ultraget gui` / `ultraget-gui`) with live speed graph, per-segment progress bars, clipboard watcher, and `UltraGet.exe` PyInstaller packaging.

## Quick Install (Windows — No Python Required)

Run in PowerShell to download `UltraGet.exe`, create a Desktop shortcut, and launch:

```powershell
irm https://raw.githubusercontent.com/Ajay199707/ultra-download/main/install.ps1 | iex
```

## Setup (From Source)

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e .
```

## Usage

### CLI Download
```powershell
.\.venv\Scripts\ultraget https://example.com/file.zip -n 8 --max-speed 2M --sha256 <hex>
```

### Streaming Media (requires `ffmpeg` on PATH)
```powershell
.\.venv\Scripts\ultraget https://example.com/master.m3u8 -o video.mp4
.\.venv\Scripts\ultraget https://example.com/master.m3u8 -o audio.mp3 --audio-only
```

### Local Daemon + Browser Extension
1. Start the daemon (or launch the GUI, which starts it automatically):
   ```powershell
   .\.venv\Scripts\ultraget serve --port 9090
   ```
2. In Chrome/Edge, open `chrome://extensions`, enable **Developer mode**, click **Load unpacked**, and select the `extension/` folder.

### Desktop GUI & Build EXE
```powershell
.\.venv\Scripts\ultraget gui
# Or build dist\UltraGet.exe:
.\.venv\Scripts\python scripts\build_exe.py
```

## Run Tests

```powershell
.\.venv\Scripts\python -m unittest discover -s tests -v
```
