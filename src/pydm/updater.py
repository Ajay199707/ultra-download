"""GitHub Releases update checker for UltraGet."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import subprocess
import sys
from typing import Optional

import httpx

from . import __version__

GITHUB_LATEST_API = "https://api.github.com/repos/Ajay199707/ultra-download/releases/latest"


@dataclass
class UpdateInfo:
    latest_version: str
    release_url: str
    exe_url: Optional[str] = None


def _version_tuple(ver: str) -> tuple[int, ...]:
    cleaned = ver.strip().lstrip("vV")
    parts: list[int] = []
    for p in cleaned.split("."):
        digits = "".join(ch for ch in p if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


async def check_for_updates(
    current_version: str = __version__,
    proxy_url: Optional[str] = None,
) -> Optional[UpdateInfo]:
    """Return UpdateInfo if a newer GitHub Release exists, else None."""
    async with httpx.AsyncClient(timeout=6.0, proxy=proxy_url or None, follow_redirects=True) as client:
        resp = await client.get(
            GITHUB_LATEST_API,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "UltraGet-Updater"},
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        tag = str(data.get("tag_name") or "").strip()
        if not tag or _version_tuple(tag) <= _version_tuple(current_version):
            return None

        exe_url: Optional[str] = None
        for asset in data.get("assets") or []:
            if str(asset.get("name", "")).lower().endswith(".exe"):
                exe_url = asset.get("browser_download_url")
                break

        return UpdateInfo(
            latest_version=tag,
            release_url=str(data.get("html_url") or ""),
            exe_url=exe_url,
        )


async def download_and_apply_update(
    exe_url: str,
    proxy_url: Optional[str] = None,
) -> Path:
    """Download new UltraGet.exe and schedule an atomic replace + relaunch if frozen."""
    upd_dir = Path.home() / ".pydm" / "updates"
    upd_dir.mkdir(parents=True, exist_ok=True)
    new_exe = upd_dir / "UltraGet_new.exe"

    async with httpx.AsyncClient(timeout=120.0, proxy=proxy_url or None, follow_redirects=True) as client:
        async with client.stream("GET", exe_url) as resp:
            resp.raise_for_status()
            with open(new_exe, "wb") as fh:
                async for chunk in resp.aiter_bytes(64 * 1024):
                    fh.write(chunk)

    if getattr(sys, "frozen", False) and sys.platform == "win32":
        cur_exe = Path(sys.executable)
        bat_path = upd_dir / "apply_update.bat"
        bat_content = (
            "@echo off\r\n"
            "timeout /t 2 /nobreak >nul\r\n"
            f'move /y "{new_exe}" "{cur_exe}" >nul\r\n'
            f'start "" "{cur_exe}"\r\n'
            'del "%~f0"\r\n'
        )
        bat_path.write_text(bat_content, encoding="utf-8")
        subprocess.Popen(
            ["cmd.exe", "/c", str(bat_path)],
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0x00000008),
            close_fds=True,
        )
    return new_exe
