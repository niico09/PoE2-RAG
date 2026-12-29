# Empirical research playbook

A pre-implementation playbook for changing the PoE2-RAG pipeline: measure first, isolate the subsystem,
argue the idea against the project's principles and goals, state a hypothesis in metric fields, get
approval, then implement and re-measure with the same dataset.

## 1. Measure the baseline

- Retrieval: `uv run poe2-rag eval` (defaults: dataset `eval/dataset.jsonl`, `--k 1,3,5`, report directory
  `data/eval/runs`). Retrieval evaluation is deterministic and needs no API key.
- When the change involves generation: `uv run poe2-rag eval --generation`, optionally with `--passes N`
  (default `1`) and `--limit N` (first N cases). Generation is not deterministic, so `--passes N` answers
  every case N times and scores every attempt on its own.
- Pass an explicit `--dataset` for every run (`eval/dataset.example.jsonl` for the committed fixture set) and
  use `--output-dir` if you want the baseline and the candidate runs side by side.
- Read the JSON reports written under `data/eval/runs/` (gitignored; `POE2_RAG_EVAL_RUNS_DIR` overrides the
  directory). There is one report per run; the generation report adds a `-generation.json` suffix. The
  schema is shown by the two example reports,
  [`examples/retrieval-report.example.json`](examples/retrieval-report.example.json) and
  [`examples/generation-report.example.json`](examples/generation-report.example.json), described in
  [`examples/README.md`](examples/README.md).

Before trusting a baseline, check that it is comparable: `dataset.sha256` identifies the dataset and
`run.git_commit` identifies the code that produced the numbers. An expected chunk id missing from the corpus
aborts the run with the complete list instead of producing numbers over a drifted dataset (`eval/README.md`).

## 2. Isolate the dominant failing subsystem

Read the per-case records and the per-tag tables, not just the aggregate.

- **Retrieval report:** top-level `cases`, one record per case with `id`, `answerable`, `tags`, `patch`,
  `first_hit_rank`, `expected_chunk_ids`, `delivered_chunk_ids` and `stale_chunk_ids`; and
  `metrics.by_tag.<tag>` with the same fields as `metrics.aggregate` (`answerable_cases`,
  `evaluated_cases`, `hit_at_k`, `recall_at_k`, `mrr`, `stale_retrieval_rate`).
- **Generation report:** top-level `attempts`, one record per attempt with `id`, `pass`, `answerable`,
  `tags`, `patch`, `status`, `expected_chunk_ids`, `delivered_chunk_ids`, `cited_chunk_ids`,
  `stale_cited_chunk_ids`, `leaked_canary`, `error` and `judge` (`faithful`, `correct`, `error`); and
  `metrics.by_tag.<tag>` with the same fields as `metrics.aggregate`.
- **Tags in the example reports:** `gems`, `injection`, `lexical`, `multi-chunk`, `patch-notes`; the
  generation report also has `unanswerable`.

Read the evidence against the three subsystems:

| Evidence in the report | Subsystem to look at |
| --- | --- |
| `first_hit_rank` is `null` or larger than the K being measured, for a case whose expected chunk exists and is valid | Retrieval: lexical index, dense index, fusion or reranking order |
| The expected chunk is in `delivered_chunk_ids` but the attempt is `failed` or `abstained`, `cited_chunk_ids` misses the expected chunk, or the per-attempt `judge.faithful` is `false` | Generation: prompt, citation handling or answer validation |
| `stale_chunk_ids` (retrieval) or `stale_cited_chunk_ids` (generation) is non-empty, or a stored chunk carries the wrong validity range compared with the source | Ingestion: validity or supersession; `stale_retrieval_rate` is a D1 guard and should stay `0` |
| One `metrics.by_tag` row carries most of the failures | The tag names the class of input to investigate first |

For ingestion, the stored corpus is `data/processed/chunks.json` (`POE2_RAG_PROCESSED_DIR`), and
`ReindexReport.truncated_chunk_ids` names chunks the dense index only reaches through a prefix.

## 3. Contrast the idea with the principles and goals

Check the proposal against [`design-principles.md`](design-principles.md) and
[`project-goals.md`](project-goals.md) before measuring anything. If it conflicts with a principle, name the
principle and say why the principle should change (a new ADR) instead of implementing around it. If it moves
no goal, or moves a field in the wrong direction, say so. If it needs a metric that no report carries, that
is part of the proposal: the metric has to be added to the report schema deliberately, not asserted in
prose.

## 4. State a measurable hypothesis

Name the exact report fields expected to move, in which direction, and the fields that must not regress.
Use the names as they appear in the report, for example:

- retrieval: raise `metrics.aggregate.mrr` and `metrics.aggregate.recall_at_k` at `3`, with
  `metrics.aggregate.hit_at_k` at `1` not regressing and `metrics.aggregate.stale_retrieval_rate` staying at
  `0`;
- generation: raise `metrics.aggregate.expected_citation_rate`, with
  `metrics.aggregate.false_abstention_rate` and `metrics.aggregate.stale_citation_rate` not rising.

State a numeric target only where the repository states one (`stale_retrieval_rate` = `0`); otherwise the bar
is the baseline report from step 1. A hypothesis that cannot be falsified with the fields in the reports is
not ready.

## 5. Implement only after approval

Do not write code, tests or configuration before the hypothesis is approved. The approval is the human
decision on the hypothesis; a progress update is not approval.

## 6. Re-measure with the same dataset and compare reports

- Re-run the same commands from step 1 with the same `--dataset` (and, for generation, the same `--passes`
  and `--limit`), then confirm that `dataset.sha256` matches the baseline report.
- Compare field by field: `metrics.aggregate` first, then `metrics.by_tag`, then the per-case records
  (`cases` or `attempts`) whose outcome changed. Use the per-attempt `judge`, `cited_chunk_ids`,
  `delivered_chunk_ids` and `stale_cited_chunk_ids` fields to explain a difference instead of guessing.
- If the hypothesis did not move its field, treat it as a negative result and report it; do not widen the
  change until something moves.

## Generation evaluation and CI

`eval --generation` calls the configured LLM provider and the OpenCode judge, so it is opt-in and **never
runs in CI** (`eval/README.md`, `README.md`). CI runs the default test suite, ruff and pyright only. Believe
the reports, not the test suite, for anything that depends on generation quality.

## Sources

- Inspiration (owner-provided starting point, cited without attributing claims):
  <https://x.com/poteto/status/2137630422595231887>.
- Repository files used:
  - [`docs/examples/README.md`](examples/README.md),
    [`docs/examples/retrieval-report.example.json`](examples/retrieval-report.example.json),
    [`docs/examples/generation-report.example.json`](examples/generation-report.example.json)
  - [`docs/design-principles.md`](design-principles.md), [`docs/project-goals.md`](project-goals.md)
  - [`eval/README.md`](../eval/README.md), [`README.md`](../README.md)
  - [`src/poe2_rag/cli.py`](../src/poe2_rag/cli.py)
  - [`src/poe2_rag/evaluation/application/run_evaluation.py`](../src/poe2_rag/evaluation/application/run_evaluation.py),
    [`run_generation_evaluation.py`](../src/poe2_rag/evaluation/application/run_generation_evaluation.py)
  - [`src/poe2_rag/evaluation/domain/metrics.py`](../src/poe2_rag/evaluation/domain/metrics.py),
    [`generation_metrics.py`](../src/poe2_rag/evaluation/domain/generation_metrics.py)
  - [`src/poe2_rag/ingestion/application/reindex_corpus.py`](../src/poe2_rag/ingestion/application/reindex_corpus.py)
