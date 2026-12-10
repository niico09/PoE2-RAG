"""Opt-in live ingest of one real poe2db unique-item page through the container (S5).

Run manually with a real contact; the default suite excludes this module's `network` marker:

    POE2_RAG_HTTP_CONTACT="<your contact>" \
        uv run pytest -q -m network tests/network/test_poe2db_item_network.py \
        --basetemp=/tmp/poe2db-item-capture

The fetched page and metadata stay under `tmp_path` and are never committed.
"""

from __future__ import annotations

import os
from pathlib import Path

import httpx2
import pytest

from poe2_rag.bootstrap import Container
from poe2_rag.config import (
    HTTP_CONTACT_VARIABLE,
    INDEX_DIR_VARIABLE,
    PATCH_CATALOG_VARIABLE,
    PROCESSED_DIR_VARIABLE,
    RAW_DIR_VARIABLE,
    load_config,
)
from poe2_rag.ingestion.application import IngestSource

pytestmark = pytest.mark.network

URL = "https://poe2db.tw/us/The_Bringer_of_Rain"
CATALOG = Path(__file__).parents[2] / "config" / "patches.toml"


def test_one_real_unique_page_ingests_an_item_chunk_through_the_container(
    tmp_path: Path,
) -> None:
    contact = (os.environ.get(HTTP_CONTACT_VARIABLE) or "").strip()
    if not contact:
        pytest.skip(
            f"{HTTP_CONTACT_VARIABLE} is not set; the live unique-page ingest requires "
            "a real contact so the User-Agent identifies the operator"
        )

    environ = {
        HTTP_CONTACT_VARIABLE: contact,
        RAW_DIR_VARIABLE: str(tmp_path / "raw"),
        PROCESSED_DIR_VARIABLE: str(tmp_path / "processed"),
        INDEX_DIR_VARIABLE: str(tmp_path / "index"),
        PATCH_CATALOG_VARIABLE: str(CATALOG),
        "POE2_RAG_HTTP_TIMEOUT": "60",
    }
    with httpx2.Client(timeout=60.0) as client:
        container = Container(load_config(environ), environ=environ, http_client=client)
        pipeline = container.ingest_source(source="poe2db", refresh=False)
        assert isinstance(pipeline, IngestSource)
        raw = pipeline._fetcher.fetch(URL)
        chunks = pipeline._parser.parse(raw)

    assert raw.locator == URL
    assert raw.source_type == "poe2db"
    assert raw.fetched_at.tzinfo is not None
    assert any(chunk.entity.kind == "item" for chunk in chunks)
    assert {chunk.source.url for chunk in chunks} == {URL}
