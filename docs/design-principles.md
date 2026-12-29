# Design principles

Durable decision-making principles for PoE2-RAG. Each one points to the architecture section or ADR
that establishes it, so a proposal can be checked against the record before any code is written.

These principles restate decisions already taken in [`architecture.md`](architecture.md) and the
[`adr/`](adr/) records; they add no new rules. How to test a change against them is in
[`empirical-research.md`](empirical-research.md), and what the project is trying to reach is in
[`project-goals.md`](project-goals.md).

## 1. Strict patch-awareness

A correct answer for `0.1.1` can be false in `0.2.0`, and a stale datum is worse than none (driver D1,
`architecture.md` §2, architecture drivers).

- Validity is the half-open interval `[valid_from, valid_until)`: `valid_until` empty means still valid,
  and the invariant is `valid_from < valid_until` (`architecture.md` §4.2, concepts, `Validity`).
  `is_valid_at(version)` is inclusive on the lower bound and exclusive on the upper bound.
- The validity filter runs **before fusion**, never after: filtering late would let RRF mix rankings with
  stale data and leave gaps in the top-K. If an index returns a chunk that is not valid for the target
  version, `AnswerQuestion` fails with `StaleChunkError` instead of dropping it
  (`architecture.md` §5.1, AnswerQuestion flow, step 2).
- Patches are never mixed. A snapshot that describes one identity in two versions aborts with
  `MixedSnapshotVersionError`; a chunk whose `valid_from` is not in the `PatchCatalog` aborts with
  `UnknownPatchError`; a stored chunk reaching beyond the snapshot's version aborts with
  `OutOfOrderSnapshotError` (`architecture.md` §5.2, IngestSource flow, steps 3 and 6).
- A hotfix is its own version, never an alias of its base patch (`architecture.md` §4.2, `PatchVersion`).
- The dense index filters **inside the query** with the orderable integer encoding of a patch version,
  `valid_from_code <= v AND valid_until_code > v` (ADR-0003).

## 2. Verifiable, cited sources

Every claim in an answer must be traceable to a chunk and its source (driver D3,
`architecture.md` §2, architecture drivers).

- `Chunk.source` is a `SourceRef` (source type, URL and capture date) and is the base of citations
  (`architecture.md` §4.2, concepts). The value object rejects a blank type, a non-absolute or non-HTTP(S)
  URL, and a `captured_at` that is a datetime instead of a date
  (`src/poe2_rag/shared/domain/source_ref.py`).
- Citations are validated against the chunks actually delivered: a citation naming a chunk that was not
  delivered rejects the whole answer with `InvalidCitationError`, and an answer without citations is built
  with `supported=False` (`architecture.md` §5.1 step 8).
- Only indexed, verifiable sources are in scope: poe2db, the official patch notes (the source of truth for
  `Validity`) and poe2wiki.net. The community forum is **not** indexed (it is only raw material for the
  evaluation dataset) and poe.ninja is excluded (ADR-0002).
- The adoption rules of ADR-0002 are part of the principle: non-commercial use, attribution through
  `SourceRef`, no corpus redistribution and polite access.

## 3. Local embeddings and embedded Chroma

- The `VectorIndex` adapter is **embedded Chroma**: persistent on disk, no server (ADR-0003).
- The `Embedder` adapter is a local model, initially `BAAI/bge-base-en-v1.5` (768 dimensions, 512-token
  maximum input), of the same family as the reranker `bge-reranker-base` (ADR-0004). One adapter serves
  both `Embedder` and `DocumentEmbedder`, and the retrieval instruction is applied on the query side only
  (ADR-0004, `architecture.md` §6, ports).
- The consequence for changes: ingestion needs no API key and the read path can run without a hosted
  embedding service. A change that would introduce a vector-store server or a hosted embedding API
  contradicts ADR-0003 and ADR-0004 and needs a new ADR, not an adapter detail.
- The persisted index records the `embedding_model` and the `dimension`, and inputs longer than the model
  maximum are reported instead of silently truncated (ADR-0004).

## 4. Lexical precision

`increased` (additive) and `more` (multiplicative) are not synonyms, and proper names require exact
matching (driver D2, `architecture.md` §2, architecture drivers).

- The lexical tokenizer is the same for indexing and querying: lowercase, split on whitespace and
  punctuation, numbers kept whole, and game compound terms kept both whole and as their parts. There is
  **no stemming and no stopword list** in v1, because `more`, `less` and `increased` are different
  mechanics (`architecture.md` §5.4, lexical search flow).
- Narrow lexical recall is deliberate: semantic recall is the job of the embedder and the reranker, not of
  lexical search (`architecture.md` §10, risks). A change that adds stemming or a stopword list would
  trade the D2 guarantee away and is a design decision, not a micro-optimisation.
- The structured `Modifier` value object resolves D2 by structure as well as by search: its `kind` is one
  of `increased`, `reduced`, `more`, `less`, `added` or `flat` (`architecture.md` §4.2, concepts).

## 5. A reproducible CLI as the only interface

- The only interface of the MVP is a CLI with three commands, each mapped to one use case: `ingest` to
  `IngestSource`, `ask [--patch]` to `AnswerQuestion`, and `eval [--dataset]` to `RunEvaluation`
  (ADR-0006).
- The CLI is an **input adapter** and contains no business logic (ADR-0006). A new capability reaches the
  user through this boundary and a use case, not through a second surface such as a library entry point or
  a server.
- Exit codes are part of that contract: `0` success, `1` expected error (one line on stderr, no traceback)
  and `2` command-line usage error (`README.md`, *Usage*).
- The evaluation commands keep the pipeline reproducible: each run writes one JSON report under
  `data/eval/runs/` with the run timestamp, the git commit, the dataset digest and the config snapshot
  (`eval/README.md`).

## 6. Replaceable adapters behind ports

The vector store, embedding model, reranker and LLM must be swappable without touching business logic
(driver D5, `architecture.md` §2, architecture drivers).

- The project is a hexagonal architecture (ports and adapters) with two flows that meet only through the
  indexes, and a composition root (`bootstrap.py`) that wires the halves (`architecture.md` §3,
  architectural style, and §6, ports).
- Ports are small `typing.Protocol` interfaces with one main method. `LexicalIndex` and `VectorIndex` are
  separate ports because their filter capabilities and parameters differ; each index adds a write port
  implemented by the same adapter, so a query never acquires the ability to rewrite an index
  (`architecture.md` §6, ports).
- The record shows it holds: generation started with Claude by API (ADR-0005) and moved to the OpenCode CLI
  (ADR-0007) through a third adapter behind the same `LanguageModel` port, with no change in the domain or
  the application. Chroma (ADR-0003) and the local embedding model (ADR-0004) enter the same way.

## 7. Abstain rather than hallucinate

An answer without support carries no citation.

- The domain enforces it: an `Answer` with `supported=True` and no citations is rejected, and
  `Answer.build` returns `supported=bool(accepted)`
  (`src/poe2_rag/answering/domain/answer.py`; `architecture.md` §4.2, concepts, `Answer`).
- A citation naming a chunk that was not delivered invalidates the complete answer with
  `InvalidCitationError`; nothing is silently dropped (`architecture.md` §5.1 step 8).
- When retrieval delivers nothing, `AnswerQuestion` returns the fixed sentence in `NO_INFORMATION_TEXT`
  ("No information available for this question in the selected patch.") and the CLI notes that no citation
  backs it (`src/poe2_rag/answering/application/answer_question.py`, `README.md` *Usage*). The system
  prompt asks the model to use that same fixed sentence when the context is not enough
  (`architecture.md` §5.1 step 7).
- In the generation report an attempt without a citation is `abstained`, which is the correct behaviour for
  an unanswerable case (`eval/README.md`, *Generation evaluation*).

## 8. Every pipeline change is measured against the fixed dataset

Every change in the pipeline is measured against a fixed dataset before it is accepted (driver D4,
`architecture.md` §2, architecture drivers).

- `eval/dataset.jsonl` is the default dataset and `eval/dataset.example.jsonl` is the committed golden set
  over the fixtures. Any expected chunk id missing from the corpus aborts the run with the complete list,
  because an outdated dataset produces no comparable numbers (`eval/README.md`).
- `eval` measures retrieval deterministically and costs no API call; `eval --generation` measures the whole
  read path and is opt-in (`README.md`, *Evaluation*).
- Reports record `run.git_commit` and `dataset.sha256` next to the metrics, so two runs can be compared
  honestly (`docs/examples/`). The procedure that applies this principle is
  [`empirical-research.md`](empirical-research.md).

## 9. English-only MVP

In the MVP the corpus, the queries, the answers and the evaluation dataset are in English (ADR-0001), and
all Markdown in the repository is written in English (`AGENTS.md`).

- Multilingual query handling, answer translation and non-English sources are out of scope by that
  decision; they would be revisited as a new ADR, not as an incidental change.

## Sources

- Inspiration (owner-provided starting point, cited without attributing claims):
  <https://x.com/poteto/status/2137630422595231887>.
- Repository files used:
  - [`docs/architecture.md`](architecture.md) §1, §2, §3, §4.2, §5.1, §5.2, §5.4, §6, §10
  - [`docs/adr/0001-idioma-mvp-ingles.md`](adr/0001-idioma-mvp-ingles.md),
    [`docs/adr/0002-fuentes-de-datos-mvp.md`](adr/0002-fuentes-de-datos-mvp.md),
    [`docs/adr/0003-vector-store-chroma.md`](adr/0003-vector-store-chroma.md),
    [`docs/adr/0004-embeddings-locales.md`](adr/0004-embeddings-locales.md),
    [`docs/adr/0005-llm-por-api.md`](adr/0005-llm-por-api.md),
    [`docs/adr/0006-cli-como-interfaz.md`](adr/0006-cli-como-interfaz.md),
    [`docs/adr/0007-generacion-via-opencode.md`](adr/0007-generacion-via-opencode.md)
  - [`README.md`](../README.md), [`eval/README.md`](../eval/README.md), [`AGENTS.md`](../AGENTS.md)
  - [`src/poe2_rag/shared/domain/source_ref.py`](../src/poe2_rag/shared/domain/source_ref.py)
  - [`src/poe2_rag/answering/domain/answer.py`](../src/poe2_rag/answering/domain/answer.py)
  - [`src/poe2_rag/answering/application/answer_question.py`](../src/poe2_rag/answering/application/answer_question.py)
