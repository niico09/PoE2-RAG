"""Fixture-driven unique-item parsing: exact sections and the shared modifier rule (S5)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from chunk_text import body, context_line

from poe2_rag.ingestion.adapters.outbound.poe2db.gem_page_parser import (
    MissingPageUrlError,
    NaiveFetchedAtError,
    Poe2dbSourceTypeError,
)
from poe2_rag.ingestion.adapters.outbound.poe2db.item_page_parser import (
    Poe2dbItemPageParser,
)
from poe2_rag.ingestion.application import DocumentParser, RawDocument
from poe2_rag.shared.domain import (
    Chunk,
    InMemoryPatchCatalog,
    ModifierKind,
    PatchRelease,
    PatchVersion,
)

FIXTURES = Path(__file__).parents[4] / "fixtures" / "poe2db"
URL = "https://poe2db.tw/us/Demigods_Promise"
FETCHED_AT = datetime(2026, 12, 10, 12, 30, tzinfo=UTC)
CURRENT = PatchVersion.parse("1.0.0")


def build_catalog() -> InMemoryPatchCatalog:
    return InMemoryPatchCatalog(
        [
            PatchRelease(PatchVersion.parse("0.1.0"), date(2024, 12, 6)),
            PatchRelease(CURRENT, date(2026, 12, 10)),
        ],
        CURRENT,
    )


def raw_document(
    *,
    locator: str = URL,
    source_type: str = "poe2db",
    content: str | None = None,
    fetched_at: datetime = FETCHED_AT,
) -> RawDocument:
    if content is None:
        content = (FIXTURES / "unique_item_demigods_promise.html").read_text(
            encoding="utf-8"
        )
    return RawDocument(
        locator=locator,
        content=content,
        fetched_at=fetched_at,
        source_type=source_type,
    )


def parse() -> tuple[Chunk, ...]:
    return Poe2dbItemPageParser(build_catalog()).parse(raw_document())


def by_section(chunks: tuple[Chunk, ...], section: str) -> Chunk:
    return next(chunk for chunk in chunks if chunk.section == section)


def test_is_a_document_parser() -> None:
    assert isinstance(Poe2dbItemPageParser(build_catalog()), DocumentParser)


def test_properties_form_an_item_chunk_with_the_shared_domain_identity() -> None:
    chunks = parse()

    assert [chunk.section for chunk in chunks] == [
        "properties",
        "implicit-modifiers",
        "explicit-modifiers",
    ]
    properties = by_section(chunks, "properties")
    assert context_line(properties) == "Demigod's Promise — Properties"
    assert body(properties) == "Quality: +20%\nRequires: Level 64, 142 Dex"
    assert properties.entity.kind == "item"
    assert properties.entity.name == "Demigod's Promise"
    assert properties.entity.slug == "demigod-s-promise"
    assert properties.validity.valid_from == CURRENT
    assert properties.validity.valid_until is None
    assert properties.source.type == "poe2db"
    assert properties.source.url == URL
    assert properties.source.captured_at == FETCHED_AT.date()
    assert properties.chunk_id == "poe2db:item:demigod-s-promise@1.0.0#properties"
    assert all(chunk.entity == properties.entity for chunk in chunks)
    assert all(chunk.source == properties.source for chunk in chunks)


def test_a_pre_1_0_0_capture_expires_at_1_0_0() -> None:
    chunks = Poe2dbItemPageParser(build_catalog()).parse(
        raw_document(fetched_at=datetime(2026, 11, 1, 12, 30, tzinfo=UTC))
    )

    assert {chunk.validity.valid_from for chunk in chunks} == {
        PatchVersion.parse("0.1.0")
    }
    assert {chunk.validity.valid_until for chunk in chunks} == {CURRENT}
    assert all(not chunk.is_valid_at(CURRENT) for chunk in chunks)


def test_implicit_modifiers_keep_both_clean_structured_forms() -> None:
    implicit = by_section(parse(), "implicit-modifiers")

    assert context_line(implicit) == "Demigod's Promise — Implicit Modifiers"
    assert body(implicit) == "+20 to maximum Life\n10% increased Elemental Resistances"
    assert [
        (modifier.stat, modifier.value, modifier.kind)
        for modifier in implicit.modifiers
    ] == [
        ("maximum Life", 20.0, ModifierKind.FLAT),
        ("Elemental Resistances", 10.0, ModifierKind.INCREASED),
    ]


def test_explicit_modifiers_parse_only_the_clean_flat_and_percentage_lines() -> None:
    explicit = by_section(parse(), "explicit-modifiers")

    assert context_line(explicit) == "Demigod's Promise — Explicit Modifiers"
    assert body(explicit) == (
        "+45 to Dexterity\n"
        "25% increased Projectile Speed\n"
        "Adds 5 to 10 Physical Damage\n"
        "Bow Attacks fire an additional Arrow"
    )
    assert [
        (modifier.stat, modifier.value, modifier.kind)
        for modifier in explicit.modifiers
    ] == [
        ("Dexterity", 45.0, ModifierKind.FLAT),
        ("Projectile Speed", 25.0, ModifierKind.INCREASED),
    ]


def test_a_non_clean_range_stays_text_only() -> None:
    explicit = by_section(parse(), "explicit-modifiers")

    assert "Adds 5 to 10 Physical Damage" in explicit.text
    assert all(modifier.stat != "Physical Damage" for modifier in explicit.modifiers)
    assert len(explicit.modifiers) == 2


def test_the_same_naive_capture_time_error_is_used() -> None:
    with pytest.raises(NaiveFetchedAtError, match="timezone"):
        Poe2dbItemPageParser(build_catalog()).parse(
            raw_document(fetched_at=datetime(2026, 12, 10, 12, 30))
        )


def test_the_same_source_and_locator_validation_is_used() -> None:
    parser = Poe2dbItemPageParser(build_catalog())

    with pytest.raises(Poe2dbSourceTypeError):
        parser.parse(raw_document(source_type="patch_notes"))
    with pytest.raises(MissingPageUrlError):
        parser.parse(raw_document(locator="data/raw/unique.html"))
