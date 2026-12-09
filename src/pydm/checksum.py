"""Automatic .sha256 / SHA256SUMS sidecar fetching and parsing."""

from __future__ import annotations

import re
from typing import Optional
from urllib.parse import urljoin

import httpx

_HEX64_RE = re.compile(r"\b([0-9a-fA-F]{64})\b")


def parse_sha256_text(text: str, target_filename: Optional[str] = None) -> Optional[str]:
    """Extract a 64-char SHA-256 hash from a .sha256 or SHA256SUMS file."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not lines:
        return None
    if target_filename:
        fname_lower = target_filename.lower()
        for ln in lines:
            if fname_lower in ln.lower():
                m = _HEX64_RE.search(ln)
                if m:
                    return m.group(1).lower()
    if len(lines) == 1:
        m = _HEX64_RE.search(lines[0])
        if m:
            return m.group(1).lower()
    return None


async def fetch_sidecar_sha256(
    url: str,
    filename: str,
    headers: Optional[dict[str, str]] = None,
    proxy_url: Optional[str] = None,
) -> Optional[str]:
    """Best-effort fetch of <url>.sha256 or SHA256SUMS in the same directory."""
    base_url = url.split("?")[0]
    candidates = [f"{base_url}.sha256", urljoin(base_url, "SHA256SUMS")]
    try:
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=True, proxy=proxy_url or None) as client:
            for cand in candidates:
                resp = await client.get(cand, headers=headers or {})
                if resp.status_code == 200 and len(resp.text) < 256 * 1024:
                    digest = parse_sha256_text(resp.text, target_filename=filename)
                    if digest:
                        return digest
    except Exception:
        pass
    return None
