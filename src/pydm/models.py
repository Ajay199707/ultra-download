"""Data models for the segmented download engine."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


@dataclass
class ProbeResult:
    """Metadata discovered by probing a download URL."""

    url: str
    final_url: str
    filename: str
    total_size: Optional[int]
    supports_ranges: bool
    etag: Optional[str] = None
    last_modified: Optional[str] = None


@dataclass
class Segment:
    """Represents a byte-range segment [start, end] (inclusive)."""

    index: int
    start: int
    end: int
    current: int = field(init=False)
    completed: bool = False

    def __post_init__(self) -> None:
        self.current = self.start

    @property
    def total_bytes(self) -> int:
        return self.end - self.start + 1

    @property
    def downloaded_bytes(self) -> int:
        return self.current - self.start


@dataclass
class DownloadConfig:
    """Configuration options for a download job."""

    connections: int = 8
    min_segment_size: int = 256 * 1024  # 256 KiB
    chunk_size: int = 64 * 1024  # 64 KiB
    max_retries: int = 10
    timeout: float = 30.0
    max_speed_bps: Optional[int] = None
    expected_sha256: Optional[str] = None
    proxy_url: Optional[str] = None
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class DownloadResult:
    """Summary returned after a download finishes."""

    output_path: Path
    total_bytes: int
    elapsed_seconds: float
    segments_used: int
    resumed: bool = False
    sha256_verified: Optional[bool] = None
