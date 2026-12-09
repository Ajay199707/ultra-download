"""Tests for Phases 2-5: resume, rate limit, checksum, queue, HLS parser, and IPC server."""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from aiohttp.test_utils import AioHTTPTestCase

from datetime import datetime

from pydm.config import AppSettings, is_within_schedule, load_settings, save_settings
from pydm.engine import DownloadPaused, download_file
from pydm.gui import _fmt_bytes, _fmt_duration
from pydm.kaggle import parse_kaggle_dataset_url, resolve_kaggle_download
from pydm.updater import _version_tuple
from pydm.media import is_stream_url, parse_hls_playlist
from pydm.models import DownloadConfig
from pydm.queue import DownloadQueue
from pydm.ratelimit import parse_speed_limit
from pydm.server import create_app
from pydm.state import state_path_for


class _SlowRangeHandler(BaseHTTPRequestHandler):
    payload: bytes = b""

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def do_HEAD(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.payload)))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", '"test-etag-1"')
        self.end_headers()

    def do_GET(self) -> None:
        range_header = self.headers.get("Range")
        if range_header and range_header.startswith("bytes="):
            start_s, end_s = range_header.removeprefix("bytes=").split("-", 1)
            start = int(start_s)
            end = min(int(end_s), len(self.payload) - 1) if end_s else len(self.payload) - 1
            chunk = self.payload[start : end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(self.payload)}")
            self.send_header("Content-Length", str(len(chunk)))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", '"test-etag-1"')
            self.end_headers()
            self.wfile.write(chunk)
        else:
            self.send_response(200)
            self.send_header("Content-Length", str(len(self.payload)))
            self.end_headers()
            self.wfile.write(self.payload)


class Phase2And3Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.payload = os.urandom(1024 * 1024)  # 1 MiB
        self.sha256 = hashlib.sha256(self.payload).hexdigest()

    def _start_server(self) -> tuple[ThreadingHTTPServer, str]:
        handler = type("ConfiguredSlowHandler", (_SlowRangeHandler,), {"payload": self.payload})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        host, port = server.server_address
        return server, f"http://{host}:{port}/archive.bin"

    def test_speed_limit_parser(self) -> None:
        self.assertEqual(parse_speed_limit("500K"), 500 * 1024)
        self.assertEqual(parse_speed_limit("2M"), 2 * 1024 * 1024)
        self.assertIsNone(parse_speed_limit("0"))
        with self.assertRaises(ValueError):
            parse_speed_limit("fast")

    def test_hls_master_and_media_parsing(self) -> None:
        master = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=800000
low/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2500000
high/index.m3u8
"""
        parsed_master = parse_hls_playlist(master, "https://cdn.example.com/video/master.m3u8")
        self.assertTrue(parsed_master.is_master)
        self.assertEqual(parsed_master.variants[0][1], "https://cdn.example.com/video/high/index.m3u8")

        media = """#EXTM3U
#EXTINF:4.0,
seg0.ts
#EXTINF:4.0,
seg1.ts
"""
        parsed_media = parse_hls_playlist(media, "https://cdn.example.com/video/high/index.m3u8")
        self.assertFalse(parsed_media.is_master)
        self.assertEqual(
            parsed_media.segments,
            [
                "https://cdn.example.com/video/high/seg0.ts",
                "https://cdn.example.com/video/high/seg1.ts",
            ],
        )
        self.assertTrue(is_stream_url("https://cdn.example.com/live/stream.m3u8?token=abc"))
        self.assertFalse(is_stream_url("https://cdn.example.com/file.zip"))

    async def test_pause_resume_and_checksum(self) -> None:
        server, url = self._start_server()
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                dest = Path(tmpdir) / "resumable.bin"
                cancel_ev = asyncio.Event()
                seen_bytes = 0

                def on_progress(_idx: int, written: int, _total) -> None:
                    nonlocal seen_bytes
                    seen_bytes += written
                    if seen_bytes >= 128 * 1024:
                        cancel_ev.set()

                cfg = DownloadConfig(connections=4, min_segment_size=64 * 1024, chunk_size=32 * 1024)
                with self.assertRaises(DownloadPaused):
                    await download_file(url, output_path=dest, config=cfg, cancel_event=cancel_ev, on_progress=on_progress)

                self.assertTrue(state_path_for(dest).exists())

                cfg_resume = DownloadConfig(
                    connections=4,
                    min_segment_size=64 * 1024,
                    expected_sha256=self.sha256,
                )
                result = await download_file(url, output_path=dest, config=cfg_resume)
                self.assertTrue(result.resumed)
                self.assertTrue(result.sha256_verified)
                self.assertFalse(state_path_for(dest).exists())
                self.assertEqual(hashlib.sha256(dest.read_bytes()).hexdigest(), self.sha256)
        finally:
            server.shutdown()
            server.server_close()

    async def test_queue_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db = Path(tmpdir) / "q.db"
            q = DownloadQueue(db_path=db, download_dir=Path(tmpdir))
            sample_sha = "a" * 64
            job = q.add_job("https://example.com/test.zip", expected_sha256=sample_sha, auto_start=False)
            self.assertEqual(job.status, "queued")

            q2 = DownloadQueue(db_path=db, download_dir=Path(tmpdir))
            loaded = q2.get_job(job.id)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded.url, "https://example.com/test.zip")
            self.assertEqual(loaded.expected_sha256, sample_sha)

            # Test Update URL on paused job
            q2.pause_job(job.id)
            self.assertTrue(q2.update_job_url(job.id, "https://cdn2.example.com/fresh.zip", auto_resume=False))
            q3 = DownloadQueue(db_path=db, download_dir=Path(tmpdir))
            self.assertEqual(q3.get_job(job.id).url, "https://cdn2.example.com/fresh.zip")

    def test_gui_helpers(self) -> None:
        self.assertEqual(_fmt_bytes(1024), "1.0 KiB")
        self.assertEqual(_fmt_bytes(None), "—")
        self.assertEqual(_fmt_duration(4.25), "4.2s")
        self.assertEqual(_fmt_duration(95.0), "1m 35s")

    def test_kaggle_url_resolution(self) -> None:
        url = "https://www.kaggle.com/datasets/a2015003713/militaryaircraftdetectiondataset?resource=download"
        self.assertEqual(
            parse_kaggle_dataset_url(url),
            ("a2015003713", "militaryaircraftdetectiondataset"),
        )
        self.assertIsNone(parse_kaggle_dataset_url("https://example.com/datasets/a/b"))

        api_url, fname, headers = resolve_kaggle_download(url, creds=("alice", "secretkey"))
        self.assertEqual(
            api_url,
            "https://www.kaggle.com/api/v1/datasets/download/a2015003713/militaryaircraftdetectiondataset",
        )
        self.assertEqual(fname, "militaryaircraftdetectiondataset.zip")
        self.assertTrue(headers["Authorization"].startswith("Basic "))

    def test_settings_persistence_and_scheduler(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            s = AppSettings(
                download_dir=tmpdir,
                appearance_mode="light",
                default_connections=12,
                proxy_url="http://127.0.0.1:8080",
                scheduler_enabled=True,
                schedule_start="23:00",
                schedule_end="06:00",
            )
            save_settings(s, cfg_path)
            loaded = load_settings(cfg_path)
            self.assertEqual(loaded.default_connections, 12)
            self.assertEqual(loaded.proxy_url, "http://127.0.0.1:8080")
            self.assertTrue(loaded.scheduler_enabled)

        self.assertTrue(is_within_schedule("23:00", "06:00", datetime(2026, 1, 1, 23, 30)))
        self.assertTrue(is_within_schedule("23:00", "06:00", datetime(2026, 1, 1, 3, 0)))
        self.assertFalse(is_within_schedule("23:00", "06:00", datetime(2026, 1, 1, 14, 0)))
        self.assertGreater(_version_tuple("v0.1.8"), _version_tuple("0.1.7"))


class ServerApiTests(AioHTTPTestCase):
    async def get_application(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.queue = DownloadQueue(
            db_path=Path(self._tmpdir.name) / "q.db",
            download_dir=Path(self._tmpdir.name),
        )
        return create_app(self.queue, api_token="secret-token")

    async def tearDownAsync(self) -> None:
        for task in list(self.queue._tasks.values()):
            task.cancel()
        if self.queue._tasks:
            await asyncio.gather(*self.queue._tasks.values(), return_exceptions=True)
        self._tmpdir.cleanup()

    async def test_health_and_auth_and_crud(self) -> None:
        resp = await self.client.request("GET", "/api/health")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(data["status"], "ok")

        unauth = await self.client.request("GET", "/api/downloads")
        self.assertEqual(unauth.status, 401)

        headers = {"X-PyDM-Token": "secret-token"}
        created = await self.client.request(
            "POST",
            "/api/downloads",
            headers=headers,
            json={"url": "https://example.com/file.iso", "connections": 4},
        )
        self.assertEqual(created.status, 201)
        job = await created.json()

        listed = await self.client.request("GET", "/api/downloads", headers=headers)
        self.assertEqual(listed.status, 200)
        jobs = (await listed.json())["downloads"]
        self.assertEqual(len(jobs), 1)

        deleted = await self.client.request("DELETE", f"/api/downloads/{job['id']}", headers=headers)
        self.assertEqual(deleted.status, 200)


class Phase6FeaturesTests(unittest.TestCase):
    def test_site_profiles_and_cookies_txt(self) -> None:
        from pydm.profiles import match_site_headers, parse_cookies_txt

        cookies_txt = (
            "# Netscape HTTP Cookie File\n"
            ".kaggle.com\tTRUE\t/\tTRUE\t0\tsid\tabc123\n"
            "huggingface.co\tFALSE\t/\tTRUE\t0\thf_token\txyz\n"
        )
        parsed = parse_cookies_txt(cookies_txt)
        self.assertEqual(parsed["kaggle.com"], "sid=abc123")
        self.assertEqual(parsed["huggingface.co"], "hf_token=xyz")

        profiles = {
            "kaggle.com": {"Cookie": "sid=abc123"},
            "api.kaggle.com": {"Authorization": "Bearer k_key"},
        }
        hdrs = match_site_headers("https://api.kaggle.com/v1/data.zip", profiles)
        self.assertEqual(hdrs["Cookie"], "sid=abc123")
        self.assertEqual(hdrs["Authorization"], "Bearer k_key")

    def test_categories_and_safe_extract_zip(self) -> None:
        import zipfile
        from pydm.categories import categorize_filename, safe_extract_zip

        self.assertEqual(categorize_filename("movie.mp4"), "Videos")
        self.assertEqual(categorize_filename("dataset.zip"), "Archives")
        self.assertEqual(categorize_filename("setup.exe"), "Programs")
        self.assertIsNone(categorize_filename("noext"))

        with tempfile.TemporaryDirectory() as tmp:
            zp = Path(tmp) / "sample.zip"
            with zipfile.ZipFile(zp, "w") as zf:
                zf.writestr("hello.txt", "world")
            out_dir = safe_extract_zip(zp)
            self.assertEqual((out_dir / "hello.txt").read_text(encoding="utf-8"), "world")

            bad_zp = Path(tmp) / "evil.zip"
            with zipfile.ZipFile(bad_zp, "w") as zf:
                zf.writestr("../escape.txt", "nope")
            with self.assertRaises(ValueError):
                safe_extract_zip(bad_zp)

    def test_torrent_and_magnet_parsing(self) -> None:
        from pydm.torrent import is_torrent_url, parse_magnet, parse_torrent_bytes

        mag = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Ubuntu%20ISO"
        self.assertTrue(is_torrent_url(mag))
        self.assertTrue(is_torrent_url("https://example.com/linux.torrent"))
        self.assertFalse(is_torrent_url("https://example.com/linux.iso"))

        meta = parse_magnet(mag)
        self.assertEqual(meta["name"], "Ubuntu ISO")
        self.assertEqual(meta["info_hash"], "0123456789abcdef0123456789abcdef01234567")

        raw_tor = b"d4:infod6:lengthi1024e4:name8:test.bin12:piece lengthi16384e6:pieces0:ee"
        tor_meta = parse_torrent_bytes(raw_tor)
        self.assertEqual(tor_meta["name"], "test.bin")
        self.assertEqual(tor_meta["total_size"], 1024)

    def test_queue_categorize_and_duplicate(self) -> None:
        from pydm.queue import DownloadQueue

        with tempfile.TemporaryDirectory() as tmp:
            q = DownloadQueue(
                db_path=Path(tmp) / "q.db",
                download_dir=Path(tmp),
                auto_categorize=True,
                site_profiles={"example.com": {"Authorization": "Bearer tok"}},
            )
            job = q.add_job("https://example.com/archive.zip", auto_start=False)
            self.assertTrue(Path(job.output_path).parent.name == "Archives")
            self.assertEqual(job.headers.get("Authorization"), "Bearer tok")
            self.assertIsNotNone(q.find_duplicate("https://example.com/archive.zip"))

    def test_gdrive_and_social_video_and_multifile_torrent_and_hls_labels(self) -> None:
        from pydm.gdrive import _parse_confirm_form, extract_gdrive_file_id, is_gdrive_url
        from pydm.media import parse_hls_playlist
        from pydm.scanner import scan_with_defender
        from pydm.torrent import parse_torrent_bytes
        from pydm.video import _format_selector, is_social_video_url

        gd = "https://drive.google.com/file/d/1AbCDefGhIjK_123/view?usp=sharing"
        self.assertTrue(is_gdrive_url(gd))
        self.assertEqual(extract_gdrive_file_id(gd), "1AbCDefGhIjK_123")
        html_doc = (
            '<form id="download-form" action="https://drive.usercontent.google.com/download" method="get">'
            '<input type="hidden" name="id" value="1AbCDefGhIjK_123">'
            '<input type="hidden" name="confirm" value="t">'
            '<input type="hidden" name="uuid" value="u-99"></form>'
        )
        resolved = _parse_confirm_form(html_doc, "1AbCDefGhIjK_123")
        self.assertIn("confirm=t", resolved or "")
        self.assertIn("uuid=u-99", resolved or "")

        self.assertTrue(is_social_video_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ"))
        self.assertTrue(is_social_video_url("https://youtu.be/dQw4w9WgXcQ"))
        self.assertFalse(is_social_video_url("https://example.com/file.zip"))
        self.assertIn("mp3", _format_selector("audio"))
        self.assertIn("height<=720", " ".join(_format_selector("720p")))

        m3u8 = (
            "#EXTM3U\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1920x1080\n"
            "1080.m3u8\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720\n"
            "720.m3u8\n"
        )
        pl = parse_hls_playlist(m3u8, "https://cdn.example.com/master.m3u8")
        self.assertEqual(pl.variant_labels[0][1], "1080p")
        self.assertEqual(pl.variant_labels[1][1], "720p")

        multi_tor = (
            b"d4:infod5:filesld6:lengthi100e4:pathl5:a.txteed6:lengthi200e4:pathl3:dir5:b.bineee"
            b"4:name6:bundle12:piece lengthi16384e6:pieces0:ee"
        )
        tmeta = parse_torrent_bytes(multi_tor)
        self.assertEqual(tmeta["total_size"], 300)
        self.assertEqual(len(tmeta["files"]), 2)
        self.assertEqual(tmeta["files"][1]["path"], "dir/b.bin")

        st, _ = asyncio.run(scan_with_defender(Path("notes.txt")))
        self.assertEqual(st, "skipped")

    def test_sidecar_sha256_and_global_speed_limit(self) -> None:
        from pydm.checksum import parse_sha256_text
        from pydm.queue import DownloadQueue

        digest = "a" * 64
        digest2 = "b" * 64
        sums = f"{digest}  other.zip\n{digest2}  target.iso\n"
        self.assertEqual(parse_sha256_text(sums, "target.iso"), digest2)
        self.assertEqual(parse_sha256_text(digest), digest)

        with tempfile.TemporaryDirectory() as tmp:
            q = DownloadQueue(db_path=Path(tmp) / "q.db", download_dir=Path(tmp))
            job = q.add_job("https://example.com/a.bin", max_speed_bps=5_000_000, auto_start=False)
            q.set_global_speed_limit(1_000_000)
            self.assertEqual(q._effective_speed_bps(job), 1_000_000)
            q.set_global_speed_limit(None)
            self.assertEqual(q._effective_speed_bps(job), 5_000_000)

    def test_sqlite_persists_quality_and_scan_status(self) -> None:
        from pydm.queue import DownloadQueue

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "q.db"
            q1 = DownloadQueue(db_path=db, download_dir=Path(tmp))
            job = q1.add_job("https://example.com/vid.mp4", quality="720p", selected_files=[1, 3], auto_start=False)
            job.scan_status = "clean"
            q1._save_job(job)

            q2 = DownloadQueue(db_path=db, download_dir=Path(tmp))
            loaded = q2.get_job(job.id)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded.quality, "720p")
            self.assertEqual(loaded.scan_status, "clean")
            self.assertEqual(loaded.selected_files, [1, 3])

            # Test verify_job_sha256 & clear_completed
            out_file = Path(loaded.output_path)
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_bytes(b"hello")
            loaded.status = "completed"
            q2._save_job(loaded)
            digest, _ = q2.verify_job_sha256(loaded.id)
            self.assertEqual(len(digest), 64)
            self.assertEqual(q2.clear_completed(), 1)
            self.assertIsNone(q2.get_job(loaded.id))

    def test_backup_export_import_and_per_job_speed(self) -> None:
        from pydm.backup import export_backup, import_backup
        from pydm.config import AppSettings
        from pydm.queue import DownloadQueue

        with tempfile.TemporaryDirectory() as tmp:
            q1 = DownloadQueue(db_path=Path(tmp) / "q1.db", download_dir=Path(tmp))
            job = q1.add_job("https://example.com/file.zip", auto_start=False)
            self.assertTrue(q1.set_job_speed_limit(job.id, 256_000))
            self.assertEqual(q1.get_job(job.id).max_speed_bps, 256_000)

            s = AppSettings(download_dir=tmp, daemon_port=9191)
            bak_path = Path(tmp) / "backup.json"
            export_backup(s, q1, bak_path)

            q2 = DownloadQueue(db_path=Path(tmp) / "q2.db", download_dir=Path(tmp))
            restored_s, added = import_backup(bak_path, q2, config_path=Path(tmp) / "config.json")
            self.assertEqual(restored_s.daemon_port, 9191)
            self.assertEqual(added, 1)
            self.assertEqual(q2.get_job(job.id).max_speed_bps, 256_000)


if __name__ == "__main__":
    unittest.main()
