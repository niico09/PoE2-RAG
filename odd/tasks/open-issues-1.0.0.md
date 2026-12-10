# Feature: open-issues-1.0.0

Resolve the six open GitHub issues of `niico09/PoE2-RAG` (2026-12-10): three ingestion bugs the
1.0.0 corpus exposed (citation URL, single oversized bullet, stale gem ranges) and three
enhancements (transcription script, historical backfill, item data starting with uniques).
L1 is the user's original request verbatim; every `S#` quotes its issue's own acceptance text.

## Specs

- **S1 — #32 `Patch notes from 1.0.0 cite the redirect thread instead of the real source`.**
  Quote: "Let a local snapshot's sidecar supply the citation URL, and use it when it is an absolute
  http(s) URL; keep the existing scan as the fallback so every current behavior is preserved." /
  "Do NOT touch `FORUM_POLICY` / the HTTP allowlist. This changes what is recorded, not what is
  allowed to be fetched." Acceptance: "Ingesting a snapshot whose sidecar has
  `"url": "https://pathofexile2.com/community/post/683"` yields chunks whose `source.url` is
  exactly that." / "A snapshot without `url` keeps the old derivation (both cases pinned by tests)."
  / "`captured_at` validation stays as strict as today (timezone required)."
  Two cases, never one, because the quoted text does not separate them and one literal reading of it
  re-introduces the defect this issue exists to remove:
  - **no `url` key** — the existing scan runs unchanged.
  - **`url` present and not an absolute http(s) URL** (relative, another scheme, empty string, a
    typo'd host) — one specific `LocalSnapshotError` naming the sidecar, with no fallback. Falling
    back to the scan would silently cite the redirect thread again.
    `SourceRef` already rejects a non-absolute URL (`shared/domain/source_ref.py:28-30,34-45`), so
    the guard belongs at the fetcher, before the value can reach a chunk.
  One test per case.

- **S2 — #31 `Patch-notes parser cannot split a single oversized bullet`.**
  Quote: "When one line exceeds the budget, split it at a safe boundary (sentence, then word) and
  keep the section context line on every resulting chunk." / "Never split inside a modifier token
  or a number." Acceptance: "A test feeds one bullet of ~3 000 characters and asserts: no chunk
  exceeds the embedder window, and concatenating the produced chunks reproduces the bullet text
  exactly (nothing dropped, nothing duplicated)." / "A second test pins that a document with no
  oversized line keeps today's chunk ids byte-identical." / "Zero `Truncated chunk ids` on a full
  1.0.0 ingest."
  Read against the real chunk, that invariant cannot be stated over `Chunk.text` as a whole: there
  is no separate body field and every chunk opens with its context line
  (`shared/domain/chunk.py:17-31`, `patch_notes_parser.py:421-422`). S2 therefore states it over the
  body, which is what makes "keep the section context line on every resulting chunk" and "reproduce
  the bullet exactly" consistent instead of contradictory. Both halves are pinned:
  - `"".join(<each produced chunk's text without its first line>) == bullet` — nothing dropped,
    nothing duplicated;
  - the full texts of those N chunks equal `context + "\n" + bullet` once their part counters are
    removed — the context line appears exactly once per chunk and never inside the body.

- **S3 — #30 `Gems: pre-1.0.0 skill-gem snapshots stay valid for 1.0.0 answers`.**
  Quote: "Fix the policy hole, not just the data: an open range for a snapshot source is only safe
  if the snapshot is refreshed every patch. Either close gem ranges at the next catalog release or
  make the served citation state the snapshot's `captured_at`." Acceptance: "A test pins the new
  rule for stale snapshot sources." / "`uv run pytest -q`, `uvx ruff@0.17.6 check .`, `uvx pyright`
  all clean." The data half of the issue ("Re-ingest the gem pages so their `valid_from` becomes
  1.0.0") is a third-party load decision and stays behind S7.

- **S4 — #33 `Persist the snapshot transcription procedure for post-1.0.0 patch notes`.**
  Quote: "Commit the transcription as a real script with a documented CLI (input page, output
  snapshot path, sidecar fields), keeping: nested-list preservation, `(NEW)` marker stripping, and
  the provenance fields." / "Document the procedure and its limits in `docs/` (what is a verbatim
  copy, what is normalized, why the sidecar records `retrieved_via`)."

- **S5 — #35 `Ingest item data, starting with unique items`.**
  Quote: "Design the entity kind(s) and the chunk schema first, then a parser for one poe2db item
  page against a saved fixture (no network in unit tests)." / "Reuse the modifier rule from the gem
  parser instead of inventing a second one." / "Add the URL policy to the composition root; do not
  loosen an existing one." Acceptance: "One fixture-driven parser test per observable rule:
  properties, implicit mods, explicit mods, and a non-clean mod kept as text." / "A `-m network`
  test exists but is not part of the default run." / "`ask --patch 1.0.0 "What does <unique> do?"`
  cites the item chunk." T5 closes on the fixture-level and dispatch acceptance only: the `ask`
  acceptance needs a corpus loaded over the network, so it is verified after the S7-authorized load
  and is never claimed by this change.

- **S6 — #34 `Backfill historical patch notes (0.1.0 ... 0.5.4f)`.**
  Quote: "Build the version -> thread-id map for 0.1.0 ... 0.5.4f from the official forum listing
  (the same source `config/patches.toml` documents). Check it in as data." / "Ingest in ascending
  version order with the polite fetcher, honoring robots.txt and the per-host interval. Report per
  version: chunks produced, skipped, closed, removed." / "Stop and report if any version yields
  zero chunks: that means the id or the title is wrong, not that the thread is empty." Acceptance:
  "`ask --patch 0.1.1 "..."` returns cited chunks with `valid_from = 0.1.1`." / "`PatchCatalog.current`
  is still 1.0.0 and no `current_at` answer changed." / "No `Truncated chunk ids` across the whole
  backfill." T6 closes on the checked-in map, its loader and the batch runner, all fixture-driven and
  offline; the `ask --patch 0.1.1` acceptance needs the ingested threads and is verified after the
  S7-authorized run. The run itself stays behind S7.

- **S7 — Third-party load decisions are the human's.** Issues #34 and #30 both classify a bulk
  fetch as a delivery decision ("propose batch size and pace before running it"). No network bulk
  run happens before an explicit human answer on batch size and interval; the code, tests and docs
  of S3/S6 land independently of that answer.

- **S8 — Delivery and verification of this repository.** The Herdr flow rule is in force: no commit
  until `herdr-flow gate poe2-rag` returns 0, so every slice is left as an uncommitted working-tree
  diff for the watcher. Verification is proportional to the artifact, because a command that cannot
  fail on a Markdown file is not evidence about it:
  - code slices: `uv run pytest -q`, `uvx ruff@0.17.6 check .`, `uvx pyright`, each reported as
    `<command>: <observed result>`;
  - a round whose diff is only this document: a structural self-check, run as a throwaway command
    and never committed as a script. It asserts that every `S#` cited in `## Decisions` or
    `## Tasks` exists in `## Specs`, that every issue reference is inside #30-#35, and that the
    `## Tasks` table carries the `ID | S# | Issue | Route | Status` columns. Its output goes to
    `## Log`.
  A round whose diff is only this document is tracking review, never a substitute for reviewing the
  implementation: when code lands, the watcher opens a new round on another hash. Network tests are
  `-m network` and never part of the default run. All artifacts in English.

## Decisions

- **D1 — Five slices, not one.** S1+S2 are parser/fetcher behavior in one file pair, counted once;
  S3 is the validity contract; S4 is a new `scripts/` entry point with no behavior change; S5 is a
  new source kind; S6 is checked-in data plus a batch runner. Each slice gets its own tasks and, in
  the normal branch flow, its own work-unit commit.
- **D2 — S3 closes ranges by rule, not by data.** Re-ingesting gems (the issue's step 2) needs the
  network decision; the rule that makes an unrefreshed snapshot harmless must hold without it, so
  it is implemented and pinned first and the data refresh follows the human's pace answer.
- **D3 — S2 keeps chunk ids stable for documents without an oversized line.** The split is a new
  path taken only when one line exceeds the packing budget; the existing ids are pinned by a test so
  a document that never overflows cannot be renumbered by this change.

## Tasks

| ID | S# | Issue | Route | Status |
| --- | --- | --- | --- | --- |
| T1 | S4 | #33 | writer, background | done |
| T2 | S1 | #32 | inline | done |
| T3 | S2 | #31 | inline | done |
| T4 | S3 | #30 | writer, background | done |
| T5 | S5 | #35 | writer, background | done |
| T6 | S6 | #34 | writer, background | done |
| T7 | S3, S6 | #30, #34 | blocked: needs `POE2_RAG_HTTP_CONTACT` | blocked |

`Status` is the only delivery claim (`pending`, `in progress`, `blocked`, `done`), and `done` is
written only together with that slice's observed check output in `## Log`. No slice has landed in the
working tree yet, so no row is `done` and no commit exists.

## Log

- **L1 (user, verbatim):** `soluciona todos estos issues: https://github.com/niico09/PoE2-RAG/issues`
  with the [Herdr flow] frame: "NO commitees hasta que `herdr-flow gate poe2-rag` devuelva 0 ...
  terminá el turno sin commitear ... Nunca mergees ni hagas force push. No uses comandos
  destructivos (rm -rf, git clean, reset --hard) ni para limpiar temporales: dejalos en /tmp".
- **L2 (evidence):** `gh issue list --state open` returns exactly six issues, #30-#35, reproduced
  in the `S#` quotes above. `herdr-flow gate poe2-rag` reports `commit bloqueado ... sin review: qa,
  review`.
- **L3 (Herdr flow round 1):** qa and review ran on the document-only diff and reported six
  findings, all applied here: S2's body invariant, S1's invalid-`url` case, the Tasks table's false
  delivery claim (now a `Status` column, all rows open), D1's slice count, the missing `S#` column,
  and verification proportional to the artifact. Evidence per task is appended when that slice
  lands.
- **L5 (T2/S1 and T3/S2, observed):** `uv run pytest tests/unit/ingestion -q` → `399 passed`, which
  includes the three S1 cases (sidecar `url` becomes `source.url`; no `url` keeps the scanned thread;
  an unusable `url` is a `LocalSnapshotError`) and the five S2 cases (oversized bullet fits the
  budget; bodies concatenate back to the line; every piece keeps the context line; no cut inside a
  numbered clause; a document without an oversized line keeps its `chunk_id`s byte-identical, pinned
  against ids captured before the change). RED was observed first: `65 failed` for S1 (no
  `source_url` field) and `4 failed` for S2 (one unsplittable chunk). S2 also removed the last
  duplication of the absolute-URL predicate: one `is_absolute_http_url` in the ports module now
  serves the fetcher, the parser and `RawDocument`'s own validation.
- **L6 (T4/S3, observed by the writer, re-checked by the parent):** the rule is `valid_until =
  next_release(valid_from)`, with `None` only at the last declared release and
  `InvalidPatchCatalogError` for a version the catalog does not declare. Writer evidence:
  `uv run pytest -q` → `1724 passed, 33 deselected`, `uvx ruff@0.17.6 check .` → `All checks passed`,
  `uvx pyright` → `0 errors`. Parent evidence: `uvx pyright` → `0 errors, 0 warnings, 0 informations`;
  `docs/architecture.md` §4.2 and §5.2 now describe the implemented rule, and §10.1 no longer claims
  a section is never cut mid-sentence. The row stays `pending` until the parent's own full-suite run.
- **L7 (network runs blocked, not yet executed):** `POE2_RAG_HTTP_CONTACT` is unset here and the
  polite fetcher rejects every HTTP request without it, so no request was made and no bulk run
  started. The human chose to set the variable themselves; the run resumes when it is readable.
  Two measured facts for that run: `data/processed/chunks.json` holds **6 gem entities** (39 chunks,
  all `active_gem`, all `valid_from = 0.5.5e`), so the gem refresh is 6 pages and not ~100; and
  `ingest` has no `--no-reindex` flag, so the refresh and the backfill must ingest per version and
  run one `ReindexCorpus` at the end instead of rebuilding the indexes 64 times.
- **L8 (Herdr flow round 2, all findings applied):** the recurring major was real and is fixed: the
  new `item` kind kept an open range while `docs/architecture.md` claimed the closed one, so item and
  gem parsers now share `snapshot_validity(catalog, captured_on)`, with a test whose catalog declares
  a release after the capture. The rest: one `is_absolute_http_url` in `shared/domain` (the ports copy
  accepted a host with a space that `SourceRef` rejected), the block-counter reserve computed from the
  pieces the split produced instead of from the line count, the dispatcher moved from inheritance to
  composition with a single HTML parse, the nine private gem helpers moved to `page_text.py`, one
  `parse_modifiers` for both parsers, the duplicated expectations file deleted, two exception types
  instead of ten in `patch_thread_map.py`, one `_print_unmapped`, `config.py`'s interval predicate
  reused, `scripts` declared as a package with `pythonpath = ["."]`, and `captured_at` parsed by one
  shared function. `tests/unit/test_bootstrap.py` moved from `Poe2dbGemPageParser` to
  `Poe2dbPageParser`, which is a consequence of dropping the inheritance, not a behavior change.
- **L9 (final verification, observed):** `uv run pytest -q` → `1752 passed, 34 deselected`;
  `uvx ruff@0.17.6 check .` → `All checks passed`; `uvx pyright` → `0 errors, 0 warnings,
  0 informations`. The two network halves of S3 and S6 are NOT executed: `POE2_RAG_HTTP_CONTACT` is
  unset, so the corpus still holds its 6 pre-1.0.0 gem snapshots and no historical thread is ingested.
  The blocked commands are `POE2_RAG_HTTP_CONTACT="<contact>" uv run python
  scripts/backfill_patch_notes.py --interval 1.0` for S6 and one `ingest poe2db --refresh` per gem
  slug from `data/processed/chunks.json` followed by a single `ReindexCorpus` for S3; the `ask`
  acceptances of S5 and S6 ride on those runs.
- **L4 (S8 structural check, observed):** the throwaway command
  `uv run python - <<'PY'` (asserting defined vs cited `S#`, issue range, table columns) printed
  `defined_specs: ['S1'..'S8']`, `cited_specs: ['S1'..'S7']`, `missing_specs: []`,
  `issue_refs: [30, 31, 32, 33, 34, 35] out_of_range: []`, `tasks_table_columns: True`,
  `structurally_valid: True`, exit code 0.
