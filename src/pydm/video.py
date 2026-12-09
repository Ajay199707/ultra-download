"""YouTube & social media video downloader powered by yt-dlp + auto-ffmpeg."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

import httpx

from .media import ensure_ffmpeg

_SOCIAL_HOSTS = (
    "youtube.com",
    "youtu.be",
    "music.youtube.com",
    "twitter.com",
    "x.com",
    "instagram.com",
    "vimeo.com",
    "tiktok.com",
    "twitch.tv",
    "reddit.com",
    "v.redd.it",
)


def is_social_video_url(url: str) -> bool:
    """Return True if the URL belongs to a supported video/social platform."""
    host = (urlparse(url.strip()).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in _SOCIAL_HOSTS)


def ytdlp_bin_path() -> Path:
    return Path.home() / ".pydm" / "bin" / ("yt-dlp.exe" if os.name == "nt" else "yt-dlp")


def find_ytdlp() -> Optional[Path]:
    found = shutil.which("yt-dlp")
    if found:
        return Path(found)
    local = ytdlp_bin_path()
    if local.exists():
        return local
    return None


async def ensure_ytdlp() -> Path:
    """Return path to yt-dlp, auto-downloading the Windows executable if missing."""
    existing = find_ytdlp()
    if existing:
        return existing
    if os.name != "nt":
        raise RuntimeError("yt-dlp is required for social video downloads. Install yt-dlp.")

    dest = ytdlp_bin_path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    url = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
    async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        dest.write_bytes(resp.content)
    return dest


_SIZE_UNITS = {"B": 1, "KIB": 1024, "MIB": 1024**2, "GIB": 1024**3, "KB": 1000, "MB": 1000**2, "GB": 1000**3}


def _parse_size(token: str) -> int:
    m = re.match(r"([\d.]+)\s*([A-Za-z]+)", token.strip())
    if not m:
        return 0
    return int(float(m.group(1)) * _SIZE_UNITS.get(m.group(2).upper(), 1))


_DL_RE = re.compile(
    r"\[download\]\s+([\d.]+)%\s+of\s+~?([\d.]+\w+)\s+at\s+([\d.]+\w+)/s"
)


def _format_selector(quality: str) -> list[str]:
    q = (quality or "best").lower().strip()
    if q == "audio":
        return ["-f", "bestaudio/best", "-x", "--audio-format", "mp3"]
    if q == "1080p":
        return ["-f", "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best", "--merge-output-format", "mp4"]
    if q == "720p":
        return ["-f", "bestvideo[height<=720]+bestaudio/best[height<=720]/best", "--merge-output-format", "mp4"]
    if q == "480p":
        return ["-f", "bestvideo[height<=480]+bestaudio/best[height<=480]/best", "--merge-output-format", "mp4"]
    return ["-f", "bestvideo+bestaudio/best", "--merge-output-format", "mp4"]


async def download_social_video(
    url: str,
    output_dir: Path,
    quality: str = "best",
    connections: int = 4,
    allow_playlist: bool = False,
    subtitles: bool = False,
    cancel_event: Optional[asyncio.Event] = None,
    proxy_url: Optional[str] = None,
    max_speed_bps: Optional[int] = None,
    on_progress: Optional[Callable[[int, Optional[int], float], None]] = None,
) -> Path:
    """Download a YouTube/social video using yt-dlp + ffmpeg."""
    ytdlp_exe = await ensure_ytdlp()
    ffmpeg_exe = await ensure_ffmpeg()
    output_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        str(ytdlp_exe),
        "--continue",
        "--yes-playlist" if allow_playlist else "--no-playlist",
        "--newline",
        "--ffmpeg-location",
        str(Path(ffmpeg_exe).parent),
        "-N",
        str(max(1, min(connections, 8))),
        *_format_selector(quality),
        "-o",
        str(output_dir / "%(title).80s.%(ext)s"),
        "--print",
        "after_move:filepath",
    ]
    if subtitles:
        cmd.extend(["--write-subs", "--write-auto-subs", "--embed-subs", "--sub-langs", "en.*"])
    if proxy_url:
        cmd.extend(["--proxy", proxy_url])
    if max_speed_bps and max_speed_bps > 0:
        cmd.extend(["-r", str(max_speed_bps)])
    cmd.append(url)

    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        **kwargs,
    )

    async def _watch_cancel() -> None:
        if not cancel_event:
            return
        await cancel_event.wait()
        if proc.returncode is None:
            proc.terminate()

    cancel_task = asyncio.create_task(_watch_cancel()) if cancel_event else None
    final_path: Optional[Path] = None
    last_lines: list[str] = []
    try:
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            last_lines.append(line)
            if len(last_lines) > 15:
                last_lines.pop(0)

            m = _DL_RE.search(line)
            if m and on_progress:
                pct = float(m.group(1))
                tot = _parse_size(m.group(2))
                spd = float(_parse_size(m.group(3)))
                dl = int(tot * (pct / 100.0)) if tot else 0
                on_progress(dl, tot or None, spd)
            elif not line.startswith("[") and Path(line).exists():
                final_path = Path(line)

        rc = await proc.wait()
        if cancel_event and cancel_event.is_set():
            raise asyncio.CancelledError("Video download paused")
        if rc != 0:
            raise RuntimeError(f"yt-dlp exited with code {rc}: {' | '.join(last_lines[-3:])}")
    finally:
        if cancel_task:
            cancel_task.cancel()
        if proc.returncode is None:
            proc.terminate()

    return final_path or output_dir
