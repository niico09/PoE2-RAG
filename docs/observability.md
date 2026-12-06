# Observability

PoE2-RAG can trace every query with OpenTelemetry and show the traces in a local
[Arize Phoenix](https://arize.com/docs/phoenix). Tracing is **off by default**: with it off, nothing is
wrapped and the pipeline runs exactly as before.

## What a trace contains

One trace per query. `ask` and `eval --generation` produce an `answer_question` root; `eval`
(retrieval only) produces a `retrieve_context` root per case.

```
answer_question            CHAIN      question, target patch, supported, cited chunk ids
└── retrieve_context       CHAIN      delivered chunk ids and rerank scores
    ├── embed              EMBEDDING  vector dimension
    ├── lexical.search     RETRIEVER  BM25 hits: chunk ids and scores
    ├── dense.search       RETRIEVER  Chroma hits: chunk ids and scores
    └── rerank             RERANKER   candidates in, order out, with scores
└── generate               LLM        model, answer, cited ids, token counts
```

Attributes follow the [OpenInference semantic conventions](https://github.com/Arize-ai/openinference/blob/main/spec/semantic_conventions.md)
(`openinference.span.kind`, `retrieval.documents.N.document.id`, `llm.token_count.*`) so Phoenix renders
retriever and LLM spans natively, plus the OpenTelemetry
[GenAI](https://opentelemetry.io/docs/specs/semconv/gen-ai/) `gen_ai.usage.input_tokens` and
`gen_ai.usage.output_tokens`. Token counts come from the provider: the `step_finish` events of
`opencode run --format json`, or the `usage` block of the Anthropic API.

Spans carry questions, answers, chunk ids and scores. They never carry chunk text, so a trace does not
copy the CC BY-NC-SA corpus (ADR-0002).

A failing stage marks its span and the root as errors, with the exception recorded on the span.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `POE2_RAG_TRACING` | `off` | `off`, `file` or `otlp`. |
| `POE2_RAG_TRACES_DIR` | `data/traces` | Where `file` mode appends `spans-YYYYMMDD.jsonl` (UTC day). Gitignored. |
| `POE2_RAG_OTLP_ENDPOINT` | `http://localhost:6006/v1/traces` | OTLP/HTTP endpoint for `otlp` mode; the default is a local Phoenix. |

`file` mode needs nothing beyond the core dependencies (`opentelemetry-sdk`). `otlp` mode needs the
OTLP exporter, which comes with the `observability` dependency group together with Phoenix:

```bash
uv sync --group observability
```

## Opening Phoenix

1. Install the group once: `uv sync --group observability`.
2. Start Phoenix in its own terminal and leave it running:

   ```bash
   PHOENIX_HOST=127.0.0.1 uv run --group observability phoenix serve
   ```

   The UI listens on <http://localhost:6006>. Without `PHOENIX_HOST`, Phoenix binds to `0.0.0.0` and is
   reachable from the local network; binding it to `127.0.0.1` keeps the traces on this machine.
   Phoenix keeps its data under `~/.phoenix` unless `PHOENIX_WORKING_DIR` says otherwise.
3. Run any command with tracing pointed at it:

   ```bash
   POE2_RAG_TRACING=otlp uv run poe2-rag ask "How much mana does Spark cost?"
   POE2_RAG_TRACING=otlp uv run poe2-rag eval
   POE2_RAG_TRACING=otlp uv run poe2-rag eval --generation --limit 5
   ```

4. Open <http://localhost:6006> and select the `poe2-rag` project. Every query is one trace; open one to
   see the retrieval stages, the scores and the generation span with its token counts.

Spans are exported in batches and flushed when the command exits, so a short `ask` still reaches Phoenix.
If Phoenix is not running, the command still answers and exits `0`; only the export fails. The exporter
retries for a few seconds and logs `Failed to export spans batch` on stderr, which in practice adds about
ten seconds to the run.

## Tests

The default test suite captures spans with the SDK's in-memory exporter and never starts Phoenix, opens
a port or writes outside a temporary directory. `pytest` runs with `-p no:phoenix` so the pytest plugin
that the observability group installs cannot change the suite.
