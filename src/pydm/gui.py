"""Modern CustomTkinter Desktop GUI for PyDM with live speed graph, cards, and IPC daemon."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from collections import deque
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog
from typing import Optional

import customtkinter as ctk
from PIL import Image, ImageDraw

try:
    import pystray
except Exception:  # pragma: no cover
    pystray = None

from .backup import export_backup, import_backup
from .config import AppSettings, is_within_schedule, load_settings, save_settings
from .kaggle import load_kaggle_credentials, parse_kaggle_dataset_url, save_kaggle_credentials
from .media import ensure_ffmpeg, find_ffmpeg
from .profiles import parse_cookies_txt
from .queue import DownloadJob, DownloadQueue
from .ratelimit import parse_speed_limit
from .server import serve_daemon
from .telegram_bot import poll_telegram_links, send_telegram_message
from .torrent import ensure_aria2c, find_aria2c, is_torrent_url, parse_torrent_bytes
from .updater import UpdateInfo, check_for_updates, download_and_apply_update
from .video import ensure_ytdlp, fetch_video_formats, find_ytdlp, is_social_video_url
from .winreg_helper import (
    is_magnet_handler_registered,
    is_startup_enabled,
    register_magnet_handler,
    set_startup_enabled,
)


def _fmt_bytes(num: Optional[int | float]) -> str:
    if num is None:
        return "—"
    val = float(num)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if val < 1024.0 or unit == "GiB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.1f} GiB"


def _fmt_eta(total_bytes: Optional[int], downloaded: int, speed_bps: float) -> str:
    if not total_bytes or speed_bps <= 1.0 or downloaded >= total_bytes:
        return "—"
    secs = int((total_bytes - downloaded) / speed_bps)
    if secs < 60:
        return f"{secs}s"
    mins, sec = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m {sec}s"
    hrs, mins = divmod(mins, 60)
    return f"{hrs}h {mins}m"


def _fmt_duration(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0:
        return "—"
    if seconds < 60:
        return f"{seconds:.1f}s"
    total_secs = int(round(seconds))
    mins, sec = divmod(total_secs, 60)
    if mins < 60:
        return f"{mins}m {sec}s"
    hrs, mins = divmod(mins, 60)
    return f"{hrs}h {mins}m {sec}s"


def _open_path(path: Path, select_in_folder: bool = False) -> None:
    if sys.platform == "win32":
        if select_in_folder and path.exists():
            subprocess.Popen(["explorer", "/select,", str(path)])
        elif path.exists():
            os.startfile(str(path))
        elif path.parent.exists():
            os.startfile(str(path.parent))
    elif sys.platform == "darwin":
        target = ["-R", str(path)] if select_in_folder else [str(path)]
        subprocess.Popen(["open", *target])
    else:
        target = str(path.parent if select_in_folder else path)
        subprocess.Popen(["xdg-open", target])


STATUS_COLORS = {
    "downloading": ("#2563eb", "#3b82f6"),
    "merging": ("#7c3aed", "#8b5cf6"),
    "queued": ("#64748b", "#94a3b8"),
    "paused": ("#d97706", "#f59e0b"),
    "completed": ("#16a34a", "#22c55e"),
    "failed": ("#dc2626", "#ef4444"),
}


class _DownloadCard(ctk.CTkFrame):
    """Compact, modern card widget representing a single download job."""

    def __init__(self, master, job: DownloadJob, app: "PyDMApp") -> None:
        super().__init__(
            master,
            corner_radius=12,
            fg_color=("#ffffff", "#131b2e"),
            border_width=1,
            border_color=("#e2e8f0", "#1f2a44"),
        )
        self.job_id = job.id
        self.app = app
        self._last_status: Optional[str] = None
        self._segments_expanded = False
        self._seg_rows: list[tuple[ctk.CTkLabel, ctk.CTkProgressBar, ctk.CTkLabel]] = []
        self._empty_seg_msg: Optional[str] = None

        self.grid_columnconfigure(0, weight=1)

        # Row 0: Filename + Status badge
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=12, pady=(9, 3))
        top.grid_columnconfigure(0, weight=1)

        self.title_lbl = ctk.CTkLabel(
            top,
            text=job.filename,
            font=ctk.CTkFont(size=13, weight="bold"),
            anchor="w",
        )
        self.title_lbl.grid(row=0, column=0, sticky="w")

        self._ctx_menu = tk.Menu(self, tearoff=0)
        self._ctx_menu.add_command(label="Copy URL", command=self._copy_url)
        self._ctx_menu.add_command(label="Set Speed Limit...", command=self._set_job_speed)
        self._ctx_menu.add_command(label="Re-check SHA-256", command=self._recheck_sha256)
        self._ctx_menu.add_command(label="Open Folder", command=self._open_folder)
        for w in (self, self.title_lbl):
            w.bind("<Button-3>", self._show_ctx_menu)

        self.status_badge = ctk.CTkLabel(
            top,
            text=job.status.upper(),
            font=ctk.CTkFont(size=10, weight="bold"),
            corner_radius=6,
            padx=7,
            pady=1,
            text_color="#ffffff",
        )
        self.status_badge.grid(row=0, column=1, sticky="e", padx=(8, 0))

        # Row 1: Slim progress bar
        self.progress_bar = ctk.CTkProgressBar(
            self,
            height=5,
            corner_radius=3,
            fg_color=("#e2e8f0", "#1e293b"),
            progress_color=("#2563eb", "#38bdf8"),
        )
        self.progress_bar.grid(row=1, column=0, sticky="ew", padx=12, pady=(2, 3))
        self.progress_bar.set(0.0)

        # Row 2: Compact multi-segment strip
        self.seg_canvas = tk.Canvas(self, height=4, bg="#0d1321", highlightthickness=0)
        self.seg_canvas.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 5))

        # Row 3: Compact metadata + pill action buttons
        bottom = ctk.CTkFrame(self, fg_color="transparent")
        bottom.grid(row=3, column=0, sticky="ew", padx=12, pady=(0, 9))
        bottom.grid_columnconfigure(0, weight=1)

        self.meta_lbl = ctk.CTkLabel(
            bottom,
            text="",
            font=ctk.CTkFont(size=11),
            text_color=("#64748b", "#94a3b8"),
            anchor="w",
            justify="left",
            wraplength=340,
        )
        self.meta_lbl.grid(row=0, column=0, sticky="w", padx=(0, 8))

        self.btn_box = ctk.CTkFrame(bottom, fg_color="transparent")
        self.btn_box.grid(row=0, column=1, sticky="e")

        self.seg_btn = ctk.CTkButton(
            self.btn_box,
            text="Parts ▾",
            width=62,
            height=24,
            corner_radius=6,
            fg_color=("#f1f5f9", "#1e293b"),
            hover_color=("#e2e8f0", "#334155"),
            text_color=("#334155", "#cbd5e1"),
            font=ctk.CTkFont(size=11),
            command=self._toggle_segments,
        )
        self.seg_btn.pack(side="left", padx=(0, 4))

        self.primary_btn = ctk.CTkButton(
            self.btn_box,
            width=64,
            height=24,
            corner_radius=6,
            font=ctk.CTkFont(size=11, weight="bold"),
        )
        self.primary_btn.pack(side="left", padx=(0, 4))

        self.url_btn = ctk.CTkButton(
            self.btn_box,
            text="URL",
            width=42,
            height=24,
            corner_radius=6,
            fg_color=("#f1f5f9", "#1e293b"),
            hover_color=("#e2e8f0", "#334155"),
            text_color=("#334155", "#cbd5e1"),
            font=ctk.CTkFont(size=11),
            command=lambda: self.app.open_update_url_dialog(self.job_id),
        )

        self.folder_btn = ctk.CTkButton(
            self.btn_box,
            text="Folder",
            width=52,
            height=24,
            corner_radius=6,
            fg_color=("#f1f5f9", "#1e293b"),
            hover_color=("#e2e8f0", "#334155"),
            text_color=("#334155", "#cbd5e1"),
            font=ctk.CTkFont(size=11),
            command=lambda: _open_path(Path(job.output_path), select_in_folder=True),
        )
        self.folder_btn.pack(side="left", padx=(0, 4))

        self.remove_btn = ctk.CTkButton(
            self.btn_box,
            text="✕",
            width=26,
            height=24,
            corner_radius=6,
            fg_color="transparent",
            border_width=1,
            border_color=("#cbd5e1", "#334155"),
            hover_color=("#fee2e2", "#7f1d1d"),
            text_color=("#64748b", "#94a3b8"),
            font=ctk.CTkFont(size=11),
            command=lambda: self.app.remove_job(self.job_id),
        )
        self.remove_btn.pack(side="left")

        # Collapsible per-segment breakdown panel
        self.segments_panel = ctk.CTkFrame(self, fg_color=("#f8fafc", "#0d1321"), corner_radius=8)

        self.update_from_job(job)

    def _show_ctx_menu(self, event) -> None:
        try:
            self._ctx_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._ctx_menu.grab_release()

    def _copy_url(self) -> None:
        job = self.app.queue.get_job(self.job_id)
        if not job:
            return
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append(job.url)

    def _set_job_speed(self) -> None:
        raw = simpledialog.askstring(
            "Per-Job Speed Limit",
            "Enter max speed (e.g. 500K, 2M) or leave blank for Unlimited:",
            parent=self.app.root,
        )
        if raw is None:
            return
        try:
            bps = parse_speed_limit(raw.strip() or None)
        except ValueError as exc:
            messagebox.showerror("Invalid Speed", str(exc), parent=self.app.root)
            return
        self.app.loop.call_soon_threadsafe(lambda: self.app.queue.set_job_speed_limit(self.job_id, bps))

    def _open_folder(self) -> None:
        job = self.app.queue.get_job(self.job_id)
        if job:
            _open_path(Path(job.output_path), select_in_folder=True)

    def _recheck_sha256(self) -> None:
        try:
            digest, matches = self.app.queue.verify_job_sha256(self.job_id)
            if matches is True:
                messagebox.showinfo("SHA-256 Verified", f"Matches expected hash:\n{digest}", parent=self.app.root)
            elif matches is False:
                messagebox.showerror("SHA-256 Mismatch", f"Actual hash:\n{digest}", parent=self.app.root)
            else:
                messagebox.showinfo("SHA-256 Computed", f"SHA-256:\n{digest}", parent=self.app.root)
        except Exception as exc:
            messagebox.showerror("SHA-256 Error", str(exc), parent=self.app.root)

    def _toggle_segments(self) -> None:
        self._segments_expanded = not self._segments_expanded
        if self._segments_expanded:
            self.seg_btn.configure(text="Parts ▴")
            self.segments_panel.grid(row=4, column=0, sticky="ew", padx=12, pady=(0, 10))
        else:
            self.seg_btn.configure(text="Parts ▾")
            self.segments_panel.grid_forget()

    def _draw_segment_strip(self, segs: list[dict]) -> None:
        c = self.seg_canvas
        c.delete("all")
        is_dark = ctk.get_appearance_mode() == "Dark"
        c.configure(bg="#131b2e" if is_dark else "#ffffff")
        if not segs:
            return
        w = max(c.winfo_width(), 200)
        h = 4
        n = len(segs)
        gap = 3
        seg_w = max(4.0, (w - gap * (n - 1)) / n)
        for i, seg in enumerate(segs):
            x0 = i * (seg_w + gap)
            x1 = x0 + seg_w
            c.create_rectangle(x0, 0, x1, h, fill="#1e293b" if is_dark else "#e2e8f0", outline="")
            frac = min(1.0, seg["downloaded"] / max(1, seg["total"]))
            if frac > 0:
                fill_color = "#22c55e" if seg["completed"] else "#38bdf8"
                c.create_rectangle(x0, 0, x0 + seg_w * frac, h, fill=fill_color, outline="")

    def _update_segment_rows(self, segs: list[dict], status: str = "", is_single_stream: Optional[bool] = None) -> None:
        if not segs:
            if status == "downloading":
                msg = (
                    "Single-stream mode (1 connection — server does not support byte ranges)."
                    if is_single_stream is True
                    else "Probing server and preparing parallel segments..."
                )
            else:
                msg = "No active segment data (paused or completed)."
            if self._empty_seg_msg != msg or not self.segments_panel.winfo_children():
                self._empty_seg_msg = msg
                for child in self.segments_panel.winfo_children():
                    child.destroy()
                self._seg_rows.clear()
                ctk.CTkLabel(
                    self.segments_panel,
                    text=msg,
                    font=ctk.CTkFont(size=11),
                    text_color=("#475569", "#94a3b8"),
                ).pack(padx=12, pady=8, anchor="w")
            return

        self._empty_seg_msg = None

        if len(self._seg_rows) != len(segs):
            for child in self.segments_panel.winfo_children():
                child.destroy()
            self._seg_rows.clear()
            self.segments_panel.grid_columnconfigure(1, weight=1)
            for idx, seg in enumerate(segs):
                lbl = ctk.CTkLabel(
                    self.segments_panel,
                    text=f"Conn {seg['index'] + 1}",
                    font=ctk.CTkFont(size=11, weight="bold"),
                    width=56,
                    anchor="w",
                )
                lbl.grid(row=idx, column=0, padx=(10, 8), pady=3, sticky="w")
                bar = ctk.CTkProgressBar(self.segments_panel, height=6, corner_radius=3)
                bar.grid(row=idx, column=1, padx=4, pady=3, sticky="ew")
                stat = ctk.CTkLabel(
                    self.segments_panel,
                    text="0%",
                    font=ctk.CTkFont(size=11),
                    text_color=("#475569", "#94a3b8"),
                    width=135,
                    anchor="e",
                )
                stat.grid(row=idx, column=2, padx=(8, 10), pady=3, sticky="e")
                self._seg_rows.append((lbl, bar, stat))

        for seg, (_lbl, bar, stat) in zip(segs, self._seg_rows):
            frac = min(1.0, seg["downloaded"] / max(1, seg["total"]))
            bar.set(frac)
            stat.configure(text=f"{frac * 100:.0f}% ({_fmt_bytes(seg['downloaded'])})")

    def update_from_job(self, job: DownloadJob) -> None:
        data = job.to_dict()
        pct = data["progress_pct"]
        self.title_lbl.configure(text=job.filename)
        if job.status == "completed":
            self.progress_bar.set(1.0)
        elif job.status == "merging":
            self.progress_bar.set(max(0.0, min(1.0, data["merge_pct"] / 100.0)))
        else:
            self.progress_bar.set(max(0.0, min(1.0, pct / 100.0)))

        segs = job.segments_info()
        self._draw_segment_strip(segs)
        if self._segments_expanded:
            self._update_segment_rows(segs, job.status, job.is_single_stream)

        size_part = f"{_fmt_bytes(job.downloaded_bytes)} / {_fmt_bytes(job.total_bytes)}"
        if job.status == "downloading":
            eta = _fmt_eta(job.total_bytes, job.downloaded_bytes, job.speed_bps)
            meta = f"{pct:.1f}%  •  {size_part}  •  {_fmt_bytes(job.speed_bps)}/s  •  ETA {eta}"
        elif job.status == "merging":
            meta = f"Merging parts... {data['merge_pct']:.1f}%  •  {_fmt_bytes(job.total_bytes)}"
        elif job.status == "completed":
            sha_badge = "  •  SHA-256 Verified" if job.sha256_verified else ""
            scan_badge = (
                "  •  Scan Clean"
                if job.scan_status == "clean"
                else ("  •  THREAT DETECTED" if job.scan_status == "threat" else "")
            )
            if job.elapsed_seconds is not None and job.elapsed_seconds > 0 and job.total_bytes:
                avg_bps = job.total_bytes / job.elapsed_seconds
                meta = f"100.0%  •  {_fmt_bytes(job.total_bytes)}  •  Done in {_fmt_duration(job.elapsed_seconds)} ({_fmt_bytes(avg_bps)}/s avg){sha_badge}{scan_badge}"
            else:
                meta = f"100.0%  •  {_fmt_bytes(job.total_bytes)}{sha_badge}{scan_badge}"
        elif job.status == "failed" and job.error:
            err_short = job.error if len(job.error) <= 75 else job.error[:72] + "..."
            meta = f"{pct:.1f}%  •  {size_part}  •  {err_short}"
        else:
            meta = f"{pct:.1f}%  •  {size_part}"
        self.meta_lbl.configure(text=meta)

        if job.status != self._last_status:
            self._last_status = job.status
            color = STATUS_COLORS.get(job.status, ("#64748b", "#64748b"))
            self.status_badge.configure(text=job.status.upper(), fg_color=color)

            if job.status == "merging":
                self.url_btn.pack_forget()
                self.primary_btn.configure(
                    text="Merging",
                    state="disabled",
                    fg_color=("#7c3aed", "#6d28d9"),
                )
            elif job.status in ("downloading", "queued"):
                self.url_btn.pack_forget()
                self.primary_btn.configure(
                    text="Pause",
                    state="normal",
                    fg_color=("#d97706", "#b45309"),
                    hover_color=("#b45309", "#92400e"),
                    command=lambda: self.app.pause_job(self.job_id),
                )
            elif job.status in ("paused", "failed"):
                self.url_btn.pack(side="left", padx=(0, 6), before=self.folder_btn)
                self.primary_btn.configure(
                    text="Resume",
                    state="normal",
                    fg_color=("#2563eb", "#1d4ed8"),
                    hover_color=("#1d4ed8", "#1e40af"),
                    command=lambda: self.app.resume_job(self.job_id),
                )
            else:  # completed
                self.url_btn.pack_forget()
                self.primary_btn.configure(
                    text="Open",
                    state="normal",
                    fg_color=("#16a34a", "#15803d"),
                    hover_color=("#15803d", "#166534"),
                    command=lambda p=Path(job.output_path): _open_path(p, select_in_folder=False),
                )


def _asset_path(name: str) -> Path:
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / "assets" / name
    return Path(__file__).resolve().parents[2] / "assets" / name


def _extension_dir() -> Path:
    """Return a persistent extension folder (copied to ~/.pydm/extension when frozen)."""
    import shutil

    base = getattr(sys, "_MEIPASS", None)
    if base:
        bundled = Path(base) / "extension"
        dest = Path.home() / ".pydm" / "extension"
        if bundled.is_dir():
            shutil.copytree(bundled, dest, dirs_exist_ok=True)
            return dest
    src_ext = Path(__file__).resolve().parents[2] / "extension"
    return src_ext if src_ext.is_dir() else (Path.home() / ".pydm")


class PyDMApp:
    """Modern CustomTkinter desktop application for UltraGet."""

    def __init__(self, root: ctk.CTk, port: Optional[int] = None) -> None:
        self.root = root
        self.settings: AppSettings = load_settings()
        self.port = port or self.settings.daemon_port or 9090
        ctk.set_appearance_mode(self.settings.appearance_mode or "dark")
        ctk.set_default_color_theme("blue")

        self.root.title("UltraGet")
        ico = _asset_path("ultraget.ico")
        if ico.exists() and sys.platform == "win32":
            try:
                self.root.iconbitmap(default=str(ico))
            except Exception:
                pass
        png = _asset_path("ultraget.png")
        if png.exists():
            try:
                self._icon_img = tk.PhotoImage(file=str(png))
                self.root.iconphoto(True, self._icon_img)
            except Exception:
                pass
        self.root.geometry("820x500")
        self.root.minsize(680, 420)

        self.loop = asyncio.new_event_loop()
        try:
            day_bps = parse_speed_limit(self.settings.day_speed_limit or None)
        except ValueError:
            day_bps = None
        self.queue = DownloadQueue(
            download_dir=self.settings.resolved_download_dir(),
            max_concurrent=self.settings.max_concurrent,
            proxy_url=self.settings.proxy_url or None,
            scheduler_enabled=self.settings.scheduler_enabled,
            scheduler_mode=self.settings.scheduler_mode,
            schedule_start=self.settings.schedule_start,
            schedule_end=self.settings.schedule_end,
            day_speed_bps=day_bps,
            auto_categorize=self.settings.auto_categorize,
            auto_extract_archives=self.settings.auto_extract_archives,
            auto_defender_scan=self.settings.auto_defender_scan,
            auto_sha256_sidecar=self.settings.auto_sha256_sidecar,
            site_profiles=self.settings.site_profiles,
            on_external_add=lambda job: self.root.after(0, lambda j=job: self._open_mini_status_dialog(j)),
        )
        self._bg_thread = threading.Thread(target=self._run_async_loop, daemon=True)
        self._bg_thread.start()

        self._filter = "all"
        self._search_var = ctk.StringVar(value="")
        self._cards: dict[str, _DownloadCard] = {}
        self._speed_history: deque[float] = deque([0.0] * 60, maxlen=60)
        self._last_clipboard: str = ""
        self._watch_clipboard = ctk.BooleanVar(value=self.settings.watch_clipboard)
        self._auto_action = ctk.StringVar(value="Off")
        self._had_active = False
        self._schedule_tick_counter = 0
        self._notified_completed: set[str] = {
            j.id for j in self.queue.list_jobs() if j.status == "completed"
        }
        self._tray_icon = None
        self._tray_hint_shown = False
        self._telegram_offset = 0

        self._build_ui()
        self._start_tray()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close_window)
        self.root.after(2500, self._check_updates_silently)
        self.root.after(6000, self._poll_telegram)
        self._refresh_ui()

    def _run_async_loop(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.create_task(serve_daemon(self.queue, host="127.0.0.1", port=self.port))
        self.loop.run_forever()

    def _build_ui(self) -> None:
        self.root.grid_columnconfigure(1, weight=1)
        self.root.grid_rowconfigure(0, weight=1)

        # --- Left Sidebar ---
        sidebar = ctk.CTkFrame(self.root, width=180, corner_radius=0, fg_color=("#f1f5f9", "#090d16"))
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)
        sidebar.grid_rowconfigure(9, weight=1)

        logo = ctk.CTkLabel(sidebar, text="UltraGet", font=ctk.CTkFont(size=20, weight="bold"), text_color=("#2563eb", "#38bdf8"))
        logo.grid(row=0, column=0, padx=14, pady=(16, 0), sticky="w")
        sub = ctk.CTkLabel(sidebar, text="Parallel Downloader", font=ctk.CTkFont(size=11), text_color=("#64748b", "#64748b"))
        sub.grid(row=1, column=0, padx=14, pady=(0, 12), sticky="w")

        add_btn = ctk.CTkButton(
            sidebar,
            text="+  New Download",
            height=34,
            corner_radius=8,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda: self._open_add_dialog(),
        )
        add_btn.grid(row=2, column=0, padx=12, pady=(0, 5), sticky="ew")

        batch_btn = ctk.CTkButton(
            sidebar,
            text="+  Batch URLs",
            height=28,
            corner_radius=8,
            fg_color=("#e2e8f0", "#131b2e"),
            hover_color=("#cbd5e1", "#1e293b"),
            text_color=("#0f172a", "#cbd5e1"),
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._open_batch_dialog,
        )
        batch_btn.grid(row=3, column=0, padx=12, pady=(0, 10), sticky="ew")

        self._filter_btns: dict[str, ctk.CTkButton] = {}
        filters = [
            ("all", "All"),
            ("downloading", "Active"),
            ("paused", "Paused"),
            ("completed", "Done"),
            ("failed", "Failed"),
        ]
        for idx, (key, label) in enumerate(filters, start=4):
            btn = ctk.CTkButton(
                sidebar,
                text=label,
                height=30,
                corner_radius=7,
                anchor="w",
                font=ctk.CTkFont(size=12),
                fg_color="transparent",
                text_color=("#334155", "#cbd5e1"),
                hover_color=("#e2e8f0", "#131b2e"),
                command=lambda k=key: self._set_filter(k),
            )
            btn.grid(row=idx, column=0, padx=10, pady=1, sticky="ew")
            self._filter_btns[key] = btn

        # Bottom sidebar controls
        bottom_side = ctk.CTkFrame(sidebar, fg_color="transparent")
        bottom_side.grid(row=10, column=0, padx=12, pady=12, sticky="sew")

        ctk.CTkLabel(bottom_side, text="On Finish:", font=ctk.CTkFont(size=10), text_color=("#64748b", "#64748b")).pack(anchor="w")
        ctk.CTkOptionMenu(
            bottom_side,
            values=["Off", "Sleep PC", "Shut Down PC"],
            variable=self._auto_action,
            height=26,
            corner_radius=6,
            fg_color=("#e2e8f0", "#131b2e"),
            button_color=("#cbd5e1", "#1e293b"),
            text_color=("#0f172a", "#e2e8f0"),
            font=ctk.CTkFont(size=11),
        ).pack(fill="x", pady=(2, 8))

        clip_sw = ctk.CTkSwitch(
            bottom_side,
            text="Clipboard",
            variable=self._watch_clipboard,
            font=ctk.CTkFont(size=11),
            switch_width=32,
            switch_height=16,
            command=self._on_clipboard_toggle,
        )
        clip_sw.pack(anchor="w", pady=(0, 8))

        self.theme_btn = ctk.CTkButton(
            bottom_side,
            text="Dark Mode" if (self.settings.appearance_mode or "dark").lower() == "light" else "Light Mode",
            height=26,
            corner_radius=6,
            fg_color=("#e2e8f0", "#131b2e"),
            hover_color=("#cbd5e1", "#1e293b"),
            text_color=("#0f172a", "#cbd5e1"),
            font=ctk.CTkFont(size=11),
            command=self._toggle_theme,
        )
        self.theme_btn.pack(fill="x", pady=(0, 5))

        settings_btn = ctk.CTkButton(
            bottom_side,
            text="Settings",
            height=26,
            corner_radius=6,
            fg_color=("#e2e8f0", "#131b2e"),
            hover_color=("#cbd5e1", "#1e293b"),
            text_color=("#0f172a", "#cbd5e1"),
            font=ctk.CTkFont(size=11),
            command=self._open_settings_dialog,
        )
        settings_btn.pack(fill="x")

        # --- Main Content Area ---
        main = ctk.CTkFrame(self.root, corner_radius=0, fg_color=("#f8fafc", "#0d1321"))
        main.grid(row=0, column=1, sticky="nsew")
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(2, weight=1)

        # Top Stats + Live Speed Graph
        header = ctk.CTkFrame(
            main,
            corner_radius=12,
            fg_color=("#ffffff", "#131b2e"),
            border_width=1,
            border_color=("#e2e8f0", "#1f2a44"),
        )
        header.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 6))
        header.grid_columnconfigure(1, weight=1)

        stats_box = ctk.CTkFrame(header, fg_color="transparent")
        stats_box.grid(row=0, column=0, padx=14, pady=10, sticky="w")

        self.speed_lbl = ctk.CTkLabel(
            stats_box, text="0.0 B/s", font=ctk.CTkFont(size=19, weight="bold"), text_color=("#2563eb", "#38bdf8")
        )
        self.speed_lbl.pack(anchor="w")

        self.summary_lbl = ctk.CTkLabel(
            stats_box, text=f"0 active  •  Daemon :{self.port}", font=ctk.CTkFont(size=11), text_color=("#64748b", "#94a3b8")
        )
        self.summary_lbl.pack(anchor="w")

        self.graph_canvas = tk.Canvas(header, height=40, bg="#131b2e", highlightthickness=0)
        self.graph_canvas.grid(row=0, column=1, sticky="ew", padx=(8, 8), pady=10)

        speed_ctrl = ctk.CTkFrame(header, fg_color="transparent")
        speed_ctrl.grid(row=0, column=2, padx=(0, 12), pady=10, sticky="e")
        ctk.CTkLabel(speed_ctrl, text="Speed Cap", font=ctk.CTkFont(size=10), text_color=("#64748b", "#94a3b8")).pack(
            anchor="w"
        )
        self._global_speed_var = ctk.StringVar(value="Unlimited")
        ctk.CTkOptionMenu(
            speed_ctrl,
            values=["Unlimited", "500K", "2M", "5M", "10M", "25M"],
            variable=self._global_speed_var,
            width=96,
            height=24,
            font=ctk.CTkFont(size=11),
            command=self._on_global_speed_change,
        ).pack()

        # Search Bar + Bulk Actions
        search_row = ctk.CTkFrame(main, fg_color="transparent")
        search_row.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 6))
        search_row.grid_columnconfigure(0, weight=1)
        ctk.CTkEntry(
            search_row,
            textvariable=self._search_var,
            placeholder_text="Search downloads by name, URL, or status...",
            height=28,
            corner_radius=8,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 6))
        ctk.CTkButton(
            search_row,
            text="Pause All",
            width=72,
            height=26,
            font=ctk.CTkFont(size=11),
            fg_color=("#e2e8f0", "#1e293b"),
            text_color=("#0f172a", "#cbd5e1"),
            command=lambda: self.loop.call_soon_threadsafe(self.queue.pause_all),
        ).grid(row=0, column=1, padx=(0, 4))
        ctk.CTkButton(
            search_row,
            text="Resume All",
            width=80,
            height=26,
            font=ctk.CTkFont(size=11),
            fg_color=("#e2e8f0", "#1e293b"),
            text_color=("#0f172a", "#cbd5e1"),
            command=lambda: self.loop.call_soon_threadsafe(self.queue.resume_all),
        ).grid(row=0, column=2, padx=(0, 4))
        ctk.CTkButton(
            search_row,
            text="Clear Done",
            width=76,
            height=26,
            font=ctk.CTkFont(size=11),
            fg_color=("#e2e8f0", "#1e293b"),
            text_color=("#0f172a", "#cbd5e1"),
            command=lambda: self.loop.call_soon_threadsafe(self.queue.clear_completed),
        ).grid(row=0, column=3)

        # Scrollable Downloads List
        self.scroll_frame = ctk.CTkScrollableFrame(main, fg_color="transparent")
        self.scroll_frame.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 12))
        self.scroll_frame.grid_columnconfigure(0, weight=1)

        self.empty_lbl = ctk.CTkLabel(
            self.scroll_frame,
            text="No downloads yet.\nClick '+ New Download' or use the browser extension.",
            font=ctk.CTkFont(size=14),
            text_color=("#64748b", "#64748b"),
        )

        self._set_filter("all")

    def _set_filter(self, key: str) -> None:
        self._filter = key
        for k, btn in self._filter_btns.items():
            if k == key:
                btn.configure(fg_color=("#cbd5e1", "#1e293b"))
            else:
                btn.configure(fg_color="transparent")
        self._rebuild_visible_cards()

    def _on_clipboard_toggle(self) -> None:
        self.settings.watch_clipboard = bool(self._watch_clipboard.get())
        save_settings(self.settings)

    def _on_global_speed_change(self, choice: str) -> None:
        bps = None if choice == "Unlimited" else parse_speed_limit(choice)
        self.loop.call_soon_threadsafe(lambda: self.queue.set_global_speed_limit(bps))

    def _toggle_theme(self) -> None:
        current = ctk.get_appearance_mode()
        if current == "Dark":
            ctk.set_appearance_mode("light")
            self.settings.appearance_mode = "light"
            self.theme_btn.configure(text="Dark Mode")
            self.graph_canvas.configure(bg="#ffffff")
        else:
            ctk.set_appearance_mode("dark")
            self.settings.appearance_mode = "dark"
            self.theme_btn.configure(text="Light Mode")
            self.graph_canvas.configure(bg="#131b2e")
        save_settings(self.settings)

    def _choose_folder(self) -> None:
        chosen = filedialog.askdirectory(initialdir=str(self.queue.download_dir))
        if chosen:
            self.queue.download_dir = Path(chosen)
            self.settings.download_dir = chosen
            save_settings(self.settings)
            messagebox.showinfo("Save Folder Updated", f"Downloads will be saved to:\n{chosen}", parent=self.root)

    def _open_add_dialog(self, prefill_url: str = "") -> None:
        dlg = ctk.CTkToplevel(self.root)
        dlg.title("New Download")
        dlg.geometry("630x385")
        dlg.transient(self.root)
        dlg.grab_set()

        dlg.grid_columnconfigure(1, weight=1)
        selected_torrent_files: dict[str, Optional[list[int]]] = {"indices": None}
        format_map: dict[str, str] = {
            "best": "best",
            "1080p": "1080p",
            "720p": "720p",
            "480p": "480p",
            "audio": "audio",
        }

        ctk.CTkLabel(dlg, text="Download URL:", font=ctk.CTkFont(size=13, weight="bold")).grid(
            row=0, column=0, padx=16, pady=(20, 6), sticky="w"
        )
        url_var = ctk.StringVar(value=prefill_url)
        url_entry = ctk.CTkEntry(
            dlg, textvariable=url_var, placeholder_text="https://..., YouTube, .m3u8, magnet:?, or .torrent"
        )
        url_entry.grid(row=0, column=1, padx=(0, 6), pady=(20, 6), sticky="ew")
        url_entry.focus_set()

        def browse_torrent() -> None:
            fp = filedialog.askopenfilename(
                title="Select .torrent file",
                filetypes=[("Torrent files", "*.torrent"), ("All files", "*.*")],
                parent=dlg,
            )
            if not fp:
                return
            url_var.set(fp)
            try:
                meta = parse_torrent_bytes(Path(fp).read_bytes())
                if not name_var.get().strip():
                    name_var.set(meta["name"])
                files = meta.get("files") or []
                if len(files) > 1:
                    selected_torrent_files["indices"] = self._pick_torrent_files(dlg, files)
            except Exception as exc:
                messagebox.showerror("Torrent Error", str(exc), parent=dlg)

        def do_fetch_formats() -> None:
            u = url_var.get().strip()
            if not is_social_video_url(u):
                messagebox.showinfo(
                    "Fetch Formats",
                    "Enter a YouTube or social media video URL first.",
                    parent=dlg,
                )
                return
            fetch_btn.configure(text="Fetching...", state="disabled")

            async def _fetch() -> None:
                try:
                    title, opts = await fetch_video_formats(u, proxy_url=self.settings.proxy_url or None)
                    def _apply() -> None:
                        if title and not name_var.get().strip():
                            name_var.set(title)
                        format_map.clear()
                        labels = []
                        for o in opts:
                            format_map[o["label"]] = o["format_id"]
                            labels.append(o["label"])
                        if labels:
                            quality_menu.configure(values=labels)
                            quality_var.set(labels[1] if len(labels) > 1 else labels[0])
                        fetch_btn.configure(text="Fetch Formats", state="normal")

                    self.root.after(0, _apply)
                except Exception as exc:
                    self.root.after(
                        0,
                        lambda: (
                            fetch_btn.configure(text="Fetch Formats", state="normal"),
                            messagebox.showerror("Format Lookup Failed", str(exc), parent=dlg),
                        ),
                    )

            asyncio.run_coroutine_threadsafe(_fetch(), self.loop)

        url_btns = ctk.CTkFrame(dlg, fg_color="transparent")
        url_btns.grid(row=0, column=2, padx=(0, 16), pady=(20, 6))
        fetch_btn = ctk.CTkButton(url_btns, text="Fetch Formats", width=92, command=do_fetch_formats)
        fetch_btn.pack(side="left", padx=(0, 4))
        ctk.CTkButton(url_btns, text=".torrent", width=62, command=browse_torrent).pack(side="left")

        ctk.CTkLabel(dlg, text="Filename (optional):").grid(row=1, column=0, padx=16, pady=6, sticky="w")
        name_var = ctk.StringVar()
        ctk.CTkEntry(dlg, textvariable=name_var, placeholder_text="Auto-detect from server").grid(
            row=1, column=1, columnspan=2, padx=(0, 16), pady=6, sticky="ew"
        )

        ctk.CTkLabel(dlg, text="Connections:").grid(row=2, column=0, padx=16, pady=6, sticky="w")
        conn_var = ctk.StringVar(value=str(self.settings.default_connections))
        ctk.CTkEntry(dlg, textvariable=conn_var, width=80).grid(row=2, column=1, pady=6, sticky="w")

        ctk.CTkLabel(dlg, text="Video / Stream Quality:").grid(row=3, column=0, padx=16, pady=6, sticky="w")
        q_row = ctk.CTkFrame(dlg, fg_color="transparent")
        q_row.grid(row=3, column=1, columnspan=2, pady=6, sticky="w")
        quality_var = ctk.StringVar(value="best")
        quality_menu = ctk.CTkOptionMenu(
            q_row, values=["best", "1080p", "720p", "480p", "audio"], variable=quality_var, width=180
        )
        quality_menu.pack(side="left", padx=(0, 10))
        playlist_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(q_row, text="Playlist", variable=playlist_var, width=75).pack(side="left", padx=(0, 8))
        subs_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(q_row, text="Subtitles", variable=subs_var, width=85).pack(side="left")

        ctk.CTkLabel(dlg, text="Max Speed (e.g. 2M):").grid(row=4, column=0, padx=16, pady=6, sticky="w")
        speed_var = ctk.StringVar(value=self.settings.default_max_speed)
        ctk.CTkEntry(dlg, textvariable=speed_var, width=120, placeholder_text="Unlimited").grid(
            row=4, column=1, pady=6, sticky="w"
        )

        ctk.CTkLabel(dlg, text="SHA-256 (optional):").grid(row=5, column=0, padx=16, pady=6, sticky="w")
        sha_var = ctk.StringVar(value="")
        ctk.CTkEntry(dlg, textvariable=sha_var, placeholder_text="64-character hex checksum to verify").grid(
            row=5, column=1, columnspan=2, padx=(0, 16), pady=6, sticky="ew"
        )

        def submit() -> None:
            url = url_var.get().strip()
            if not (url.lower().startswith(("http://", "https://")) or is_torrent_url(url)):
                messagebox.showerror("Invalid URL", "Please enter a valid http(s), .torrent, or magnet: URL.", parent=dlg)
                return
            try:
                conns = max(1, int(conn_var.get().strip() or "8"))
                max_bps = parse_speed_limit(speed_var.get().strip() or None)
            except ValueError as exc:
                messagebox.showerror("Invalid Option", str(exc), parent=dlg)
                return

            sha_val = sha_var.get().strip().lower() or None
            if sha_val and not re.fullmatch(r"[0-9a-f]{64}", sha_val):
                messagebox.showerror(
                    "Invalid SHA-256",
                    "SHA-256 must be a 64-character hexadecimal string.",
                    parent=dlg,
                )
                return

            if parse_kaggle_dataset_url(url) and not load_kaggle_credentials():
                if not self._prompt_kaggle_credentials(dlg):
                    return

            fname = name_var.get().strip() or None
            dup = self.queue.find_duplicate(url, fname)
            if dup is not None:
                if dup.status in ("paused", "failed"):
                    if messagebox.askyesno(
                        "Duplicate Download",
                        f"'{dup.filename}' is already in your list ({dup.status}).\nResume existing download instead?",
                        parent=dlg,
                    ):
                        self.resume_job(dup.id)
                        dlg.destroy()
                        return
                else:
                    if not messagebox.askyesno(
                        "Duplicate Download",
                        f"'{dup.filename}' already exists ({dup.status}).\nDownload another copy anyway?",
                        parent=dlg,
                    ):
                        return

            q_choice = format_map.get(quality_var.get().strip(), quality_var.get().strip()) or "best"
            sel_files = selected_torrent_files["indices"]
            pl_flag = bool(playlist_var.get())
            subs_flag = bool(subs_var.get())
            self.loop.call_soon_threadsafe(
                lambda: self.queue.add_job(
                    url=url,
                    filename=fname,
                    connections=conns,
                    max_speed_bps=max_bps,
                    expected_sha256=sha_val,
                    quality=q_choice,
                    selected_files=sel_files,
                    allow_playlist=pl_flag,
                    subtitles=subs_flag,
                )
            )
            dlg.destroy()

        btn_row = ctk.CTkFrame(dlg, fg_color="transparent")
        btn_row.grid(row=6, column=0, columnspan=3, padx=16, pady=(16, 12), sticky="e")
        ctk.CTkButton(btn_row, text="Cancel", fg_color="transparent", border_width=1, command=dlg.destroy).pack(
            side="left", padx=(0, 8)
        )
        ctk.CTkButton(btn_row, text="Start Download", command=submit).pack(side="left")

    def _pick_torrent_files(self, parent, files: list[dict]) -> Optional[list[int]]:
        """Show a checklist dialog to select which files inside a .torrent to download."""
        sub = ctk.CTkToplevel(parent)
        sub.title("Select Torrent Files")
        sub.geometry("460x360")
        sub.transient(parent)
        sub.grab_set()
        sub.grid_columnconfigure(0, weight=1)
        sub.grid_rowconfigure(0, weight=1)

        sf = ctk.CTkScrollableFrame(sub)
        sf.grid(row=0, column=0, padx=12, pady=(12, 6), sticky="nsew")
        vars_list: list[tuple[int, ctk.BooleanVar]] = []
        for f in files:
            var = ctk.BooleanVar(value=True)
            vars_list.append((int(f["index"]), var))
            ctk.CTkCheckBox(
                sf,
                text=f"{f['path']} ({_fmt_bytes(f['length'])})",
                variable=var,
            ).pack(anchor="w", pady=2)

        chosen: dict[str, Optional[list[int]]] = {"res": None}

        def confirm() -> None:
            picked = [idx for idx, v in vars_list if v.get()]
            chosen["res"] = picked if picked and len(picked) < len(vars_list) else None
            sub.destroy()

        btn_f = ctk.CTkFrame(sub, fg_color="transparent")
        btn_f.grid(row=1, column=0, padx=12, pady=(4, 12), sticky="e")
        ctk.CTkButton(btn_f, text="Download All", fg_color="transparent", border_width=1, command=sub.destroy).pack(
            side="left", padx=(0, 8)
        )
        ctk.CTkButton(btn_f, text="Use Selected", command=confirm).pack(side="left")
        parent.wait_window(sub)
        return chosen["res"]

    def _prompt_kaggle_credentials(self, parent) -> bool:
        """Ask the user for Kaggle API credentials once and save to ~/.kaggle/kaggle.json."""
        k_dlg = ctk.CTkToplevel(parent)
        k_dlg.title("Kaggle API Token Required")
        k_dlg.geometry("440x230")
        k_dlg.transient(parent)
        k_dlg.grab_set()
        k_dlg.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            k_dlg,
            text="Kaggle requires an API token (Kaggle → Settings → API → Create New Token).",
            font=ctk.CTkFont(size=12),
            wraplength=400,
            justify="left",
        ).grid(row=0, column=0, columnspan=2, padx=16, pady=(14, 10), sticky="w")

        ctk.CTkLabel(k_dlg, text="Username:").grid(row=1, column=0, padx=16, pady=6, sticky="w")
        u_var = ctk.StringVar()
        u_entry = ctk.CTkEntry(k_dlg, textvariable=u_var, placeholder_text="your_kaggle_username")
        u_entry.grid(row=1, column=1, padx=(0, 16), pady=6, sticky="ew")
        u_entry.focus_set()

        ctk.CTkLabel(k_dlg, text="API Key:").grid(row=2, column=0, padx=16, pady=6, sticky="w")
        k_var = ctk.StringVar()
        ctk.CTkEntry(k_dlg, textvariable=k_var, show="*", placeholder_text="kaggle API key").grid(
            row=2, column=1, padx=(0, 16), pady=6, sticky="ew"
        )

        saved = {"ok": False}

        def save_and_close() -> None:
            u = u_var.get().strip()
            k = k_var.get().strip()
            if not u or not k:
                messagebox.showerror("Missing Fields", "Enter both Username and API Key.", parent=k_dlg)
                return
            save_kaggle_credentials(u, k)
            saved["ok"] = True
            k_dlg.destroy()

        row = ctk.CTkFrame(k_dlg, fg_color="transparent")
        row.grid(row=3, column=0, columnspan=2, padx=16, pady=(14, 12), sticky="e")
        ctk.CTkButton(row, text="Cancel", fg_color="transparent", border_width=1, command=k_dlg.destroy).pack(
            side="left", padx=(0, 8)
        )
        ctk.CTkButton(row, text="Save & Download", command=save_and_close).pack(side="left")

        k_dlg.wait_window()
        return saved["ok"]

    def pause_job(self, job_id: str) -> None:
        self.loop.call_soon_threadsafe(lambda: self.queue.pause_job(job_id))

    def resume_job(self, job_id: str) -> None:
        self.loop.call_soon_threadsafe(lambda: self.queue.resume_job(job_id))

    def remove_job(self, job_id: str) -> None:
        self.loop.call_soon_threadsafe(lambda: self.queue.remove_job(job_id))

    def open_update_url_dialog(self, job_id: str) -> None:
        job = self.queue.get_job(job_id)
        if not job:
            return
        dlg = ctk.CTkToplevel(self.root)
        dlg.title("Update Expired URL")
        dlg.geometry("520x185")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            dlg,
            text=f"File: {job.filename}",
            font=ctk.CTkFont(size=12, weight="bold"),
        ).grid(row=0, column=0, columnspan=2, padx=16, pady=(14, 6), sticky="w")

        ctk.CTkLabel(dlg, text="New URL:").grid(row=1, column=0, padx=16, pady=6, sticky="w")
        url_var = ctk.StringVar(value=job.url)
        entry = ctk.CTkEntry(dlg, textvariable=url_var)
        entry.grid(row=1, column=1, padx=(0, 16), pady=6, sticky="ew")
        entry.focus_set()
        entry.select_range(0, tk.END)

        def save_and_resume() -> None:
            new_url = url_var.get().strip()
            if not new_url.startswith(("http://", "https://")):
                messagebox.showerror("Invalid URL", "Please enter a valid http(s) URL.", parent=dlg)
                return
            if parse_kaggle_dataset_url(new_url) and not load_kaggle_credentials():
                if not self._prompt_kaggle_credentials(dlg):
                    return
            self.loop.call_soon_threadsafe(lambda: self.queue.update_job_url(job_id, new_url, auto_resume=True))
            dlg.destroy()

        row = ctk.CTkFrame(dlg, fg_color="transparent")
        row.grid(row=2, column=0, columnspan=2, padx=16, pady=(16, 12), sticky="e")
        ctk.CTkButton(row, text="Cancel", fg_color="transparent", border_width=1, command=dlg.destroy).pack(
            side="left", padx=(0, 8)
        )
        ctk.CTkButton(row, text="Save & Resume", command=save_and_resume).pack(side="left")

    def _open_batch_dialog(self) -> None:
        dlg = ctk.CTkToplevel(self.root)
        dlg.title("Batch Download (Multiple URLs)")
        dlg.geometry("540x360")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.grid_columnconfigure(1, weight=1)
        dlg.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(dlg, text="Paste URLs (one per line):", font=ctk.CTkFont(size=13, weight="bold")).grid(
            row=0, column=0, columnspan=3, padx=16, pady=(14, 6), sticky="w"
        )
        textbox = ctk.CTkTextbox(dlg, corner_radius=8)
        textbox.grid(row=1, column=0, columnspan=3, padx=16, pady=(0, 10), sticky="nsew")
        textbox.focus_set()

        ctk.CTkLabel(dlg, text="Connections:").grid(row=2, column=0, padx=16, pady=4, sticky="w")
        conn_var = ctk.StringVar(value="8")
        ctk.CTkEntry(dlg, textvariable=conn_var, width=70).grid(row=2, column=1, pady=4, sticky="w")

        ctk.CTkLabel(dlg, text="Max Speed:").grid(row=3, column=0, padx=16, pady=4, sticky="w")
        speed_var = ctk.StringVar(value="")
        ctk.CTkEntry(dlg, textvariable=speed_var, width=110, placeholder_text="Unlimited").grid(
            row=3, column=1, pady=4, sticky="w"
        )

        def queue_all() -> None:
            raw_lines = textbox.get("1.0", tk.END).splitlines()
            urls = [ln.strip() for ln in raw_lines if ln.strip().startswith(("http://", "https://"))]
            if not urls:
                messagebox.showerror("No Valid URLs", "Paste at least one http(s) URL.", parent=dlg)
                return
            try:
                conns = max(1, int(conn_var.get().strip() or "8"))
                max_bps = parse_speed_limit(speed_var.get().strip() or None)
            except ValueError as exc:
                messagebox.showerror("Invalid Option", str(exc), parent=dlg)
                return

            if any(parse_kaggle_dataset_url(u) for u in urls) and not load_kaggle_credentials():
                if not self._prompt_kaggle_credentials(dlg):
                    return

            def enqueue() -> None:
                for u in urls:
                    self.queue.add_job(url=u, connections=conns, max_speed_bps=max_bps)

            self.loop.call_soon_threadsafe(enqueue)
            dlg.destroy()

        btn_row = ctk.CTkFrame(dlg, fg_color="transparent")
        btn_row.grid(row=4, column=0, columnspan=3, padx=16, pady=(10, 14), sticky="e")
        ctk.CTkButton(btn_row, text="Cancel", fg_color="transparent", border_width=1, command=dlg.destroy).pack(
            side="left", padx=(0, 8)
        )
        ctk.CTkButton(btn_row, text="Queue All", command=queue_all).pack(side="left")

    def _create_tray_image(self) -> Image.Image:
        png = _asset_path("ultraget.png")
        if png.exists():
            try:
                return Image.open(png).convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
            except Exception:
                pass
        img = Image.new("RGBA", (64, 64), (15, 23, 42, 255))
        draw = ImageDraw.Draw(img)
        draw.polygon([(34, 8), (18, 36), (30, 36), (26, 54), (46, 26), (34, 26)], fill=(56, 189, 248, 255))
        return img

    def _start_tray(self) -> None:
        if pystray is None:
            return
        try:
            menu = pystray.Menu(
                pystray.MenuItem("Show UltraGet", lambda _icon, _item: self.root.after(0, self._show_window), default=True),
                pystray.MenuItem("Pause All", lambda _icon, _item: self.loop.call_soon_threadsafe(self.queue.pause_all)),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Exit UltraGet", lambda _icon, _item: self.root.after(0, self._quit_app)),
            )
            self._tray_icon = pystray.Icon("UltraGet", self._create_tray_image(), "UltraGet", menu=menu)
            threading.Thread(target=self._tray_icon.run, daemon=True).start()
        except Exception:
            self._tray_icon = None

    def _show_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _on_close_window(self) -> None:
        if self._tray_icon is not None:
            self.root.withdraw()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self._notify("Running in system tray. Right-click the tray icon to exit.")
        else:
            self._quit_app()

    def _quit_app(self) -> None:
        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
            self._tray_icon = None
        try:
            self.loop.call_soon_threadsafe(self.queue.pause_all)
            self.loop.call_soon_threadsafe(self.loop.stop)
        except Exception:
            pass
        self.root.destroy()

    def _notify(self, message: str, title: str = "UltraGet") -> None:
        if self._tray_icon is not None:
            try:
                self._tray_icon.notify(message, title)
            except Exception:
                pass

    def _trigger_power_action(self, action: str) -> None:
        dlg = ctk.CTkToplevel(self.root)
        dlg.title(f"Auto Action: {action}")
        dlg.geometry("380x160")
        dlg.attributes("-topmost", True)
        cancelled = {"flag": False}
        secs = {"val": 10}

        lbl = ctk.CTkLabel(
            dlg,
            text=f"All downloads finished.\n{action} in {secs['val']} seconds...",
            font=ctk.CTkFont(size=13, weight="bold"),
        )
        lbl.pack(padx=20, pady=(22, 14))

        def cancel() -> None:
            cancelled["flag"] = True
            dlg.destroy()

        ctk.CTkButton(dlg, text="Cancel", command=cancel).pack()

        def tick() -> None:
            if cancelled["flag"]:
                return
            secs["val"] -= 1
            if secs["val"] <= 0:
                dlg.destroy()
                if sys.platform == "win32":
                    if action == "Shut Down PC":
                        subprocess.Popen(["shutdown", "/s", "/t", "5"])
                    elif action == "Sleep PC":
                        subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
                return
            lbl.configure(text=f"All downloads finished.\n{action} in {secs['val']} seconds...")
            dlg.after(1000, tick)

    def _open_settings_dialog(self) -> None:
        dlg = ctk.CTkToplevel(self.root)
        dlg.title("UltraGet Settings")
        dlg.geometry("540x635")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(dlg, text="Save Folder:").grid(row=0, column=0, padx=16, pady=(14, 6), sticky="w")
        dir_var = ctk.StringVar(value=str(self.queue.download_dir))
        ctk.CTkEntry(dlg, textvariable=dir_var).grid(row=0, column=1, padx=(0, 6), pady=(14, 6), sticky="ew")
        ctk.CTkButton(
            dlg,
            text="Browse",
            width=70,
            command=lambda: dir_var.set(filedialog.askdirectory(initialdir=dir_var.get()) or dir_var.get()),
        ).grid(row=0, column=2, padx=(0, 16), pady=(14, 6))

        ctk.CTkLabel(dlg, text="Default Connections:").grid(row=1, column=0, padx=16, pady=5, sticky="w")
        conns_var = ctk.StringVar(value=str(self.settings.default_connections))
        ctk.CTkEntry(dlg, textvariable=conns_var, width=80).grid(row=1, column=1, pady=5, sticky="w")

        ctk.CTkLabel(dlg, text="Max Concurrent / Port:").grid(row=2, column=0, padx=16, pady=5, sticky="w")
        conc_port_row = ctk.CTkFrame(dlg, fg_color="transparent")
        conc_port_row.grid(row=2, column=1, columnspan=2, pady=5, sticky="w")
        conc_var = ctk.StringVar(value=str(self.settings.max_concurrent))
        ctk.CTkEntry(conc_port_row, textvariable=conc_var, width=60).pack(side="left", padx=(0, 12))
        ctk.CTkLabel(conc_port_row, text="Daemon Port:").pack(side="left", padx=(0, 6))
        port_var = ctk.StringVar(value=str(self.settings.daemon_port))
        ctk.CTkEntry(conc_port_row, textvariable=port_var, width=70).pack(side="left")

        ctk.CTkLabel(dlg, text="Default Max Speed:").grid(row=3, column=0, padx=16, pady=5, sticky="w")
        spd_var = ctk.StringVar(value=self.settings.default_max_speed)
        ctk.CTkEntry(dlg, textvariable=spd_var, width=120, placeholder_text="e.g. 5M").grid(row=3, column=1, pady=5, sticky="w")

        ctk.CTkLabel(dlg, text="Proxy URL (optional):").grid(row=4, column=0, padx=16, pady=5, sticky="w")
        proxy_var = ctk.StringVar(value=self.settings.proxy_url)
        ctk.CTkEntry(dlg, textvariable=proxy_var, placeholder_text="http://127.0.0.1:8080 or socks5://...").grid(
            row=4, column=1, columnspan=2, padx=(0, 16), pady=5, sticky="ew"
        )

        cat_var = ctk.BooleanVar(value=self.settings.auto_categorize)
        ctk.CTkSwitch(dlg, text="Auto-categorize downloads into subfolders (Videos, Archives...)", variable=cat_var).grid(
            row=5, column=0, columnspan=3, padx=16, pady=(8, 4), sticky="w"
        )

        ext_var = ctk.BooleanVar(value=self.settings.auto_extract_archives)
        ctk.CTkSwitch(dlg, text="Auto-extract .zip archives on completion", variable=ext_var).grid(
            row=6, column=0, columnspan=3, padx=16, pady=4, sticky="w"
        )

        scan_var = ctk.BooleanVar(value=self.settings.auto_defender_scan)
        ctk.CTkSwitch(dlg, text="Auto-scan downloaded files with Windows Defender", variable=scan_var).grid(
            row=7, column=0, columnspan=3, padx=16, pady=4, sticky="w"
        )

        sha_sidecar_var = ctk.BooleanVar(value=self.settings.auto_sha256_sidecar)
        ctk.CTkSwitch(dlg, text="Auto-verify .sha256 / SHA256SUMS sidecar files", variable=sha_sidecar_var).grid(
            row=8, column=0, columnspan=3, padx=16, pady=4, sticky="w"
        )

        win_row = ctk.CTkFrame(dlg, fg_color="transparent")
        win_row.grid(row=9, column=0, columnspan=3, padx=16, pady=4, sticky="w")
        startup_var = ctk.BooleanVar(value=is_startup_enabled())
        ctk.CTkSwitch(win_row, text="Start with Windows", variable=startup_var).pack(side="left", padx=(0, 14))
        magnet_var = ctk.BooleanVar(value=is_magnet_handler_registered())
        ctk.CTkSwitch(win_row, text="Handle magnet: links", variable=magnet_var).pack(side="left")

        sched_var = ctk.BooleanVar(value=self.settings.scheduler_enabled)
        ctk.CTkSwitch(dlg, text="Enable Download Scheduler (HH:MM)", variable=sched_var).grid(
            row=10, column=0, columnspan=3, padx=16, pady=(8, 4), sticky="w"
        )

        sched_row = ctk.CTkFrame(dlg, fg_color="transparent")
        sched_row.grid(row=11, column=0, columnspan=3, padx=16, pady=4, sticky="w")
        ctk.CTkLabel(sched_row, text="Fast Start:").pack(side="left")
        start_var = ctk.StringVar(value=self.settings.schedule_start)
        ctk.CTkEntry(sched_row, textvariable=start_var, width=68).pack(side="left", padx=(6, 12))
        ctk.CTkLabel(sched_row, text="Stop:").pack(side="left")
        end_var = ctk.StringVar(value=self.settings.schedule_end)
        ctk.CTkEntry(sched_row, textvariable=end_var, width=68).pack(side="left", padx=(6, 12))

        mode_row = ctk.CTkFrame(dlg, fg_color="transparent")
        mode_row.grid(row=12, column=0, columnspan=3, padx=16, pady=4, sticky="w")
        ctk.CTkLabel(mode_row, text="Outside Window:").pack(side="left")
        mode_var = ctk.StringVar(value=self.settings.scheduler_mode or "pause_outside")
        ctk.CTkOptionMenu(mode_row, values=["pause_outside", "bandwidth_profile"], variable=mode_var, width=155).pack(
            side="left", padx=(6, 12)
        )
        ctk.CTkLabel(mode_row, text="Day Speed:").pack(side="left")
        day_spd_var = ctk.StringVar(value=self.settings.day_speed_limit or "2M")
        ctk.CTkEntry(mode_row, textvariable=day_spd_var, width=70).pack(side="left", padx=(6, 0))

        extra_row = ctk.CTkFrame(dlg, fg_color="transparent")
        extra_row.grid(row=13, column=0, columnspan=3, padx=16, pady=(10, 4), sticky="ew")
        ctk.CTkButton(
            extra_row,
            text="Site Profiles / cookies.txt",
            fg_color=("#e2e8f0", "#1e293b"),
            text_color=("#0f172a", "#e2e8f0"),
            command=lambda: self._open_site_profiles_dialog(dlg),
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            extra_row,
            text="Telegram Bot",
            fg_color=("#e2e8f0", "#1e293b"),
            text_color=("#0f172a", "#e2e8f0"),
            command=lambda: self._open_telegram_dialog(dlg),
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            extra_row,
            text="Extension",
            width=80,
            fg_color=("#e2e8f0", "#1e293b"),
            text_color=("#0f172a", "#e2e8f0"),
            command=lambda: _open_path(_extension_dir()),
        ).pack(side="left", padx=(0, 8))

        def install_helpers() -> None:
            async def _install() -> None:
                errs = []
                for name, fn in (("ffmpeg", ensure_ffmpeg), ("aria2c", ensure_aria2c), ("yt-dlp", ensure_ytdlp)):
                    try:
                        await fn()
                    except Exception as exc:
                        errs.append(f"{name}: {exc}")
                self.root.after(
                    0,
                    lambda: (
                        messagebox.showerror("Helper Install", "\n".join(errs), parent=dlg)
                        if errs
                        else messagebox.showinfo("Helpers Ready", "ffmpeg, aria2c, and yt-dlp are installed!", parent=dlg)
                    ),
                )

            asyncio.run_coroutine_threadsafe(_install(), self.loop)

        helpers_ok = sum(1 for x in (find_ffmpeg(), find_aria2c(), find_ytdlp()) if x)
        ctk.CTkButton(
            extra_row,
            text=f"Helpers ({helpers_ok}/3)",
            width=95,
            fg_color=("#e2e8f0", "#1e293b"),
            text_color=("#0f172a", "#e2e8f0"),
            command=install_helpers,
        ).pack(side="left")

        def save_all() -> None:
            try:
                conns = max(1, min(16, int(conns_var.get().strip() or "8")))
                conc = max(1, min(10, int(conc_var.get().strip() or "3")))
                dport = max(1024, min(65535, int(port_var.get().strip() or "9090")))
                parse_speed_limit(spd_var.get().strip() or None)
                day_bps = parse_speed_limit(day_spd_var.get().strip() or None)
                if sched_var.get():
                    is_within_schedule(start_var.get(), end_var.get())
            except ValueError as exc:
                messagebox.showerror("Invalid Setting", str(exc), parent=dlg)
                return

            self.settings.download_dir = dir_var.get().strip()
            self.settings.default_connections = conns
            self.settings.max_concurrent = conc
            self.settings.daemon_port = dport
            self.settings.default_max_speed = spd_var.get().strip()
            self.settings.proxy_url = proxy_var.get().strip()
            self.settings.auto_categorize = bool(cat_var.get())
            self.settings.auto_extract_archives = bool(ext_var.get())
            self.settings.auto_defender_scan = bool(scan_var.get())
            self.settings.auto_sha256_sidecar = bool(sha_sidecar_var.get())
            self.settings.scheduler_enabled = bool(sched_var.get())
            self.settings.scheduler_mode = mode_var.get().strip()
            self.settings.schedule_start = start_var.get().strip()
            self.settings.schedule_end = end_var.get().strip()
            self.settings.day_speed_limit = day_spd_var.get().strip()
            save_settings(self.settings)

            set_startup_enabled(bool(startup_var.get()))
            register_magnet_handler(bool(magnet_var.get()))

            self.queue.download_dir = self.settings.resolved_download_dir()
            self.queue.max_concurrent = conc
            self.queue.proxy_url = self.settings.proxy_url or None
            self.queue.auto_categorize = self.settings.auto_categorize
            self.queue.auto_extract_archives = self.settings.auto_extract_archives
            self.queue.auto_defender_scan = self.settings.auto_defender_scan
            self.queue.auto_sha256_sidecar = self.settings.auto_sha256_sidecar
            self.queue.scheduler_enabled = self.settings.scheduler_enabled
            self.queue.scheduler_mode = self.settings.scheduler_mode
            self.queue.schedule_start = self.settings.schedule_start
            self.queue.schedule_end = self.settings.schedule_end
            self.queue.day_speed_bps = day_bps
            self.loop.call_soon_threadsafe(self.queue.apply_schedule_tick)
            dlg.destroy()

        def do_export() -> None:
            fp = filedialog.asksaveasfilename(
                title="Export UltraGet Backup",
                defaultextension=".json",
                initialfile="ultraget_backup.json",
                filetypes=[("JSON files", "*.json")],
                parent=dlg,
            )
            if fp:
                export_backup(self.settings, self.queue, Path(fp))
                messagebox.showinfo("Backup Exported", f"Saved backup to:\n{fp}", parent=dlg)

        def do_import() -> None:
            fp = filedialog.askopenfilename(
                title="Import UltraGet Backup",
                filetypes=[("JSON files", "*.json")],
                parent=dlg,
            )
            if not fp:
                return
            try:
                new_settings, added = import_backup(Path(fp), self.queue)
                self.settings = new_settings
                messagebox.showinfo("Backup Imported", f"Restored settings and {added} download entries.", parent=dlg)
                dlg.destroy()
            except Exception as exc:
                messagebox.showerror("Import Failed", str(exc), parent=dlg)

        btn_row = ctk.CTkFrame(dlg, fg_color="transparent")
        btn_row.grid(row=14, column=0, columnspan=3, padx=16, pady=(14, 12), sticky="ew")
        ctk.CTkButton(
            btn_row,
            text="Check Updates",
            width=105,
            fg_color=("#e2e8f0", "#1e293b"),
            text_color=("#0f172a", "#e2e8f0"),
            command=lambda: self._check_updates_manual(dlg),
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            btn_row,
            text="Export",
            width=64,
            fg_color=("#e2e8f0", "#1e293b"),
            text_color=("#0f172a", "#e2e8f0"),
            command=do_export,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            btn_row,
            text="Import",
            width=64,
            fg_color=("#e2e8f0", "#1e293b"),
            text_color=("#0f172a", "#e2e8f0"),
            command=do_import,
        ).pack(side="left")
        ctk.CTkButton(btn_row, text="Save", command=save_all).pack(side="right")
        ctk.CTkButton(btn_row, text="Cancel", fg_color="transparent", border_width=1, command=dlg.destroy).pack(
            side="right", padx=(0, 8)
        )

    def _open_site_profiles_dialog(self, parent) -> None:
        dlg = ctk.CTkToplevel(parent)
        dlg.title("Site Profiles & Cookies")
        dlg.geometry("500x360")
        dlg.transient(parent)
        dlg.grab_set()
        dlg.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(dlg, text="Domain (e.g. huggingface.co):").grid(row=0, column=0, padx=14, pady=(14, 6), sticky="w")
        dom_var = ctk.StringVar()
        ctk.CTkEntry(dlg, textvariable=dom_var).grid(row=0, column=1, padx=(0, 14), pady=(14, 6), sticky="ew")

        ctk.CTkLabel(dlg, text="Authorization / Bearer Token:").grid(row=1, column=0, padx=14, pady=6, sticky="w")
        auth_var = ctk.StringVar()
        ctk.CTkEntry(dlg, textvariable=auth_var, placeholder_text="Bearer hf_...").grid(
            row=1, column=1, padx=(0, 14), pady=6, sticky="ew"
        )

        ctk.CTkLabel(dlg, text="Cookie Header (optional):").grid(row=2, column=0, padx=14, pady=6, sticky="w")
        cookie_var = ctk.StringVar()
        ctk.CTkEntry(dlg, textvariable=cookie_var, placeholder_text="session=...; token=...").grid(
            row=2, column=1, padx=(0, 14), pady=6, sticky="ew"
        )

        status_lbl = ctk.CTkLabel(
            dlg,
            text=f"Saved domains: {', '.join(sorted(self.settings.site_profiles.keys())) or 'None'}",
            wraplength=460,
            justify="left",
            text_color=("#64748b", "#94a3b8"),
        )
        status_lbl.grid(row=3, column=0, columnspan=2, padx=14, pady=(10, 6), sticky="w")

        def import_cookies_file() -> None:
            fp = filedialog.askopenfilename(title="Select cookies.txt", filetypes=[("Text files", "*.txt"), ("All files", "*.*")], parent=dlg)
            if not fp:
                return
            parsed = parse_cookies_txt(Path(fp).read_text(encoding="utf-8", errors="replace"))
            for dom, cookie_str in parsed.items():
                prof = self.settings.site_profiles.setdefault(dom, {})
                prof["Cookie"] = cookie_str
            save_settings(self.settings)
            self.queue.site_profiles = dict(self.settings.site_profiles)
            status_lbl.configure(text=f"Imported {len(parsed)} domains. Saved: {', '.join(sorted(self.settings.site_profiles.keys()))}")

        def save_profile() -> None:
            dom = dom_var.get().strip().lower().lstrip(".")
            if not dom:
                messagebox.showerror("Missing Domain", "Enter a domain name.", parent=dlg)
                return
            hdrs = self.settings.site_profiles.setdefault(dom, {})
            if auth_var.get().strip():
                hdrs["Authorization"] = auth_var.get().strip()
            if cookie_var.get().strip():
                hdrs["Cookie"] = cookie_var.get().strip()
            save_settings(self.settings)
            self.queue.site_profiles = dict(self.settings.site_profiles)
            status_lbl.configure(text=f"Saved domains: {', '.join(sorted(self.settings.site_profiles.keys()))}")
            dom_var.set("")
            auth_var.set("")
            cookie_var.set("")

        def delete_profile() -> None:
            dom = dom_var.get().strip().lower().lstrip(".")
            if not dom or dom not in self.settings.site_profiles:
                messagebox.showerror("Not Found", "Enter a saved domain name to delete.", parent=dlg)
                return
            self.settings.site_profiles.pop(dom, None)
            save_settings(self.settings)
            self.queue.site_profiles = dict(self.settings.site_profiles)
            status_lbl.configure(text=f"Saved domains: {', '.join(sorted(self.settings.site_profiles.keys())) or 'None'}")
            dom_var.set("")

        btn_row = ctk.CTkFrame(dlg, fg_color="transparent")
        btn_row.grid(row=4, column=0, columnspan=2, padx=14, pady=(18, 12), sticky="ew")
        ctk.CTkButton(btn_row, text="Import cookies.txt", command=import_cookies_file).pack(side="left")
        ctk.CTkButton(
            btn_row,
            text="Delete Domain",
            fg_color=("#dc2626", "#991b1b"),
            hover_color=("#b91c1c", "#7f1d1d"),
            command=delete_profile,
        ).pack(side="left", padx=(8, 0))
        ctk.CTkButton(btn_row, text="Close", fg_color="transparent", border_width=1, command=dlg.destroy).pack(side="right")
        ctk.CTkButton(btn_row, text="Save Domain", command=save_profile).pack(side="right", padx=(0, 8))

    def _check_updates_silently(self) -> None:
        async def _check() -> None:
            try:
                info = await check_for_updates(proxy_url=self.settings.proxy_url or None)
                if info:
                    self.root.after(0, lambda: self._prompt_update(info))
            except Exception:
                pass

        asyncio.run_coroutine_threadsafe(_check(), self.loop)

    def _check_updates_manual(self, parent) -> None:
        async def _check() -> None:
            try:
                info = await check_for_updates(proxy_url=self.settings.proxy_url or None)
                if info:
                    self.root.after(0, lambda: self._prompt_update(info, parent))
                else:
                    self.root.after(
                        0,
                        lambda: messagebox.showinfo("Up to Date", "You are running the latest version of UltraGet.", parent=parent),
                    )
            except Exception as exc:
                self.root.after(
                    0,
                    lambda: messagebox.showerror("Update Check Failed", str(exc), parent=parent),
                )

        asyncio.run_coroutine_threadsafe(_check(), self.loop)

    def _open_telegram_dialog(self, parent) -> None:
        dlg = ctk.CTkToplevel(parent)
        dlg.title("Telegram Bot Remote")
        dlg.geometry("460x240")
        dlg.transient(parent)
        dlg.grab_set()
        dlg.grid_columnconfigure(1, weight=1)

        en_var = ctk.BooleanVar(value=self.settings.telegram_enabled)
        ctk.CTkSwitch(dlg, text="Enable Telegram Notifications & Remote Links", variable=en_var).grid(
            row=0, column=0, columnspan=2, padx=14, pady=(14, 8), sticky="w"
        )
        ctk.CTkLabel(dlg, text="Bot Token:").grid(row=1, column=0, padx=14, pady=6, sticky="w")
        tok_var = ctk.StringVar(value=self.settings.telegram_bot_token)
        ctk.CTkEntry(dlg, textvariable=tok_var, show="*").grid(row=1, column=1, padx=(0, 14), pady=6, sticky="ew")

        ctk.CTkLabel(dlg, text="Chat ID:").grid(row=2, column=0, padx=14, pady=6, sticky="w")
        cid_var = ctk.StringVar(value=self.settings.telegram_chat_id)
        ctk.CTkEntry(dlg, textvariable=cid_var).grid(row=2, column=1, padx=(0, 14), pady=6, sticky="ew")

        def save_tg() -> None:
            self.settings.telegram_enabled = bool(en_var.get())
            self.settings.telegram_bot_token = tok_var.get().strip()
            self.settings.telegram_chat_id = cid_var.get().strip()
            save_settings(self.settings)
            if self.settings.telegram_enabled:
                asyncio.run_coroutine_threadsafe(
                    send_telegram_message(
                        self.settings.telegram_bot_token,
                        self.settings.telegram_chat_id,
                        "UltraGet connected!",
                        proxy_url=self.settings.proxy_url or None,
                    ),
                    self.loop,
                )
            dlg.destroy()

        def test_tg() -> None:
            tok = tok_var.get().strip()
            cid = cid_var.get().strip()
            if not tok or not cid:
                messagebox.showerror("Missing Fields", "Enter both Bot Token and Chat ID.", parent=dlg)
                return

            async def _send() -> None:
                ok = await send_telegram_message(
                    tok, cid, "UltraGet test message!", proxy_url=self.settings.proxy_url or None
                )
                self.root.after(
                    0,
                    lambda: (
                        messagebox.showinfo("Success", "Test message sent to Telegram!", parent=dlg)
                        if ok
                        else messagebox.showerror("Failed", "Could not send message. Check Token & Chat ID.", parent=dlg)
                    ),
                )

            asyncio.run_coroutine_threadsafe(_send(), self.loop)

        btn_row = ctk.CTkFrame(dlg, fg_color="transparent")
        btn_row.grid(row=3, column=0, columnspan=2, padx=14, pady=(18, 12), sticky="ew")
        ctk.CTkButton(
            btn_row,
            text="Test",
            width=70,
            fg_color=("#e2e8f0", "#1e293b"),
            text_color=("#0f172a", "#e2e8f0"),
            command=test_tg,
        ).pack(side="left")
        ctk.CTkButton(btn_row, text="Save", command=save_tg).pack(side="right")
        ctk.CTkButton(btn_row, text="Cancel", fg_color="transparent", border_width=1, command=dlg.destroy).pack(
            side="right", padx=(0, 8)
        )

    def _poll_telegram(self) -> None:
        if self.settings.telegram_enabled and self.settings.telegram_bot_token and self.settings.telegram_chat_id:
            async def _poll() -> None:
                self._telegram_offset, links = await poll_telegram_links(
                    self.settings.telegram_bot_token,
                    self.settings.telegram_chat_id,
                    offset=self._telegram_offset,
                    proxy_url=self.settings.proxy_url or None,
                )
                for link in links:
                    job = self.queue.add_job(url=link, connections=self.settings.default_connections)
                    await send_telegram_message(
                        self.settings.telegram_bot_token,
                        self.settings.telegram_chat_id,
                        f"Queued: {job.filename}",
                        proxy_url=self.settings.proxy_url or None,
                    )

            asyncio.run_coroutine_threadsafe(_poll(), self.loop)
        self.root.after(8000, self._poll_telegram)

    def _prompt_update(self, info: UpdateInfo, parent=None) -> None:
        if getattr(sys, "frozen", False) and info.exe_url:
            if messagebox.askyesno(
                "Update Available",
                f"UltraGet {info.latest_version} is available.\nDownload, install, and relaunch automatically?",
                parent=parent or self.root,
            ):
                async def _apply() -> None:
                    try:
                        await download_and_apply_update(info.exe_url, proxy_url=self.settings.proxy_url or None)
                        self.root.after(0, self._quit_app)
                    except Exception as exc:
                        self.root.after(
                            0,
                            lambda: messagebox.showerror("Self-Update Failed", str(exc), parent=parent or self.root),
                        )

                asyncio.run_coroutine_threadsafe(_apply(), self.loop)
        elif messagebox.askyesno(
            "Update Available",
            f"UltraGet {info.latest_version} is available on GitHub.\nOpen the download page?",
            parent=parent or self.root,
        ):
            webbrowser.open(info.exe_url or info.release_url)

    def _rebuild_visible_cards(self) -> None:
        for card in self._cards.values():
            card.destroy()
        self._cards.clear()

    def _draw_speed_graph(self) -> None:
        c = self.graph_canvas
        c.delete("all")
        w = max(c.winfo_width(), 200)
        h = max(c.winfo_height(), 50)
        peak = max(max(self._speed_history), 1024.0)

        points: list[float] = []
        n = len(self._speed_history)
        for i, val in enumerate(self._speed_history):
            x = (i / max(1, n - 1)) * w
            y = h - 4 - ((val / peak) * (h - 10))
            points.extend([x, y])

        if len(points) >= 4:
            poly = [0, h, *points, w, h]
            c.create_polygon(poly, fill="#1e3a5f", outline="")
            c.create_line(*points, fill="#38bdf8", width=2, smooth=True)

    def _check_clipboard(self) -> None:
        if not self._watch_clipboard.get():
            return
        try:
            text = self.root.clipboard_get().strip()
        except tk.TclError:
            return
        if text != self._last_clipboard and (text.startswith(("http://", "https://", "magnet:?"))) and " " not in text:
            self._last_clipboard = text
            if messagebox.askyesno("URL Detected in Clipboard", f"Download this URL?\n\n{text}", parent=self.root):
                self._open_add_dialog(prefill_url=text)

    def _open_mini_status_dialog(self, job: DownloadJob) -> None:
        """Open a compact XDM-style floating download status dialog for browser-triggered jobs."""
        dlg = ctk.CTkToplevel(self.root)
        dlg.title("UltraGet — Downloading")
        dlg.geometry("440x185")
        dlg.resizable(False, False)
        dlg.attributes("-topmost", True)
        dlg.grid_columnconfigure(0, weight=1)

        top = ctk.CTkFrame(dlg, fg_color="transparent")
        top.grid(row=0, column=0, padx=16, pady=(14, 6), sticky="ew")
        top.grid_columnconfigure(0, weight=1)
        name_lbl = ctk.CTkLabel(top, text=job.filename, font=ctk.CTkFont(size=13, weight="bold"), anchor="w")
        name_lbl.grid(row=0, column=0, sticky="w")
        badge = ctk.CTkLabel(
            top,
            text=job.status.upper(),
            font=ctk.CTkFont(size=10, weight="bold"),
            corner_radius=6,
            padx=7,
            pady=1,
            text_color="#ffffff",
            fg_color=STATUS_COLORS.get(job.status, ("#64748b", "#64748b")),
        )
        badge.grid(row=0, column=1, padx=(8, 0), sticky="e")

        pbar = ctk.CTkProgressBar(dlg, height=8, corner_radius=4)
        pbar.set(0.0)
        pbar.grid(row=1, column=0, padx=16, pady=(4, 6), sticky="ew")

        meta_lbl = ctk.CTkLabel(dlg, text="Connecting...", font=ctk.CTkFont(size=11), text_color=("#64748b", "#94a3b8"), anchor="w")
        meta_lbl.grid(row=2, column=0, padx=16, pady=(0, 10), sticky="ew")

        btn_row = ctk.CTkFrame(dlg, fg_color="transparent")
        btn_row.grid(row=3, column=0, padx=16, pady=(0, 14), sticky="ew")

        def open_main() -> None:
            self._show_window()
            dlg.destroy()

        ctk.CTkButton(
            btn_row,
            text="Show Main App",
            width=110,
            fg_color=("#e2e8f0", "#1e293b"),
            text_color=("#0f172a", "#e2e8f0"),
            command=open_main,
        ).pack(side="left")

        ctk.CTkButton(
            btn_row,
            text="Close",
            width=70,
            fg_color="transparent",
            border_width=1,
            command=dlg.destroy,
        ).pack(side="right")

        folder_btn = ctk.CTkButton(
            btn_row,
            text="Folder",
            width=70,
            fg_color=("#e2e8f0", "#1e293b"),
            text_color=("#0f172a", "#e2e8f0"),
            command=lambda: _open_path(Path(job.output_path), select_in_folder=True),
        )
        folder_btn.pack(side="right", padx=(0, 6))

        act_btn = ctk.CTkButton(btn_row, text="Pause", width=80, command=lambda: self.pause_job(job.id))
        act_btn.pack(side="right", padx=(0, 6))

        def refresh_mini() -> None:
            if not dlg.winfo_exists():
                return
            cur = self.queue.get_job(job.id)
            if cur is None:
                dlg.destroy()
                return
            data = cur.to_dict()
            name_lbl.configure(text=cur.filename)
            badge.configure(text=cur.status.upper(), fg_color=STATUS_COLORS.get(cur.status, ("#64748b", "#64748b")))
            if cur.status == "completed":
                pbar.set(1.0)
                meta_lbl.configure(text=f"100.0%  •  {_fmt_bytes(cur.total_bytes)}  •  Completed")
                act_btn.configure(text="Open", fg_color=("#16a34a", "#15803d"), command=lambda p=Path(cur.output_path): _open_path(p, False))
            elif cur.status in ("paused", "failed"):
                pbar.set(max(0.0, min(1.0, data["progress_pct"] / 100.0)))
                err = f"  •  {cur.error[:45]}" if cur.error else ""
                meta_lbl.configure(text=f"{data['progress_pct']:.1f}%  •  {_fmt_bytes(cur.downloaded_bytes)} / {_fmt_bytes(cur.total_bytes)}{err}")
                act_btn.configure(text="Resume", fg_color=("#2563eb", "#1d4ed8"), command=lambda: self.resume_job(cur.id))
            else:
                pbar.set(max(0.0, min(1.0, data["progress_pct"] / 100.0)))
                eta = _fmt_eta(cur.total_bytes, cur.downloaded_bytes, cur.speed_bps)
                meta_lbl.configure(
                    text=f"{data['progress_pct']:.1f}%  •  {_fmt_bytes(cur.downloaded_bytes)} / {_fmt_bytes(cur.total_bytes)}  •  {_fmt_bytes(cur.speed_bps)}/s  •  ETA {eta}"
                )
                act_btn.configure(text="Pause", fg_color=("#d97706", "#b45309"), command=lambda: self.pause_job(cur.id))
            dlg.after(300, refresh_mini)

        refresh_mini()

    def _refresh_ui(self) -> None:
        jobs = self.queue.list_jobs()
        query = self._search_var.get().strip().lower()
        visible = [
            j
            for j in jobs
            if (
                self._filter == "all"
                or j.status == self._filter
                or (self._filter == "downloading" and j.status == "merging")
            )
            and (
                not query
                or query in j.filename.lower()
                or query in j.url.lower()
                or query in j.status.lower()
            )
        ]

        # Update sidebar counts
        counts = {"all": len(jobs), "downloading": 0, "paused": 0, "completed": 0, "failed": 0}
        total_speed = 0.0
        for j in jobs:
            if j.status == "merging":
                counts["downloading"] += 1
            elif j.status in counts:
                counts[j.status] += 1
            if j.status == "downloading":
                total_speed += j.speed_bps

        labels = {
            "all": "All",
            "downloading": "Active",
            "paused": "Paused",
            "completed": "Done",
            "failed": "Failed",
        }
        for k, btn in self._filter_btns.items():
            btn.configure(text=f"{labels[k]} ({counts[k]})")

        self._speed_history.append(total_speed)
        self.speed_lbl.configure(text=f"{_fmt_bytes(total_speed)}/s" if total_speed > 0 else "0.0 B/s")
        self.summary_lbl.configure(
            text=f"{counts['downloading']} active  •  {counts['completed']} done  •  :{self.port}"
        )
        self._draw_speed_graph()

        # Completion toast notifications
        for j in jobs:
            if j.status == "completed" and j.id not in self._notified_completed:
                self._notified_completed.add(j.id)
                self._notify(f"Completed: {j.filename}")
                if self.settings.telegram_enabled and self.settings.telegram_bot_token and self.settings.telegram_chat_id:
                    asyncio.run_coroutine_threadsafe(
                        send_telegram_message(
                            self.settings.telegram_bot_token,
                            self.settings.telegram_chat_id,
                            f"Completed: {j.filename}",
                            proxy_url=self.settings.proxy_url or None,
                        ),
                        self.loop,
                    )

        # Auto-action (Sleep / Shut Down) when active queue finishes
        active_now = sum(1 for j in jobs if j.status in ("downloading", "queued", "merging"))
        if active_now > 0:
            self._had_active = True
        elif self._had_active and active_now == 0:
            self._had_active = False
            action = self._auto_action.get()
            if action != "Off":
                self._auto_action.set("Off")
                self._trigger_power_action(action)

        visible_ids = {j.id for j in visible}
        for jid in list(self._cards.keys()):
            if jid not in visible_ids:
                self._cards.pop(jid).destroy()

        if not visible:
            self.empty_lbl.grid(row=0, column=0, pady=60)
        else:
            self.empty_lbl.grid_forget()
            for row_idx, job in enumerate(visible):
                card = self._cards.get(job.id)
                if card is None:
                    card = _DownloadCard(self.scroll_frame, job, self)
                    self._cards[job.id] = card
                else:
                    card.update_from_job(job)
                card.grid(row=row_idx, column=0, sticky="ew", padx=4, pady=5)

        self._schedule_tick_counter += 1
        if self._schedule_tick_counter % 15 == 0 and self.queue.scheduler_enabled:
            self.loop.call_soon_threadsafe(self.queue.apply_schedule_tick)

        self._check_clipboard()
        self.root.after(300, self._refresh_ui)


def _handle_native_host() -> int:
    """Handle one Chrome/Edge Native Messaging launch request and spawn UltraGet."""
    import json
    import struct

    if getattr(sys, "stdin", None) and getattr(sys.stdin, "buffer", None):
        raw_len = sys.stdin.buffer.read(4)
        if len(raw_len) == 4:
            msg_len = struct.unpack("<I", raw_len)[0]
            if 0 < msg_len < 1024 * 1024:
                sys.stdin.buffer.read(msg_len)

    cmd = [sys.executable, "--minimized"] if getattr(sys, "frozen", False) else [sys.executable, "-m", "pydm.gui", "--minimized"]
    flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    child_env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"TCL_LIBRARY", "TK_LIBRARY", "TIX_LIBRARY", "_MEIPASS2"} and not k.startswith("_PYI_")
    }
    child_env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    try:
        subprocess.Popen(
            cmd,
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags if sys.platform == "win32" else 0,
            close_fds=True,
        )
    except Exception:
        pass

    if getattr(sys, "stdout", None) and getattr(sys.stdout, "buffer", None):
        reply = json.dumps({"ok": True}).encode("utf-8")
        sys.stdout.buffer.write(struct.pack("<I", len(reply)) + reply)
        sys.stdout.buffer.flush()
    return 0


def main() -> int:
    args = sys.argv[1:]
    if "--native-host" in args or any(a.startswith("chrome-extension://") for a in args):
        return _handle_native_host()
    minimized = "--minimized" in args
    url_arg = next((a for a in args if a != "--minimized" and (a.startswith(("http://", "https://", "magnet:?")) or is_torrent_url(a))), None)

    root = ctk.CTk()
    if minimized:
        root.withdraw()
    app = PyDMApp(root)
    if minimized:
        root.after(50, root.withdraw)
    if url_arg:
        root.after(400, lambda u=url_arg: app._open_add_dialog(prefill_url=u))
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
