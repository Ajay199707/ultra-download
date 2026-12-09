"""Domain-based header/cookie profiles and Netscape cookies.txt parser."""

from __future__ import annotations

from urllib.parse import urlparse


def parse_cookies_txt(text: str) -> dict[str, str]:
    """Parse a Netscape cookies.txt string into {domain: 'name=val; ...'}."""
    grouped: dict[str, list[str]] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_") :]
        elif line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain = parts[0].lstrip(".").lower()
        name = parts[5].strip()
        value = parts[6].strip()
        if not domain or not name:
            continue
        grouped.setdefault(domain, []).append(f"{name}={value}")
    return {dom: "; ".join(pairs) for dom, pairs in grouped.items()}


def match_site_headers(url: str, profiles: dict[str, dict[str, str]]) -> dict[str, str]:
    """Return merged headers for the URL's host from saved site profiles."""
    if not profiles:
        return {}
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return {}

    matched: dict[str, str] = {}
    # Match broadest parent domain first so more specific subdomains override.
    candidates: list[tuple[int, dict[str, str]]] = []
    for domain, hdrs in profiles.items():
        clean_dom = domain.strip().lstrip(".").lower()
        if not clean_dom or not isinstance(hdrs, dict):
            continue
        if host == clean_dom or host.endswith("." + clean_dom):
            candidates.append((len(clean_dom), hdrs))

    candidates.sort(key=lambda item: item[0])
    for _length, hdrs in candidates:
        for k, v in hdrs.items():
            if k and v:
                matched[str(k)] = str(v)
    return matched
