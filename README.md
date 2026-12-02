# pydm

A full-featured, multi-connection segmented HTTP & streaming media download manager in Python (inspired by Xtreme Download Manager).

## Features
- **Phase 1 — Segmented Engine:** `HEAD` / `Range: bytes=0-0` probing, parallel `HTTP 206` byte-range workers, automatic single-stream fallback, and `rich` CLI progress bar.
- **Phase 2 — Resume, Queue & Integrity:** Sidecar `.pydm.json` + `.part` pause/resume with `ETag`/`Last-Modified` validation, token-bucket `--max-speed` throttling, `--sha256` verification, and SQLite-backed `DownloadQueue`.
- **Phase 3 — Streaming Media:** HLS (`.m3u8`) master/media playlist parsing, parallel segment fetching, DASH (`.mpd`) support, and `ffmpeg` muxing (`--audio-only` for MP3 extraction).
- **Phase 4 — Local IPC & Browser Extension:** `aiohttp` REST daemon (`pydm serve`) + Manifest V3 Chrome/Edge extension (`extension/`) for media sniffing and download interception with cookies/referer.
- **Phase 5 — Desktop GUI & Packaging:** Tkinter desktop app (`pydm gui` / `pydm-gui`) with integrated daemon and `scripts/build_exe.py` for PyInstaller packaging.

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e .
```

## Usage

### CLI Download
```powershell
.\.venv\Scripts\pydm https://example.com/file.zip -n 8 --max-speed 2M --sha256 <hex>
```

### Streaming Media (requires `ffmpeg` on PATH)
```powershell
.\.venv\Scripts\pydm https://example.com/master.m3u8 -o video.mp4
.\.venv\Scripts\pydm https://example.com/master.m3u8 -o audio.mp3 --audio-only
```

### Local Daemon + Browser Extension
1. Start the daemon (or launch the GUI, which starts it automatically):
   ```powershell
   .\.venv\Scripts\pydm serve --port 9090
   ```
2. In Chrome/Edge, open `chrome://extensions`, enable **Developer mode**, click **Load unpacked**, and select the `extension/` folder.

### Desktop GUI
```powershell
.\.venv\Scripts\pydm gui
# or
.\.venv\Scripts\pydm-gui
```

## Run Tests

```powershell
.\.venv\Scripts\python -m unittest discover -s tests -v
```
