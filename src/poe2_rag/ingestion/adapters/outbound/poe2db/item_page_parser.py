"""Parse one poe2db unique-item page into properties and modifier chunks.

The item marker is a non-gem popup with `.itemHeader .itemName` and a `.Stats` block containing
`.explicitMod`. The item name excludes the following `.typeLine`, which holds the base type. Property
and requirement rows keep their rendered text, while `.implicitMod` and `.explicitMod` become separate
sections. Only the shared clean-modifier rule produces structured values; ranges and conditionals stay
available in chunk text without inventing a numeric value.

Validity and provenance follow the gem parser: `fetched_at` must be timezone-aware, its UTC date selects
`catalog.current_at(...)`, and the range closes at the next declared release. The source URL is the
absolute HTTP(S) locator supplied by the fetcher.
"""

from __future__ import annotations

from bs4 import BeautifulSoup
from bs4.element import Tag

from poe2_rag.ingestion.adapters.outbound.poe2db.modifiers import parse_modifiers
from poe2_rag.ingestion.adapters.outbound.poe2db.page_text import (
    Poe2dbParseError,
    capture_date,
    clean_text,
    describe,
    document_soup,
    inline,
    modifier_lines,
    nested_modifier_lines,
    page_url,
    property_lines,
    slugify,
    snapshot_validity,
)
from poe2_rag.ingestion.application import RawDocument
from poe2_rag.shared.domain import Chunk, EntityRef, Modifier, PatchCatalog, SourceRef

_SOURCE_TYPE = "poe2db"


class NotAnItemPageError(Poe2dbParseError):
    """Raised when the document lacks the item header, name or stats region."""


class EmptyItemPageError(Poe2dbParseError):
    """Raised when an item page has no properties or modifiers that can form a chunk."""


class Poe2dbItemPageParser:
    """Turn one unique-item page into `properties`, `implicit-modifiers` and `explicit-modifiers`."""

    __slots__ = ("_catalog",)

    def __init__(self, catalog: PatchCatalog) -> None:
        self._catalog = catalog

    def parse(self, raw: RawDocument) -> tuple[Chunk, ...]:
        """Parse one item capture, valid from its capture patch up to the next release."""
        return self.parse_soup(raw, document_soup(raw))

    def parse_soup(self, raw: RawDocument, soup: BeautifulSoup) -> tuple[Chunk, ...]:
        """Parse an already validated and parsed item document."""
        captured_on = capture_date(raw.fetched_at)
        url = page_url(raw.locator)

        if isinstance(soup.find(class_="GemPopup"), Tag):
            raise NotAnItemPageError("item parser received a gem page")
        header = soup.find(class_="itemHeader")
        if not isinstance(header, Tag):
            raise NotAnItemPageError("item page has no header")
        name = _item_name(header)
        properties = _stats_block(header)
        if properties is None:
            raise NotAnItemPageError(f"item page {name!r} has no Stats block")

        sections = _sections(properties, name)
        if not sections:
            raise EmptyItemPageError(f"item page {name!r} has no properties or modifiers")
        entity = EntityRef("item", slugify(name), name)
        validity = snapshot_validity(self._catalog, captured_on)
        source = SourceRef(_SOURCE_TYPE, url, captured_on)
        return tuple(
            Chunk(entity, validity, section, text, source, (), modifiers)
            for section, text, modifiers in sections
        )


def _item_name(header: Tag) -> str:
    """Return the unique name, never the base-type line that follows it."""
    for item_name in header.find_all(class_="itemName"):
        classes = item_name.get("class") or ()
        if "typeLine" in classes:
            continue
        name = clean_text(inline(item_name))
        if name:
            return name
    raise NotAnItemPageError("item block has no name")


def _stats_block(header: Tag) -> Tag | None:
    """Keep stats from the same popup as the item name, ignoring unrelated page regions."""
    popup = header.find_parent(class_="newItemPopup")
    if not isinstance(popup, Tag):
        popup = header.parent if isinstance(header.parent, Tag) else None
    if popup is None:
        return None
    content = popup.find(class_="content")
    scope = content if isinstance(content, Tag) else popup
    stats = scope.find(class_="Stats")
    return stats if isinstance(stats, Tag) else None


def _sections(stats: Tag, name: str) -> list[tuple[str, str, tuple[Modifier, ...]]]:
    sections: list[tuple[str, str, tuple[Modifier, ...]]] = []
    properties = property_lines(stats)
    if properties:
        sections.append(
            ("properties", describe(name, "Properties", "\n".join(properties)), ())
        )

    implicit = nested_modifier_lines(stats, "implicitMod")
    if implicit:
        sections.append(
            (
                "implicit-modifiers",
                describe(name, "Implicit Modifiers", "\n".join(implicit)),
                parse_modifiers(implicit),
            )
        )

    explicit = modifier_lines(stats, "explicitMod")
    if explicit:
        sections.append(
            (
                "explicit-modifiers",
                describe(name, "Explicit Modifiers", "\n".join(explicit)),
                parse_modifiers(explicit),
            )
        )
    return sections
