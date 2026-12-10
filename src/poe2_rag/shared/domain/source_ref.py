"""Provenance of a chunk, used to build citations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import urlsplit

from poe2_rag.shared.domain._text import is_blank
from poe2_rag.shared.domain.errors import InvalidSourceRefError

_ALLOWED_SCHEMES = frozenset({"http", "https"})


@dataclass(frozen=True, slots=True)
class SourceRef:
    """Where a piece of content came from and when it was captured."""

    type: str
    url: str
    captured_at: date

    def __post_init__(self) -> None:
        if is_blank(self.type):
            raise InvalidSourceRefError("type must be a non-blank string")
        if isinstance(self.url, str):
            object.__setattr__(self, "url", self.url.strip())
        if not is_absolute_http_url(self.url):
            raise InvalidSourceRefError(f"url must be an absolute http(s) URL, got {self.url!r}")
        if isinstance(self.captured_at, datetime) or not isinstance(self.captured_at, date):
            raise InvalidSourceRefError(f"captured_at must be a date, got {self.captured_at!r}")


def is_absolute_http_url(value: object) -> bool:
    """Return True when `value` is an absolute http(s) URL with a usable host.

    This is the single definition of that rule: `SourceRef` validates a citation with it,
    `RawDocument` validates `source_url` with it, and the snapshot fetcher uses it to decide whether
    a sidecar's `url` may become a citation. A host carrying whitespace is not a URL, and taking
    only the scheme and a non-empty authority would let `https://exa mple.com` through, which the
    citation would then reject far from the sidecar that caused it.
    """
    if not isinstance(value, str):
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    if parts.scheme not in _ALLOWED_SCHEMES:
        return False
    hostname = parts.hostname
    if not hostname:
        return False
    if any(char.isspace() for char in hostname):
        return False
    return ":" in hostname or all(hostname.split("."))
