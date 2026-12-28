# PoE2-RAG: Retrieval-Augmented Generation for Path of Exile 2

A modular RAG pipeline built for the problems of a domain with dense technical data, lexical ambiguity (*more* vs. *increased* damage) and frequent obsolescence caused by the continuous balance patches of *Path of Exile 2*.

> **Status:** in implementation, with the MVP CLI working. The shared domain model, the patch catalog, the `AnswerQuestion` use case and its query ports, the first ingestion slice (`IngestSource`, JSON repository, local snapshot fetcher and patch-notes parser), the polite HTTP fetcher and the poe2db adapter (local cache, `robots.txt`, request pacing and gem page parser), the BM25 lexical index (`ReindexCorpus`, own tokenizer and a persisted JSON index), the dense index (local `bge-base-en-v1.5` embedder over embedded Chroma), the cross-encoder reranker, generation with native citations, the configuration (`AppConfig`), the composition root (`bootstrap.py`) and the `ingest`, `ask` and `eval` commands all exist with tests. Patch-notes ingestion accepts the official thread by URL or a local snapshot: the HTTP fetcher applies a closed per-host policy and caches the thread under `data/raw/patch_notes/`. `eval` measures retrieval (Hit@K, Recall@K, MRR and the stale-retrieval rate) at no API cost, and `eval --generation` measures the whole read path with deterministic rates and an OpenCode judge. Read queries can be traced with OpenTelemetry and inspected in a local Phoenix. Not yet: the poe2wiki.net adapter.
> The full design is in [`docs/architecture.md`](docs/architecture.md) and the decisions in [`docs/adr/`](docs/adr/). The durable rules are in [`docs/design-principles.md`](docs/design-principles.md), the measurable goals in [`docs/project-goals.md`](docs/project-goals.md) and the change playbook in [`docs/empirical-research.md`](docs/empirical-research.md).

---

## 🎯 Goal and technical challenges

Conventional RAG systems (naive RAG based only on vector similarity over dense embeddings) fail on PoE2 for three structural reasons:

1. **Lexical vs. semantic ambiguity:** terms that are semantically identical have opposite mathematical meanings in the game's calculation engine (for example, `+X% increased damage` is additive, while `+X% more damage` is multiplicative). Dense embedding search tends to blur them together.
2. **Proper names and exact modifiers:** questions about passive nodes, gem names (`Spark`, `Blight`) or item modifiers need exact lexical matches, where embeddings suffer from semantic false positives.
3. **Patch obsolescence:** a mechanic or balance value valid in version `0.1.0` may be outdated or removed in `0.2.0`. The pipeline must always filter by version and validity metadata.

---

## 🏗️ System architecture

Hexagonal architecture with two flows that only meet through the indexes: **ingestion** (offline) and **query** (online). Details in [`docs/architecture.md`](docs/architecture.md).

```text
[ Sources: poe2db / poe2wiki.net / Patch notes ]
                    │
                    ▼
     [ Ingestion & semantic parser ]
   (structured chunking per gem / section,
    validity as a patch range)
                    │
                    ▼
          [ Hybrid indexing ]
    ┌───────────────┴───────────────┐
    ▼                               ▼
[ BM25 lexical index ]      [ Dense vector store ]
(names, exact tags)         (Chroma + bge-base-en-v1.5)
    └───────────────┬───────────────┘
                    │  pre-filter by patch validity
                    ▼
       [ Reciprocal Rank Fusion ]
                    │
                    ▼
     [ Reranking (cross-encoder) ]
    (bge-reranker-base, final top-K)
                    │
                    ▼
   [ LLM with native citations (OpenCode or Claude) ]
```

| Component | MVP choice | Decision |
|---|---|---|
| Language | Everything in English | [ADR-0001](docs/adr/0001-idioma-mvp-ingles.md) |
| Sources | poe2db, official patch notes, poe2wiki.net | [ADR-0002](docs/adr/0002-fuentes-de-datos-mvp.md) |
| Vector store | Embedded Chroma | [ADR-0003](docs/adr/0003-vector-store-chroma.md) |
| Embeddings | Local `bge-base-en-v1.5` | [ADR-0004](docs/adr/0004-embeddings-locales.md) |
| Generation | Claude Sonnet 5.5 by API | [ADR-0005](docs/adr/0005-llm-por-api.md) |
| Generation (default) | OpenCode CLI, no API billing | [ADR-0007](docs/adr/0007-generacion-via-opencode.md) |
| Interface | CLI (`ingest`, `ask`, `eval`) | [ADR-0006](docs/adr/0006-cli-como-interfaz.md) |

---

## 🚀 Usage

Requirements: Python ≥ 3.12 and [`uv`](https://docs.astral.sh/uv/). Derived artifacts (`data/raw/`, `data/processed/`, `data/index/`, `data/eval/`, `data/traces/`) are produced locally and kept out of version control ([ADR-0002](docs/adr/0002-fuentes-de-datos-mvp.md)).

### Ingestion

```bash
# Ingest a local patch-notes snapshot and rebuild both indexes
uv run poe2-rag ingest patch-notes data/raw/patch-notes-0.1.1.html

# Ingest an official forum thread from its URL (no sidecar or prior download needed)
uv run poe2-rag ingest patch-notes https://www.pathofexile.com/forum/view-thread/4009785

# Force a fresh download of that thread
uv run poe2-rag ingest patch-notes https://www.pathofexile.com/forum/view-thread/4009785 --refresh

# Ingest a poe2db gem page (uses the local cache if it was already downloaded)
uv run poe2-rag ingest poe2db https://poe2db.tw/us/Spark

# Force a fresh download of that page
uv run poe2-rag ingest poe2db https://poe2db.tw/us/Spark --refresh
```

The `patch-notes` locator is a local path or the URL of an official thread. A local snapshot needs its `<file>.meta.json` sidecar with `{"captured_at": "<ISO 8601 with timezone>"}`; without it the run fails instead of inventing a capture date. A forum URL is downloaded instead: only `https://www.pathofexile.com/forum/view-thread/<id>` is accepted (no port, query, fragment, trailing slash or other host), the thread is cached under `data/raw/patch_notes/` and `captured_at` comes from the download time, not from the run date; `--refresh` forces a new download and without the flag the run reads the cache. `--refresh` on a local path is a usage error (exit 2), because a snapshot has no cache to skip. Every source fetched over HTTP (poe2db, `https://poe2db.tw/us/<slug>`, and the forum) requires `POE2_RAG_HTTP_CONTACT`: the value travels in the `User-Agent` so the site knows who is asking, it has no default and the run fails without it; a local snapshot does not need it. Downloads respect `robots.txt`, wait `POE2_RAG_HTTP_REQUEST_INTERVAL` between requests to the same host, use a timeout and store the page under `data/raw/poe2db/` with a sidecar (`url`, `fetched_at`, `status`, digest); a second run without `--refresh` reads the cache and does not touch the network. poe2db content belongs to Grinding Gear Games and is wiki-like content under CC BY-NC-SA 3.0: it is used non-commercially, every chunk keeps its `SourceRef` and the corpus is not redistributed ([ADR-0002](docs/adr/0002-fuentes-de-datos-mvp.md)). If you update `config/patches.toml`, run `--refresh` before re-ingesting: a page served from the cache is tagged with the patch current at ingestion time, not at capture time. `poe2wiki.net` will join the same command once its adapter exists. Ingestion **needs no key**: the dense index embeddings come from a local model, so the command works on a machine that never calls an API.

> **From 1.0.0 on, the Early Access forum no longer hosts the notes.** Each release's `view-thread/<id>` is now only a redirect to `https://pathofexile2.com/community/post/<id>`, and that post is served by an auth-gated SPA: no static HTML and no public JSON, so the URL locator —and its host allowlist— cannot reach those versions. The route is a local snapshot transcribed into the news layout documented in [`docs/architecture.md` §5.2](docs/architecture.md), with its `captured_at` sidecar and the real provenance (`url`, `retrieved_via`) in its own sidecar fields. Use [`scripts/transcribe_patch_notes.py`](scripts/transcribe_patch_notes.py); its CLI, normalization rules, and limits are documented in [`docs/patch-notes-snapshots.md`](docs/patch-notes-snapshots.md).

### Query

Generation runs through the configured provider. The default is the local OpenCode CLI with `opencode-go/deepseek-v4.1-flash` ([ADR-0007](docs/adr/0007-generacion-via-opencode.md)), which needs no API key. With `POE2_RAG_LLM_PROVIDER=claude` generation uses the Claude API ([ADR-0005](docs/adr/0005-llm-por-api.md)): the key is read from the environment by the SDK and is never stored in the configuration or printed. Copy `.env.example` to `.env`, fill in `ANTHROPIC_API_KEY` and run the commands with `--env-file`:

```bash
uv run poe2-rag ask "How much mana does Spark cost?"
uv run --env-file .env poe2-rag ask "What changed for Spark?" --patch 0.1.0
```

Without `--patch` the answer is for the `current` patch of `config/patches.toml`. The output shows the answer, the version used and the numbered citations (chunk, quoted text and source URL); if the retrieved context is not enough, the fixed "no information" answer is printed with a note that no citation backs it.

Exit codes: `0` success, `1` expected error (one line on stderr, no traceback) and `2` command-line usage error.

> **Known caveat:** a local model that cannot be loaded (no network on the first run, or a misspelled model id) still surfaces as a `sentence-transformers` traceback, because the adapter does not wrap that error. It joins the contract as soon as `BgeEmbedder` translates it into its own error; wrapping it is an adapter change, not a boundary change, and catching `OSError` at the boundary would also hide permission and disk failures.

### Evaluation

`eval` measures retrieval: retrieval is deterministic, so the run needs neither `ANTHROPIC_API_KEY` nor a generation model. `eval --generation` measures the whole read path, generation included, and is opt-in. The dataset is versioned JSONL and its format, the two dataset layers and every metric are described in [`eval/README.md`](eval/README.md); each command prints a table and writes one JSON report per run under `data/eval/runs/`, which is out of version control.

```bash
# Measure the configured dataset (eval/dataset.jsonl) with Hit@K, Recall@K and MRR at 1, 3 and 5
uv run poe2-rag eval

# Explicit dataset, cut-offs and report directory
uv run poe2-rag eval --dataset eval/dataset.example.jsonl --k 1,5 --output-dir /tmp/eval-runs

# Answer and grade the first 5 cases once (OpenCode generator and OpenCode judge)
uv run poe2-rag eval --generation --limit 5

# Every case three times, because generation is not deterministic
uv run poe2-rag eval --generation --passes 3
```

The golden set has two layers. `eval/dataset.example.jsonl` is committed: fourteen cases written against the test fixtures (answerable cases with one or more acceptable chunks, patch-notes and lexical cases, unanswerable cases that are counted apart and never scored as misses, and two prompt-injection cases). `eval/dataset.jsonl` is the realistic dataset written against the local corpus; it is gitignored because its chunk ids name CC BY-NC-SA content the repository does not redistribute. Any expected chunk id missing from the corpus aborts the run with the complete list, because an outdated dataset produces no comparable numbers.

`eval --generation` reports deterministic rates first (answered, failed, correct abstention on unanswerable cases, false abstention, citation of an expected chunk, stale citations, prompt-injection resistance) and, apart from them, the judge's faithfulness and correctness. The judge is the OpenCode CLI as an isolated no-tool agent, so judging needs no API key either.

### Observability

Every query can be traced with OpenTelemetry: a root span per question or retrieval and a child span per stage (embedding, BM25, dense search, rerank, generation with token counts). Tracing is off by default. `POE2_RAG_TRACING=file` appends JSONL spans under `data/traces/`; `POE2_RAG_TRACING=otlp` sends them to a local [Phoenix](https://arize.com/docs/phoenix):

```bash
uv sync --group observability                          # once: Phoenix and the OTLP exporter
PHOENIX_HOST=127.0.0.1 uv run --group observability phoenix serve   # own terminal; UI on http://localhost:6006
POE2_RAG_TRACING=otlp uv run poe2-rag ask "How much mana does Spark cost?"
```

Details, span attributes and caveats are in [`docs/observability.md`](docs/observability.md).

### Retrieval budget

The MVP retrieves 50 lexical and 50 dense candidates, fuses and reranks 20 and delivers 5 to the model. They are fixed values, chosen so the prompt sees little while retrieval stays wide; there is no environment variable for them yet, which is why they are not in the table below. A model error is fixed by reindexing, not by changing these numbers.

### Configuration by environment

Everything can be set through environment variables; an empty value uses the default and `.env.example` lists the names without values.

| Variable | Default | What it sets |
|---|---|---|
| `ANTHROPIC_API_KEY` | — | credential for generation when the provider is `claude`; read by the SDK |
| `POE2_RAG_PROJECT_ROOT` | working directory | root the defaults hang from |
| `POE2_RAG_RAW_DIR` | `data/raw` | root of snapshots and of the HTTP cache (`poe2db/` and `patch_notes/`); a relative path in `ingest` resolves here |
| `POE2_RAG_PROCESSED_DIR` | `data/processed` | processed corpus (`chunks.json`) |
| `POE2_RAG_INDEX_DIR` | `data/index` | derived indexes (`bm25.json` and `chroma/`) |
| `POE2_RAG_PATCH_CATALOG` | `config/patches.toml` | patch catalog |
| `POE2_RAG_EMBEDDER_MODEL` | `BAAI/bge-base-en-v1.5` | local embedding model |
| `POE2_RAG_RERANKER_MODEL` | `BAAI/bge-reranker-base` | reranking cross-encoder |
| `POE2_RAG_LLM_PROVIDER` | `opencode` | generation provider: `opencode` (local CLI, no API billing) or `claude` (Anthropic API) |
| `POE2_RAG_LLM_MODEL` | depends on the provider | generation model: `opencode-go/deepseek-v4.1-flash` with `opencode`, `claude-sonnet-5-5` with `claude` |
| `POE2_RAG_LLM_MAX_TOKENS` | `1024` | answer token ceiling (`claude` only) |
| `POE2_RAG_LLM_EFFORT` | `medium` | model reasoning depth (`claude` only) |
| `POE2_RAG_LLM_TIMEOUT` | `120.0` | seconds a generation may run before the process is killed (`opencode` only; also the judge's timeout) |
| `POE2_RAG_HTTP_CONTACT` | — | mandatory contact for `ingest poe2db`; travels in the `User-Agent` |
| `POE2_RAG_HTTP_REQUEST_INTERVAL` | `1.0` | minimum seconds between requests to the same host |
| `POE2_RAG_HTTP_TIMEOUT` | `30.0` | seconds a single HTTP request may take |
| `POE2_RAG_EVAL_DATASET` | `eval/dataset.jsonl` | dataset `eval` measures by default |
| `POE2_RAG_EVAL_RUNS_DIR` | `data/eval/runs` | directory of the `eval` JSON reports (gitignored) |
| `POE2_RAG_TRACING` | `off` | `off`, `file` or `otlp` |
| `POE2_RAG_TRACES_DIR` | `data/traces` | where `file` tracing writes its JSONL spans (gitignored) |
| `POE2_RAG_OTLP_ENDPOINT` | `http://localhost:6006/v1/traces` | OTLP/HTTP endpoint for `otlp` tracing; the default is a local Phoenix |

### Development

```bash
uv sync                                   # runtime and dev dependencies
uv run pytest                             # default suite: no network, no model download, no API, no UI
uv run pytest -m integration              # opt in: real embedding and reranking models
uvx ruff@0.17.6 check .
uvx pyright
```

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs the default suite, ruff and pyright on every push and pull request. It never runs `eval --generation`, the `live` or `network` markers, or Phoenix.

---

## 📂 Repository layout

```text
poe2-rag/
├── .github/workflows/ci.yml  # Tests, ruff and pyright on every push and pull request
├── config/
│   └── patches.toml         # Patch catalog: which patches exist and which one is current
├── data/                    # Local artifacts, all gitignored
│   ├── raw/                 # Unprocessed snapshots and poe2db cache (HTML + sidecar)
│   ├── processed/           # Normalised chunks in JSON with metadata
│   ├── index/               # Derived indexes (BM25 JSON and Chroma), rebuildable from data/processed/
│   ├── eval/                # Evaluation reports of each run
│   └── traces/              # JSONL spans when POE2_RAG_TRACING=file
├── eval/
│   ├── dataset.example.jsonl  # Fourteen cases against the fixtures; the real one (dataset.jsonl) is not committed
│   └── README.md              # Dataset format and metric definitions
├── docs/
│   ├── architecture.md       # System design
│   ├── design-principles.md  # Durable decision-making principles
│   ├── project-goals.md      # Project goal and measurable goals per subsystem
│   ├── empirical-research.md # Measure-first playbook for pipeline changes
│   ├── observability.md      # Tracing, Phoenix and span attributes
│   ├── examples/             # Example evaluation reports (ids and metrics only)
│   └── adr/                  # Architecture decision records
├── src/poe2_rag/
│   ├── shared/
│   │   ├── domain/          # PatchVersion, Validity, PatchCatalog, Chunk, Modifier, ...
│   │   └── adapters/outbound/  # shared adapters (patch catalog)
│   ├── ingestion/           # Sources, parsers, chunking and indexing
│   ├── answering/           # Hybrid retrieval, RRF, reranking and generation
│   ├── evaluation/          # Fixed dataset, retrieval and generation metrics, the judge
│   ├── cli.py               # CLI (`ingest`, `ask`, `eval`): argparse, dispatch and error contract
│   ├── config.py            # AppConfig: paths, models, LLM budget and tracing from the environment
│   ├── tracing.py           # OpenTelemetry decorators and exporters, wired by the composition root
│   └── bootstrap.py         # Composition root
└── tests/                   # Unit, contract and evaluation tests
```

Each capability is split into `domain/`, `application/` and `adapters/`.

---

## ⚙️ Chunk schema

Validity is expressed as a patch range, not as a "current patch" flag: the patch catalog is the only one that knows which patch is current. The entity identity (`active_gem:spark`) is independent of the version.

The catalog is declared in `config/patches.toml` (`current` plus one `[[patches]]` table per patch) and loaded by the `TomlPatchCatalog` adapter; the `PatchCatalog` port is the single source of truth for "current patch".

> The version values in the following example are illustrative: the authoritative current patch is `current` in `config/patches.toml`.

```json
{
  "chunk_id": "poe2db:active_gem:spark@0.1.1#description",
  "entity": { "kind": "active_gem", "slug": "spark", "name": "Spark" },
  "validity": { "valid_from": "0.1.1", "valid_until": null },
  "section": "description",
  "tags": ["Spell", "Lightning", "Projectile"],
  "modifiers": [
    { "stat": "mana_cost", "value": 12, "kind": "flat" }
  ],
  "source": {
    "type": "poe2db",
    "url": "https://poe2db.tw/us/Spark",
    "captured_at": "2026-10-29"
  },
  "text": "Spark — Description\nLaunch a spray of sparking Projectiles ..."
}
```

---

## 🗺️ Roadmap

- [x] Architecture design and MVP decisions.
- [x] Review poe2db's terms of use ([ADR-0002](docs/adr/0002-fuentes-de-datos-mvp.md)).
- [ ] Get authorised access to poe2wiki.net.
- [x] Domain model (`PatchVersion`, `Validity`, `EntityRef`, `SourceRef`, `Modifier`, `Chunk`) and patch catalog (`PatchCatalog`) with unit and contract tests.
- [x] `AnswerQuestion` use case and query ports (`Embedder`, `LexicalIndex`, `VectorIndex`, `Reranker`, `LanguageModel`) with unit tests and fakes.
- [x] First ingestion slice: official patch notes → validated, persisted chunks (`IngestSource`, JSON `ChunkRepository`, snapshot fetcher with metadata and forum parser) with minimal fixtures.
- [x] Patch notes from the official thread URL: `LocatorFetcher` picks a branch per locator, the HTTP fetcher applies a closed policy (`www.pathofexile.com/forum/view-thread/<id>`, https, no query) and caches under
  `data/raw/patch_notes/`; `--refresh` downloads again and `captured_at` comes from the download.
- [x] Ingestion and chunking of skill gem metadata: polite HTTP fetcher, local cache and poe2db gem page
  parser (`active_gem` and `support_gem`). Items and mechanics are out of this slice.
- [x] BM25 lexical index (Okapi, pure Python) rebuilt from the corpus with `ReindexCorpus`, with validity
  pre-filtering, a deterministic tokenizer and unit, contract and integration tests.
- [x] Dense index: local `bge-base-en-v1.5` embedder over embedded Chroma, with validity pre-filtering
  inside the query, persisted model identity and a report of truncated texts.
- [x] Hybrid retriever (BM25 + Chroma) with validity pre-filtering, fused with RRF inside
  `AnswerQuestion` and exposed by the `ask` command.
- [x] Cross-encoder reranking (`bge-reranker-base`).
- [x] Generation with native citations, composition root (`bootstrap.py`), configuration (`AppConfig`) and
  CLI (`ingest`, `ask`).
- [x] `eval` command: retrieval half of the evaluation (Hit@K, Recall@K, MRR and stale-retrieval rate),
  versioned JSONL dataset in two layers and a report per run.
- [x] `eval --generation`: deterministic generation rates, an OpenCode judge for faithfulness and
  correctness, several passes per case and prompt-injection cases.
- [x] Tracing with OpenTelemetry and a local Phoenix, and CI on GitHub Actions.
- [ ] Compare Nemotron 3.5 Lightning as a local generator.
- [ ] Model the passive skill tree with knowledge graphs (GraphRAG).
- [ ] Support weapon balance and modifier tier calculations.
