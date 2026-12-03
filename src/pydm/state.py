"""Download state persistence (for pause/resume) and checksum verification."""

from __future__ import annotations

import ctypes
import hashlib
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

from .models import Segment


@dataclass
class DownloadState:
    """Serializable state for resuming an interrupted segmented download."""

    url: str
    final_url: str
    total_size: int
    etag: Optional[str]
    last_modified: Optional[str]
    segments: list[dict]

    @classmethod
    def from_segments(
        cls,
        url: str,
        final_url: str,
        total_size: int,
        etag: Optional[str],
        last_modified: Optional[str],
        segments: list[Segment],
    ) -> "DownloadState":
        return cls(
            url=url,
            final_url=final_url,
            total_size=total_size,
            etag=etag,
            last_modified=last_modified,
            segments=[
                {
                    "index": s.index,
                    "start": s.start,
                    "end": s.end,
                    "current": s.current,
                    "completed": s.completed,
                }
                for s in segments
            ],
        )

    def to_segments(self) -> list[Segment]:
        result: list[Segment] = []
        for item in self.segments:
            seg = Segment(index=item["index"], start=item["start"], end=item["end"])
            seg.current = item["current"]
            seg.completed = bool(item["completed"])
            result.append(seg)
        return result


def temp_dir_for(dest: Path) -> Path:
    """Return a hidden same-drive temp directory for a download's intermediate files."""
    key = hashlib.sha1(str(dest.resolve()).encode("utf-8", errors="ignore")).hexdigest()[:12]
    root = dest.parent / ".ultraget_tmp"
    job_dir = root / key
    job_dir.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        try:
            ctypes.windll.kernel32.SetFileAttributesW(str(root), 0x02)  # FILE_ATTRIBUTE_HIDDEN
        except Exception:
            pass
    return job_dir


def state_path_for(dest: Path) -> Path:
    """Return the sidecar metadata path for a destination file."""
    return temp_dir_for(dest) / f"{dest.name}.pydm.json"


def save_state(meta_path: Path, state: DownloadState) -> None:
    """Atomically write download state to disk."""
    tmp = meta_path.with_suffix(meta_path.suffix + ".tmp")
    tmp.write_text(json.dumps(asdict(state), indent=2), encoding="utf-8")
    tmp.replace(meta_path)


def load_state(meta_path: Path) -> Optional[DownloadState]:
    """Load download state if present and valid."""
    if not meta_path.exists():
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return DownloadState(**data)
    except (OSError, TypeError, json.JSONDecodeError):
        return None


def verify_sha256(file_path: Path, expected_hex: str) -> bool:
    """Compute SHA-256 of file_path and compare against expected_hex (case-insensitive)."""
    digest = hashlib.sha256()
    with open(file_path, "rb") as fh:
        while chunk := fh.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest().lower() == expected_hex.strip().lower()
