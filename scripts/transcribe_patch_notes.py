#!/usr/bin/env python3
"""Transcribe a saved poe2db patch-notes reproduction into a local snapshot.

The source's first ``div.content`` is the notes root. Its HTML is copied without flattening nested
lists; only poe2db's ``(NEW)`` diff markers are removed. The generated document uses the forum
news-post layout that ``PatchNotesParser`` already reads, and its sidecar records both the official
post URL and the mirror route used to obtain the text.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from bs4 import BeautifulSoup

from poe2_rag.ingestion.adapters.outbound.local_file_fetcher import (
    NaiveCapturedAtError,
    parse_captured_at,
)

DEFAULT_RETRIEVED_VIA = "poe2db.tw reproduction (saved local HTML)"
TRANSCRIPTION_NOTE = (
    "The official body is served only by the auth-gated pathofexile2.com SPA, so this snapshot "
    "is a verbatim transcription of the poe2db.tw reproduction into the forum DOM shape "
    "PatchNotesParser expects. Tracker-added '(NEW)' diff markers were removed."
)
_NEW_MARKER = re.compile(r"\s*\(NEW\)")


class TranscriptionError(RuntimeError):
    """An input, metadata, or output failure that the CLI can report without a traceback."""


def _parse_captured_at(value: str) -> datetime:
    """Apply the snapshot capture-time rules to the CLI's error messages."""
    try:
        return parse_captured_at(value)
    except NaiveCapturedAtError as exc:
        raise TranscriptionError(
            f"--captured-at must include a timezone, got {value!r}"
        ) from exc
    except ValueError as exc:
        raise TranscriptionError(
            f"--captured-at must be an ISO 8601 datetime, got {value!r}"
        ) from exc


def _read_input(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise TranscriptionError(f"cannot read input page {path}: {exc}") from exc


def _forum_announcement(soup: BeautifulSoup) -> str | None:
    """Keep the forum redirect link when the mirror includes one for older-parser compatibility."""
    for link in soup.find_all("a", href=True):
        href = str(link["href"])
        if "/forum/view-thread/" in href or "/forum/post-reply/" in href:
            return href
    return None


def _build_snapshot(source: str, official_url: str) -> bytes:
    """Return the complete news-layout document for one saved mirror page."""
    soup = BeautifulSoup(source, "html.parser")
    content = soup.select_one("div.content")
    if content is None:
        raise TranscriptionError(
            "input page has no expected content root: div.content"
        )

    title_node = soup.find("h1")
    if title_node is None:
        raise TranscriptionError("input page has no <h1> patch-notes title")
    title = " ".join(title_node.get_text(" ", strip=True).split())
    if not title:
        raise TranscriptionError("input page has an empty <h1> patch-notes title")

    # Replace text nodes individually. In particular, never flatten an li with get_text(): its
    # nested ul/ol elements are separate notes and must remain nested in the saved document.
    for text_node in list(content.find_all(string=True)):
        if "(NEW)" in text_node:
            text_node.replace_with(_NEW_MARKER.sub("", str(text_node)))

    escaped_title = escape(title, quote=True)
    official_link = (
        f'<a href="{escape(official_url, quote=True)}">{escape(official_url)}</a>'
    )
    forum_url = _forum_announcement(soup)
    if forum_url is None:
        metadata = official_link
    else:
        forum_link = (
            f'<a href="{escape(forum_url, quote=True)}">forum announcement</a>'
        )
        metadata = f"{forum_link}, notes at {official_link}"

    document = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{escaped_title}</title>
<meta property="og:title" content="{escaped_title}">
</head>
<body>
<h1 class="topBar">{escaped_title}</h1>
<table class="forumTable">
<tr class="newsPost">
<td class="post-metadata">{metadata}</td>
<td><div class="content">
{content.decode_contents()}
</div></td>
</tr>
</table>
</body>
</html>
"""
    return document.encode("utf-8")


def _write_snapshot(
    *,
    input_path: Path,
    output_path: Path,
    official_url: str,
    retrieved_via: str,
    captured_at: datetime,
) -> None:
    """Build and write both artifacts, digesting the exact HTML bytes that are stored."""
    if not official_url.strip():
        raise TranscriptionError("--url must be a non-blank official post URL")
    if not retrieved_via.strip():
        raise TranscriptionError("--retrieved-via must be non-blank")

    html_bytes = _build_snapshot(_read_input(input_path), official_url)
    metadata = {
        "captured_at": captured_at.isoformat(),
        "url": official_url,
        "retrieved_via": retrieved_via,
        "sha256": hashlib.sha256(html_bytes).hexdigest(),
        "transcription": TRANSCRIPTION_NOTE,
    }
    sidecar_bytes = (
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")
    sidecar_path = output_path.with_name(output_path.name + ".meta.json")

    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(html_bytes)
        sidecar_path.write_bytes(sidecar_bytes)
    except OSError as exc:
        raise TranscriptionError(f"cannot write snapshot {output_path}: {exc}") from exc


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Transcribe a saved poe2db patch-notes reproduction into the forum news layout "
            "and write its provenance sidecar."
        )
    )
    parser.add_argument("input", type=Path, help="saved local HTML of the poe2db reproduction")
    parser.add_argument("--output", type=Path, required=True, help="snapshot HTML path to write")
    parser.add_argument(
        "--url",
        required=True,
        help="real official pathofexile2.com post URL recorded as provenance",
    )
    parser.add_argument(
        "--retrieved-via",
        default=DEFAULT_RETRIEVED_VIA,
        help=f"mirror route recorded in the sidecar (default: {DEFAULT_RETRIEVED_VIA})",
    )
    parser.add_argument(
        "--captured-at",
        help=(
            "ISO 8601 capture datetime with a timezone, for example "
            "2026-12-10T17:54:59+00:00 (default: now in UTC)"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the CLI, returning 1 for expected failures and leaving usage errors to argparse."""
    args = _argument_parser().parse_args(argv)
    try:
        captured_at = (
            datetime.now(UTC)
            if args.captured_at is None
            else _parse_captured_at(args.captured_at)
        )
        _write_snapshot(
            input_path=args.input,
            output_path=args.output,
            official_url=args.url,
            retrieved_via=args.retrieved_via,
            captured_at=captured_at,
        )
    except TranscriptionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
