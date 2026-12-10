"""Fetch a saved source snapshot from the local filesystem.

Polite HTTP fetching is a separate adapter: this one reads a snapshot that was already downloaded
into `data/raw/`, so tests and manual ingests never touch the network. The capture date travels with
the content in a sidecar `<snapshot>.meta.json` (`captured_at`, ISO 8601 with timezone), never in the
file mtime: a copy that does not preserve mtime would otherwise silently falsify every citation date
of that document. The same sidecar can carry `url`, the absolute address the notes are really
published at, which is what a citation must show when the document itself only links a redirect
thread. A missing or malformed sidecar fails loud instead of guessing.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from poe2_rag.ingestion.application import RawDocument
from poe2_rag.shared.domain import is_absolute_http_url, is_blank

DEFAULT_SOURCE_TYPE = "patch_notes"
METADATA_SUFFIX = ".meta.json"


class LocalSnapshotError(RuntimeError):
    """Raised when a saved snapshot or its capture metadata cannot be read.

    Deliberately not a `DomainError` and not an `IngestionError`: a missing or undecodable file is an
    environment failure, not a malformed value produced by the application.
    """


class NaiveCapturedAtError(ValueError):
    """Raised when an ISO 8601 capture time has no usable timezone offset."""


def parse_captured_at(text: str) -> datetime:
    """Parse an ISO 8601 capture time and require an explicit, usable timezone."""
    captured_at = datetime.fromisoformat(text)
    if captured_at.tzinfo is None or captured_at.utcoffset() is None:
        raise NaiveCapturedAtError(text)
    return captured_at


class LocalFileFetcher:
    """Read a snapshot and its sidecar metadata from disk, and describe it as a `RawDocument`."""

    __slots__ = ("_source_type",)

    def __init__(self, source_type: str = DEFAULT_SOURCE_TYPE) -> None:
        if is_blank(source_type):
            raise LocalSnapshotError("source_type must be a non-blank string")
        self._source_type = source_type

    def fetch(self, locator: str) -> RawDocument:
        """Return the snapshot at `locator` with its sidecar metadata as a `RawDocument`.

        `locator` stays exactly as given so a report can echo it. The real publication address, when
        the sidecar records one, travels separately in `source_url`: the parser prefers it because a
        saved document's own links point at the forum thread the notes were redirected from.
        """
        path = Path(locator)
        try:
            content = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise LocalSnapshotError(f"cannot read snapshot {path}: {exc}") from exc
        except UnicodeDecodeError as exc:
            raise LocalSnapshotError(f"{path} is not valid UTF-8: {exc}") from exc
        metadata = _read_metadata(path)
        return RawDocument(
            locator=locator,
            content=content,
            fetched_at=_read_capture_time(metadata, path),
            source_type=self._source_type,
            source_url=_read_source_url(metadata, path),
        )


def _metadata_path(path: Path) -> Path:
    """Return the sidecar path of a snapshot: `<snapshot>.meta.json`."""
    return path.with_name(path.name + METADATA_SUFFIX)


def _read_metadata(path: Path) -> dict[str, object]:
    """Read and decode the snapshot's sidecar, or fail loud when it is unusable."""
    metadata_path = _metadata_path(path)
    try:
        text = metadata_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise LocalSnapshotError(
            f"cannot read capture metadata {metadata_path}: {exc}; create it with "
            f'{{"captured_at": "<ISO 8601 datetime with timezone>"}}'
        ) from exc
    except UnicodeDecodeError as exc:
        raise LocalSnapshotError(f"{metadata_path} is not valid UTF-8: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LocalSnapshotError(f"{metadata_path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise LocalSnapshotError(f"{metadata_path} must contain a JSON object")
    return data


def _read_capture_time(data: dict[str, object], path: Path) -> datetime:
    """Return the sidecar's `captured_at`, or fail loud when it is unusable."""
    metadata_path = _metadata_path(path)
    value = data.get("captured_at")
    if not isinstance(value, str):
        raise LocalSnapshotError(
            f"{metadata_path}: 'captured_at' must be an ISO 8601 datetime string"
        )
    try:
        return parse_captured_at(value)
    except NaiveCapturedAtError as exc:
        raise LocalSnapshotError(
            f"{metadata_path}: 'captured_at' must include a timezone, got {value!r}"
        ) from exc
    except ValueError as exc:
        raise LocalSnapshotError(
            f"{metadata_path}: 'captured_at' is not a valid ISO 8601 datetime: {value!r}"
        ) from exc


def _read_source_url(data: dict[str, object], path: Path) -> str | None:
    """Return the sidecar's `url`, the address the notes were really published at.

    Absent means the snapshot predates the field, and the parser falls back to the thread link it
    recovers from the document. Present but unusable is a mistake in our own metadata: falling back
    would silently cite the redirect thread again, which is the defect this field exists to fix, so
    it fails loud instead.
    """
    metadata_path = _metadata_path(path)
    value = data.get("url")
    if value is None:
        return None
    if isinstance(value, str) and is_absolute_http_url(value.strip()):
        return value.strip()
    raise LocalSnapshotError(
        f"{metadata_path}: 'url' must be an absolute http(s) URL, got {value!r}"
    )
