"""Async token-bucket rate limiter and speed string parser."""

from __future__ import annotations

import asyncio
import re
import time
from typing import Optional


def parse_speed_limit(value: str | int | None) -> Optional[int]:
    """Parse a human-readable speed limit (e.g. '500K', '2M', '1.5MB') into bytes/sec."""
    if value is None:
        return None
    if isinstance(value, int):
        return value if value > 0 else None

    raw = value.strip().upper()
    if not raw or raw == "0":
        return None

    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([KMG]?B?)?", raw)
    if not match:
        raise ValueError(f"Invalid speed limit '{value}'. Examples: 500K, 2M, 1.5MB")

    num = float(match.group(1))
    unit = (match.group(2) or "").rstrip("B")
    multipliers = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3}
    bps = int(num * multipliers[unit])
    return bps if bps > 0 else None


class TokenBucketLimiter:
    """Thread/coroutine-safe async token-bucket rate limiter in bytes per second."""

    def __init__(self, rate_bps: int) -> None:
        if rate_bps <= 0:
            raise ValueError("rate_bps must be positive")
        self.rate_bps = float(rate_bps)
        self.capacity = max(float(rate_bps), 64 * 1024.0)
        self._tokens = self.capacity
        self._last_refill = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self, num_bytes: int) -> None:
        """Wait until at least num_bytes tokens are available."""
        if num_bytes <= 0:
            return
        while True:
            async with self._lock:
                now = time.monotonic()
                elapsed = now - self._last_refill
                self._last_refill = now
                self._tokens = min(self.capacity, self._tokens + elapsed * self.rate_bps)

                if self._tokens >= num_bytes:
                    self._tokens -= num_bytes
                    return

                needed = num_bytes - self._tokens
                wait_seconds = needed / self.rate_bps

            await asyncio.sleep(min(wait_seconds, 0.25))
