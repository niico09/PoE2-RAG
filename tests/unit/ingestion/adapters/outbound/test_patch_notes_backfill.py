"""Offline behavior tests for the historical patch-notes batch runner (S6)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from poe2_rag.ingestion.adapters.outbound.patch_thread_map import (
    MappedPatchThread,
    load_patch_thread_map,
)
from poe2_rag.ingestion.application.ingest_source import IngestReport
from poe2_rag.ingestion.application.reindex_corpus import ReindexReport
from poe2_rag.shared.adapters.outbound.toml_patch_catalog import TomlPatchCatalog
from scripts import backfill_patch_notes as backfill

PROJECT_ROOT = Path(__file__).resolve().parents[5]
CATALOG_PATH = PROJECT_ROOT / "config" / "patches.toml"
MAP_PATH = PROJECT_ROOT / "config" / "patch_thread_ids.toml"


class FakeIngest:
    def __init__(self, reports: dict[str, IngestReport]) -> None:
        self._reports = reports
        self.calls: list[str] = []

    def execute(self, locator: str) -> IngestReport:
        self.calls.append(locator)
        return self._reports[locator]


class FakeReindex:
    def __init__(self) -> None:
        self.calls = 0

    def execute(self) -> ReindexReport:
        self.calls += 1
        return ReindexReport(
            chunk_count=128,
            rebuilt_at=datetime(2026, 12, 12, 10, 30, tzinfo=UTC),
        )


class FakeContainer:
    def __init__(self, ingest: FakeIngest, reindex: FakeReindex) -> None:
        self._ingest = ingest
        self._reindex = reindex
        self.ingest_source_calls = 0

    @property
    def expected_errors(self) -> tuple[type[Exception], ...]:
        return ()

    @property
    def patch_catalog(self) -> TomlPatchCatalog:
        return TomlPatchCatalog(CATALOG_PATH)

    @property
    def reindex_corpus(self) -> FakeReindex:
        return self._reindex

    def ingest_source(self, *, source: str, refresh: bool) -> FakeIngest:
        assert source == "patch-notes"
        assert refresh is False
        self.ingest_source_calls += 1
        return self._ingest


def _entries(first: str, last: str) -> tuple[MappedPatchThread, ...]:
    lower = backfill.PatchVersion.parse(first)
    upper = backfill.PatchVersion.parse(last)
    thread_map = load_patch_thread_map(MAP_PATH, TomlPatchCatalog(CATALOG_PATH))
    return tuple(
        entry
        for entry in thread_map.mapped
        if lower <= entry.version <= upper
    )


def _report(locator: str, count: int = 2) -> IngestReport:
    return IngestReport(
        locator=locator,
        chunk_ids=tuple(f"chunk-{index}" for index in range(count)),
        skipped=1 if count else 0,
        closed=3 if count else 0,
        removed=4 if count else 0,
    )


def test_walk_is_ascending_reports_four_counts_and_reindexes_exactly_once(
    capsys: pytest.CaptureFixture[str],
) -> None:
    entries = _entries("0.1.0b", "0.1.0d")
    ingest = FakeIngest({entry.url: _report(entry.url) for entry in entries})
    reindex = FakeReindex()
    container = FakeContainer(ingest, reindex)

    result = backfill.main(
        ["--from", "0.1.0b", "--to", "0.1.0d"],
        container=container,
    )

    captured = capsys.readouterr()
    assert result == 0
    assert ingest.calls == [entry.url for entry in entries]
    assert container.ingest_source_calls == 1
    assert reindex.calls == 1
    assert captured.out.splitlines() == [
        *(
            f"{entry.version}: 2 chunks produced, 1 skipped, 3 closed, 4 removed."
            for entry in entries
        ),
        "Reindexed 128 chunks at 2026-12-12T10:30:00+00:00.",
    ]
    assert captured.err == ""


def test_unmapped_version_is_reported_and_does_not_stop_the_walk(
    capsys: pytest.CaptureFixture[str],
) -> None:
    entry = _entries("0.1.0b", "0.1.0b")[0]
    ingest = FakeIngest({entry.url: _report(entry.url)})
    reindex = FakeReindex()
    container = FakeContainer(ingest, reindex)

    result = backfill.main(
        ["--from", "0.1.0", "--to", "0.1.0b"],
        container=container,
    )

    captured = capsys.readouterr()
    assert result == 0
    assert ingest.calls == [entry.url]
    assert reindex.calls == 1
    lines = captured.out.splitlines()
    assert lines[0] == (
        "0.1.0: unmapped: the listing holds only `0.1.0 Hotfix 1..8` threads; "
        "no base-release patch-notes thread exists."
    )
    assert lines[1] == "0.1.0b: 2 chunks produced, 1 skipped, 3 closed, 4 removed."
    assert captured.err == ""


def test_zero_chunks_stops_before_the_next_version_and_skips_reindex(
    capsys: pytest.CaptureFixture[str],
) -> None:
    entries = _entries("0.1.0b", "0.1.0d")
    reports = {entry.url: _report(entry.url) for entry in entries}
    reports[entries[1].url] = _report(entries[1].url, count=0)
    ingest = FakeIngest(reports)
    reindex = FakeReindex()
    container = FakeContainer(ingest, reindex)

    result = backfill.main(
        ["--from", "0.1.0b", "--to", "0.1.0d"],
        container=container,
    )

    captured = capsys.readouterr()
    assert result == 1
    assert ingest.calls == [entries[0].url, entries[1].url]
    assert entries[2].url not in ingest.calls
    assert reindex.calls == 0
    assert captured.out.splitlines() == [
        f"{entries[0].version}: 2 chunks produced, 1 skipped, 3 closed, 4 removed.",
        f"{entries[1].version}: 0 chunks produced, 0 skipped, 0 closed, 0 removed.",
    ]
    assert str(entries[1].version) in captured.err
    assert "zero chunks" in captured.err
    assert "thread id or title is wrong" in captured.err


def test_dry_run_prints_the_plan_without_ingesting_or_reindexing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    entries = _entries("0.1.0b", "0.1.0c")
    ingest = FakeIngest({entry.url: _report(entry.url) for entry in entries})
    reindex = FakeReindex()
    container = FakeContainer(ingest, reindex)

    result = backfill.main(
        [
            "--from",
            "0.1.0",
            "--to",
            "0.1.0c",
            "--contact",
            "operator@example.com",
            "--interval",
            "2.5",
            "--dry-run",
        ],
        container=container,
    )

    captured = capsys.readouterr()
    assert result == 0
    assert ingest.calls == []
    assert container.ingest_source_calls == 0
    assert reindex.calls == 0
    assert captured.err == ""
    lines = captured.out.splitlines()
    assert lines[0].startswith("0.1.0: unmapped:")
    assert lines[1:] == [f"{entry.version}: {entry.url} — {entry.title}" for entry in entries]
