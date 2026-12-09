"""Export and import UltraGet settings, site profiles, and download history."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Optional

from .config import AppSettings, save_settings
from .queue import DownloadJob, DownloadQueue


def export_backup(settings: AppSettings, queue: DownloadQueue, dest_path: Path) -> Path:
    """Write settings and all queue jobs to a JSON backup file."""
    payload = {
        "version": 1,
        "settings": asdict(settings),
        "jobs": [
            {
                "id": j.id,
                "url": j.url,
                "output_path": j.output_path,
                "filename": j.filename,
                "status": "paused" if j.status in ("downloading", "merging") else j.status,
                "total_bytes": j.total_bytes,
                "downloaded_bytes": j.downloaded_bytes,
                "connections": j.connections,
                "max_speed_bps": j.max_speed_bps,
                "headers": j.headers,
                "error": j.error,
                "created_at": j.created_at,
                "elapsed_seconds": j.elapsed_seconds,
                "expected_sha256": j.expected_sha256,
                "sha256_verified": j.sha256_verified,
                "quality": j.quality,
                "scan_status": j.scan_status,
                "selected_files": j.selected_files,
            }
            for j in queue.list_jobs()
        ],
    }
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return dest_path


def import_backup(
    src_path: Path,
    queue: DownloadQueue,
    config_path: Optional[Path] = None,
) -> tuple[AppSettings, int]:
    """Restore settings and merge non-duplicate jobs from a JSON backup file."""
    data = json.loads(src_path.read_text(encoding="utf-8"))
    raw_settings = data.get("settings") or {}
    defaults = asdict(AppSettings())
    defaults.update({k: v for k, v in raw_settings.items() if k in defaults})
    settings = AppSettings(**defaults)
    save_settings(settings, path=config_path)

    added = 0
    for item in data.get("jobs") or []:
        jid = item.get("id")
        if not jid or queue.get_job(jid) is not None:
            continue
        job = DownloadJob(
            id=jid,
            url=item["url"],
            output_path=item["output_path"],
            filename=item["filename"],
            status=item.get("status", "paused"),
            total_bytes=item.get("total_bytes"),
            downloaded_bytes=int(item.get("downloaded_bytes") or 0),
            connections=int(item.get("connections") or 8),
            max_speed_bps=item.get("max_speed_bps"),
            headers=dict(item.get("headers") or {}),
            error=item.get("error"),
            created_at=float(item.get("created_at") or 0.0),
            elapsed_seconds=item.get("elapsed_seconds"),
            expected_sha256=item.get("expected_sha256"),
            sha256_verified=item.get("sha256_verified"),
            quality=item.get("quality", "best"),
            scan_status=item.get("scan_status"),
            selected_files=item.get("selected_files"),
        )
        queue._jobs[job.id] = job
        queue._save_job(job)
        added += 1
    return settings, added
