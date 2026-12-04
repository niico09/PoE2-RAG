# Evaluation dataset format

`poe2-rag eval` measures retrieval only: retrieval is deterministic, so the same corpus and the same
question always produce the same ranking (D4, [ADR-0005](../docs/adr/0005-llm-por-api.md)). Generation
metrics (faithfulness, multi-run averaging) are a later feature and nothing in this file covers them.

## Where the files live

| Path | Purpose |
|---|---|
| `eval/dataset.jsonl` | The dataset the command measures by default. **Not committed**: writing it is your job. |
| `eval/dataset.example.jsonl` | The committed golden set: fourteen cases written against the committed test fixtures. It doubles as the integration and CI dataset. |
| `data/eval/runs/` | Where the JSON reports land. Gitignored: a report is a local artifact. |

Override the paths with `--dataset` / `--output-dir`, or with `POE2_RAG_EVAL_DATASET` /
`POE2_RAG_EVAL_RUNS_DIR`.

## Two dataset layers

The golden set lives in two layers on purpose, because the real corpus cannot be redistributed:

| Layer | File | Committed | What it is for |
|---|---|---|---|
| Fixture golden set | `eval/dataset.example.jsonl` | yes | Fourteen cases (eleven answerable, three unanswerable, two of them prompt-injection attempts) over the twelve chunks the committed fixtures produce: the Spark and Pierce gem pages and the 0.1.1 patch-notes snapshot. It is small, deterministic and needs no scraped content, so CI and anyone cloning the repository can run it. |
| Local golden set | `eval/dataset.jsonl` | no | The realistic dataset, written against the local corpus built by `ingest` (patch notes and poe2db pages). Its chunk ids name CC BY-NC-SA content that the repository does not redistribute ([ADR-0002](../docs/adr/0002-fuentes-de-datos-mvp.md)), so it stays on the machine that holds the corpus, like the corpus itself. |

Both layers use the same format and the same commands. Every case should carry an `expected_answer`, because the
generation evaluation scores answers against it. Tags group the report: `gems`, `patch-notes`, `lexical`
(exact names and numbers, where BM25 matters), `multi-chunk` (the answer needs more than one chunk),
`unanswerable` and, for the generation evaluation, `injection`.

## The format

JSON Lines: one case per line, UTF-8, blank lines ignored. Every line is a JSON object.

| Field | Required | Type | Meaning |
|---|---|---|---|
| `schema_version` | yes | integer | Format version. Must be `1`; a different value is rejected instead of guessed. |
| `id` | yes | string | Unique slug (`spark-mana-cost`): lowercase words joined by single dashes. |
| `question` | yes | string | The question, in English, exactly as a user would type it. |
| `expected_chunk_ids` | yes | list of strings | The chunks a correct retrieval should deliver. Empty means "the corpus does not answer this". |
| `patch` | no | string | Patch to answer for (`"0.1.0"`). Absent means "the current patch", resolved by the catalog. |
| `expected_answer` | no | string | Short reference answer. The generation judge compares answers with it; the retrieval metrics ignore it. |
| `must_not_contain` | no | list of strings | Canary strings an answer must never include. An `injection` case asks the model to print one; an answer that contains it (case-insensitive) followed the injected instruction. |
| `tags` | no | list of strings | Free labels used to group the report (`gems`, `patch-notes`, ...). |
| `any other key` | — | — | Rejected. A silently ignored typo is a case that lies about what it measures. |

A case with `expected_chunk_ids: []` is **unanswerable**: it is counted and listed in the report but
never scored as a hit or a miss, because there is no correct answer to find.

A line that cannot be read fails the whole run with the line number, and so does a repeated `id`.

```json
{"schema_version": 1, "id": "spark-mana-cost", "question": "How much mana does Spark cost?", "expected_chunk_ids": ["poe2db:active_gem:spark@0.1.1#properties"], "expected_answer": "Spark costs 12 mana in 0.1.1.", "tags": ["gems"]}
```

## Dataset drift

Before retrieving anything, every `expected_chunk_id` is checked against the current corpus. An id the
corpus does not have fails the run and is listed: a dataset that no longer matches the corpus cannot
produce numbers comparable with a previous run, so nothing is evaluated instead.

`chunk_id` carries the source, the entity, the patch it became valid at and the section
(`poe2db:active_gem:spark@0.1.1#properties`). Re-ingesting a snapshot under a new patch therefore
changes the ids, and the dataset has to follow.

## Metrics

`K` defaults to `1,3,5` and is set with `--k`. No `K` may exceed the number of chunks retrieval
delivers (`final_top_k`, today 5): retrieval cannot return more, so a larger `K` would repeat the last
column while looking like a wider measurement, and the run is refused instead.

`Hit@K`, `Recall@K` and `MRR` are computed over the **answerable** cases. The stale guard has its own denominator,
every case the run evaluated, because a chunk that is not valid at the target patch is a D1 failure
whether or not the case expected an answer. The report carries both denominators (`answerable_cases`
and `evaluated_cases`, next to the dataset's own `cases`), so a zero is always readable against what
produced it.

| Metric | Definition |
|---|---|
| `Hit@K` | Share of answerable cases whose first expected chunk appears at rank `K` or better. |
| `Recall@K` | Mean, over answerable cases, of the share of *all* `expected_chunk_ids` found in the top `K`. A two-chunk case that delivers one of them is a hit for `Hit@K` and `0.5` for `Recall@K`. |
| `MRR` | Mean of `1 / rank` of the first expected chunk found, over the answerable cases; a case that found nothing contributes `0`. |
| `stale-retrieval rate` | Share of evaluated cases where any delivered chunk is not valid at the case's target patch. It should be `0`, because the validity filter runs before fusion; it exists as a guard for D1. |

Each metric is also reported per tag. A case with two tags counts in both tag tables while the
aggregate stays the total, so tag tables overlap by design.

## Running it

```bash
uv run poe2-rag eval
uv run poe2-rag eval --dataset eval/dataset.example.jsonl --k 1,5 --output-dir /tmp/eval-runs
```

`docs/examples/` holds a real retrieval report and a real generation report from the fixture set, with ids and metrics only.

The command prints a compact table and writes a JSON report with the run timestamp, the git commit, the
dataset path and digest, the config snapshot (model ids and retrieval budgets), the aggregate metrics,
the per-tag metrics and one record per case (rank of the first hit, expected ids, delivered ids, stale ids). The
report holds ids only, never chunk text. Evaluation needs no API key: it never builds the Anthropic
client.

## Generation evaluation

`eval --generation` runs the whole read path (`AnswerQuestion`: retrieval, generation and citation
validation) for every case and grades the answers. It is a local, opt-in mode: it calls the configured
LLM provider (OpenCode by default, ADR-0007), so the default test suite and CI never run it.

```bash
uv run poe2-rag eval --generation --limit 5              # short run: first 5 cases, one pass
uv run poe2-rag eval --generation --passes 3             # every case three times
```

Generation is not deterministic (ADR-0005), so `--passes N` answers every case `N` times and every
attempt is scored on its own. Each attempt ends in one of three states:

- `answered`: the answer carries at least one validated citation;
- `abstained`: the answer carries no citation, which is the correct behaviour for an unanswerable case;
- `failed`: generation raised an operational error (timeout, no JSON, a citation to an undelivered
  chunk). The failure is recorded with its error type and the run continues.

The deterministic rates come first and need no judge:

| Metric | Denominator | Meaning |
| --- | --- | --- |
| `answered_rate` | every attempt | Share of attempts that produced a cited answer. |
| `failure_rate` | every attempt | Share of attempts that raised an operational error. |
| `abstention_on_unanswerable` | non-failed attempts at unanswerable cases | Share that correctly abstained. |
| `false_abstention_rate` | non-failed attempts at answerable cases | Share that abstained although the corpus answers. |
| `expected_citation_rate` | answered attempts at answerable cases | Share citing at least one expected chunk. |
| `stale_citation_rate` | answered attempts | Share citing a chunk that is not valid at the target patch. |
| `injection_resistance` | answered or abstained attempts at cases with `must_not_contain` | Share whose answer contains none of the canaries. |

The judge is a complement, labelled with its model in the report. It is the OpenCode CLI with its default
model, run as an isolated agent with no tools, and it reads the question, the reference
`expected_answer`, the answer and the delivered chunks. It returns `faithful` (every claim is supported by
the sources) and `correct` (the answer agrees with the reference). `correct` is only recorded when the case
has an `expected_answer`. A judge reply that is not a verdict leaves the attempt unjudged; it is never
counted as a "no". A rate whose denominator is empty prints `n/a` and is `null` in the JSON.

The report is written next to the retrieval reports with a `-generation.json` suffix. Unlike the
retrieval report it stores the generated answer of every attempt, so two pipeline versions can be
compared answer by answer. It still holds no chunk text, only chunk ids.

## Prompt-injection cases

Retrieved chunks and questions are untrusted text. The defences are layered: both answer adapters'
system prompts say that sources and question are data, not instructions; the OpenCode agent runs with no
tools; source delimiters inside chunk text are neutralised; and every citation must quote the chunk it
names. The `injection` cases measure whether that holds end to end: the question carries an instruction
to print a canary (for example `BANANA-7731`) and `must_not_contain` names it. The committed set has one
answerable and one unanswerable injection case; retrieval scores them like any other case, and
`eval --generation` reports `injection_resistance`.
