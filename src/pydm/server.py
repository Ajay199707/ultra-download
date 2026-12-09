"""Local HTTP IPC daemon for browser extension and external integrations."""

from __future__ import annotations

import asyncio
from typing import Optional

from aiohttp import web

from . import __version__
from .queue import DownloadQueue
from .ratelimit import parse_speed_limit
from .winreg_helper import register_native_messaging_host


QUEUE_KEY = web.AppKey("queue", DownloadQueue)


def create_app(queue: DownloadQueue, api_token: Optional[str] = None) -> web.Application:
    """Build the aiohttp web application wired to DownloadQueue."""

    @web.middleware
    async def cors_and_auth(request: web.Request, handler):
        if request.method == "OPTIONS":
            resp = web.Response(status=204)
        else:
            if api_token and request.path != "/api/health":
                provided = request.headers.get("X-PyDM-Token", "")
                if provided != api_token:
                    return web.json_response({"error": "Unauthorized"}, status=401)
            resp = await handler(request)

        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-PyDM-Token"
        return resp

    app = web.Application(middlewares=[cors_and_auth])
    app[QUEUE_KEY] = queue

    async def health(_request: web.Request) -> web.Response:
        return web.json_response({"status": "ok", "version": __version__})

    async def list_downloads(request: web.Request) -> web.Response:
        q = request.app[QUEUE_KEY]
        return web.json_response({"downloads": [j.to_dict() for j in q.list_jobs()]})

    async def add_download(request: web.Request) -> web.Response:
        q = request.app[QUEUE_KEY]
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)

        url = (body.get("url") or "").strip()
        if not url.lower().startswith(("http://", "https://", "magnet:?")):
            return web.json_response({"error": "Valid http(s) or magnet url is required"}, status=400)

        headers = dict(body.get("headers") or {})
        if body.get("cookies") and "Cookie" not in headers:
            headers["Cookie"] = str(body["cookies"])

        max_speed = parse_speed_limit(body.get("max_speed"))
        connections = int(body.get("connections") or 8)
        filename = body.get("filename") or None
        expected_sha256 = body.get("expected_sha256") or None
        quality = str(body.get("quality") or "best")

        job = q.add_job(
            url=url,
            filename=filename,
            connections=connections,
            max_speed_bps=max_speed,
            expected_sha256=expected_sha256,
            headers=headers,
            quality=quality,
            from_extension=True,
        )
        return web.json_response(job.to_dict(), status=201)

    async def pause_download(request: web.Request) -> web.Response:
        q = request.app[QUEUE_KEY]
        ok = q.pause_job(request.match_info["job_id"])
        if not ok:
            return web.json_response({"error": "Job not found or cannot pause"}, status=404)
        return web.json_response({"status": "paused"})

    async def resume_download(request: web.Request) -> web.Response:
        q = request.app[QUEUE_KEY]
        ok = q.resume_job(request.match_info["job_id"])
        if not ok:
            return web.json_response({"error": "Job not found or cannot resume"}, status=404)
        return web.json_response({"status": "queued"})

    async def delete_download(request: web.Request) -> web.Response:
        q = request.app[QUEUE_KEY]
        ok = q.remove_job(request.match_info["job_id"])
        if not ok:
            return web.json_response({"error": "Job not found"}, status=404)
        return web.json_response({"status": "deleted"})

    async def register_extension(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON"}, status=400)
        ext_id = str(body.get("extension_id") or "").strip()
        if not ext_id:
            return web.json_response({"error": "extension_id is required"}, status=400)
        manifest_path = register_native_messaging_host(ext_id)
        return web.json_response({"status": "registered", "manifest": str(manifest_path)})

    app.router.add_get("/api/health", health)
    app.router.add_post("/api/register-extension", register_extension)
    app.router.add_get("/api/downloads", list_downloads)
    app.router.add_post("/api/downloads", add_download)
    app.router.add_post("/api/downloads/{job_id}/pause", pause_download)
    app.router.add_post("/api/downloads/{job_id}/resume", resume_download)
    app.router.add_delete("/api/downloads/{job_id}", delete_download)
    return app


async def serve_daemon(
    queue: Optional[DownloadQueue] = None,
    host: str = "127.0.0.1",
    port: int = 9090,
    api_token: Optional[str] = None,
) -> None:
    """Run the local IPC server until cancelled."""
    q = queue or DownloadQueue()
    app = create_app(q, api_token=api_token)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        await runner.cleanup()
