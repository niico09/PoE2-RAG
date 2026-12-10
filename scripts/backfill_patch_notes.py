"""Backfill mapped historical patch-notes threads in ascending version order.

Each version uses the container's existing patch-notes ``IngestSource`` pipeline: polite fetch,
parse and persist. Index rebuilding is deliberately deferred until every mapped version succeeds,
so a 57-thread walk rebuilds BM25 and Chroma once, not once per thread. An evidenced unmapped
version is reported and skipped. Zero chunks is a mapping failure: it stops the walk and suppresses
the final reindex so stale indexes cannot masquerade as a successful backfill.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from poe2_rag.config import (
    HTTP_CONTACT_VARIABLE,
    HTTP_REQUEST_INTERVAL_VARIABLE,
    ConfigurationError,
    _require_positive_seconds,
)
from poe2_rag.ingestion.adapters.outbound.patch_thread_map import (
    FIRST_BACKFILL_VERSION,
    LAST_BACKFILL_VERSION,
    MappedPatchThread,
    PatchThreadMapError,
    UnmappedPatchThread,
    load_patch_thread_map,
)
from poe2_rag.ingestion.application.ingest_source import IngestReport
from poe2_rag.ingestion.application.reindex_corpus import ReindexReport
from poe2_rag.shared.domain import InvalidPatchVersionError, PatchCatalog, PatchVersion

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MAP_PATH = PROJECT_ROOT / "config" / "patch_thread_ids.toml"


class IngestSourceRunner(Protocol):
    def execute(self, locator: str) -> IngestReport:
        """Fetch, parse and persist one thread without rebuilding indexes."""
        ...


class ReindexCorpusRunner(Protocol):
    def execute(self) -> ReindexReport:
        """Rebuild both indexes once from the completed corpus."""
        ...


class BackfillContainer(Protocol):
    @property
    def expected_errors(self) -> tuple[type[Exception], ...]:
        """Operational failures the composition root exposes to command boundaries."""
        ...

    @property
    def patch_catalog(self) -> PatchCatalog:
        """The catalog against which the shipped map is validated."""
        ...

    @property
    def reindex_corpus(self) -> ReindexCorpusRunner:
        """The one reindex use case called after a successful walk."""
        ...

    def ingest_source(self, *, source: str, refresh: bool) -> IngestSourceRunner:
        """Return the existing source-specific ingest use case."""
        ...


def _patch_version(raw: str) -> PatchVersion:
    try:
        return PatchVersion.parse(raw)
    except InvalidPatchVersionError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _positive_interval(raw: str) -> float:
    try:
        # Reuse the configuration predicate after converting argparse's string input.
        return _require_positive_seconds("interval", float(raw))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"expected a positive finite number of seconds, got {raw!r}"
        ) from exc


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Ingest mapped official patch-notes threads from 0.1.0 through 0.5.4f in "
            "ascending order, then rebuild the indexes once."
        )
    )
    parser.add_argument(
        "--contact",
        help=f"User-Agent contact (default: {HTTP_CONTACT_VARIABLE})",
    )
    parser.add_argument(
        "--interval",
        type=_positive_interval,
        help=(
            "minimum seconds between requests to the forum host "
            f"(default: {HTTP_REQUEST_INTERVAL_VARIABLE}, or 1.0)"
        ),
    )
    parser.add_argument(
        "--from",
        dest="from_version",
        type=_patch_version,
        default=FIRST_BACKFILL_VERSION,
        metavar="VERSION",
        help="first catalog version to walk (default: 0.1.0)",
    )
    parser.add_argument(
        "--to",
        dest="to_version",
        type=_patch_version,
        default=LAST_BACKFILL_VERSION,
        metavar="VERSION",
        help="last catalog version to walk (default: 0.5.4f)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the ascending plan, including evidenced gaps, without fetching or reindexing",
    )
    return parser


def _default_container(args: argparse.Namespace) -> BackfillContainer:
    """Build the real container with only the two CLI HTTP overrides applied."""
    from poe2_rag import bootstrap

    environ = dict(os.environ)
    if args.contact is not None:
        environ[HTTP_CONTACT_VARIABLE] = args.contact
    if args.interval is not None:
        environ[HTTP_REQUEST_INTERVAL_VARIABLE] = str(args.interval)
    bootstrap.silence_model_loading_noise()
    return bootstrap.build_container(environ)


def _report_error(error: Exception) -> int:
    print(f"error: {' '.join(str(error).split())}", file=sys.stderr)
    return 1


def _print_reindex(report: ReindexReport) -> None:
    line = f"Reindexed {report.chunk_count} chunks at {report.rebuilt_at.isoformat()}."
    if report.truncated_chunk_ids:
        line += " Truncated chunk ids: " + ", ".join(report.truncated_chunk_ids) + "."
    print(line)


def _print_unmapped(entry: UnmappedPatchThread) -> None:
    print(f"{entry.version}: unmapped: {entry.reason}.")


def _print_plan(entries: Sequence[MappedPatchThread | UnmappedPatchThread]) -> None:
    for entry in entries:
        if isinstance(entry, UnmappedPatchThread):
            _print_unmapped(entry)
        else:
            print(f"{entry.version}: {entry.url} — {entry.title}")


def main(
    argv: Sequence[str] | None = None,
    *,
    container: BackfillContainer | None = None,
) -> int:
    """Run the batch, returning 1 for an expected failure or a zero-chunk mapping."""
    parser = _argument_parser()
    args = parser.parse_args(argv)
    if args.from_version > args.to_version:
        parser.error("--from must not exceed --to")
    if (
        args.from_version < FIRST_BACKFILL_VERSION
        or args.to_version > LAST_BACKFILL_VERSION
    ):
        parser.error("version bounds must stay within 0.1.0 and 0.5.4f")

    try:
        runtime = container if container is not None else _default_container(args)
    except ConfigurationError as exc:
        return _report_error(exc)

    try:
        thread_map = load_patch_thread_map(DEFAULT_MAP_PATH, runtime.patch_catalog)
        entries = tuple(
            entry
            for entry in thread_map.entries
            if args.from_version <= entry.version <= args.to_version
        )
        if args.dry_run:
            _print_plan(entries)
            return 0

        ingest = runtime.ingest_source(source="patch-notes", refresh=False)
        for entry in entries:
            if isinstance(entry, UnmappedPatchThread):
                _print_unmapped(entry)
                continue
            report = ingest.execute(entry.url)
            produced = len(report.chunk_ids)
            print(
                f"{entry.version}: {produced} chunks produced, {report.skipped} skipped, "
                f"{report.closed} closed, {report.removed} removed."
            )
            if produced == 0:
                print(
                    f"error: {entry.version} produced zero chunks; the thread id or title "
                    f"is wrong: {entry.url} — {entry.title}",
                    file=sys.stderr,
                )
                return 1

        _print_reindex(runtime.reindex_corpus.execute())
    except (PatchThreadMapError, *runtime.expected_errors) as exc:
        return _report_error(exc)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
