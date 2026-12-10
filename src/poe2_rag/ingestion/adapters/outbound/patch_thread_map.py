"""Load and validate the checked-in historical patch-notes thread map.

The shipped data covers every catalog version from 0.1.0 through 0.5.4f exactly once, either
with a mapped thread or with an evidenced unmapped reason. Listing titles normally contain a
canonical ``PatchVersion`` token. One documented listing typo, ``0.3.1.d``, has a narrow
normalization: one extra dot immediately before one lowercase hotfix letter names that hotfix.
The helper below does not ignore dots generally and rejects two-letter or multi-dot suffixes.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from poe2_rag.shared.domain import (
    InvalidPatchVersionError,
    PatchCatalog,
    PatchVersion,
    is_blank,
)

FIRST_BACKFILL_VERSION = PatchVersion.parse("0.1.0")
LAST_BACKFILL_VERSION = PatchVersion.parse("0.5.4f")
THREAD_URL_PREFIX = "https://www.pathofexile.com/forum/view-thread/"
_ROOT_KEYS = frozenset({"threads", "unmapped"})
_THREAD_KEYS = frozenset({"version", "thread_id", "title"})
_UNMAPPED_KEYS = frozenset({"version", "reason"})
_COMPONENT = r"(0|[1-9][0-9]*)"
_EXTRA_HOTFIX_DOT = re.compile(
    rf"{_COMPONENT}\.{_COMPONENT}\.{_COMPONENT}\.([a-z])"
)


class PatchThreadMapError(RuntimeError):
    """Raised when the patch-thread map is unreadable or inconsistent."""


class UnknownPatchThreadVersionError(PatchThreadMapError):
    """Raised when an entry names a version outside the catalog's declared backfill range."""


@dataclass(frozen=True, slots=True)
class MappedPatchThread:
    """One official listing row whose canonical catalog version has a thread id."""

    version: PatchVersion
    thread_id: str
    title: str

    @property
    def url(self) -> str:
        """The canonical official URL accepted by the existing forum fetch policy."""
        return f"{THREAD_URL_PREFIX}{self.thread_id}"


@dataclass(frozen=True, slots=True)
class UnmappedPatchThread:
    """One declared version for which the official listing proves there is no thread id."""

    version: PatchVersion
    reason: str


PatchThreadEntry = MappedPatchThread | UnmappedPatchThread


@dataclass(frozen=True, slots=True)
class PatchThreadMap:
    """Complete mapped and unmapped entries, always exposed in ascending version order."""

    entries: tuple[PatchThreadEntry, ...]

    @property
    def mapped(self) -> tuple[MappedPatchThread, ...]:
        """Only entries with a thread to ingest."""
        return tuple(entry for entry in self.entries if isinstance(entry, MappedPatchThread))

    @property
    def unmapped(self) -> tuple[UnmappedPatchThread, ...]:
        """Only the evidenced gaps."""
        return tuple(entry for entry in self.entries if isinstance(entry, UnmappedPatchThread))

    def missing_versions(self) -> tuple[PatchVersion, ...]:
        """Return declared versions intentionally left unmapped, in ascending order."""
        return tuple(entry.version for entry in self.unmapped)


def parse_listing_version_token(raw: str) -> PatchVersion:
    """Parse a canonical token or the single-extra-dot hotfix form found in the listing.

    ``0.3.1.d`` therefore becomes ``0.3.1d``. The original parse error is preserved for wider
    malformed forms such as ``0.3.1.de`` and ``0.3.1.d.e`` rather than repairing arbitrary dots.
    """
    try:
        return PatchVersion.parse(raw)
    except InvalidPatchVersionError as original:
        match = _EXTRA_HOTFIX_DOT.fullmatch(raw)
        if match is None:
            raise
        major, minor, patch, hotfix = match.groups()
        try:
            return PatchVersion.parse(f"{major}.{minor}.{patch}{hotfix}")
        except InvalidPatchVersionError:
            raise original from None


def load_patch_thread_map(
    path: str | Path,
    catalog: PatchCatalog,
    *,
    first: PatchVersion = FIRST_BACKFILL_VERSION,
    last: PatchVersion = LAST_BACKFILL_VERSION,
) -> PatchThreadMap:
    """Load ``path`` and prove complete, non-overlapping coverage of the selected range."""
    source = Path(path)
    data = _read_toml(source)
    unknown_root = set(data) - _ROOT_KEYS
    if unknown_root:
        raise PatchThreadMapError(f"{source}: unknown key(s) {sorted(unknown_root)}")

    mapped = tuple(
        _mapped_entry(source, position, entry, catalog, first, last)
        for position, entry in enumerate(
            _entry_tables(source, data, "threads"), start=1
        )
    )
    unmapped = tuple(
        _unmapped_entry(source, position, entry, catalog, first, last)
        for position, entry in enumerate(
            _entry_tables(source, data, "unmapped"), start=1
        )
    )
    _reject_duplicates(mapped, "threads")
    _reject_duplicates(unmapped, "unmapped")

    mapped_versions = {entry.version for entry in mapped}
    unmapped_versions = {entry.version for entry in unmapped}
    conflicts = sorted(mapped_versions & unmapped_versions)
    if conflicts:
        raise PatchThreadMapError(
            f"{source}: version(s) both mapped and unmapped: "
            + ", ".join(str(version) for version in conflicts)
        )

    expected = tuple(version for version in catalog.known() if first <= version <= last)
    covered = mapped_versions | unmapped_versions
    missing = tuple(version for version in expected if version not in covered)
    if missing:
        raise PatchThreadMapError(
            f"{source}: version(s) missing from both threads and unmapped: "
            + ", ".join(str(version) for version in missing)
        )

    entries = tuple(sorted((*mapped, *unmapped), key=lambda entry: entry.version))
    return PatchThreadMap(entries)


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except OSError as exc:
        raise PatchThreadMapError(f"cannot read {path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise PatchThreadMapError(f"{path} is not valid TOML: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise PatchThreadMapError(f"{path} is not valid UTF-8: {exc}") from exc


def _entry_tables(
    path: Path, data: dict[str, Any], key: str
) -> tuple[dict[str, Any], ...]:
    entries = data.get(key, [])
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        raise PatchThreadMapError(
            f"{path}: {key!r} must be an array of tables, got {entries!r}"
        )
    return tuple(cast(dict[str, Any], entry) for entry in entries)


def _mapped_entry(
    path: Path,
    position: int,
    entry: dict[str, Any],
    catalog: PatchCatalog,
    first: PatchVersion,
    last: PatchVersion,
) -> MappedPatchThread:
    where = f"{path}: threads[{position}]"
    _reject_unknown_keys(where, entry, _THREAD_KEYS)
    version = _version(where, entry, catalog, first, last)
    raw_id = entry.get("thread_id")
    if type(raw_id) is int and raw_id > 0:
        thread_id = str(raw_id)
    elif (
        isinstance(raw_id, str)
        and raw_id.isascii()
        and raw_id.isdigit()
        and int(raw_id) > 0
    ):
        thread_id = raw_id
    else:
        raise PatchThreadMapError(
            f"{where}: thread_id must be a positive integer or a string of digits, "
            f"got {raw_id!r}"
        )
    title = entry.get("title")
    if not isinstance(title, str) or is_blank(title):
        raise PatchThreadMapError(
            f"{where}: title must be a non-blank string, got {title!r}"
        )
    return MappedPatchThread(version, thread_id, title)


def _unmapped_entry(
    path: Path,
    position: int,
    entry: dict[str, Any],
    catalog: PatchCatalog,
    first: PatchVersion,
    last: PatchVersion,
) -> UnmappedPatchThread:
    where = f"{path}: unmapped[{position}]"
    _reject_unknown_keys(where, entry, _UNMAPPED_KEYS)
    version = _version(where, entry, catalog, first, last)
    reason = entry.get("reason")
    if not isinstance(reason, str) or is_blank(reason):
        raise PatchThreadMapError(
            f"{where}: reason must be a non-blank string, got {reason!r}"
        )
    return UnmappedPatchThread(version, reason)


def _reject_unknown_keys(
    where: str, entry: dict[str, Any], allowed: frozenset[str]
) -> None:
    unknown = set(entry) - allowed
    if unknown:
        raise PatchThreadMapError(f"{where}: unknown key(s) {sorted(unknown)}")


def _version(
    where: str,
    entry: dict[str, Any],
    catalog: PatchCatalog,
    first: PatchVersion,
    last: PatchVersion,
) -> PatchVersion:
    raw = entry.get("version")
    if not isinstance(raw, str):
        raise PatchThreadMapError(f"{where}: version must be a string, got {raw!r}")
    try:
        version = PatchVersion.parse(raw)
    except InvalidPatchVersionError as exc:
        raise PatchThreadMapError(f"{where}: invalid version: {exc}") from exc
    if not first <= version <= last or not catalog.contains(version):
        raise UnknownPatchThreadVersionError(
            f"{where}: version {version} is not declared in the selected catalog range"
        )
    return version


def _reject_duplicates(entries: tuple[PatchThreadEntry, ...], kind: str) -> None:
    seen: set[PatchVersion] = set()
    for entry in entries:
        if entry.version in seen:
            raise PatchThreadMapError(f"duplicate version {entry.version} in {kind}")
        seen.add(entry.version)
