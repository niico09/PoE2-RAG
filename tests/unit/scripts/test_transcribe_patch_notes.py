"""Behavior tests for the patch-notes snapshot transcription CLI (S4)."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from poe2_rag.ingestion.adapters.outbound.patch_notes_parser import PatchNotesParser
from poe2_rag.ingestion.application import RawDocument

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = PROJECT_ROOT / "scripts" / "transcribe_patch_notes.py"
FIXTURE = PROJECT_ROOT / "tests" / "fixtures" / "scripts" / "poe2db_patch_notes.html"
OFFICIAL_URL = "https://pathofexile2.com/community/post/683"
MIRROR_URL = "https://poe2db.tw/us/Version_1.0.0"
CAPTURED_AT = "2026-12-10T17:54:59+00:00"


def _run_cli(*arguments: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *(str(argument) for argument in arguments)],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _transcribe(
    output: Path,
    *,
    captured_at: str | None = CAPTURED_AT,
    retrieved_via: str | None = MIRROR_URL,
) -> subprocess.CompletedProcess[str]:
    arguments: list[object] = [FIXTURE, "--output", output, "--url", OFFICIAL_URL]
    if retrieved_via is not None:
        arguments.extend(["--retrieved-via", retrieved_via])
    if captured_at is not None:
        arguments.extend(["--captured-at", captured_at])
    return _run_cli(*arguments)


def _assert_success(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert result.stderr == ""


def _sidecar_path(output: Path) -> Path:
    return output.with_name(output.name + ".meta.json")


def test_nested_lists_survive_and_the_existing_parser_reads_the_snapshot(
    tmp_path: Path,
) -> None:
    output = tmp_path / "snapshot.html"

    _assert_success(_transcribe(output))

    soup = BeautifulSoup(output.read_text(encoding="utf-8"), "html.parser")
    content = soup.select_one("tr.newsPost > td > div.content")
    assert content is not None
    top_list = content.find("ul", recursive=False)
    assert top_list is not None
    top_items = top_list.find_all("li", recursive=False)
    assert len(top_items) == 2
    nested_unordered = top_items[0].find("ul", recursive=False)
    nested_ordered = top_items[1].find("ol", recursive=False)
    assert nested_unordered is not None
    assert nested_ordered is not None
    assert [
        item.get_text(strip=True)
        for item in nested_unordered.find_all("li", recursive=False)
    ] == ["First nested change", "Second nested change"]
    assert nested_ordered.find("li", recursive=False) is not None

    raw = RawDocument(
        locator=str(output),
        content=output.read_text(encoding="utf-8"),
        fetched_at=datetime.fromisoformat(CAPTURED_AT),
        source_type="patch_notes",
    )
    chunks = PatchNotesParser().parse(raw)
    rendered = "\n".join(chunk.text for chunk in chunks)
    assert "- Parent change" in rendered
    assert "- First nested change" in rendered
    assert "- Second nested change" in rendered
    assert "- Ordered nested change" in rendered


def test_new_diff_markers_are_removed_without_removing_the_note_text(
    tmp_path: Path,
) -> None:
    output = tmp_path / "snapshot.html"

    _assert_success(_transcribe(output))

    soup = BeautifulSoup(output.read_text(encoding="utf-8"), "html.parser")
    content = soup.select_one("div.content")
    assert content is not None
    assert "(NEW)" not in str(content)
    paragraph = content.find("p")
    assert paragraph is not None
    assert paragraph.get_text(strip=True) == "Introductory text"
    assert "Parent change" in content.get_text(" ", strip=True)
    assert "Second nested change" in content.get_text(" ", strip=True)


def test_sidecar_records_provenance_capture_time_and_the_output_digest(
    tmp_path: Path,
) -> None:
    output = tmp_path / "snapshot.html"

    _assert_success(_transcribe(output))

    metadata = json.loads(_sidecar_path(output).read_text(encoding="utf-8"))
    assert metadata["captured_at"] == CAPTURED_AT
    assert metadata["url"] == OFFICIAL_URL
    assert metadata["retrieved_via"] == MIRROR_URL
    assert metadata["sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()


def test_default_metadata_uses_utc_and_describes_the_mirror_route(
    tmp_path: Path,
) -> None:
    output = tmp_path / "snapshot.html"

    _assert_success(_transcribe(output, captured_at=None, retrieved_via=None))

    metadata = json.loads(_sidecar_path(output).read_text(encoding="utf-8"))
    captured_at = datetime.fromisoformat(metadata["captured_at"])
    assert captured_at.tzinfo is not None
    assert captured_at.utcoffset() == UTC.utcoffset(None)
    assert metadata["retrieved_via"] == "poe2db.tw reproduction (saved local HTML)"


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (
            "2026-12-10T17:54:59",
            "--captured-at must include a timezone, got '2026-12-10T17:54:59'",
        ),
        (
            "not-a-datetime",
            "--captured-at must be an ISO 8601 datetime, got 'not-a-datetime'",
        ),
    ],
)
def test_invalid_captured_at_is_a_one_line_expected_error(
    tmp_path: Path, value: str, message: str
) -> None:
    output = tmp_path / "snapshot.html"

    result = _transcribe(output, captured_at=value)

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == f"error: {message}\n"
    assert "Traceback" not in result.stderr
    assert not output.exists()
    assert not _sidecar_path(output).exists()


def test_unknown_input_layout_is_a_one_line_expected_error(tmp_path: Path) -> None:
    source = tmp_path / "unknown.html"
    source.write_text("<html><h1>1.0.0 Patch Notes</h1><p>Notes</p></html>", encoding="utf-8")
    output = tmp_path / "snapshot.html"

    result = _run_cli(
        source,
        "--output",
        output,
        "--url",
        OFFICIAL_URL,
        "--captured-at",
        CAPTURED_AT,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    assert result.stderr.startswith("error:")
    assert "content root" in result.stderr
    assert "Traceback" not in result.stderr
    assert not output.exists()
    assert not _sidecar_path(output).exists()


def test_unreadable_input_is_a_one_line_expected_error(tmp_path: Path) -> None:
    missing = tmp_path / "missing.html"
    output = tmp_path / "snapshot.html"

    result = _run_cli(
        missing,
        "--output",
        output,
        "--url",
        OFFICIAL_URL,
        "--captured-at",
        CAPTURED_AT,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    assert result.stderr.startswith("error:")
    assert "cannot read input page" in result.stderr
    assert "Traceback" not in result.stderr
    assert not output.exists()
    assert not _sidecar_path(output).exists()


def test_same_input_and_arguments_produce_byte_identical_outputs(tmp_path: Path) -> None:
    output = tmp_path / "snapshot.html"
    sidecar = _sidecar_path(output)

    _assert_success(_transcribe(output))
    first_html = output.read_bytes()
    first_sidecar = sidecar.read_bytes()
    _assert_success(_transcribe(output))

    assert output.read_bytes() == first_html
    assert sidecar.read_bytes() == first_sidecar


def test_missing_required_arguments_are_an_argparse_usage_error() -> None:
    result = _run_cli()

    assert result.returncode == 2
    assert result.stdout == ""
    assert "usage:" in result.stderr
    assert "Traceback" not in result.stderr
