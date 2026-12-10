"""Dispatch one poe2db document to the gem or item parser by its DOM markers (S5)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from poe2_rag.ingestion.adapters.outbound.poe2db import (
    page_text as page_text_module,
)
from poe2_rag.ingestion.adapters.outbound.poe2db.gem_page_parser import (
    Poe2dbGemPageParser,
)
from poe2_rag.ingestion.adapters.outbound.poe2db.page_parser import (
    Poe2dbPageParser,
    UnsupportedPoe2dbPageError,
)
from poe2_rag.ingestion.application import DocumentParser, RawDocument
from poe2_rag.shared.domain import InMemoryPatchCatalog, PatchRelease, PatchVersion

FIXTURES = Path(__file__).parents[4] / "fixtures" / "poe2db"
CURRENT = PatchVersion.parse("1.0.0")


def build_parser() -> Poe2dbPageParser:
    catalog = InMemoryPatchCatalog(
        [PatchRelease(CURRENT, date(2026, 12, 10))], CURRENT
    )
    return Poe2dbPageParser(catalog)


def raw_document(filename: str, *, locator: str) -> RawDocument:
    return RawDocument(
        locator=locator,
        content=(FIXTURES / filename).read_text(encoding="utf-8"),
        fetched_at=datetime(2026, 12, 10, 12, tzinfo=UTC),
        source_type="poe2db",
    )


@pytest.mark.parametrize(
    ("filename", "url", "kind"),
    [
        ("active_gem_spark.html", "https://poe2db.tw/us/Spark", "active_gem"),
        ("support_gem_pierce.html", "https://poe2db.tw/us/Pierce", "support_gem"),
    ],
)
def test_gem_pages_dispatch_to_the_existing_gem_parser(
    filename: str, url: str, kind: str
) -> None:
    parser = build_parser()

    chunks = parser.parse(raw_document(filename, locator=url))

    assert isinstance(parser, DocumentParser)
    assert not isinstance(parser, Poe2dbGemPageParser)
    assert chunks
    assert {chunk.entity.kind for chunk in chunks} == {kind}


@pytest.mark.parametrize(
    ("filename", "url"),
    [
        ("active_gem_spark.html", "https://poe2db.tw/us/Spark"),
        ("unique_item_demigods_promise.html", "https://poe2db.tw/us/Demigods_Promise"),
    ],
)
def test_dispatched_document_is_parsed_once(
    filename: str, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0
    parse_html = BeautifulSoup

    def counting_parser(markup: str, features: str) -> BeautifulSoup:
        nonlocal calls
        calls += 1
        return parse_html(markup, features)

    monkeypatch.setattr(page_text_module, "BeautifulSoup", counting_parser)

    build_parser().parse(raw_document(filename, locator=url))

    assert calls == 1


def test_item_pages_dispatch_to_item_chunks() -> None:
    chunks = build_parser().parse(
        raw_document(
            "unique_item_demigods_promise.html",
            locator="https://poe2db.tw/us/Demigods_Promise",
        )
    )

    assert [chunk.section for chunk in chunks] == [
        "properties",
        "implicit-modifiers",
        "explicit-modifiers",
    ]
    assert {chunk.entity.kind for chunk in chunks} == {"item"}


def test_an_unknown_page_names_its_url_and_both_accepted_shapes() -> None:
    raw = RawDocument(
        locator="https://poe2db.tw/us/Unknown",
        content="<html><body><h1>Search results</h1></body></html>",
        fetched_at=datetime(2026, 12, 10, 12, tzinfo=UTC),
        source_type="poe2db",
    )

    with pytest.raises(UnsupportedPoe2dbPageError) as raised:
        build_parser().parse(raw)

    assert str(raised.value) == (
        "unsupported poe2db page 'https://poe2db.tw/us/Unknown': expected a gem page "
        "with .GemPopup or an item page with .itemHeader .itemName, .Stats and .explicitMod"
    )
