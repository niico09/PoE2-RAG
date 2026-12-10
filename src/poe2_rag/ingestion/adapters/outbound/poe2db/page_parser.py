"""Dispatch a poe2db page by the source DOM instead of by its URL slug.

A page containing `.GemPopup` is always a gem page. Without that marker, an item page must have
`.itemHeader .itemName` and a `.Stats` region containing `.explicitMod`; requiring the complete item
shape prevents search and error pages from being ingested as items. Every other page raises one error
that names its locator and both accepted shapes.
"""

from __future__ import annotations

from bs4 import BeautifulSoup
from bs4.element import Tag

from poe2_rag.ingestion.adapters.outbound.poe2db.gem_page_parser import (
    DEFAULT_LEVEL_BLOCK_SIZE,
    Poe2dbGemPageParser,
)
from poe2_rag.ingestion.adapters.outbound.poe2db.item_page_parser import (
    Poe2dbItemPageParser,
)
from poe2_rag.ingestion.adapters.outbound.poe2db.page_text import (
    Poe2dbParseError,
    document_soup,
)
from poe2_rag.ingestion.application import RawDocument
from poe2_rag.shared.domain import Chunk, PatchCatalog


class UnsupportedPoe2dbPageError(Poe2dbParseError):
    """Raised when a document is neither a marked gem page nor a marked item page."""


class Poe2dbPageParser:
    """Route each parsed document to its composed gem or unique-item parser."""

    __slots__ = ("_gem_parser", "_item_parser")

    def __init__(
        self, catalog: PatchCatalog, *, level_block_size: int = DEFAULT_LEVEL_BLOCK_SIZE
    ) -> None:
        self._gem_parser = Poe2dbGemPageParser(
            catalog, level_block_size=level_block_size
        )
        self._item_parser = Poe2dbItemPageParser(catalog)

    def parse(self, raw: RawDocument) -> tuple[Chunk, ...]:
        """Dispatch on `.GemPopup` first, then the item header and stats markers."""
        soup = document_soup(raw)
        if isinstance(soup.find(class_="GemPopup"), Tag):
            return self._gem_parser.parse_soup(raw, soup)
        if _has_item_markers(soup):
            return self._item_parser.parse_soup(raw, soup)
        raise UnsupportedPoe2dbPageError(
            f"unsupported poe2db page {raw.locator!r}: expected a gem page with .GemPopup "
            "or an item page with .itemHeader .itemName, .Stats and .explicitMod"
        )


def _has_item_markers(soup: BeautifulSoup) -> bool:
    name = soup.select_one(".itemHeader .itemName")
    stats = soup.find(class_="Stats")
    return (
        isinstance(name, Tag)
        and isinstance(stats, Tag)
        and isinstance(stats.find(class_="explicitMod"), Tag)
    )
