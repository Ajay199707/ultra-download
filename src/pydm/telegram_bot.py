"""Telegram Bot notifications and remote add-link polling."""

from __future__ import annotations

from typing import Optional

import httpx


async def send_telegram_message(
    bot_token: str,
    chat_id: str,
    text: str,
    proxy_url: Optional[str] = None,
) -> bool:
    """Send a notification message via Telegram Bot API."""
    if not bot_token.strip() or not chat_id.strip():
        return False
    url = f"https://api.telegram.org/bot{bot_token.strip()}/sendMessage"
    try:
        async with httpx.AsyncClient(timeout=10.0, proxy=proxy_url or None) as client:
            resp = await client.post(url, json={"chat_id": chat_id.strip(), "text": text})
            return resp.status_code == 200
    except Exception:
        return False


async def poll_telegram_links(
    bot_token: str,
    allowed_chat_id: str,
    offset: int = 0,
    proxy_url: Optional[str] = None,
) -> tuple[int, list[str]]:
    """Poll Telegram getUpdates for http(s) or magnet: links from the authorized chat."""
    if not bot_token.strip() or not allowed_chat_id.strip():
        return offset, []
    url = f"https://api.telegram.org/bot{bot_token.strip()}/getUpdates"
    links: list[str] = []
    next_offset = offset
    try:
        async with httpx.AsyncClient(timeout=10.0, proxy=proxy_url or None) as client:
            resp = await client.get(url, params={"offset": offset, "timeout": 0})
            if resp.status_code != 200:
                return offset, []
            data = resp.json()
            for upd in data.get("result", []):
                uid = int(upd.get("update_id", 0))
                next_offset = max(next_offset, uid + 1)
                msg = upd.get("message") or {}
                cid = str((msg.get("chat") or {}).get("id", ""))
                if cid != allowed_chat_id.strip():
                    continue
                text = (msg.get("text") or "").strip()
                if text.lower().startswith(("http://", "https://", "magnet:?")) and " " not in text:
                    links.append(text)
    except Exception:
        pass
    return next_offset, links
