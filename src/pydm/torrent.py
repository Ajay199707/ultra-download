"""BitTorrent (.torrent / magnet:) metadata parser and aria2c download runner."""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, unquote, urlparse

import httpx


def is_torrent_url(url: str) -> bool:
    """Return True if the URL or local path points to a magnet link or .torrent file."""
    lower = url.strip().lower()
    if lower.startswith("magnet:?"):
        return True
    path_part = urlparse(lower).path if "://" in lower else lower.split("?")[0]
    return path_part.endswith(".torrent")


def _bdecode_at(data: bytes, idx: int) -> tuple[Any, int]:
    ch = data[idx : idx + 1]
    if ch == b"i":
        end = data.index(b"e", idx + 1)
        return int(data[idx + 1 : end]), end + 1
    if ch == b"l":
        items = []
        idx += 1
        while data[idx : idx + 1] != b"e":
            val, idx = _bdecode_at(data, idx)
            items.append(val)
        return items, idx + 1
    if ch == b"d":
        mapping: dict[bytes, Any] = {}
        idx += 1
        while data[idx : idx + 1] != b"e":
            key, idx = _bdecode_at(data, idx)
            val, idx = _bdecode_at(data, idx)
            mapping[key] = val
        return mapping, idx + 1
    if ch.isdigit():
        colon = data.index(b":", idx)
        length = int(data[idx:colon])
        start = colon + 1
        end = start + length
        return data[start:end], end
    raise ValueError(f"Invalid bencode token at index {idx}: {ch!r}")


def bdecode(data: bytes) -> Any:
    """Decode bencoded bytes into Python primitives."""
    val, _ = _bdecode_at(data, 0)
    return val


def parse_magnet(uri: str) -> dict[str, Any]:
    """Extract display name, info_hash, and trackers from a magnet URI."""
    parsed = urlparse(uri.strip())
    qs = parse_qs(parsed.query)
    name = unquote(qs["dn"][0]) if "dn" in qs and qs["dn"] else ""
    xt_list = qs.get("xt", [])
    info_hash = ""
    for xt in xt_list:
        if xt.lower().startswith("urn:btih:"):
            info_hash = xt.split(":")[-1].strip()
            break
    trackers = [unquote(t) for t in qs.get("tr", [])]
    if not name:
        name = f"torrent_{info_hash[:12]}" if info_hash else "torrent_download"
    return {"name": name, "info_hash": info_hash, "trackers": trackers}


def parse_torrent_bytes(data: bytes) -> dict[str, Any]:
    """Parse a .torrent file's bencoded bytes for name, total size, and file list."""
    meta = bdecode(data)
    if not isinstance(meta, dict) or b"info" not in meta:
        raise ValueError("Invalid .torrent metadata: missing info dict")
    info = meta[b"info"]
    name_raw = info.get(b"name.utf-8") or info.get(b"name") or b"torrent_download"
    name = name_raw.decode("utf-8", errors="replace")
    files: list[dict[str, Any]] = []
    if b"files" in info:
        total_size = 0
        for idx, f in enumerate(info[b"files"], start=1):
            length = int(f.get(b"length", 0))
            total_size += length
            parts = [p.decode("utf-8", errors="replace") for p in (f.get(b"path.utf-8") or f.get(b"path") or [])]
            files.append({"index": idx, "path": "/".join(parts) or f"file_{idx}", "length": length})
    else:
        total_size = int(info.get(b"length", 0))
        files.append({"index": 1, "path": name, "length": total_size})
    return {"name": name, "total_size": total_size, "files": files}


def aria2c_bin_path() -> Path:
    return Path.home() / ".pydm" / "bin" / ("aria2c.exe" if os.name == "nt" else "aria2c")


def find_aria2c() -> Optional[Path]:
    """Locate aria2c on PATH or in ~/.pydm/bin/."""
    found = shutil.which("aria2c")
    if found:
        return Path(found)
    local = aria2c_bin_path()
    if local.exists():
        return local
    return None


async def ensure_aria2c() -> Path:
    """Return path to aria2c, downloading the official Windows build if missing."""
    existing = find_aria2c()
    if existing:
        return existing
    if os.name != "nt":
        raise RuntimeError("aria2c is required for torrent/magnet downloads. Install aria2 via your package manager.")

    dest = aria2c_bin_path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        rel = await client.get(
            "https://api.github.com/repos/aria2/aria2/releases/latest",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "UltraGet"},
        )
        rel.raise_for_status()
        assets = rel.json().get("assets", [])
        zip_url = None
        for asset in assets:
            name = (asset.get("name") or "").lower()
            if "win-64bit" in name and name.endswith(".zip"):
                zip_url = asset.get("browser_download_url")
                break
        if not zip_url:
            raise RuntimeError("Could not find Windows aria2c release asset on GitHub.")

        resp = await client.get(zip_url, timeout=60.0)
        resp.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            for member in zf.namelist():
                if member.lower().endswith("aria2c.exe"):
                    dest.write_bytes(zf.read(member))
                    return dest
    raise RuntimeError("aria2c.exe not found inside downloaded archive.")


_SIZE_UNITS = {"B": 1, "KIB": 1024, "MIB": 1024**2, "GIB": 1024**3, "KB": 1000, "MB": 1000**2, "GB": 1000**3}


def _parse_aria_size(token: str) -> int:
    m = re.match(r"([\d.]+)\s*([A-Za-z]+)", token.strip())
    if not m:
        return 0
    val = float(m.group(1))
    unit = m.group(2).upper()
    return int(val * _SIZE_UNITS.get(unit, 1))


_SUMMARY_RE = re.compile(
    r"\[#\S+\s+([\d.]+\w+)/([\d.]+\w+)\(\d+%\).*?DL:([\d.]+\w+)"
)


async def download_torrent(
    url: str,
    output_dir: Path,
    cancel_event: Optional[asyncio.Event] = None,
    max_speed_bps: Optional[int] = None,
    proxy_url: Optional[str] = None,
    selected_files: Optional[list[int]] = None,
    on_progress: Optional[Callable[[int, Optional[int], float], None]] = None,
) -> Path:
    """Download a magnet URI or .torrent using aria2c with live progress & pause support."""
    exe = await ensure_aria2c()
    output_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        str(exe),
        f"--dir={output_dir}",
        "--seed-time=0",
        "--summary-interval=1",
        "--follow-torrent=true",
        "--allow-overwrite=true",
        "--file-allocation=none",
    ]
    if selected_files:
        cmd.append(f"--select-file={','.join(str(i) for i in selected_files)}")
    if max_speed_bps and max_speed_bps > 0:
        cmd.append(f"--max-overall-download-limit={max_speed_bps}")
    if proxy_url:
        cmd.append(f"--all-proxy={proxy_url}")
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
    last_lines: list[str] = []
    try:
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if line:
                last_lines.append(line)
                if len(last_lines) > 20:
                    last_lines.pop(0)
            m = _SUMMARY_RE.search(line)
            if m and on_progress:
                dl_bytes = _parse_aria_size(m.group(1))
                tot_bytes = _parse_aria_size(m.group(2))
                speed = float(_parse_aria_size(m.group(3)))
                on_progress(dl_bytes, tot_bytes or None, speed)
        rc = await proc.wait()
        if cancel_event and cancel_event.is_set():
            raise asyncio.CancelledError("Torrent paused")
        if rc != 0:
            tail = " | ".join(last_lines[-3:])
            raise RuntimeError(f"aria2c exited with code {rc}: {tail}")
    finally:
        if cancel_task:
            cancel_task.cancel()
        if proc.returncode is None:
            proc.terminate()

    if url.strip().lower().startswith("magnet:?"):
        meta = parse_magnet(url)
        candidate = output_dir / meta["name"]
        if candidate.exists():
            return candidate
    return output_dir
