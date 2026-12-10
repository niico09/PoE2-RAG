"""Patch catalog read from a TOML configuration file.

The file is a repository artifact, not package data: `uv build` ships this module but not
`config/`, because operators add patches by editing the file instead of reinstalling the package.
`TomlPatchCatalog` receives the path; `bootstrap.py` owns how that path is resolved.
"""

from __future__ import annotations

import tomllib
from datetime import date
from pathlib import Path
from typing import Any

from poe2_rag.shared.domain.errors import (
    InvalidPatchCatalogError,
    InvalidPatchVersionError,
)
from poe2_rag.shared.domain.patch_catalog import InMemoryPatchCatalog
from poe2_rag.shared.domain.patch_release import PatchRelease
from poe2_rag.shared.domain.patch_version import PatchVersion

_ROOT_KEYS = frozenset({"current", "patches"})
_PATCH_KEYS = frozenset({"version", "released_on"})


class PatchCatalogLoadError(RuntimeError):
    """Raised when a catalog file cannot be read or decoded.

    Deliberately not a `DomainError`: a broken file is an environment failure, not a violated
    invariant. Invariants violated by a file that did decode raise `InvalidPatchCatalogError`.
    """


class TomlPatchCatalog:
    """Catalog of the patches declared in a TOML file, validated before it is returned."""

    __slots__ = ("_catalog",)

    def __init__(self, path: str | Path) -> None:
        self._catalog = _load(Path(path))

    def current(self) -> PatchVersion:
        return self._catalog.current()

    def current_at(self, day: date) -> PatchVersion:
        return self._catalog.current_at(day)

    def next_release(self, version: PatchVersion) -> PatchVersion | None:
        return self._catalog.next_release(version)

    def known(self) -> tuple[PatchVersion, ...]:
        return self._catalog.known()

    def contains(self, version: PatchVersion) -> bool:
        return self._catalog.contains(version)


def _load(path: Path) -> InMemoryPatchCatalog:
    """Read and decode `path` into a validated catalog, or raise without exposing anything partial."""
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except OSError as exc:
        raise PatchCatalogLoadError(f"cannot read {path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise PatchCatalogLoadError(f"{path} is not valid TOML: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise PatchCatalogLoadError(f"{path} is not valid UTF-8: {exc}") from exc
    return _build(path, data)


def _build(path: Path, data: dict[str, Any]) -> InMemoryPatchCatalog:
    """Turn decoded TOML data into a catalog, letting the domain reject invariant violations."""
    unknown = set(data) - _ROOT_KEYS
    if unknown:
        raise PatchCatalogLoadError(f"{path}: unknown key(s) {sorted(unknown)}")
    if "current" not in data:
        raise PatchCatalogLoadError(f"{path}: missing 'current'")
    current = _parse_current(path, data["current"])
    entries = data.get("patches", [])
    if not isinstance(entries, list):
        raise PatchCatalogLoadError(f"{path}: 'patches' must be an array of tables, got {entries!r}")
    releases = tuple(
        _entry_release(path, index, entry) for index, entry in enumerate(entries, start=1)
    )
    try:
        return InMemoryPatchCatalog(releases, current)
    except InvalidPatchCatalogError as exc:
        raise InvalidPatchCatalogError(f"{path}: {exc}") from exc


def _parse_current(path: Path, raw: object) -> PatchVersion:
    if not isinstance(raw, str):
        raise PatchCatalogLoadError(f"{path}: 'current' must be a string, got {raw!r}")
    try:
        return PatchVersion.parse(raw)
    except InvalidPatchVersionError as exc:
        raise PatchCatalogLoadError(f"{path}: invalid 'current': {exc}") from exc


def _entry_release(path: Path, position: int, entry: object) -> PatchRelease:
    """Validate one `[[patches]]` table and return the release it declares.

    `released_on` is required: a known patch without a date cannot answer "which patch was current
    on this day", which is what the poe2db snapshot needs to place its values on the timeline.
    """
    where = f"{path}: patches[{position}]"
    if not isinstance(entry, dict):
        raise PatchCatalogLoadError(f"{where} must be a table, got {entry!r}")
    unknown = set(entry) - _PATCH_KEYS
    if unknown:
        raise PatchCatalogLoadError(f"{where}: unknown key(s) {sorted(unknown)}")
    if "version" not in entry:
        raise PatchCatalogLoadError(f"{where}: missing 'version'")
    if "released_on" not in entry:
        raise PatchCatalogLoadError(f"{where}: missing 'released_on'")
    raw = entry["version"]
    if not isinstance(raw, str):
        raise PatchCatalogLoadError(f"{where}: 'version' must be a string, got {raw!r}")
    try:
        version = PatchVersion.parse(raw)
    except InvalidPatchVersionError as exc:
        raise PatchCatalogLoadError(f"{where}: invalid version: {exc}") from exc
    released_on = entry["released_on"]
    if type(released_on) is not date:
        raise PatchCatalogLoadError(f"{where}: 'released_on' must be a TOML date, got {released_on!r}")
    return PatchRelease(version, released_on)
