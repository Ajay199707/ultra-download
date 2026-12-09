"""Core async multi-connection segmented HTTP download engine."""

from __future__ import annotations

import asyncio
import hashlib
import mimetypes
import re
import shutil
import time
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import unquote, urlparse

import httpx

from .models import DownloadConfig, DownloadResult, ProbeResult, Segment
from .ratelimit import TokenBucketLimiter
from .state import DownloadState, load_state, save_state, state_path_for, temp_dir_for, verify_sha256

ProgressCallback = Callable[[int, int, Optional[int]], None]
"""Callback signature: (segment_index, bytes_just_written, total_size_or_none)."""


class DownloadPaused(Exception):
    """Raised when a download is paused or cancelled cleanly after saving state."""


def sanitize_filename(name: str, max_len: int = 120) -> str:
    """Sanitize a filename for Windows/POSIX and cap length well below MAX_PATH."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    if not cleaned:
        return "download.bin"
    if len(cleaned) <= max_len:
        return cleaned

    p = Path(cleaned)
    ext = p.suffix if len(p.suffix) <= 16 else ""
    digest = hashlib.sha1(cleaned.encode("utf-8", errors="ignore")).hexdigest()[:6]
    keep = max(16, max_len - len(ext) - len(digest) - 1)
    stem = p.stem[:keep].rstrip(" ._")
    return f"{stem}_{digest}{ext}"


def _parse_filename_from_cd(content_disposition: str | None) -> Optional[str]:
    """Extract a filename from a Content-Disposition header if present."""
    if not content_disposition:
        return None

    match_ext = re.search(r"filename\*\s*=\s*[^']*'[^']*'(?P<name>[^;]+)", content_disposition, re.IGNORECASE)
    if match_ext:
        return sanitize_filename(Path(unquote(match_ext.group("name").strip().strip('"'))).name)

    match_std = re.search(r'filename\s*=\s*"?(?P<name>[^";]+)"?', content_disposition, re.IGNORECASE)
    if match_std:
        return sanitize_filename(Path(unquote(match_std.group("name").strip())).name)

    return None


_CONTENT_TYPE_EXTS = {
    "application/zip": ".zip",
    "application/x-zip-compressed": ".zip",
    "application/x-rar-compressed": ".rar",
    "application/vnd.rar": ".rar",
    "application/x-7z-compressed": ".7z",
    "application/gzip": ".gz",
    "application/x-tar": ".tar",
    "application/pdf": ".pdf",
    "video/mp4": ".mp4",
    "video/x-matroska": ".mkv",
    "video/webm": ".webm",
    "audio/mpeg": ".mp3",
    "application/x-iso9660-image": ".iso",
}


def _infer_extension(content_type: str | None) -> str:
    if not content_type:
        return ""
    ctype = content_type.split(";", 1)[0].strip().lower()
    if ctype in _CONTENT_TYPE_EXTS:
        return _CONTENT_TYPE_EXTS[ctype]
    if ctype == "application/octet-stream":
        return ""
    return mimetypes.guess_extension(ctype) or ""


def _filename_from_url(url: str) -> str:
    """Derive a safe fallback filename from a URL."""
    parsed = urlparse(url)
    name = Path(unquote(parsed.path)).name
    return sanitize_filename(name) if name else "download.bin"


def _parse_content_range_total(content_range: str | None) -> Optional[int]:
    """Parse total size from a Content-Range header like 'bytes 0-0/12345'."""
    if not content_range:
        return None
    match = re.search(r"/(\d+)$", content_range.strip())
    return int(match.group(1)) if match else None


async def probe_url(client: httpx.AsyncClient, url: str, headers: dict[str, str] | None = None) -> ProbeResult:
    """Probe a URL via HEAD (with Range GET fallback) to determine size and range support."""
    req_headers = dict(headers or {})
    final_url = url
    resp_headers: httpx.Headers | None = None
    supports_ranges = False
    total_size: Optional[int] = None

    try:
        head_resp = await client.head(url, headers=req_headers, follow_redirects=True)
        if head_resp.status_code < 400:
            final_url = str(head_resp.url)
            resp_headers = head_resp.headers
            accept_ranges = resp_headers.get("accept-ranges", "").lower()
            supports_ranges = "bytes" in accept_ranges
            if "content-length" in resp_headers and resp_headers["content-length"].isdigit():
                total_size = int(resp_headers["content-length"])
    except httpx.HTTPError:
        pass

    if resp_headers is None or not supports_ranges or total_size is None:
        probe_headers = {**req_headers, "Range": "bytes=0-0"}
        async with client.stream("GET", final_url, headers=probe_headers, follow_redirects=True) as get_resp:
            get_resp.raise_for_status()
            final_url = str(get_resp.url)
            resp_headers = get_resp.headers
            if get_resp.status_code == 206:
                supports_ranges = True
                total_size = _parse_content_range_total(resp_headers.get("content-range"))
            elif "content-length" in resp_headers and resp_headers["content-length"].isdigit():
                total_size = int(resp_headers["content-length"])

    cd_name = _parse_filename_from_cd(resp_headers.get("content-disposition") if resp_headers else None)
    filename = cd_name or _filename_from_url(final_url)
    if not cd_name and not Path(filename).suffix:
        ext = _infer_extension(resp_headers.get("content-type") if resp_headers else None)
        if ext:
            filename = sanitize_filename(f"{filename}{ext}")

    return ProbeResult(
        url=url,
        final_url=final_url,
        filename=filename,
        total_size=total_size,
        supports_ranges=supports_ranges,
        etag=resp_headers.get("etag") if resp_headers else None,
        last_modified=resp_headers.get("last-modified") if resp_headers else None,
    )


def compute_segments(total_size: int, connections: int, min_segment_size: int) -> list[Segment]:
    """Divide total_size into inclusive byte-range segments."""
    if total_size <= 0:
        return []

    max_possible = max(1, total_size // max(1, min_segment_size))
    count = max(1, min(connections, max_possible))
    chunk = total_size // count

    segments: list[Segment] = []
    start = 0
    for idx in range(count):
        end = (total_size - 1) if idx == count - 1 else (start + chunk - 1)
        segments.append(Segment(index=idx, start=start, end=end))
        start = end + 1
    return segments


def _segment_part_path(dest: Path, index: int) -> Path:
    """Return the temporary part file path for segment index inside .ultraget_tmp."""
    return temp_dir_for(dest) / f"{dest.name}.part.{index}"


def _can_resume(saved: Optional[DownloadState], probe: ProbeResult, dest: Path) -> bool:
    """Verify saved state matches the remote resource and local .part.<index> files."""
    if saved is None or probe.total_size is None:
        return False
    if saved.total_size != probe.total_size:
        return False
    if saved.etag and probe.etag and saved.etag != probe.etag:
        return False
    if saved.last_modified and probe.last_modified and saved.last_modified != probe.last_modified:
        return False
    if not saved.segments:
        return False
    # Ensure every segment with downloaded bytes has its .part.<index> file intact
    for s in saved.segments:
        downloaded = s["current"] - s["start"]
        if downloaded > 0:
            part = _segment_part_path(dest, s["index"])
            if not part.exists() or part.stat().st_size < downloaded:
                return False
    return True


def _steal_segment(
    segments: list[Segment],
    min_steal_bytes: int = 512 * 1024,
) -> Optional[Segment]:
    """Split the slowest active segment in half and return the new stolen tail segment."""
    best_seg: Optional[Segment] = None
    best_rem = 0
    for s in segments:
        if s.completed:
            continue
        rem = s.end - s.current + 1
        if rem > best_rem:
            best_rem = rem
            best_seg = s

    if best_seg is None or best_rem < min_steal_bytes * 2:
        return None

    mid = best_seg.current + (best_rem // 2)
    stolen = Segment(index=len(segments), start=mid, end=best_seg.end)
    best_seg.end = mid - 1
    segments.append(stolen)
    return stolen


class _RetryAfterError(httpx.HTTPError):
    """Raised when server responds with 429/503 and optional Retry-After delay."""

    def __init__(self, message: str, delay: float) -> None:
        super().__init__(message)
        self.delay = delay


async def _download_segment(
    client: httpx.AsyncClient,
    url: str,
    segment: Segment,
    dest: Path,
    config: DownloadConfig,
    limiter: Optional[TokenBucketLimiter] = None,
    cancel_event: Optional[asyncio.Event] = None,
    on_progress: Optional[ProgressCallback] = None,
    total_size: Optional[int] = None,
    throttle_state: Optional[dict[str, int]] = None,
) -> None:
    """Download a single byte-range segment to its own .part.<index> file."""
    if segment.completed or segment.current > segment.end:
        segment.completed = True
        return

    part_path = _segment_part_path(dest, segment.index)
    attempt = 0
    while attempt <= config.max_retries:
        if cancel_event and cancel_event.is_set():
            raise DownloadPaused()
        if segment.current > segment.end:
            segment.completed = True
            return

        req_headers = {
            **config.headers,
            "Range": f"bytes={segment.current}-{segment.end}",
        }
        bytes_in_attempt = 0
        try:
            async with client.stream("GET", url, headers=req_headers, follow_redirects=True) as resp:
                if resp.status_code in (429, 503):
                    ra = resp.headers.get("retry-after", "")
                    wait_s = float(ra) if ra.isdigit() else 3.0
                    raise _RetryAfterError(
                        f"HTTP {resp.status_code}",
                        delay=max(1.0, min(wait_s, 30.0)),
                    )
                if resp.status_code not in (200, 206):
                    resp.raise_for_status()

                mode = "r+b" if part_path.exists() else "wb"
                with open(part_path, mode) as fh:
                    fh.seek(segment.downloaded_bytes)
                    fh.truncate(segment.downloaded_bytes)
                    async for chunk in resp.aiter_bytes(chunk_size=config.chunk_size):
                        if cancel_event and cancel_event.is_set():
                            raise DownloadPaused()
                        if not chunk:
                            continue
                        # Re-read segment.end dynamically in case another worker stole the tail
                        remaining = segment.end - segment.current + 1
                        if remaining <= 0:
                            break
                        if len(chunk) > remaining:
                            chunk = chunk[:remaining]

                        if limiter:
                            await limiter.acquire(len(chunk))

                        fh.write(chunk)
                        written = len(chunk)
                        bytes_in_attempt += written
                        segment.current += written
                        if on_progress:
                            on_progress(segment.index, written, total_size)

                        if segment.current > segment.end:
                            break

            segment.completed = True
            return
        except DownloadPaused:
            raise
        except _RetryAfterError as exc:
            if throttle_state is not None:
                throttle_state["active_cap"] = max(2, throttle_state["active_cap"] // 2)
            attempt += 1
            if attempt > config.max_retries:
                raise RuntimeError(
                    f"Segment {segment.index} rate-limited after {config.max_retries + 1} attempts: {exc}"
                ) from exc
            await asyncio.sleep(exc.delay)
        except (httpx.HTTPError, OSError) as exc:
            if bytes_in_attempt > 0:
                # Server/CDN dropped an active connection after sending data; reset retry budget.
                attempt = 0
            else:
                attempt += 1
            if attempt > config.max_retries:
                raise RuntimeError(
                    f"Segment {segment.index} failed after {config.max_retries + 1} attempts: {exc}"
                ) from exc
            await asyncio.sleep(min(2**min(attempt, 4), 15))


async def _download_single_stream(
    client: httpx.AsyncClient,
    url: str,
    output_path: Path,
    config: DownloadConfig,
    limiter: Optional[TokenBucketLimiter] = None,
    cancel_event: Optional[asyncio.Event] = None,
    on_progress: Optional[ProgressCallback] = None,
    total_size: Optional[int] = None,
) -> int:
    """Fallback single-connection download when byte ranges are not supported."""
    bytes_written = 0
    async with client.stream("GET", url, headers=config.headers, follow_redirects=True) as resp:
        resp.raise_for_status()
        with open(output_path, "wb") as fh:
            async for chunk in resp.aiter_bytes(chunk_size=config.chunk_size):
                if cancel_event and cancel_event.is_set():
                    raise DownloadPaused()
                if not chunk:
                    continue
                if limiter:
                    await limiter.acquire(len(chunk))
                fh.write(chunk)
                written = len(chunk)
                bytes_written += written
                if on_progress:
                    on_progress(0, written, total_size)
    return bytes_written


async def _periodic_state_saver(
    meta_path: Path,
    probe: ProbeResult,
    segments: list[Segment],
    stop_event: asyncio.Event,
) -> None:
    """Persist segment offsets periodically so crashes/interrupts can resume."""
    while not stop_event.is_set():
        await asyncio.sleep(1.0)
        if probe.total_size is not None:
            state = DownloadState.from_segments(
                url=probe.url,
                final_url=probe.final_url,
                total_size=probe.total_size,
                etag=probe.etag,
                last_modified=probe.last_modified,
                segments=segments,
            )
            save_state(meta_path, state)


def _retry_replace(src: Path, dst: Path, retries: int = 20, delay: float = 0.5) -> None:
    """Rename src -> dst with retries for transient Windows Defender / Explorer locks."""
    for attempt in range(retries):
        try:
            src.replace(dst)
            return
        except PermissionError:
            if attempt >= retries - 1:
                raise
            time.sleep(delay)


def _unique_path(dest: Path) -> Path:
    """Return a non-conflicting path like 'file (1).zip' if dest is locked."""
    for n in range(1, 100):
        candidate = dest.with_name(f"{dest.stem} ({n}){dest.suffix}")
        if not candidate.exists():
            return candidate
    return dest


def _merge_segment_parts(
    dest: Path,
    temp_dest: Path,
    segments: list[Segment],
    total_size: int = 0,
    on_merge_progress: Optional[Callable[[int, int], None]] = None,
) -> Path:
    """Combine .part.<index> files sequentially (sorted by start offset) into dest."""
    ordered = sorted(segments, key=lambda s: s.start)
    part0 = _segment_part_path(dest, ordered[0].index)
    if part0.exists():
        _retry_replace(part0, temp_dest)
    merged = temp_dest.stat().st_size if temp_dest.exists() else 0
    if on_merge_progress and total_size > 0:
        on_merge_progress(merged, total_size)

    if len(ordered) > 1:
        last_notify = time.monotonic()
        with open(temp_dest, "ab") as out_fh:
            for seg in ordered[1:]:
                p = _segment_part_path(dest, seg.index)
                if not p.exists():
                    continue
                with open(p, "rb") as in_fh:
                    while buf := in_fh.read(4 * 1024 * 1024):
                        out_fh.write(buf)
                        merged += len(buf)
                        now = time.monotonic()
                        if on_merge_progress and total_size > 0 and (now - last_notify >= 0.15):
                            on_merge_progress(merged, total_size)
                            last_notify = now
                try:
                    p.unlink(missing_ok=True)
                except PermissionError:
                    pass
    final_dest = dest
    try:
        _retry_replace(temp_dest, dest)
    except PermissionError:
        if dest.exists():
            final_dest = _unique_path(dest)
            _retry_replace(temp_dest, final_dest)
        else:
            raise
    if on_merge_progress and total_size > 0:
        on_merge_progress(total_size, total_size)
    return final_dest


async def download_file(
    url: str,
    output_path: Optional[Path] = None,
    config: Optional[DownloadConfig] = None,
    cancel_event: Optional[asyncio.Event] = None,
    on_probe: Optional[Callable[[ProbeResult], None]] = None,
    on_segments: Optional[Callable[[list[Segment]], None]] = None,
    on_progress: Optional[ProgressCallback] = None,
    on_merge_progress: Optional[Callable[[int, int], None]] = None,
    limiter: Optional[TokenBucketLimiter] = None,
) -> DownloadResult:
    """Download a file using segmented parallel connections with resume & rate-limit support."""
    cfg = config or DownloadConfig()
    start_time = time.perf_counter()
    if limiter is None and cfg.max_speed_bps:
        limiter = TokenBucketLimiter(cfg.max_speed_bps)

    limits = httpx.Limits(
        max_connections=max(cfg.connections + 4, 16),
        max_keepalive_connections=max(cfg.connections, 8),
    )
    # Fast 8s read/stall timeout so hung CDN sockets recover quickly
    timeout = httpx.Timeout(connect=15.0, read=min(cfg.timeout, 8.0), write=15.0, pool=15.0)

    async with httpx.AsyncClient(
        limits=limits,
        timeout=timeout,
        proxy=cfg.proxy_url or None,
    ) as client:
        probe = await probe_url(client, url, headers=cfg.headers)
        if on_probe:
            on_probe(probe)

        dest = Path(output_path) if output_path else Path.cwd() / probe.filename
        dest.parent.mkdir(parents=True, exist_ok=True)
        job_tmp = temp_dir_for(dest)
        temp_dest = job_tmp / f"{dest.name}.part"
        meta_path = state_path_for(dest)
        resumed = False

        if probe.supports_ranges and probe.total_size and probe.total_size > 0:
            saved = load_state(meta_path)
            if _can_resume(saved, probe, dest):
                assert saved is not None
                segments = saved.to_segments()
                resumed = True
                if on_progress:
                    already_done = sum(s.downloaded_bytes for s in segments)
                    if already_done > 0:
                        on_progress(-1, already_done, probe.total_size)
            else:
                segments = compute_segments(probe.total_size, cfg.connections, cfg.min_segment_size)
                for seg in segments:
                    _segment_part_path(dest, seg.index).unlink(missing_ok=True)

            already_on_disk = sum(s.downloaded_bytes for s in segments)
            remaining_needed = max(0, probe.total_size - already_on_disk)
            free_bytes = shutil.disk_usage(dest.parent).free
            if free_bytes < remaining_needed:
                need_gb = remaining_needed / (1024**3)
                free_gb = free_bytes / (1024**3)
                raise OSError(
                    f"Not enough disk space in {dest.parent}: need {need_gb:.1f} GiB, only {free_gb:.1f} GiB free"
                )

            if on_segments:
                on_segments(segments)

            stop_saver = asyncio.Event()
            saver_task = asyncio.create_task(_periodic_state_saver(meta_path, probe, segments, stop_saver))

            throttle_state = {
                "active_cap": len(segments),
                "active_workers": len(segments),
            }

            async def _worker(initial_seg: Segment) -> None:
                current_seg: Optional[Segment] = initial_seg
                try:
                    while current_seg is not None:
                        await _download_segment(
                            client=client,
                            url=probe.final_url,
                            segment=current_seg,
                            dest=dest,
                            config=cfg,
                            limiter=limiter,
                            cancel_event=cancel_event,
                            on_progress=on_progress,
                            total_size=probe.total_size,
                            throttle_state=throttle_state,
                        )
                        if throttle_state["active_workers"] > throttle_state["active_cap"]:
                            return
                        current_seg = _steal_segment(segments, min_steal_bytes=max(cfg.min_segment_size, 512 * 1024))
                        if current_seg is not None and on_segments:
                            on_segments(segments)
                finally:
                    throttle_state["active_workers"] = max(0, throttle_state["active_workers"] - 1)

            try:
                tasks = [asyncio.create_task(_worker(seg)) for seg in list(segments)]
                try:
                    await asyncio.gather(*tasks)
                except BaseException:
                    for t in tasks:
                        if not t.done():
                            t.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    raise
            except BaseException:
                state = DownloadState.from_segments(
                    url=probe.url,
                    final_url=probe.final_url,
                    total_size=probe.total_size,
                    etag=probe.etag,
                    last_modified=probe.last_modified,
                    segments=segments,
                )
                save_state(meta_path, state)
                raise
            finally:
                stop_saver.set()
                saver_task.cancel()
                try:
                    await saver_task
                except asyncio.CancelledError:
                    pass

            dest = await asyncio.to_thread(
                _merge_segment_parts,
                dest,
                temp_dest,
                segments,
                probe.total_size,
                on_merge_progress,
            )
            if meta_path.exists():
                meta_path.unlink()
            shutil.rmtree(job_tmp, ignore_errors=True)
            tmp_root = job_tmp.parent
            if tmp_root.exists() and not any(tmp_root.iterdir()):
                tmp_root.rmdir()
            total_written = probe.total_size
            segments_used = len(segments)
        else:
            if on_segments:
                on_segments([])
            total_written = await _download_single_stream(
                client=client,
                url=probe.final_url,
                output_path=temp_dest,
                config=cfg,
                limiter=limiter,
                cancel_event=cancel_event,
                on_progress=on_progress,
                total_size=probe.total_size,
            )
            temp_dest.replace(dest)
            shutil.rmtree(job_tmp, ignore_errors=True)
            tmp_root = job_tmp.parent
            if tmp_root.exists() and not any(tmp_root.iterdir()):
                tmp_root.rmdir()
            segments_used = 1

    sha_ok: Optional[bool] = None
    if cfg.expected_sha256:
        sha_ok = await asyncio.to_thread(verify_sha256, dest, cfg.expected_sha256)
        if not sha_ok:
            raise ValueError(f"SHA-256 mismatch for {dest}")

    elapsed = time.perf_counter() - start_time
    return DownloadResult(
        output_path=dest,
        total_bytes=total_written,
        elapsed_seconds=elapsed,
        segments_used=segments_used,
        resumed=resumed,
        sha256_verified=sha_ok,
    )
