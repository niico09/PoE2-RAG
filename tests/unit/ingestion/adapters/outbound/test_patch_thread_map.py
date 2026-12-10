"""Validation and shipped-data tests for the historical patch-thread map (S6)."""

from __future__ import annotations

from pathlib import Path

import pytest

from poe2_rag.ingestion.adapters.outbound.patch_thread_map import (
    MappedPatchThread,
    PatchThreadMapError,
    UnknownPatchThreadVersionError,
    UnmappedPatchThread,
    load_patch_thread_map,
    parse_listing_version_token,
)
from poe2_rag.shared.adapters.outbound.toml_patch_catalog import TomlPatchCatalog
from poe2_rag.shared.domain import InvalidPatchVersionError, PatchVersion

PROJECT_ROOT = Path(__file__).resolve().parents[5]
CATALOG_PATH = PROJECT_ROOT / "config" / "patches.toml"
MAP_PATH = PROJECT_ROOT / "config" / "patch_thread_ids.toml"
FIRST = PatchVersion.parse("0.1.0")
LAST = PatchVersion.parse("0.5.4f")


def _catalog() -> TomlPatchCatalog:
    return TomlPatchCatalog(CATALOG_PATH)


def _write_map(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "patch_thread_ids.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_shipped_map_covers_the_declared_range_with_one_explicit_gap() -> None:
    thread_map = load_patch_thread_map(MAP_PATH, _catalog())
    expected = tuple(version for version in _catalog().known() if FIRST <= version <= LAST)

    assert tuple(entry.version for entry in thread_map.entries) == expected
    assert len(thread_map.mapped) == 57
    assert len(thread_map.unmapped) == 1
    assert thread_map.missing_versions() == (FIRST,)
    assert thread_map.unmapped[0].reason == (
        "the listing holds only `0.1.0 Hotfix 1..8` threads; "
        "no base-release patch-notes thread exists"
    )
    assert all(isinstance(entry, MappedPatchThread) for entry in thread_map.mapped)
    assert all(isinstance(entry, UnmappedPatchThread) for entry in thread_map.unmapped)
    assert all(entry.title.strip() for entry in thread_map.mapped)
    assert all(entry.thread_id.isdigit() for entry in thread_map.mapped)


def test_entries_are_exposed_in_ascending_order_regardless_of_file_order(
    tmp_path: Path,
) -> None:
    path = _write_map(
        tmp_path,
        """
[[threads]]
version = "0.1.0c"
thread_id = 3611708
title = "0.1.0c Patch Notes (restartless)"

[[threads]]
version = "0.1.0b"
thread_id = "3606561"
title = "0.1.0b Patch Notes (restartless)"
""",
    )

    thread_map = load_patch_thread_map(
        path,
        _catalog(),
        first=PatchVersion.parse("0.1.0b"),
        last=PatchVersion.parse("0.1.0c"),
    )

    assert [str(entry.version) for entry in thread_map.entries] == ["0.1.0b", "0.1.0c"]
    assert [entry.thread_id for entry in thread_map.mapped] == ["3606561", "3611708"]
    assert thread_map.mapped[0].url == (
        "https://www.pathofexile.com/forum/view-thread/3606561"
    )


def test_unknown_key_is_rejected(tmp_path: Path) -> None:
    path = _write_map(tmp_path, "unexpected = true\n")

    with pytest.raises(PatchThreadMapError) as exc_info:
        load_patch_thread_map(path, _catalog())

    assert str(exc_info.value) == f"{path}: unknown key(s) ['unexpected']"


def test_unknown_entry_key_is_rejected(tmp_path: Path) -> None:
    path = _write_map(
        tmp_path,
        """
[[threads]]
version = "0.1.0b"
thread_id = 123
title = "0.1.0b Patch Notes"
unexpected = true
""",
    )

    with pytest.raises(PatchThreadMapError) as exc_info:
        load_patch_thread_map(path, _catalog())

    assert str(exc_info.value) == (
        f"{path}: threads[1]: unknown key(s) ['unexpected']"
    )


def test_version_outside_the_catalog_is_rejected(tmp_path: Path) -> None:
    path = _write_map(
        tmp_path,
        """
[[threads]]
version = "0.6.0"
thread_id = 123
title = "0.6.0 Patch Notes"
""",
    )

    with pytest.raises(UnknownPatchThreadVersionError) as exc_info:
        load_patch_thread_map(path, _catalog())

    assert str(exc_info.value) == (
        f"{path}: threads[1]: version 0.6.0 is not declared in the selected catalog range"
    )


def test_duplicate_mapped_version_is_rejected(tmp_path: Path) -> None:
    path = _write_map(
        tmp_path,
        """
[[threads]]
version = "0.1.0b"
thread_id = 123
title = "first"

[[threads]]
version = "0.1.0b"
thread_id = 456
title = "second"
""",
    )

    with pytest.raises(PatchThreadMapError) as exc_info:
        load_patch_thread_map(path, _catalog())

    assert str(exc_info.value) == "duplicate version 0.1.0b in threads"


def test_non_numeric_thread_id_is_rejected(tmp_path: Path) -> None:
    path = _write_map(
        tmp_path,
        """
[[threads]]
version = "0.1.0b"
thread_id = "not-a-thread"
title = "0.1.0b Patch Notes"
""",
    )

    with pytest.raises(PatchThreadMapError) as exc_info:
        load_patch_thread_map(path, _catalog())

    assert str(exc_info.value) == (
        f"{path}: threads[1]: thread_id must be a positive integer or a string of digits, "
        "got 'not-a-thread'"
    )


@pytest.mark.parametrize(("title_line", "value"), [("", "None"), ('title = "   "', "'   '")])
def test_mapped_entry_requires_a_non_blank_title(
    tmp_path: Path, title_line: str, value: str
) -> None:
    path = _write_map(
        tmp_path,
        f"""
[[threads]]
version = "0.1.0b"
thread_id = 123
{title_line}
""",
    )

    with pytest.raises(PatchThreadMapError) as exc_info:
        load_patch_thread_map(path, _catalog())

    assert str(exc_info.value) == (
        f"{path}: threads[1]: title must be a non-blank string, got {value}"
    )


def test_unmapped_entry_requires_a_non_blank_reason(tmp_path: Path) -> None:
    path = _write_map(
        tmp_path,
        """
[[unmapped]]
version = "0.1.0"
reason = "  "
""",
    )

    with pytest.raises(PatchThreadMapError) as exc_info:
        load_patch_thread_map(path, _catalog())

    assert str(exc_info.value) == (
        f"{path}: unmapped[1]: reason must be a non-blank string, got '  '"
    )


def test_version_missing_from_mapped_and_unmapped_is_rejected(tmp_path: Path) -> None:
    path = _write_map(
        tmp_path,
        """
[[threads]]
version = "0.1.0b"
thread_id = 123
title = "0.1.0b Patch Notes"
""",
    )

    with pytest.raises(PatchThreadMapError) as exc_info:
        load_patch_thread_map(
            path,
            _catalog(),
            first=PatchVersion.parse("0.1.0b"),
            last=PatchVersion.parse("0.1.0c"),
        )

    assert str(exc_info.value) == (
        f"{path}: version(s) missing from both threads and unmapped: 0.1.0c"
    )


def test_version_present_as_mapped_and_unmapped_is_rejected(tmp_path: Path) -> None:
    path = _write_map(
        tmp_path,
        """
[[threads]]
version = "0.1.0b"
thread_id = 123
title = "0.1.0b Patch Notes"

[[unmapped]]
version = "0.1.0b"
reason = "conflicting evidence"
""",
    )

    with pytest.raises(PatchThreadMapError) as exc_info:
        load_patch_thread_map(path, _catalog())

    assert str(exc_info.value) == (
        f"{path}: version(s) both mapped and unmapped: 0.1.0b"
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0.3.1.d", "0.3.1d"),
        ("0.3.1", "0.3.1"),
        ("0.2.0", "0.2.0"),
    ],
)
def test_listing_version_token_normalizes_only_the_extra_hotfix_dot(
    raw: str, expected: str
) -> None:
    assert parse_listing_version_token(raw) == PatchVersion.parse(expected)


@pytest.mark.parametrize("raw", ["0.3.1.de", "0.3.1.d.e", "0.3..1.d", "0.3.1.2"])
def test_listing_version_token_rejects_wider_dot_normalization(raw: str) -> None:
    with pytest.raises(InvalidPatchVersionError):
        parse_listing_version_token(raw)
