"""Opt-in live check that one mapped historical thread produces one chunk (S6).

Run manually with a real contact; the default suite excludes this module:

    POE2_RAG_HTTP_CONTACT="<your contact>" uv run pytest -q -m network \
        tests/network/test_patch_notes_backfill_network.py --basetemp=/tmp/patch-backfill-network
"""

from __future__ import annotations

import os
from pathlib import Path

import httpx2
import pytest

from poe2_rag import bootstrap
from poe2_rag.config import HTTP_CONTACT_VARIABLE
from poe2_rag.ingestion.adapters.outbound.http import PoliteHttpFetcher
from poe2_rag.ingestion.adapters.outbound.json_chunk_repository import (
    JsonChunkRepository,
)
from poe2_rag.ingestion.adapters.outbound.patch_notes_parser import PatchNotesParser
from poe2_rag.ingestion.adapters.outbound.patch_thread_map import load_patch_thread_map
from poe2_rag.ingestion.application import IngestSource
from poe2_rag.shared.adapters.outbound.toml_patch_catalog import TomlPatchCatalog
from poe2_rag.shared.domain import PatchVersion

pytestmark = pytest.mark.network

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CATALOG_PATH = PROJECT_ROOT / "config" / "patches.toml"
MAP_PATH = PROJECT_ROOT / "config" / "patch_thread_ids.toml"
VERSION = PatchVersion.parse("0.5.4e")


def test_one_mapped_thread_produces_exactly_one_chunk(tmp_path: Path) -> None:
    contact = (os.environ.get(HTTP_CONTACT_VARIABLE) or "").strip()
    if not contact:
        pytest.skip(
            f"{HTTP_CONTACT_VARIABLE} is not set; the live fetch requires a real contact"
        )

    catalog = TomlPatchCatalog(CATALOG_PATH)
    thread_map = load_patch_thread_map(MAP_PATH, catalog)
    entry = next(entry for entry in thread_map.mapped if entry.version == VERSION)
    repository = JsonChunkRepository(tmp_path / "processed")
    with httpx2.Client(timeout=60.0) as client:
        pipeline = IngestSource(
            fetcher=PoliteHttpFetcher(
                policy=bootstrap.FORUM_POLICY,
                client=client,
                cache_dir=tmp_path,
                contact=contact,
                request_interval=1.0,
                timeout=60.0,
            ),
            parser=PatchNotesParser(),
            repository=repository,
            catalog=catalog,
        )
        report = pipeline.execute(entry.url)

    chunks = repository.all()
    assert len(report.chunk_ids) == 1
    assert len(chunks) == 1
    assert report.skipped == 0
    assert chunks[0].chunk_id == report.chunk_ids[0]
    assert chunks[0].validity.valid_from == VERSION
    assert chunks[0].source.url == entry.url
