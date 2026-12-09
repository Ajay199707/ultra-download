"""Unit and integration tests for the pydm download engine."""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from unittest.mock import patch

from pydm.engine import _retry_replace, _steal_segment, compute_segments, download_file, sanitize_filename
from pydm.models import DownloadConfig


class _RangeTestHandler(BaseHTTPRequestHandler):
    """Minimal HTTP server supporting Range requests and Content-Disposition."""

    payload: bytes = b""
    support_ranges: bool = True
    omit_head_accept_ranges: bool = False
    drop_after_bytes: int = 0
    return_429_once: bool = False
    _seen_429: bool = False

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return  # Silence server logs during tests

    def do_HEAD(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.payload)))
        self.send_header("Content-Disposition", 'attachment; filename="sample.bin"')
        if self.support_ranges and not self.omit_head_accept_ranges:
            self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    def do_GET(self) -> None:
        if self.return_429_once and not type(self)._seen_429:
            type(self)._seen_429 = True
            self.send_response(429)
            self.send_header("Retry-After", "1")
            self.end_headers()
            return
        range_header = self.headers.get("Range")
        if self.support_ranges and range_header and range_header.startswith("bytes="):
            spec = range_header.removeprefix("bytes=")
            start_s, end_s = spec.split("-", 1)
            start = int(start_s)
            end = int(end_s) if end_s else len(self.payload) - 1
            end = min(end, len(self.payload) - 1)
            chunk = self.payload[start : end + 1]

            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(self.payload)}")
            self.send_header("Content-Length", str(len(chunk)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            if self.drop_after_bytes > 0 and len(chunk) > self.drop_after_bytes:
                self.wfile.write(chunk[: self.drop_after_bytes])
                self.wfile.flush()
                return  # Simulate mid-stream CDN disconnect before Content-Length completes
            self.wfile.write(chunk)
        else:
            self.send_response(200)
            self.send_header("Content-Length", str(len(self.payload)))
            self.send_header("Content-Disposition", 'attachment; filename="sample.bin"')
            self.end_headers()
            self.wfile.write(self.payload)


class EngineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.payload = os.urandom(1024 * 1024 + 137)  # ~1 MiB + odd bytes
        self.expected_sha256 = hashlib.sha256(self.payload).hexdigest()

    def _start_server(
        self,
        support_ranges: bool,
        omit_head_accept_ranges: bool = False,
        drop_after_bytes: int = 0,
        return_429_once: bool = False,
    ) -> tuple[ThreadingHTTPServer, str]:
        handler_cls = type(
            "ConfiguredHandler",
            (_RangeTestHandler,),
            {
                "payload": self.payload,
                "support_ranges": support_ranges,
                "omit_head_accept_ranges": omit_head_accept_ranges,
                "drop_after_bytes": drop_after_bytes,
                "return_429_once": return_429_once,
                "_seen_429": False,
            },
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address
        return server, f"http://{host}:{port}/file.bin"

    def test_compute_segments_covers_entire_file(self) -> None:
        segments = compute_segments(total_size=1_000_003, connections=6, min_segment_size=1024)
        self.assertEqual(len(segments), 6)
        self.assertEqual(segments[0].start, 0)
        self.assertEqual(segments[-1].end, 1_000_002)
        for prev, nxt in zip(segments, segments[1:]):
            self.assertEqual(prev.end + 1, nxt.start)
        self.assertEqual(sum(s.total_bytes for s in segments), 1_000_003)

    def test_sanitize_long_jwt_filename(self) -> None:
        long_jwt = "ag1." + ("A" * 350) + ".zip"
        safe = sanitize_filename(long_jwt)
        self.assertLessEqual(len(safe), 120)
        self.assertTrue(safe.endswith(".zip"))
        self.assertEqual(sanitize_filename('bad:name*?.zip'), "bad_name__.zip")

    def test_retry_replace_recovers_from_permission_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            src = Path(tmpdir) / "a.part"
            dst = Path(tmpdir) / "a.zip"
            src.write_bytes(b"ok")
            calls = 0
            orig_replace = Path.replace

            def flaky_replace(self_p: Path, target: Path):
                nonlocal calls
                calls += 1
                if calls < 3:
                    raise PermissionError("WinError 5 simulated lock")
                return orig_replace(self_p, target)

            with patch.object(Path, "replace", flaky_replace):
                _retry_replace(src, dst, retries=5, delay=0.01)

            self.assertEqual(calls, 3)
            self.assertEqual(dst.read_bytes(), b"ok")

    def test_steal_segment_splits_largest_active_segment(self) -> None:
        segs = compute_segments(total_size=4 * 1024 * 1024, connections=2, min_segment_size=64 * 1024)
        segs[0].completed = True
        segs[0].current = segs[0].end + 1
        stolen = _steal_segment(segs, min_steal_bytes=512 * 1024)
        self.assertIsNotNone(stolen)
        assert stolen is not None
        self.assertEqual(len(segs), 3)
        self.assertEqual(segs[1].end + 1, stolen.start)
        self.assertEqual(sum(s.total_bytes for s in segs), 4 * 1024 * 1024)

    async def test_handles_429_retry_after(self) -> None:
        server, url = self._start_server(support_ranges=True, return_429_once=True)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                dest = Path(tmpdir) / "ratelimited.bin"
                cfg = DownloadConfig(connections=4, min_segment_size=64 * 1024)
                result = await download_file(url, output_path=dest, config=cfg)

                self.assertEqual(result.total_bytes, len(self.payload))
                self.assertEqual(hashlib.sha256(dest.read_bytes()).hexdigest(), self.expected_sha256)
        finally:
            server.shutdown()
            server.server_close()

    async def test_segmented_download_matches_sha256(self) -> None:
        server, url = self._start_server(support_ranges=True)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                dest = Path(tmpdir) / "out.bin"
                cfg = DownloadConfig(connections=8, min_segment_size=64 * 1024)
                result = await download_file(url, output_path=dest, config=cfg)

                self.assertEqual(result.segments_used, 8)
                self.assertEqual(result.total_bytes, len(self.payload))
                actual_sha256 = hashlib.sha256(dest.read_bytes()).hexdigest()
                self.assertEqual(actual_sha256, self.expected_sha256)
        finally:
            server.shutdown()
            server.server_close()

    async def test_segmented_download_when_head_omits_accept_ranges(self) -> None:
        server, url = self._start_server(support_ranges=True, omit_head_accept_ranges=True)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                dest = Path(tmpdir) / "zenodo_like.bin"
                cfg = DownloadConfig(connections=8, min_segment_size=64 * 1024)
                result = await download_file(url, output_path=dest, config=cfg)

                self.assertEqual(result.segments_used, 8)
                actual_sha256 = hashlib.sha256(dest.read_bytes()).hexdigest()
                self.assertEqual(actual_sha256, self.expected_sha256)
        finally:
            server.shutdown()
            server.server_close()

    async def test_recovers_from_repeated_midstream_disconnects(self) -> None:
        # Server drops every response after 64 KiB; with max_retries=1, progress resets retry budget.
        server, url = self._start_server(support_ranges=True, drop_after_bytes=64 * 1024)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                dest = Path(tmpdir) / "resilient.bin"
                cfg = DownloadConfig(connections=4, min_segment_size=64 * 1024, max_retries=1)
                result = await download_file(url, output_path=dest, config=cfg)

                self.assertEqual(result.total_bytes, len(self.payload))
                self.assertEqual(hashlib.sha256(dest.read_bytes()).hexdigest(), self.expected_sha256)
        finally:
            server.shutdown()
            server.server_close()

    async def test_single_stream_fallback_when_ranges_unsupported(self) -> None:
        server, url = self._start_server(support_ranges=False)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                dest = Path(tmpdir) / "fallback.bin"
                cfg = DownloadConfig(connections=8, min_segment_size=64 * 1024)
                result = await download_file(url, output_path=dest, config=cfg)

                self.assertEqual(result.segments_used, 1)
                self.assertEqual(result.total_bytes, len(self.payload))
                actual_sha256 = hashlib.sha256(dest.read_bytes()).hexdigest()
                self.assertEqual(actual_sha256, self.expected_sha256)
        finally:
            server.shutdown()
            server.server_close()

    async def test_segmented_download_when_head_omits_accept_ranges(self) -> None:
        server, url = self._start_server(support_ranges=True, omit_head_accept_ranges=True)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                dest = Path(tmpdir) / "zenodo_like.bin"
                cfg = DownloadConfig(connections=8, min_segment_size=64 * 1024)
                result = await download_file(url, output_path=dest, config=cfg)

                self.assertEqual(result.segments_used, 8)
                actual_sha256 = hashlib.sha256(dest.read_bytes()).hexdigest()
                self.assertEqual(actual_sha256, self.expected_sha256)
        finally:
            server.shutdown()
            server.server_close()

    async def test_recovers_from_repeated_midstream_disconnects(self) -> None:
        # Server drops every response after 64 KiB; with max_retries=1, progress resets retry budget.
        server, url = self._start_server(support_ranges=True, drop_after_bytes=64 * 1024)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                dest = Path(tmpdir) / "resilient.bin"
                cfg = DownloadConfig(connections=4, min_segment_size=64 * 1024, max_retries=1)
                result = await download_file(url, output_path=dest, config=cfg)

                self.assertEqual(result.total_bytes, len(self.payload))
                self.assertEqual(hashlib.sha256(dest.read_bytes()).hexdigest(), self.expected_sha256)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
