"""Persistent SQLite-backed download queue manager."""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .config import is_within_schedule
from .engine import DownloadPaused, download_file, sanitize_filename
from .kaggle import parse_kaggle_dataset_url, resolve_kaggle_download
from .media import download_stream, is_stream_url
from .models import DownloadConfig, ProbeResult, Segment
from .state import load_state, save_state, state_path_for, temp_dir_for


@dataclass
class DownloadJob:
    """Represents a managed download job in the queue."""

    id: str
    url: str
    output_path: str
    filename: str
    status: str = "queued"  # queued | downloading | paused | completed | failed
    total_bytes: Optional[int] = None
    downloaded_bytes: int = 0
    speed_bps: float = 0.0
    connections: int = 8
    max_speed_bps: Optional[int] = None
    headers: dict[str, str] = field(default_factory=dict)
    error: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    elapsed_seconds: Optional[float] = None
    merge_pct: float = 0.0
    expected_sha256: Optional[str] = None
    sha256_verified: Optional[bool] = None
    live_segments: list[Segment] = field(default_factory=list, repr=False)
    is_single_stream: Optional[bool] = field(default=None, repr=False)

    def segments_info(self) -> list[dict]:
        return [
            {
                "index": s.index,
                "downloaded": s.downloaded_bytes,
                "total": s.total_bytes,
                "completed": s.completed,
            }
            for s in self.live_segments
        ]

    def to_dict(self) -> dict:
        pct = 0.0
        if self.total_bytes and self.total_bytes > 0:
            pct = min(100.0, (self.downloaded_bytes / self.total_bytes) * 100.0)
        return {
            "id": self.id,
            "url": self.url,
            "output_path": self.output_path,
            "filename": self.filename,
            "status": self.status,
            "total_bytes": self.total_bytes,
            "downloaded_bytes": self.downloaded_bytes,
            "progress_pct": round(pct, 1),
            "merge_pct": round(self.merge_pct, 1),
            "speed_bps": round(self.speed_bps, 1),
            "connections": self.connections,
            "max_speed_bps": self.max_speed_bps,
            "error": self.error,
            "created_at": self.created_at,
            "elapsed_seconds": round(self.elapsed_seconds, 2) if self.elapsed_seconds is not None else None,
            "expected_sha256": self.expected_sha256,
            "sha256_verified": self.sha256_verified,
        }


def default_db_path() -> Path:
    return Path.home() / ".pydm" / "queue.db"


class DownloadQueue:
    """Async download queue with SQLite persistence and concurrency control."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        download_dir: Optional[Path] = None,
        max_concurrent: int = 3,
        proxy_url: Optional[str] = None,
        scheduler_enabled: bool = False,
        schedule_start: str = "23:00",
        schedule_end: str = "06:00",
        on_update: Optional[Callable[[DownloadJob], None]] = None,
    ) -> None:
        self.db_path = db_path or default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.download_dir = download_dir or (Path.home() / "Downloads")
        self.download_dir.mkdir(parents=True, exist_ok=True)
        self.max_concurrent = max(1, max_concurrent)
        self.proxy_url = proxy_url or None
        self.scheduler_enabled = scheduler_enabled
        self.schedule_start = schedule_start
        self.schedule_end = schedule_end
        self.on_update = on_update

        self._jobs: dict[str, DownloadJob] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._init_db()
        self._load_jobs()

    def _connect(self):
        return contextlib.closing(sqlite3.connect(self.db_path))

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    url TEXT NOT NULL,
                    output_path TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    status TEXT NOT NULL,
                    total_bytes INTEGER,
                    downloaded_bytes INTEGER NOT NULL DEFAULT 0,
                    connections INTEGER NOT NULL DEFAULT 8,
                    max_speed_bps INTEGER,
                    headers_json TEXT NOT NULL DEFAULT '{}',
                    error TEXT,
                    created_at REAL NOT NULL,
                    elapsed_seconds REAL,
                    expected_sha256 TEXT,
                    sha256_verified INTEGER
                )
                """
            )
            for col_sql in (
                "ALTER TABLE jobs ADD COLUMN elapsed_seconds REAL",
                "ALTER TABLE jobs ADD COLUMN expected_sha256 TEXT",
                "ALTER TABLE jobs ADD COLUMN sha256_verified INTEGER",
            ):
                try:
                    conn.execute(col_sql)
                except sqlite3.OperationalError:
                    pass
            conn.commit()

    def _load_jobs(self) -> None:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, url, output_path, filename, status, total_bytes, downloaded_bytes, "
                "connections, max_speed_bps, headers_json, error, created_at, elapsed_seconds, "
                "expected_sha256, sha256_verified "
                "FROM jobs ORDER BY created_at DESC"
            ).fetchall()
        for r in rows:
            status = "paused" if r[4] in ("downloading", "merging") else r[4]
            self._jobs[r[0]] = DownloadJob(
                id=r[0],
                url=r[1],
                output_path=r[2],
                filename=r[3],
                status=status,
                total_bytes=r[5],
                downloaded_bytes=r[6],
                connections=r[7],
                max_speed_bps=r[8],
                headers=json.loads(r[9] or "{}"),
                error=r[10],
                created_at=r[11],
                elapsed_seconds=r[12],
                expected_sha256=r[13],
                sha256_verified=(bool(r[14]) if r[14] is not None else None),
            )

    def _save_job(self, job: DownloadJob) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO jobs (id, url, output_path, filename, status, total_bytes, downloaded_bytes,
                                  connections, max_speed_bps, headers_json, error, created_at,
                                  elapsed_seconds, expected_sha256, sha256_verified)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    url=excluded.url,
                    output_path=excluded.output_path,
                    filename=excluded.filename,
                    status=excluded.status,
                    total_bytes=excluded.total_bytes,
                    downloaded_bytes=excluded.downloaded_bytes,
                    connections=excluded.connections,
                    max_speed_bps=excluded.max_speed_bps,
                    headers_json=excluded.headers_json,
                    error=excluded.error,
                    elapsed_seconds=excluded.elapsed_seconds,
                    expected_sha256=excluded.expected_sha256,
                    sha256_verified=excluded.sha256_verified
                """,
                (
                    job.id,
                    job.url,
                    job.output_path,
                    job.filename,
                    job.status,
                    job.total_bytes,
                    job.downloaded_bytes,
                    job.connections,
                    job.max_speed_bps,
                    json.dumps(job.headers),
                    job.error,
                    job.created_at,
                    job.elapsed_seconds,
                    job.expected_sha256,
                    (1 if job.sha256_verified else 0) if job.sha256_verified is not None else None,
                ),
            )
            conn.commit()
        if self.on_update:
            self.on_update(job)

    def list_jobs(self) -> list[DownloadJob]:
        return list(self._jobs.values())

    def get_job(self, job_id: str) -> Optional[DownloadJob]:
        return self._jobs.get(job_id)

    def add_job(
        self,
        url: str,
        filename: Optional[str] = None,
        output_path: Optional[Path] = None,
        connections: int = 8,
        max_speed_bps: Optional[int] = None,
        expected_sha256: Optional[str] = None,
        headers: Optional[dict[str, str]] = None,
        auto_start: bool = True,
    ) -> DownloadJob:
        job_id = uuid.uuid4().hex[:10]
        merged_headers = dict(headers or {})
        if parse_kaggle_dataset_url(url) and "Authorization" not in merged_headers:
            resolved = resolve_kaggle_download(url)
            if resolved:
                api_url, default_name, auth_headers = resolved
                url = api_url
                filename = filename or default_name
                merged_headers.update(auth_headers)

        raw_name = filename or Path(url.split("?")[0]).name or f"download_{job_id}.bin"
        guessed_name = sanitize_filename(raw_name)
        dest = output_path or (self.download_dir / guessed_name)
        job = DownloadJob(
            id=job_id,
            url=url,
            output_path=str(dest),
            filename=dest.name,
            status="queued",
            connections=max(1, connections),
            max_speed_bps=max_speed_bps,
            expected_sha256=(expected_sha256.strip().lower() if expected_sha256 else None),
            headers=merged_headers,
        )
        self._jobs[job_id] = job
        self._save_job(job)
        if auto_start:
            self._schedule_next()
        return job

    def _active_count(self) -> int:
        return sum(1 for t in self._tasks.values() if not t.done())

    def apply_schedule_tick(self) -> None:
        """Start queued jobs inside the schedule window, or pause active ones outside it."""
        if not self.scheduler_enabled:
            return
        if is_within_schedule(self.schedule_start, self.schedule_end):
            self._schedule_next()
        else:
            for job in list(self._jobs.values()):
                if job.status == "downloading":
                    self.pause_job(job.id)

    def _schedule_next(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        if self.scheduler_enabled and not is_within_schedule(self.schedule_start, self.schedule_end):
            return

        while self._active_count() < self.max_concurrent:
            next_job = next(
                (j for j in reversed(list(self._jobs.values())) if j.status == "queued"),
                None,
            )
            if next_job is None:
                break
            cancel_ev = asyncio.Event()
            self._cancel_events[next_job.id] = cancel_ev
            next_job.status = "downloading"
            next_job.error = None
            self._save_job(next_job)
            self._tasks[next_job.id] = loop.create_task(self._run_job(next_job, cancel_ev))

    async def _run_job(self, job: DownloadJob, cancel_ev: asyncio.Event) -> None:
        last_tick = time.monotonic()
        bytes_since_tick = 0
        job.downloaded_bytes = 0

        def on_probe(probe: ProbeResult) -> None:
            job.total_bytes = probe.total_size
            safe_name = sanitize_filename(probe.filename)
            if not job.output_path or job.filename.startswith("download_") or len(job.filename) >= 100:
                job.filename = safe_name
                job.output_path = str(Path(job.output_path).parent / safe_name)
            self._save_job(job)

        def on_segments(segments: list[Segment]) -> None:
            job.live_segments = segments
            job.is_single_stream = len(segments) == 0
            if self.on_update:
                self.on_update(job)

        def on_progress(_seg_idx: int, written: int, _total: Optional[int]) -> None:
            nonlocal last_tick, bytes_since_tick
            job.downloaded_bytes += written
            bytes_since_tick += written
            now = time.monotonic()
            dt = now - last_tick
            if dt >= 0.4:
                job.speed_bps = bytes_since_tick / dt
                last_tick = now
                bytes_since_tick = 0
                if self.on_update:
                    self.on_update(job)

        def on_merge_progress(merged: int, total: int) -> None:
            job.status = "merging"
            job.speed_bps = 0.0
            job.merge_pct = min(100.0, (merged / max(1, total)) * 100.0)
            if self.on_update:
                self.on_update(job)

        cfg = DownloadConfig(
            connections=job.connections,
            max_speed_bps=job.max_speed_bps,
            expected_sha256=job.expected_sha256,
            proxy_url=self.proxy_url,
            headers=job.headers,
        )
        try:
            if is_stream_url(job.url):
                out_p = Path(job.output_path)
                if out_p.suffix.lower() in (".m3u8", ".mpd", ""):
                    out_p = out_p.with_suffix(".mp4")
                    job.filename = out_p.name
                    job.output_path = str(out_p)
                    self._save_job(job)

                t0 = time.perf_counter()

                def on_stream_seg(done: int, total: int) -> None:
                    job.downloaded_bytes = done
                    job.total_bytes = total
                    if self.on_update:
                        self.on_update(job)

                await download_stream(
                    url=job.url,
                    output_path=out_p,
                    connections=job.connections,
                    headers=job.headers,
                    on_segment_done=on_stream_seg,
                )
                job.status = "completed"
                job.total_bytes = out_p.stat().st_size if out_p.exists() else job.total_bytes
                job.downloaded_bytes = job.total_bytes or 0
                job.merge_pct = 100.0
                job.elapsed_seconds = time.perf_counter() - t0
                job.speed_bps = 0.0
                self._save_job(job)
                return

            res = await download_file(
                url=job.url,
                output_path=Path(job.output_path),
                config=cfg,
                cancel_event=cancel_ev,
                on_probe=on_probe,
                on_segments=on_segments,
                on_progress=on_progress,
                on_merge_progress=on_merge_progress,
            )
            job.status = "completed"
            job.total_bytes = res.total_bytes
            job.downloaded_bytes = res.total_bytes
            job.merge_pct = 100.0
            job.elapsed_seconds = res.elapsed_seconds
            job.sha256_verified = res.sha256_verified
            job.speed_bps = 0.0
            self._save_job(job)
        except (DownloadPaused, asyncio.CancelledError):
            job.status = "paused"
            job.speed_bps = 0.0
            self._save_job(job)
        except Exception as exc:
            job.status = "failed"
            job.speed_bps = 0.0
            job.error = str(exc)
            self._save_job(job)
        finally:
            self._tasks.pop(job.id, None)
            self._cancel_events.pop(job.id, None)
            self._schedule_next()

    def pause_job(self, job_id: str) -> bool:
        job = self._jobs.get(job_id)
        if not job:
            return False
        if job.status == "downloading":
            ev = self._cancel_events.get(job_id)
            if ev:
                ev.set()
            task = self._tasks.get(job_id)
            if task and not task.done():
                task.cancel()
            return True
        if job.status == "queued":
            job.status = "paused"
            self._save_job(job)
            return True
        return False

    def resume_job(self, job_id: str) -> bool:
        job = self._jobs.get(job_id)
        if not job or job.status not in ("paused", "failed"):
            return False
        safe_name = sanitize_filename(job.filename)
        if safe_name != job.filename:
            job.filename = safe_name
            job.output_path = str(Path(job.output_path).parent / safe_name)
        job.status = "queued"
        job.error = None
        self._save_job(job)
        self._schedule_next()
        return True

    def update_job_url(self, job_id: str, new_url: str, auto_resume: bool = True) -> bool:
        """Replace an expired/changed URL on a paused or failed job while keeping .part files."""
        job = self._jobs.get(job_id)
        if not job or job.status not in ("paused", "failed"):
            return False
        resolved_url = new_url.strip()
        if parse_kaggle_dataset_url(resolved_url):
            resolved = resolve_kaggle_download(resolved_url)
            if resolved:
                api_url, _default_name, auth_headers = resolved
                resolved_url = api_url
                job.headers.update(auth_headers)

        job.url = resolved_url
        job.error = None
        meta_path = state_path_for(Path(job.output_path))
        saved = load_state(meta_path)
        if saved is not None:
            saved.url = resolved_url
            saved.final_url = resolved_url
            save_state(meta_path, saved)
        self._save_job(job)
        if auto_resume:
            return self.resume_job(job_id)
        return True

    def pause_all(self) -> int:
        count = 0
        for job in list(self._jobs.values()):
            if job.status in ("downloading", "queued") and self.pause_job(job.id):
                count += 1
        return count

    def remove_job(self, job_id: str) -> bool:
        job = self._jobs.pop(job_id, None)
        if not job:
            return False
        ev = self._cancel_events.get(job_id)
        if ev:
            ev.set()
        if job.status != "completed":
            job_tmp = temp_dir_for(Path(job.output_path))
            shutil.rmtree(job_tmp, ignore_errors=True)
            if job_tmp.parent.exists() and not any(job_tmp.parent.iterdir()):
                job_tmp.parent.rmdir()
        with self._connect() as conn:
            conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
            conn.commit()
        return True
