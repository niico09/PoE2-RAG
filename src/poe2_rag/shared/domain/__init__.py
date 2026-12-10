"""Shared domain model: value objects and entities with no external dependencies."""

from poe2_rag.shared.domain._text import is_blank
from poe2_rag.shared.domain.chunk import Chunk
from poe2_rag.shared.domain.entity_ref import ENTITY_KINDS, EntityRef
from poe2_rag.shared.domain.errors import (
    DomainError,
    InvalidChunkError,
    InvalidEntityRefError,
    InvalidModifierError,
    InvalidPatchCatalogError,
    InvalidPatchVersionError,
    InvalidSourceRefError,
    InvalidValidityError,
    PatchNotReleasedError,
)
from poe2_rag.shared.domain.modifier import Modifier, ModifierKind
from poe2_rag.shared.domain.patch_catalog import InMemoryPatchCatalog, PatchCatalog
from poe2_rag.shared.domain.patch_release import PatchRelease
from poe2_rag.shared.domain.patch_version import PatchVersion
from poe2_rag.shared.domain.source_ref import SourceRef, is_absolute_http_url
from poe2_rag.shared.domain.validity import Validity

__all__ = [
    "ENTITY_KINDS",
    "Chunk",
    "DomainError",
    "EntityRef",
    "InMemoryPatchCatalog",
    "InvalidChunkError",
    "InvalidEntityRefError",
    "InvalidModifierError",
    "InvalidPatchCatalogError",
    "InvalidPatchVersionError",
    "InvalidSourceRefError",
    "InvalidValidityError",
    "Modifier",
    "ModifierKind",
    "PatchCatalog",
    "PatchNotReleasedError",
    "PatchRelease",
    "PatchVersion",
    "SourceRef",
    "Validity",
    "is_absolute_http_url",
    "is_blank",
]
