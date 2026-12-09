"""File categorization and safe archive extraction helpers."""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Optional

CATEGORY_EXTENSIONS: dict[str, set[str]] = {
    "Videos": {".mp4", ".mkv", ".avi", ".mov", ".webm", ".flv", ".m4v", ".ts", ".wmv"},
    "Audio": {".mp3", ".flac", ".wav", ".aac", ".ogg", ".m4a", ".opus", ".wma"},
    "Archives": {".zip", ".7z", ".rar", ".tar", ".gz", ".bz2", ".xz", ".tgz"},
    "Documents": {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".csv", ".md"},
    "Programs": {".exe", ".msi", ".dmg", ".pkg", ".deb", ".rpm", ".apk", ".appimage"},
    "Images": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico"},
}


def categorize_filename(filename: str) -> Optional[str]:
    """Return a category subfolder name for a filename, or None if uncategorized."""
    ext = Path(filename).suffix.lower()
    if not ext:
        return None
    for category, exts in CATEGORY_EXTENSIONS.items():
        if ext in exts:
            return category
    return None


def safe_extract_zip(zip_path: Path, dest_dir: Optional[Path] = None) -> Path:
    """Safely extract a .zip archive, guarding against zip-slip path traversal."""
    target_dir = dest_dir or zip_path.with_suffix("")
    target_dir.mkdir(parents=True, exist_ok=True)
    resolved_root = target_dir.resolve()

    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            member_path = (resolved_root / member.filename).resolve()
            if member_path != resolved_root and resolved_root not in member_path.parents:
                raise ValueError(f"Unsafe zip member path: {member.filename}")
        zf.extractall(resolved_root)
    return target_dir
