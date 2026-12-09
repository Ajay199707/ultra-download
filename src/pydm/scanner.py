"""Windows Defender (MpCmdRun.exe) post-download file scanner."""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from typing import Optional

SCANNABLE_EXTENSIONS = {".exe", ".msi", ".zip", ".7z", ".rar", ".bat", ".ps1", ".dll"}


def find_defender_cli() -> Optional[Path]:
    """Return path to Windows Defender MpCmdRun.exe if present."""
    if os.name != "nt":
        return None
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Windows Defender" / "MpCmdRun.exe",
        Path(os.environ.get("ProgramW6432", r"C:\Program Files")) / "Windows Defender" / "MpCmdRun.exe",
    ]
    for p in candidates:
        if p.exists():
            return p
    return None


async def scan_with_defender(file_path: Path) -> tuple[str, str]:
    """Scan a completed file with Windows Defender. Returns (status, detail)."""
    if file_path.suffix.lower() not in SCANNABLE_EXTENSIONS:
        return "skipped", "Extension not scanned"
    exe = find_defender_cli()
    if not exe:
        return "skipped", "Windows Defender CLI not found"
    if not file_path.exists():
        return "skipped", "File missing"

    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    proc = await asyncio.create_subprocess_exec(
        str(exe),
        "-Scan",
        "-ScanType",
        "3",
        "-File",
        str(file_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        **kwargs,
    )
    out, _ = await proc.communicate()
    msg = out.decode("utf-8", errors="replace").strip()
    if proc.returncode == 0:
        return "clean", "No threats found"
    if proc.returncode == 2:
        return "threat", msg or "Threat detected by Windows Defender"
    return "skipped", msg or f"Defender exited with code {proc.returncode}"
