"""Pins the shipped config/patches.toml: it must load and date real snapshots correctly."""

from __future__ import annotations

import tomllib
from datetime import date
from pathlib import Path

import pytest

from poe2_rag.shared.adapters.outbound.toml_patch_catalog import TomlPatchCatalog
from poe2_rag.shared.domain import (
    InMemoryPatchCatalog,
    PatchRelease,
    PatchVersion,
)

SHIPPED_CATALOG = Path(__file__).parents[5] / "config" / "patches.toml"


@pytest.fixture(scope="module")
def catalog() -> TomlPatchCatalog:
    return TomlPatchCatalog(SHIPPED_CATALOG)


@pytest.fixture(scope="module")
def in_memory_catalog() -> InMemoryPatchCatalog:
    data = tomllib.loads(SHIPPED_CATALOG.read_text(encoding="utf-8"))
    releases = [
        PatchRelease(PatchVersion.parse(entry["version"]), entry["released_on"])
        for entry in data["patches"]
    ]
    return InMemoryPatchCatalog(releases, PatchVersion.parse(data["current"]))


def v(raw: str) -> PatchVersion:
    return PatchVersion.parse(raw)


def test_the_shipped_catalog_loads_with_its_current_patch(catalog: TomlPatchCatalog) -> None:
    assert catalog.current() == v("1.0.0")


def test_the_shipped_catalog_lists_every_hotfix_version_in_order(
    catalog: TomlPatchCatalog,
) -> None:
    known = catalog.known()

    assert len(known) == 64
    assert known[0] == v("0.1.0")
    assert known[-1] == v("1.0.0")
    assert list(known) == sorted(known)
    assert known[:7] == tuple(
        v(raw) for raw in ("0.1.0", "0.1.0b", "0.1.0c", "0.1.0d", "0.1.0e", "0.1.0f", "0.1.1")
    )


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2024, 12, 6), "0.1.0"),
        (date(2024, 12, 8), "0.1.0"),
        (date(2024, 12, 9), "0.1.0b"),
        (date(2024, 12, 11), "0.1.0c"),
        (date(2025, 1, 15), "0.1.0f"),
        (date(2025, 1, 16), "0.1.1"),
        (date(2026, 9, 20), "0.5.5c"),
        (date(2026, 10, 4), "0.5.5d"),
        (date(2026, 10, 5), "0.5.5e"),
        (date(2026, 11, 4), "0.5.5e"),
        # 1.0.0 is dated by the Full Release launch day, not by the day its notes went up
        # (2026-12-08): until the realms come back the live patch is still 0.5.5e.
        (date(2026, 12, 8), "0.5.5e"),
        (date(2026, 12, 10), "0.5.5e"),
        (date(2026, 12, 11), "1.0.0"),
        (date(2026, 12, 20), "1.0.0"),
    ],
)
def test_the_shipped_catalog_dates_a_snapshot_by_release_day(
    catalog: TomlPatchCatalog, day: date, expected: str
) -> None:
    assert catalog.current_at(day) == v(expected)


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("0.1.0", "0.1.0b"),
        ("0.5.5d", "0.5.5e"),
        ("0.5.5e", "1.0.0"),
        ("1.0.0", None),
    ],
)
def test_both_catalogs_return_the_same_shipped_successor(
    catalog: TomlPatchCatalog,
    in_memory_catalog: InMemoryPatchCatalog,
    version: str,
    expected: str | None,
) -> None:
    expected_version = None if expected is None else v(expected)

    assert catalog.next_release(v(version)) == expected_version
    assert in_memory_catalog.next_release(v(version)) == expected_version
