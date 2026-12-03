"""Kaggle dataset URL detection and API credential helpers."""

from __future__ import annotations

import base64
import json
import os
import re
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

_KAGGLE_DATASET_RE = re.compile(r"^/datasets/([^/]+)/([^/]+)")


def parse_kaggle_dataset_url(url: str) -> Optional[tuple[str, str]]:
    """Return (owner, slug) if url is a Kaggle dataset page URL, else None."""
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    if host not in ("kaggle.com", "www.kaggle.com"):
        return None
    match = _KAGGLE_DATASET_RE.match(parsed.path)
    if not match:
        return None
    return match.group(1), match.group(2)


def kaggle_json_path() -> Path:
    return Path.home() / ".kaggle" / "kaggle.json"


def load_kaggle_credentials() -> Optional[tuple[str, str]]:
    """Load (username, key) from env vars or ~/.kaggle/kaggle.json."""
    env_user = os.environ.get("KAGGLE_USERNAME", "").strip()
    env_key = os.environ.get("KAGGLE_KEY", "").strip()
    if env_user and env_key:
        return env_user, env_key

    path = kaggle_json_path()
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        user = str(data.get("username") or "").strip()
        key = str(data.get("key") or "").strip()
        return (user, key) if (user and key) else None
    except (OSError, json.JSONDecodeError):
        return None


def save_kaggle_credentials(username: str, key: str) -> Path:
    """Save Kaggle API credentials to ~/.kaggle/kaggle.json."""
    path = kaggle_json_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"username": username.strip(), "key": key.strip()}, indent=2),
        encoding="utf-8",
    )
    return path


def resolve_kaggle_download(
    url: str,
    creds: Optional[tuple[str, str]] = None,
) -> Optional[tuple[str, str, dict[str, str]]]:
    """If url is a Kaggle dataset page, return (api_url, default_filename, auth_headers)."""
    parsed = parse_kaggle_dataset_url(url)
    if not parsed:
        return None
    owner, slug = parsed
    active_creds = creds or load_kaggle_credentials()
    if not active_creds:
        raise RuntimeError(
            "Kaggle API credentials not found. Add ~/.kaggle/kaggle.json or set KAGGLE_USERNAME/KAGGLE_KEY."
        )
    user, key = active_creds
    token = base64.b64encode(f"{user}:{key}".encode("utf-8")).decode("ascii")
    api_url = f"https://www.kaggle.com/api/v1/datasets/download/{owner}/{slug}"
    return api_url, f"{slug}.zip", {"Authorization": f"Basic {token}"}
