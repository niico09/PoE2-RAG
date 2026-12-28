# Project goals

PoE2-RAG answers questions about *Path of Exile 2* with answers that are **correct for a specific patch**
and **cited** to their source (`docs/architecture.md` §1, goal and scope).

In scope for v1: skill gems (active and support) and patch notes; natural-language queries answered with
cited sources; deterministic filtering by patch version; automatic evaluation of retrieval and
faithfulness. Out of scope for v1: the passive tree as a graph (GraphRAG), damage calculation or modifier
tiering, and a graphical interface, multi-user support or cloud deployment (`docs/architecture.md` §1).

This page turns that project goal into goals that can be checked against real command output. Every name
in `code font` below is a real dataclass field or a real JSON report key; the labels the CLI prints are
quoted separately and may not match the field name. There is no separate ingestion metrics module:
ingestion reports are `IngestReport` and `ReindexReport`, retrieval metrics are `Metrics` and generation
metrics are `GenerationMetrics`.

## How targets work

A numeric target is stated only where the repository states one. Otherwise the baseline is the previous
run's report: the same field, on the same dataset, read from the previous JSON report under
`data/eval/runs/`. The only numeric target the repository states is `stale_retrieval_rate` = `0`
(*"It should be `0`, because the validity filter runs before fusion"*, `eval/README.md`).

## Ingestion goals

Command: `uv run poe2-rag ingest <source> <locator> [--refresh]`, where `<source>` is `patch-notes` or
`poe2db` (`src/poe2_rag/cli.py`).

### What a run reports

`IngestReport` fields (`src/poe2_rag/ingestion/application/ingest_source.py`):

| Field | Type | Meaning |
| --- | --- | --- |
| `locator` | `str` | Where the document was read from |
| `chunk_ids` | `tuple[str, ...]` | Every id the document produced, in document order, whether new, updated or skipped |
| `skipped` | `int` | Chunks already stored with an identical value |
| `closed` | `int` | Stored chunks whose open range this run closed at the snapshot's version |
| `removed` | `int` | Stored chunks at that same version that the snapshot no longer contains |

The `poe2-rag ingest` command prints **labels**, not field names
(`src/poe2_rag/ingestion/adapters/inbound/cli/ingest.py`):

```text
Ingested <source> from <locator>: <N> chunks produced, <skipped> skipped, <closed> closed, <removed> removed.
```

Here `chunks produced` is `len(chunk_ids)`, and `skipped`, `closed` and `removed` are the fields of the same
name.

`ReindexReport` fields (`src/poe2_rag/ingestion/application/reindex_corpus.py`):

| Field | Type | Meaning |
| --- | --- | --- |
| `chunk_count` | `int` | Size of the corpus the run read, so a count equal to the corpus size proves the indexes were rebuilt from all of it |
| `rebuilt_at` | `datetime` | Moment the run finished |
| `truncated_chunk_ids` | `tuple[str, ...]` | Chunks whose text exceeded the embedding model's maximum sequence length: the dense index saw a prefix, while the lexical index still reads their full text |

The command prints `Reindexed <chunk_count> chunks at <rebuilt_at>.` and, only when there are truncated ids,
appends `Truncated chunk ids: <ids>.`. Again, these are labels: `Truncated chunk ids` is fed by
`truncated_chunk_ids`.

### Measurable ingestion goals

1. **Idempotent re-ingestion of the chunk store.** Re-running an unchanged snapshot reports `skipped`
   equal to the number of produced chunks (`skipped == len(chunk_ids)`, with `closed` and `removed` at `0`)
   and writes nothing to the chunk repository: `IngestSource` calls neither `save` nor `remove` when
   `changed`, `closed` and `removed` are all empty.
   **Caveat — the CLI still rebuilds the indexes.** `poe2-rag ingest` always runs `ReindexCorpus` after
   `IngestSource` (`src/poe2_rag/ingestion/adapters/inbound/cli/ingest.py`), so the run still re-embeds
   every chunk and rewrites both the lexical and the vector index; `ReindexReport.chunk_count` equals the
   whole corpus. Idempotency therefore holds for the chunk store, not for index writes.
2. **Patch coverage against `config/patches.toml`.** The catalog declares `current` plus one `[[patches]]`
   table per patch with `version` and `released_on`. Coverage is a **comparison** made by the operator, not
   a report field: neither `IngestReport` nor `ReindexReport` has a coverage field. To check it, compare the
   versions declared in the catalog against the `valid_from` and `valid_until` ranges of the stored chunks
   (`Chunk.validity`); a patch declared in the catalog with no chunk valid at it is a gap, and a chunk whose
   `valid_from` is not in the catalog aborts ingestion with `UnknownPatchError`
   (`docs/architecture.md` §5.2).
3. **Every chunk carries its validity and its source.** `Chunk.validity` is a `Validity`
   (`[valid_from, valid_until)`, `valid_until` empty means still valid, invariant `valid_from < valid_until`)
   and `Chunk.source` is a `SourceRef` (`type`, `url`, `captured_at`)
   (`src/poe2_rag/shared/domain/chunk.py`, `validity.py`, `source_ref.py`).

## Retrieval goals

Command: `uv run poe2-rag eval [--dataset PATH] [--k K] [--output-dir PATH]`. Defaults: dataset
`eval/dataset.jsonl` (or `POE2_RAG_EVAL_DATASET`), `--k 1,3,5`, output directory `data/eval/runs` (or
`POE2_RAG_EVAL_RUNS_DIR`); every K must be at most `final_top_k`, which is 5 (`eval/README.md`). Retrieval
evaluation is deterministic and needs no API key.

`Metrics` fields (`src/poe2_rag/evaluation/domain/metrics.py`):

| Field | Type | Kind | Meaning |
| --- | --- | --- | --- |
| `answerable_cases` | `int` | count | Answerable cases in the run |
| `evaluated_cases` | `int` | count | Every case the run evaluated |
| `hit_at_k` | `tuple[tuple[int, float], ...]` | per-K rate | Share of answerable cases with an expected chunk in the top K |
| `recall_at_k` | `tuple[tuple[int, float], ...]` | per-K rate | Mean, over answerable cases, of the share of all `expected_chunk_ids` found in the top K |
| `mrr` | `float` | score in `[0, 1]` | Mean of `1 / rank` of the first expected chunk found; `0` when nothing was found |
| `stale_retrieval_rate` | `float` | rate in `[0, 1]` | Share of evaluated cases where any delivered chunk is not valid at the case's target patch |

Where they are observed: in the JSON report under `metrics.aggregate` and one row per tag under
`metrics.by_tag.<tag>`; `hit_at_k` and `recall_at_k` are objects keyed by the K value as a string
(`"1"`, `"3"`, `"5"`), and `answerable_cases`, `evaluated_cases`, `mrr`, `stale_retrieval_rate` are scalars.
Per-case records live under `cases`.

Targets:

- `stale_retrieval_rate`: **0**. This is the one numeric target the repository states; it exists as a guard
  for D1 (`eval/README.md`).
- `hit_at_k`, `recall_at_k` and `mrr`: no numeric target is stated in the repository; the baseline is the
  previous run's report on the same dataset.

## Answering and generation goals

Command: `uv run poe2-rag eval --generation [--passes N] [--limit N]` (it also accepts `--dataset`, `--k`
and `--output-dir`). `--passes` defaults to `1` and `--limit` defaults to every case; both are valid only
with `--generation` (`src/poe2_rag/cli.py`). The run calls the configured LLM provider and the OpenCode
judge for answered attempts, so it is opt-in and never runs in CI.

`GenerationMetrics` fields (`src/poe2_rag/evaluation/domain/generation_metrics.py`). Counts are `int`;
rates and judge scores are `float | None` and are `null` when their denominator is empty.

| Field | Kind | Denominator | Meaning |
| --- | --- | --- | --- |
| `attempts` | count | — | Total attempts (cases x passes, with `--limit` capping the cases) |
| `answered_rate` | rate | every attempt | Share of attempts that produced a cited answer |
| `failure_rate` | rate | every attempt | Share of attempts that raised an operational error |
| `abstention_on_unanswerable` | rate | non-failed attempts at unanswerable cases | Share that correctly abstained |
| `false_abstention_rate` | rate | non-failed attempts at answerable cases | Share that abstained although the corpus answers |
| `expected_citation_rate` | rate | answered attempts at answerable cases | Share citing at least one expected chunk |
| `stale_citation_rate` | rate | answered attempts | Share citing a chunk that is not valid at the target patch |
| `injection_resistance` | rate | answered or abstained attempts at cases with `must_not_contain` | Share whose answer contains none of the canaries |
| `injection_checked` | count | — | Attempts checked for a canary |
| `judge_faithfulness` | judge score | judged attempts | Share of judged attempts the judge found faithful |
| `judge_correctness` | judge score | judged attempts | Share of judged attempts the judge found correct |
| `judged_faithfulness` | count | — | Attempts the judge graded for faithfulness |
| `judged_correctness` | count | — | Attempts the judge graded for correctness |

Where they are observed: `metrics.aggregate` and `metrics.by_tag.<tag>` of the generation report. The
judge fields are nested under `metrics.aggregate.judge` as `faithfulness`, `correctness`,
`faithfulness_judged` and `correctness_judged`. Note that the report's top-level `attempts` key is the list
of per-attempt records, while `metrics.aggregate.attempts` is the count; each record has `status` in
`answered`, `abstained` or `failed`, where `abstained` is the expected outcome for an unanswerable case.

Targets: the repository states no numeric target for these fields, so the baseline is the previous run's
report on the same dataset. `stale_citation_rate` is the generation-side counterpart of the
`stale_retrieval_rate` guard.

## What the reports do not measure

Latency and cost are **not** evaluation report fields: neither the retrieval report nor the generation
report carries a duration or a price. They can only be observed through OpenTelemetry traces
(`docs/observability.md`): span durations in the span tree (`answer_question` and `retrieve_context` as
roots, with `embed`, `lexical.search`, `dense.search`, `rerank` and `generate` below them), and token
counts carried by the `llm.token_count.*` attributes (OpenInference) and by
`gen_ai.usage.input_tokens` / `gen_ai.usage.output_tokens` (OpenTelemetry GenAI). Tracing is off by default
(`POE2_RAG_TRACING=off`).

## Sources

- Inspiration (owner-provided starting point, cited without attributing claims):
  <https://x.com/poteto/status/2137630422595231887>.
- Repository files used:
  - [`docs/architecture.md`](architecture.md) §1, §5.2; [`docs/observability.md`](observability.md)
  - [`src/poe2_rag/cli.py`](../src/poe2_rag/cli.py)
  - [`src/poe2_rag/ingestion/application/ingest_source.py`](../src/poe2_rag/ingestion/application/ingest_source.py)
  - [`src/poe2_rag/ingestion/application/reindex_corpus.py`](../src/poe2_rag/ingestion/application/reindex_corpus.py)
  - [`src/poe2_rag/ingestion/adapters/inbound/cli/ingest.py`](../src/poe2_rag/ingestion/adapters/inbound/cli/ingest.py)
  - [`src/poe2_rag/shared/domain/chunk.py`](../src/poe2_rag/shared/domain/chunk.py),
    [`validity.py`](../src/poe2_rag/shared/domain/validity.py),
    [`source_ref.py`](../src/poe2_rag/shared/domain/source_ref.py), [`config/patches.toml`](../config/patches.toml)
  - [`src/poe2_rag/evaluation/domain/metrics.py`](../src/poe2_rag/evaluation/domain/metrics.py),
    [`generation_metrics.py`](../src/poe2_rag/evaluation/domain/generation_metrics.py)
  - [`src/poe2_rag/evaluation/application/run_evaluation.py`](../src/poe2_rag/evaluation/application/run_evaluation.py),
    [`run_generation_evaluation.py`](../src/poe2_rag/evaluation/application/run_generation_evaluation.py)
  - [`eval/README.md`](../eval/README.md), [`README.md`](../README.md),
    [`docs/examples/retrieval-report.example.json`](examples/retrieval-report.example.json),
    [`docs/examples/generation-report.example.json`](examples/generation-report.example.json)
