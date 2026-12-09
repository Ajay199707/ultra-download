"""Google Drive large-file virus-scan confirmation bypass."""

from __future__ import annotations

import html
import re
from typing import Optional
from urllib.parse import parse_qs, urlparse

import httpx


_FILE_ID_PATTERNS = (
    re.compile(r"/file/d/([a-zA-Z0-9_-]+)"),
    re.compile(r"/uc\?.*?\bid=([a-zA-Z0-9_-]+)"),
    re.compile(r"/open\?.*?\bid=([a-zA-Z0-9_-]+)"),
)


def extract_gdrive_file_id(url: str) -> Optional[str]:
    """Extract a Google Drive file ID from share/view/uc URLs, or None."""
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    if host not in ("drive.google.com", "docs.google.com", "drive.usercontent.google.com"):
        return None
    qs = parse_qs(parsed.query)
    if "id" in qs and qs["id"]:
        return qs["id"][0]
    for pat in _FILE_ID_PATTERNS:
        m = pat.search(url)
        if m:
            return m.group(1)
    return None


def is_gdrive_url(url: str) -> bool:
    return extract_gdrive_file_id(url) is not None


def _parse_confirm_form(html_text: str, file_id: str) -> Optional[str]:
    """Extract direct download URL from Google Drive's virus-scan warning HTML."""
    action_m = re.search(r'<form[^>]+id="download-form"[^>]+action="([^"]+)"', html_text)
    if action_m:
        action = html.unescape(action_m.group(1))
        inputs = dict(re.findall(r'<input[^>]+type="hidden"[^>]+name="([^"]+)"[^>]+value="([^"]*)"', html_text))
        if inputs:
            params = "&".join(f"{k}={html.unescape(v)}" for k, v in inputs.items())
            sep = "&" if "?" in action else "?"
            return f"{action}{sep}{params}"
    confirm_m = re.search(r"confirm=([0-9A-Za-z_-]+)", html_text)
    if confirm_m:
        return f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm={confirm_m.group(1)}"
    return None


async def resolve_gdrive_download(
    url: str,
    proxy_url: Optional[str] = None,
) -> tuple[str, Optional[str], dict[str, str]]:
    """Resolve a Google Drive link into a direct download URL bypassing the virus-scan warning."""
    file_id = extract_gdrive_file_id(url)
    if not file_id:
        return url, None, {}

    direct_url = f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t"
    headers: dict[str, str] = {}
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True, proxy=proxy_url or None) as client:
        resp = await client.get(direct_url)
        ctype = (resp.headers.get("content-type") or "").lower()
        if "text/html" in ctype:
            parsed_url = _parse_confirm_form(resp.text, file_id)
            if parsed_url:
                direct_url = parsed_url
        cookie_pairs = [f"{k}={v}" for k, v in resp.cookies.items()]
        if cookie_pairs:
            headers["Cookie"] = "; ".join(cookie_pairs)
        cd = resp.headers.get("content-disposition") or ""
        fn_m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";\r\n]+)"?', cd)
        filename = fn_m.group(1).strip() if fn_m else None
        return str(resp.url) if "text/html" not in ctype else direct_url, filename, headers
