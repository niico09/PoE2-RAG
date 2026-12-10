"""Shared validation, text rendering and snapshot validity for poe2db page parsers."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from bs4.element import NavigableString, PageElement, Tag

from poe2_rag.ingestion.application import RawDocument
from poe2_rag.shared.domain import PatchCatalog, Validity, is_blank

_SOURCE_TYPE = "poe2db"
_PROPERTY_CLASSES = frozenset({"property", "requirements", "hybridProperty"})
_PUNCTUATION_SPACE = re.compile(r"\s+([,.;:])")


class Poe2dbParseError(RuntimeError):
    """Base class for every failure the poe2db page parsers own."""


class Poe2dbSourceTypeError(Poe2dbParseError):
    """Raised when the document was fetched from a source this parser does not handle."""


class MissingPageUrlError(Poe2dbParseError):
    """Raised when the locator is not the absolute page URL `SourceRef` needs."""


class NaiveFetchedAtError(Poe2dbParseError):
    """Raised when the capture time has no timezone, so its UTC day cannot be known."""


def document_soup(raw: RawDocument) -> BeautifulSoup:
    """Validate the common document contract and parse its HTML exactly once."""
    if raw.source_type != _SOURCE_TYPE:
        raise Poe2dbSourceTypeError(
            f"the parser handles {_SOURCE_TYPE!r}, got {raw.source_type!r}"
        )
    if is_blank(raw.content):
        raise Poe2dbParseError("document is blank")
    return BeautifulSoup(raw.content, "html.parser")


def capture_date(fetched_at: datetime) -> date:
    """Return the UTC day `fetched_at` fell on, rejecting a naive instant instead of guessing a zone.

    A `datetime` without a timezone cannot be converted: assuming UTC or the machine's local zone
    would move the capture across a release boundary and label the page with the wrong patch. The
    exception includes the offset, which the fetcher asserts is present before it reaches here.
    """
    if fetched_at.tzinfo is None or fetched_at.utcoffset() is None:
        raise NaiveFetchedAtError(
            f"fetched_at must be timezone-aware, got {fetched_at!r}: "
            "the capture day decides which patch the page is valid from"
        )
    return fetched_at.astimezone(UTC).date()


def page_url(locator: str) -> str:
    """Return the page URL, rejecting a locator that cannot become a `SourceRef.url`."""
    try:
        parsed = urlparse(locator)
    except ValueError as exc:
        raise MissingPageUrlError(f"locator is not a URL: {locator!r}") from exc
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise MissingPageUrlError(f"locator must be an absolute http(s) URL, got {locator!r}")
    return locator.strip()


def snapshot_validity(catalog: PatchCatalog, captured_on: date) -> Validity:
    """Close a snapshot's range at the first release after its capture patch."""
    valid_from = catalog.current_at(captured_on)
    return Validity(valid_from, catalog.next_release(valid_from))


def describe(name: str, label: str, body: str) -> str:
    """Prefix `body` with the one line that names the entity and the part of its page it holds.

    The dense embedder and the reranker score a chunk's text alone, so this line is what lets
    `Fireball — Properties` answer a question about Fireball's cast time; the lexical index also
    appends the entity name and the section to the text it indexes. `body` keeps the page's own
    rendering, verbatim, because a citation quotes it, and a block that already carries its range
    passes that range as `label` instead of adding a second line.
    """
    return f"{name} — {label}\n{body}"


def property_lines(block: Tag) -> list[str]:
    """Render the property and requirement rows; separators and description are not properties."""
    lines: list[str] = []
    for child in block.find_all(recursive=False):
        if not _classes(child) & _PROPERTY_CLASSES:
            continue
        text = clean_text(inline(child))
        if text:
            lines.append(text)
    return lines


def modifier_lines(block: Tag, class_name: str) -> list[str]:
    """Return the text of every direct modifier of `class_name` inside `block`."""
    return [
        text
        for child in block.find_all(recursive=False)
        if class_name in _classes(child)
        for text in [clean_text(inline(child))]
        if text
    ]


def nested_modifier_lines(block: Tag | None, class_name: str) -> list[str]:
    """Return the text of every nested modifier of `class_name` inside `block`."""
    if not isinstance(block, Tag):
        return []
    return [
        text
        for tag in block.find_all(class_=class_name)
        for text in [clean_text(inline(tag))]
        if text
    ]


def inline(node: PageElement) -> str:
    """Flatten inline markup, turning `<br>` into a space and adding no other separators."""
    if isinstance(node, NavigableString):
        return str(node)
    if isinstance(node, Tag):
        if node.name == "br":
            return " "
        return "".join(inline(child) for child in node.children)
    return ""


def clean_text(text: str) -> str:
    """Collapse whitespace and drop the formatting space the browser does not show before `,`."""
    return _PUNCTUATION_SPACE.sub(r"\1", " ".join(text.split()))


def slugify(text: str) -> str:
    """Case-fold and replace non-alphanumeric runs with dashes, like the patch-notes parser."""
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")


def _classes(tag: PageElement) -> set[str]:
    if not isinstance(tag, Tag):
        return set()
    return set(tag.get("class") or ())
