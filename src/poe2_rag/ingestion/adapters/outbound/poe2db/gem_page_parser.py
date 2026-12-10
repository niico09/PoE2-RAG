"""parser for one poe2db gem page.

The captured page (2026-11-01) duplicates its gem block for responsive layouts: the first
`.GemPopup` is the gem and the rest are copies, so only that one is read. The gem name lives in
`.itemHeader .itemName` (the second `.itemName` holds the type line, `Spell` for an active gem and
`Support` for a support gem, which is what decides the entity kind). The first `.Stats` block holds
the tags, the properties and `.secDescrText` (the description); the modifier block is the one after
the first `gemTabs` header (`Base`), and later variant tabs (`Cold-Infused`) are intentionally not
mixed into the base entity. `.implicitMod` is read from inside the popup only, so the page's cosmetic
effect list is never mistaken for gem implicits.

The page has no canonical link and no `h1`, so the source URL is the fetcher's locator and a locator
that is not an absolute http(s) URL is rejected instead of inventing one. Text is rendered with
`<br>` as a space and whitespace collapsed, which keeps the page's exact numbers and wording while
removing formatting spaces the browser does not show.

The per-level table is the first table whose first header is `Level`; the page has one table per gem
tab and the main tab is the first. It is rendered as consecutive blocks of at most
`DEFAULT_LEVEL_BLOCK_SIZE` rows, each one a section of its own that repeats the gem name, the level
range and the table header before its rows: the embedder and the reranker read one chunk's text
alone, and a single 40-row table overflows the 512-token window they share, so rows past the first
third would never reach dense retrieval or reranking (D1 of `odd/tasks/poe2db-source.md`,
superseded by this feature).

Every chunk opens with one context line, `<gem> — <section>` (`Fireball — Properties`) or, for a
level block, `<gem> — levels 11–20`: the dense embedder and the reranker score a chunk's text alone
(the lexical index also appends the gem name and the section), so a chunk that named its gem only in
the `chunk_id` was unreachable by name. Split blocks carry their range in that same line instead of
adding a second one, and everything below it stays the page's own rendering, verbatim, because a
citation quotes it.

`valid_from` is the patch the catalog says was current at the capture instant:
`current_at(captured_on)`, where `captured_on` is `fetched_at` normalized to a UTC date. The page
carries no patch version, so the capture time is the only evidence available; a naive `fetched_at` is
rejected instead of guessing a timezone, and a capture older than the first known release raises
`PatchNotReleasedError` rather than inventing an earlier patch. `valid_until` is the next release
the catalog declares after `valid_from`, so a snapshot describes one patch only; the range stays
open only when the catalog declares no later release.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from itertools import pairwise

from bs4 import BeautifulSoup
from bs4.element import PageElement, Tag

from poe2_rag.ingestion.adapters.outbound.poe2db.modifiers import parse_modifiers
from poe2_rag.ingestion.adapters.outbound.poe2db.page_text import (
    MissingPageUrlError,
    NaiveFetchedAtError,
    Poe2dbParseError,
    Poe2dbSourceTypeError,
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
from poe2_rag.shared.domain import Chunk, EntityRef, PatchCatalog, SourceRef

__all__ = [
    "DEFAULT_LEVEL_BLOCK_SIZE",
    "EmptyGemPageError",
    "InvalidLevelBlockSizeError",
    "MissingPageUrlError",
    "NaiveFetchedAtError",
    "NotAGemPageError",
    "Poe2dbGemPageParser",
    "Poe2dbParseError",
    "Poe2dbSourceTypeError",
]

_SOURCE_TYPE = "poe2db"
_SUPPORT_MARKER = "support"
_BASE_TAB_CLASS = "gemTabs"
_MODIFIER_SECTIONS = frozenset({"explicit-modifiers", "implicit-modifiers"})
_LEVEL_LABEL = re.compile(r"[0-9]{1,4}")
"""A level cell: at most four digits, which no gem level column exceeds and `int` always parses."""

DEFAULT_LEVEL_BLOCK_SIZE = 10
"""Rows per per-level block, the size the dense and rerank token windows allow (S4)."""


class NotAGemPageError(Poe2dbParseError):
    """Raised when the document is not a gem page (no gem block, name or type line)."""


class EmptyGemPageError(Poe2dbParseError):
    """Raised when a gem page has a name but no content this parser can turn into a chunk."""


class InvalidLevelBlockSizeError(Poe2dbParseError):
    """Raised when the per-level block size is not a positive integer."""


class Poe2dbGemPageParser:
    """Turn one poe2db gem page into chunks: description, properties, modifiers and level blocks."""

    __slots__ = ("_catalog", "_level_block_size")

    def __init__(
        self, catalog: PatchCatalog, *, level_block_size: int = DEFAULT_LEVEL_BLOCK_SIZE
    ) -> None:
        """Build the parser, rejecting a block size that would produce no rows or a fraction of one."""
        if type(level_block_size) is not int or level_block_size < 1:
            raise InvalidLevelBlockSizeError(
                f"level_block_size must be a positive int, got {level_block_size!r}"
            )
        self._catalog = catalog
        self._level_block_size = level_block_size

    def parse(self, raw: RawDocument) -> tuple[Chunk, ...]:
        """Parse one gem page for the patch current at capture, up to the next declared release."""
        return self.parse_soup(raw, document_soup(raw))

    def parse_soup(self, raw: RawDocument, soup: BeautifulSoup) -> tuple[Chunk, ...]:
        """Parse an already validated and parsed gem document."""
        captured_on = capture_date(raw.fetched_at)
        url = page_url(raw.locator)

        popup = soup.find(class_="GemPopup")
        if not isinstance(popup, Tag):
            raise NotAGemPageError("no gem block found")
        name = _gem_name(popup)
        kind = _gem_kind(popup)

        entity = EntityRef(kind, slugify(name), name)
        validity = snapshot_validity(self._catalog, captured_on)
        source = SourceRef(_SOURCE_TYPE, url, captured_on)
        sections = _sections(popup, name, self._level_block_size)
        if not _has_core_sections(sections):
            raise EmptyGemPageError(
                f"gem page {name!r} has no properties and no description or modifiers"
            )
        return tuple(
            Chunk(entity, validity, section, text, source, tags, modifiers)
            for section, text, tags, modifiers in sections
        )


def _gem_name(popup: Tag) -> str:
    """Return the gem's own name, never the type line that follows it."""
    header = popup.find(class_="itemHeader")
    if not isinstance(header, Tag):
        raise NotAGemPageError("gem block has no header")
    for item_name in header.find_all(class_="itemName"):
        classes = item_name.get("class") or ()
        if "typeLine" in classes:
            continue
        name = clean_text(inline(item_name))
        if name:
            return name
    raise NotAGemPageError("gem block has no name")


def _gem_kind(popup: Tag) -> str:
    """Decide the entity kind from the page's own type line."""
    type_line = popup.find(class_="typeLine")
    if not isinstance(type_line, Tag):
        raise NotAGemPageError("gem block has no type line")
    text = clean_text(inline(type_line)).casefold()
    return "support_gem" if _SUPPORT_MARKER in text else "active_gem"


def _sections(
    popup: Tag, name: str, level_block_size: int
) -> list[tuple[str, str, tuple, tuple]]:
    """Build every section the page offers, in a stable order, each with its context line."""
    content = popup.find(class_="content")
    scope = content if isinstance(content, Tag) else popup
    blocks = _direct_tags(scope, "Stats")
    properties = blocks[0] if blocks else None
    modifiers = _base_modifier_block(scope)

    sections: list[tuple[str, str, tuple, tuple]] = []
    description = (
        properties.find(class_="secDescrText") if isinstance(properties, Tag) else None
    )
    if isinstance(description, Tag):
        text = clean_text(inline(description))
        if text:
            sections.append(("description", describe(name, "Description", text), (), ()))

    if isinstance(properties, Tag):
        lines = property_lines(properties)
        if lines:
            sections.append(
                (
                    "properties",
                    describe(name, "Properties", "\n".join(lines)),
                    _tags(properties),
                    (),
                )
            )

    implicit = _implicit_modifiers(properties, modifiers)
    if implicit:
        sections.append(
            (
                "implicit-modifiers",
                describe(name, "Implicit Modifiers", "\n".join(implicit)),
                (),
                parse_modifiers(implicit),
            )
        )

    explicit = modifier_lines(modifiers, "explicitMod") if isinstance(modifiers, Tag) else []
    if explicit:
        sections.append(
            (
                "explicit-modifiers",
                describe(name, "Explicit Modifiers", "\n".join(explicit)),
                (),
                parse_modifiers(explicit),
            )
        )

    sections.extend(_level_blocks(popup, name, level_block_size))
    return sections


def _has_core_sections(sections: Sequence[tuple[str, str, tuple, tuple]]) -> bool:
    """Require the gem's properties plus something citable; a lone level table is not a gem page."""
    names = {section for section, _, _, _ in sections}
    has_modifiers = bool(names & _MODIFIER_SECTIONS)
    return "properties" in names and (has_modifiers or "description" in names)


def _implicit_modifiers(properties: Tag | None, modifiers: Tag | None) -> list[str]:
    """Collect implicit mods once even when the fallback made one block serve both roles."""
    blocks: list[Tag] = []
    for block in (properties, modifiers):
        if isinstance(block, Tag) and not any(block is seen for seen in blocks):
            blocks.append(block)
    lines = [
        line for block in blocks for line in nested_modifier_lines(block, "implicitMod")
    ]
    return list(dict.fromkeys(lines))


def _base_modifier_block(scope: Tag) -> Tag | None:
    """Return the `Stats` block of the `Base` gem tab, which holds the base mods.

    The tab label is checked, not assumed: a page that renders a variant tab first must not have its
    mods attributed to the base gem. The `Stats` block may be separated from its header by other
    elements, so the scan walks forward until the next tab header instead of requiring an immediate
    sibling.
    """
    tabs = [child for child in _direct_tags(scope) if _BASE_TAB_CLASS in _classes(child)]
    if tabs:
        base = next((tab for tab in tabs if _tab_label(tab) == "Base"), None)
        if base is None:
            return None
        sibling = _next_sibling_tag(base)
        while isinstance(sibling, Tag) and _BASE_TAB_CLASS not in _classes(sibling):
            if "Stats" in _classes(sibling):
                return sibling
            nested = sibling.find(class_="Stats")
            if isinstance(nested, Tag):
                return nested
            sibling = _next_sibling_tag(sibling)
        return None
    for block in _direct_tags(scope, "Stats"):
        if modifier_lines(block, "explicitMod"):
            return block
    return None


def _tab_label(tab: Tag) -> str:
    """Return the gem tab header's own label (`Base`, `Cold-Infused`)."""
    return clean_text(inline(tab))


def _next_sibling_tag(node: PageElement) -> PageElement | None:
    for sibling in node.next_siblings:
        if isinstance(sibling, Tag):
            return sibling
    return None


def _tags(block: Tag) -> tuple[str, ...]:
    """Read the first property row as the gem's tags, from its `GemTags` links when present.

    The links are the authoritative markup and keep a single-tag gem (`Attack`) from losing its
    tuple; the comma split is only the fallback for a page that rendered the tags as plain text.
    """
    for child in _direct_tags(block, "property"):
        anchors = child.find_all(class_="GemTags")
        if anchors:
            tags = tuple(
                tag
                for anchor in anchors
                for tag in [clean_text(inline(anchor))]
                if tag
            )
            if tags:
                return tags
        text = clean_text(inline(child))
        if ":" in text:
            return ()
        return tuple(tag.strip() for tag in text.split(",") if tag.strip())
    return ()


def _level_blocks(
    popup: Tag, name: str, block_size: int
) -> list[tuple[str, str, tuple, tuple]]:
    """Split the gem's per-level table into row blocks that name their own range (D1).

    A block is `levels-<first>-<last>` (or `rows-<first>-<last>` when the first column is not a level
    series), zero-padded so the ids sort in table order, and its body is the table header plus its
    rows, exactly as the page renders them: a chunk is read alone by the embedder and the reranker,
    so a block that dropped the header would turn a column of numbers into unexplained values. Its
    label is `levels 1–10`, which `describe` turns into the same single context line the whole
    sections carry. Empty cells are kept so a value never slides under the wrong column header, and
    a table with a header but no data rows is no table of levels at all.
    """
    table = _level_table(popup)
    if table is None:
        return []
    header, rows = table
    prefix, labels, width = _level_labels(rows)
    header_line = " | ".join(header)
    blocks: list[tuple[str, str, tuple, tuple]] = []
    for start in range(0, len(rows), block_size):
        block = rows[start : start + block_size]
        first, last = labels[start], labels[start + len(block) - 1]
        section = f"{prefix}-{first.zfill(width)}-{last.zfill(width)}"
        rendered = [" | ".join(cells) for cells in block]
        blocks.append(
            (
                section,
                describe(name, f"{prefix} {first}–{last}", "\n".join([header_line, *rendered])),
                (),
                (),
            )
        )
    return blocks


def _level_labels(rows: Sequence[Sequence[str]]) -> tuple[str, list[str], int]:
    """Return the id prefix, the label of every row and the width that keeps the ids sortable.

    The observed table labels each row with its level, 1 to 40 in order, so a block is
    `levels-<first>-<last>` and its title names levels the page really renders, with the width of the
    widest level (`40` → two digits → `levels-01-10`). Any other first column is labelled by its
    1-based position instead, as `rows-<first>-<last>`: a value the page does not render must not
    become a level in the id or in the title a citation quotes, and a series that repeats a value
    would otherwise give two blocks the same `chunk_id` and make the corpus unloadable.
    """
    labels = [cells[0] for cells in rows]
    if _is_level_series(labels):
        return "levels", labels, max(len(label) for label in labels)
    return "rows", [str(index) for index in range(1, len(rows) + 1)], len(str(len(rows)))


def _is_level_series(labels: Sequence[str]) -> bool:
    """Return True when every label is a run of digits and the series strictly increases."""
    if not all(_LEVEL_LABEL.fullmatch(label) for label in labels):
        return False
    values = [int(label) for label in labels]
    return all(current < following for current, following in pairwise(values))


def _level_table(popup: Tag) -> tuple[list[str], list[list[str]]] | None:
    """Return the gem's per-level header and data rows, or None when the page has no such table.

    Only tables inside or after the gem block are considered; an unrelated `Level` table earlier in
    the page must not be cited as this gem's.
    """
    tables = list(popup.find_all("table")) + list(popup.find_all_next("table"))
    for table in tables:
        rows = table.find_all("tr")
        if not rows:
            continue
        header = [_cell(cell) for cell in rows[0].find_all(["th", "td"], recursive=False)]
        if not header or header[0] != "Level":
            continue
        data: list[list[str]] = []
        for row in rows[1:]:
            values = [_cell(cell) for cell in row.find_all(["th", "td"], recursive=False)]
            if values and any(values):
                data.append(values)
        return (header, data) if data else None
    return None


def _cell(cell: Tag) -> str:
    return clean_text(inline(cell))


def _classes(tag: PageElement) -> set[str]:
    if not isinstance(tag, Tag):
        return set()
    return set(tag.get("class") or ())


def _direct_tags(scope: Tag, class_name: str | None = None) -> list[Tag]:
    """Return the direct child tags, optionally only those carrying `class_name`."""
    return [
        child
        for child in scope.find_all(recursive=False)
        if isinstance(child, Tag) and (class_name is None or class_name in _classes(child))
    ]
