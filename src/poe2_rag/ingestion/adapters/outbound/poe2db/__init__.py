"""Outbound poe2db adapter: dispatching gem and unique-item page parsers."""

from poe2_rag.ingestion.adapters.outbound.poe2db.gem_page_parser import (
    DEFAULT_LEVEL_BLOCK_SIZE,
    EmptyGemPageError,
    MissingPageUrlError,
    NotAGemPageError,
    Poe2dbGemPageParser,
    Poe2dbParseError,
    Poe2dbSourceTypeError,
)
from poe2_rag.ingestion.adapters.outbound.poe2db.item_page_parser import (
    EmptyItemPageError,
    NotAnItemPageError,
    Poe2dbItemPageParser,
)
from poe2_rag.ingestion.adapters.outbound.poe2db.page_parser import (
    Poe2dbPageParser,
    UnsupportedPoe2dbPageError,
)

__all__ = [
    "DEFAULT_LEVEL_BLOCK_SIZE",
    "EmptyGemPageError",
    "EmptyItemPageError",
    "MissingPageUrlError",
    "NotAGemPageError",
    "NotAnItemPageError",
    "Poe2dbGemPageParser",
    "Poe2dbItemPageParser",
    "Poe2dbPageParser",
    "Poe2dbParseError",
    "Poe2dbSourceTypeError",
    "UnsupportedPoe2dbPageError",
]
