"""Persistent user settings (~/.pydm/config.json) and schedule window helpers."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, time as dt_time
from pathlib import Path
from typing import Optional


def default_config_path() -> Path:
    return Path.home() / ".pydm" / "config.json"


@dataclass
class AppSettings:
    """User preferences persisted across UltraGet restarts."""

    download_dir: str = ""
    appearance_mode: str = "dark"
    watch_clipboard: bool = False
    default_connections: int = 8
    default_max_speed: str = ""
    max_concurrent: int = 3
    daemon_port: int = 9090
    proxy_url: str = ""
    scheduler_enabled: bool = False
    scheduler_mode: str = "pause_outside"  # pause_outside | bandwidth_profile
    schedule_start: str = "23:00"
    schedule_end: str = "06:00"
    day_speed_limit: str = "2M"
    auto_categorize: bool = False
    auto_extract_archives: bool = False
    auto_defender_scan: bool = False
    auto_sha256_sidecar: bool = True
    telegram_enabled: bool = False
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    site_profiles: dict[str, dict[str, str]] = field(default_factory=dict)

    def resolved_download_dir(self) -> Path:
        if self.download_dir:
            p = Path(self.download_dir)
            if p.exists() or p.parent.exists():
                return p
        return Path.home() / "Downloads"


def load_settings(path: Optional[Path] = None) -> AppSettings:
    cfg_path = path or default_config_path()
    if not cfg_path.exists():
        return AppSettings(download_dir=str(Path.home() / "Downloads"))
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        defaults = asdict(AppSettings(download_dir=str(Path.home() / "Downloads")))
        defaults.update({k: v for k, v in raw.items() if k in defaults})
        return AppSettings(**defaults)
    except (OSError, TypeError, json.JSONDecodeError):
        return AppSettings(download_dir=str(Path.home() / "Downloads"))


def save_settings(settings: AppSettings, path: Optional[Path] = None) -> None:
    cfg_path = path or default_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")
    tmp.replace(cfg_path)


def _parse_hhmm(value: str) -> dt_time:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid time '{value}', expected HH:MM")
    hour, minute = int(parts[0]), int(parts[1])
    return dt_time(hour=hour, minute=minute)


def is_within_schedule(start_hhmm: str, end_hhmm: str, now: Optional[datetime] = None) -> bool:
    """Return True if current local time falls inside [start, end] (supports overnight windows)."""
    start_t = _parse_hhmm(start_hhmm)
    end_t = _parse_hhmm(end_hhmm)
    cur = (now or datetime.now()).time()
    if start_t <= end_t:
        return start_t <= cur <= end_t
    # Overnight window (e.g., 23:00 to 06:00)
    return cur >= start_t or cur <= end_t
