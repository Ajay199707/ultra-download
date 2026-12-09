"""Streaming media (HLS .m3u8 / DASH .mpd) downloader and FFmpeg muxer."""

from __future__ import annotations

import asyncio
import io
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urljoin, urlparse

import httpx


def is_stream_url(url: str) -> bool:
    """Return True if the URL appears to point to an HLS or DASH manifest."""
    path = urlparse(url).path.lower()
    return path.endswith(".m3u8") or path.endswith(".mpd")


def ffmpeg_bin_path() -> Path:
    return Path.home() / ".pydm" / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")


def find_ffmpeg() -> Optional[str]:
    """Return path to ffmpeg executable if available on PATH or ~/.pydm/bin."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    local = ffmpeg_bin_path()
    if local.exists():
        return str(local)
    return None


async def ensure_ffmpeg() -> str:
    """Return path to ffmpeg, auto-downloading a Windows binary if missing."""
    existing = find_ffmpeg()
    if existing:
        return existing
    if os.name != "nt":
        raise RuntimeError("ffmpeg was not found on PATH. Install FFmpeg to mux HLS/DASH streams.")

    dest = ffmpeg_bin_path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    url = "https://github.com/ffbinaries/ffbinaries-prebuilt/releases/download/v6.1/ffmpeg-6.1-win-64.zip"
    async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            for member in zf.namelist():
                if member.lower().endswith("ffmpeg.exe"):
                    dest.write_bytes(zf.read(member))
                    return str(dest)
    raise RuntimeError("ffmpeg.exe not found in downloaded archive.")


@dataclass
class HlsPlaylist:
    """Parsed HLS playlist."""

    is_master: bool
    variants: list[tuple[int, str]]  # (bandwidth, absolute_url)
    segments: list[str]
    init_segment: Optional[str] = None
    variant_labels: list[tuple[int, str, str]] = field(default_factory=list)  # (bw, height_label, url)


def parse_hls_playlist(content: str, base_url: str) -> HlsPlaylist:
    """Parse an HLS master or media playlist into absolute URLs."""
    lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
    variants: list[tuple[int, str]] = []
    variant_labels: list[tuple[int, str, str]] = []
    segments: list[str] = []
    init_segment: Optional[str] = None

    pending_bw: Optional[int] = None
    pending_res: str = ""
    for line in lines:
        if line.startswith("#EXT-X-STREAM-INF:"):
            match = re.search(r"BANDWIDTH=(\d+)", line)
            pending_bw = int(match.group(1)) if match else 0
            res_m = re.search(r"RESOLUTION=\d+x(\d+)", line)
            pending_res = f"{res_m.group(1)}p" if res_m else ""
        elif line.startswith("#EXT-X-MAP:"):
            match = re.search(r'URI="([^"]+)"', line)
            if match:
                init_segment = urljoin(base_url, match.group(1))
        elif line.startswith("#"):
            continue
        else:
            abs_url = urljoin(base_url, line)
            if pending_bw is not None:
                variants.append((pending_bw, abs_url))
                variant_labels.append((pending_bw, pending_res, abs_url))
                pending_bw = None
                pending_res = ""
            else:
                segments.append(abs_url)

    return HlsPlaylist(
        is_master=len(variants) > 0,
        variants=sorted(variants, key=lambda v: v[0], reverse=True),
        segments=segments,
        init_segment=init_segment,
        variant_labels=sorted(variant_labels, key=lambda v: v[0], reverse=True),
    )


def run_ffmpeg_mux(
    input_path: Path | str,
    output_path: Path,
    audio_only: bool = False,
    concat_demuxer: bool = False,
) -> None:
    """Invoke ffmpeg to remux (or extract audio) into output_path."""
    ffmpeg_bin = find_ffmpeg()
    if not ffmpeg_bin:
        raise RuntimeError(
            "ffmpeg was not found on PATH. Install FFmpeg to mux HLS/DASH streams into MP4/MP3."
        )

    cmd: list[str] = [ffmpeg_bin, "-y", "-loglevel", "error"]
    if concat_demuxer:
        cmd.extend(["-f", "concat", "-safe", "0"])
    cmd.extend(["-i", str(input_path)])

    if audio_only:
        cmd.extend(["-vn", "-c:a", "libmp3lame", "-q:a", "2"])
    else:
        cmd.extend(["-c", "copy"])

    cmd.append(str(output_path))
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, **kwargs)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed (code {proc.returncode}): {proc.stderr.strip()}")


async def download_stream(
    url: str,
    output_path: Path,
    connections: int = 8,
    headers: Optional[dict[str, str]] = None,
    audio_only: bool = False,
    quality: str = "best",
    on_status: Optional[Callable[[str], None]] = None,
    on_segment_done: Optional[Callable[[int, int], None]] = None,
    on_bytes: Optional[Callable[[int], None]] = None,
) -> Path:
    """Download an HLS (.m3u8) or DASH (.mpd) stream and mux with ffmpeg."""
    await ensure_ffmpeg()
    if quality.lower() == "audio":
        audio_only = True
        if output_path.suffix.lower() != ".mp3":
            output_path = output_path.with_suffix(".mp3")

    req_headers = dict(headers or {})
    output_path.parent.mkdir(parents=True, exist_ok=True)
    path_lower = urlparse(url).path.lower()

    if path_lower.endswith(".mpd"):
        if on_status:
            on_status("Downloading & muxing DASH (.mpd) stream via ffmpeg...")
        await asyncio.to_thread(run_ffmpeg_mux, url, output_path, audio_only, False)
        return output_path

    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        resp = await client.get(url, headers=req_headers)
        resp.raise_for_status()
        playlist = parse_hls_playlist(resp.text, str(resp.url))

        if playlist.is_master:
            best_bw, best_url = playlist.variants[0]
            q_lower = quality.lower().strip()
            if q_lower in ("1080p", "720p", "480p") and playlist.variant_labels:
                target_h = int(q_lower.rstrip("p"))
                matching = [
                    (bw, lbl, u)
                    for bw, lbl, u in playlist.variant_labels
                    if lbl.endswith("p") and int(lbl.rstrip("p")) <= target_h
                ]
                if matching:
                    best_bw, _lbl, best_url = matching[0]
            elif q_lower == "audio" and playlist.variants:
                # Lowest bandwidth is sufficient when extracting audio only
                best_bw, best_url = playlist.variants[-1]

            if on_status:
                on_status(f"Selected stream variant ({best_bw // 1000} kbps)")
            sub_resp = await client.get(best_url, headers=req_headers)
            sub_resp.raise_for_status()
            playlist = parse_hls_playlist(sub_resp.text, str(sub_resp.url))

        if not playlist.segments:
            raise ValueError("No media segments found in HLS playlist.")

        total_segs = len(playlist.segments)
        if on_status:
            on_status(f"Downloading {total_segs} HLS segments with {connections} connections...")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            sem = asyncio.Semaphore(max(1, connections))
            completed = 0

            init_bytes = b""
            if playlist.init_segment:
                init_resp = await client.get(playlist.init_segment, headers=req_headers)
                init_resp.raise_for_status()
                init_bytes = init_resp.content

            async def fetch_seg(idx: int, seg_url: str) -> Path:
                nonlocal completed
                seg_file = tmp / f"seg_{idx:06d}.ts"
                async with sem:
                    last_err: Optional[Exception] = None
                    seg_bytes = b""
                    for attempt in range(3):
                        try:
                            seg_resp = await client.get(seg_url, headers=req_headers)
                            seg_resp.raise_for_status()
                            seg_bytes = seg_resp.content
                            break
                        except Exception as exc:
                            last_err = exc
                            if attempt < 2:
                                await asyncio.sleep(0.5 * (attempt + 1))
                    else:
                        assert last_err is not None
                        raise last_err
                    data = (init_bytes + seg_bytes) if (idx == 0 and init_bytes) else seg_bytes
                    seg_file.write_bytes(data)
                    if on_bytes:
                        on_bytes(len(data))
                completed += 1
                if on_segment_done:
                    on_segment_done(completed, total_segs)
                return seg_file

            seg_files = await asyncio.gather(
                *(fetch_seg(i, u) for i, u in enumerate(playlist.segments))
            )

            concat_file = tmp / "concat.txt"
            concat_lines = [f"file '{p.as_posix()}'" for p in seg_files]
            concat_file.write_text("\n".join(concat_lines), encoding="utf-8")

            if on_status:
                on_status(f"Muxing {total_segs} segments into {output_path.name}...")
            await asyncio.to_thread(run_ffmpeg_mux, concat_file, output_path, audio_only, True)

    return output_path
