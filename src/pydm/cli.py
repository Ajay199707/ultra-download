"""Command-line interface for pydm (download, serve daemon, or launch GUI)."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Optional

from rich.console import Console
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)

from .engine import DownloadPaused, download_file
from .kaggle import parse_kaggle_dataset_url, resolve_kaggle_download
from .media import download_stream, is_stream_url
from .models import DownloadConfig, ProbeResult, Segment
from .queue import DownloadQueue
from .ratelimit import parse_speed_limit
from .server import serve_daemon


def _build_download_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ultraget",
        description="UltraGet - Multi-connection segmented HTTP & streaming media download manager.",
    )
    parser.add_argument(
        "target",
        help="URL to download, or subcommand ('serve' | 'gui').",
    )
    parser.add_argument("-o", "--output", type=Path, default=None, help="Destination file path.")
    parser.add_argument(
        "-n",
        "--connections",
        type=int,
        default=8,
        help="Parallel connections (default: 8).",
    )
    parser.add_argument(
        "--max-speed",
        default=None,
        help="Speed limit, e.g. 500K or 2M.",
    )
    parser.add_argument(
        "--sha256",
        default=None,
        help="Expected SHA-256 hex digest to verify after download.",
    )
    parser.add_argument(
        "--audio-only",
        action="store_true",
        help="Extract MP3 audio when downloading HLS/DASH streams.",
    )
    parser.add_argument(
        "-H",
        "--header",
        action="append",
        default=[],
        metavar="KEY:VALUE",
        help="Extra HTTP header (can be passed multiple times).",
    )
    parser.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout in seconds.")
    return parser


def _build_serve_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pydm serve", description="Run the local PyDM IPC daemon.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=9090, help="Bind port (default: 9090).")
    parser.add_argument("--token", default=None, help="Optional X-PyDM-Token auth secret.")
    parser.add_argument("--dir", type=Path, default=None, help="Default download directory.")
    return parser


def _parse_headers(raw_headers: list[str]) -> dict[str, str]:
    headers: dict[str, str] = {}
    for item in raw_headers:
        if ":" not in item:
            raise ValueError(f"Invalid header format '{item}'. Expected 'Key: Value'.")
        key, value = item.split(":", 1)
        headers[key.strip()] = value.strip()
    return headers


async def _run_download(args: argparse.Namespace, console: Console) -> int:
    headers = _parse_headers(args.header)
    target_url = args.target
    if parse_kaggle_dataset_url(target_url):
        resolved = resolve_kaggle_download(target_url)
        if resolved:
            api_url, default_name, auth_headers = resolved
            target_url = api_url
            headers = {**auth_headers, **headers}
            if args.output is None:
                args.output = Path.cwd() / default_name
            console.print(f"[cyan]Kaggle dataset resolved:[/cyan] {default_name}")

    if is_stream_url(target_url):
        ext = ".mp3" if args.audio_only else ".mp4"
        dest = args.output or Path.cwd() / f"stream{ext}"
        console.print(f"[cyan]Stream detected:[/cyan] {args.target} -> {dest}")
        await download_stream(
            url=args.target,
            output_path=dest,
            connections=max(1, args.connections),
            headers=headers,
            audio_only=args.audio_only,
            on_status=lambda msg: console.print(f"[cyan]{msg}[/cyan]"),
        )
        console.print(f"[green]Done:[/green] {dest}")
        return 0

    max_speed_bps = parse_speed_limit(args.max_speed)
    config = DownloadConfig(
        connections=max(1, args.connections),
        timeout=args.timeout,
        max_speed_bps=max_speed_bps,
        expected_sha256=args.sha256,
        headers=headers,
    )

    progress = Progress(
        SpinnerColumn(),
        TextColumn("[bold blue]{task.description}"),
        BarColumn(),
        "[progress.percentage]{task.percentage:>3.1f}%",
        DownloadColumn(),
        TransferSpeedColumn(),
        TimeRemainingColumn(),
        console=console,
    )

    total_task_id: Optional[int] = None

    def on_probe(probe: ProbeResult) -> None:
        nonlocal total_task_id
        mode = "segmented" if (probe.supports_ranges and probe.total_size) else "single-stream"
        size_label = f"{probe.total_size:,} bytes" if probe.total_size is not None else "unknown size"
        console.print(f"[cyan]File:[/cyan] {probe.filename} ({size_label}, {mode})")
        total_task_id = progress.add_task(probe.filename, total=probe.total_size)

    def on_segments(segments: list[Segment]) -> None:
        if segments:
            console.print(f"[cyan]Connections:[/cyan] {len(segments)} parallel segments")

    def on_progress(_seg_idx: int, written: int, _total: Optional[int]) -> None:
        if total_task_id is not None:
            progress.update(total_task_id, advance=written)

    with progress:
        result = await download_file(
            url=target_url,
            output_path=args.output,
            config=config,
            on_probe=on_probe,
            on_segments=on_segments,
            on_progress=on_progress,
        )

    speed_mb = (result.total_bytes / (1024 * 1024)) / max(result.elapsed_seconds, 1e-6)
    resumed_note = " [resumed]" if result.resumed else ""
    sha_note = " [SHA-256 OK]" if result.sha256_verified else ""
    console.print(
        f"[green]Done{resumed_note}{sha_note}:[/green] {result.output_path} "
        f"({result.total_bytes:,} bytes in {result.elapsed_seconds:.2f}s, "
        f"{speed_mb:.2f} MiB/s, {result.segments_used} connection(s))"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    console = Console()

    if raw_argv and raw_argv[0] == "gui":
        from .gui import main as gui_main

        return gui_main()

    if raw_argv and raw_argv[0] == "serve":
        s_args = _build_serve_parser().parse_args(raw_argv[1:])
        queue = DownloadQueue(download_dir=s_args.dir)
        console.print(f"[green]UltraGet daemon listening on http://{s_args.host}:{s_args.port}[/green]")
        try:
            asyncio.run(serve_daemon(queue=queue, host=s_args.host, port=s_args.port, api_token=s_args.token))
        except KeyboardInterrupt:
            console.print("\n[yellow]Daemon stopped.[/yellow]")
        return 0

    args = _build_download_parser().parse_args(raw_argv)
    try:
        return asyncio.run(_run_download(args, console))
    except (KeyboardInterrupt, DownloadPaused):
        console.print("\n[yellow]Download paused; state saved for resume.[/yellow]")
        return 130
    except Exception as exc:
        console.print(f"[red]Error:[/red] {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
