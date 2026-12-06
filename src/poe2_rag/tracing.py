"""OpenTelemetry tracing of the read path, wired only by the composition root (§7).

Nothing in a domain or an application layer imports OpenTelemetry. Tracing is added from the outside:
every outbound port of `RetrieveContext` and `AnswerQuestion` is wrapped in a decorator that opens one
span per call, and the two use cases get a traced subclass that opens the root span of a query. With
tracing off (the default) none of this is built and the pipeline runs unwrapped.

Span attributes follow the OpenInference conventions (`openinference.span.kind`, `input.value`,
`retrieval.documents.N.document.id`, `llm.token_count.*`) so Phoenix renders retrieval and LLM spans
natively, plus the OpenTelemetry `gen_ai.usage.*` token counts. Spans carry chunk ids and scores,
never chunk text: a trace file is a local artifact, but it should not copy the corpus either.

Two exporters exist: a JSONL file per day under `traces_dir` (`file`, no extra dependency) and
OTLP/HTTP to a collector such as a local Phoenix (`otlp`, needs `uv sync --group observability`).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.trace import Span, Tracer

from poe2_rag.answering.application import (
    AnswerQuestion,
    AnswerResult,
    Embedder,
    GeneratedAnswer,
    LanguageModel,
    LexicalIndex,
    Reranker,
    RetrievalResult,
    RetrievalSettings,
    RetrieveContext,
    VectorIndex,
)
from poe2_rag.answering.domain import RetrievedChunk
from poe2_rag.config import ConfigurationError
from poe2_rag.shared.domain import PatchCatalog, PatchVersion

SERVICE_NAME = "poe2-rag"
INSTRUMENTATION_NAME = "poe2_rag"
SPAN_KIND = "openinference.span.kind"


class TracingSetupError(ConfigurationError):
    """Raised when the configured tracing mode cannot be set up, e.g. OTLP without its exporter."""


def build_tracer_provider(
    mode: str, *, traces_dir: Path, otlp_endpoint: str
) -> TracerProvider | None:
    """Return a provider for `mode`, or `None` when tracing is off."""
    if mode == "off":
        return None
    # `openinference.project.name` is what Phoenix groups traces by: the runs get their own project.
    provider = TracerProvider(
        resource=Resource.create(
            {"service.name": SERVICE_NAME, "openinference.project.name": SERVICE_NAME}
        )
    )
    if mode == "file":
        provider.add_span_processor(SimpleSpanProcessor(JsonlSpanExporter(traces_dir)))
    elif mode == "otlp":
        provider.add_span_processor(BatchSpanProcessor(_otlp_exporter(otlp_endpoint)))
    else:
        raise TracingSetupError(f"unknown tracing mode {mode!r}")
    return provider


def _otlp_exporter(endpoint: str) -> SpanExporter:
    """Build the OTLP/HTTP exporter, which ships with the `observability` dependency group."""
    try:
        # Optional: only the `observability` group installs it, so CI's pyright cannot resolve it.
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # pyright: ignore[reportMissingImports]
            OTLPSpanExporter,
        )
    except ImportError as exc:
        raise TracingSetupError(
            "POE2_RAG_TRACING=otlp needs the OTLP exporter: run `uv sync --group observability`"
        ) from exc
    return OTLPSpanExporter(endpoint=endpoint)


class JsonlSpanExporter(SpanExporter):
    """Append every finished span as one JSON line to `<directory>/spans-YYYYMMDD.jsonl` (UTC)."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self._lock = threading.Lock()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        lines = [json.dumps(json.loads(span.to_json(indent=None))) + "\n" for span in spans]
        path = self._directory / f"spans-{datetime.now(UTC).strftime('%Y%m%d')}.jsonl"
        try:
            with self._lock:
                self._directory.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as stream:
                    stream.writelines(lines)
        except OSError:
            return SpanExportResult.FAILURE
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None


def _set_documents(span: Span, prefix: str, chunks: Sequence[RetrievedChunk], stage: str) -> None:
    """Record ids and the stage score of `chunks` under OpenInference document attributes."""
    for index, retrieved in enumerate(chunks):
        span.set_attribute(f"{prefix}.{index}.document.id", retrieved.chunk.chunk_id)
        score = getattr(retrieved.scores, stage)
        if score is not None:
            span.set_attribute(f"{prefix}.{index}.document.score", float(score))


class TracedEmbedder:
    """`Embedder` decorator: one EMBEDDING span per call."""

    __slots__ = ("_inner", "_tracer")

    def __init__(self, inner: Embedder, tracer: Tracer) -> None:
        self._inner = inner
        self._tracer = tracer

    def embed(self, text: str) -> tuple[float, ...]:
        with self._tracer.start_as_current_span("embed") as span:
            span.set_attribute(SPAN_KIND, "EMBEDDING")
            vector = self._inner.embed(text)
            span.set_attribute("embedding.dimension", len(vector))
            return vector


class TracedLexicalIndex:
    """`LexicalIndex` decorator: one RETRIEVER span per BM25 search."""

    __slots__ = ("_inner", "_tracer")

    def __init__(self, inner: LexicalIndex, tracer: Tracer) -> None:
        self._inner = inner
        self._tracer = tracer

    def search(self, text: str, version: PatchVersion, limit: int) -> Sequence[RetrievedChunk]:
        with self._tracer.start_as_current_span("lexical.search") as span:
            span.set_attribute(SPAN_KIND, "RETRIEVER")
            span.set_attribute("input.value", text)
            span.set_attribute("poe2_rag.patch", str(version))
            span.set_attribute("poe2_rag.limit", limit)
            found = self._inner.search(text, version, limit)
            _set_documents(span, "retrieval.documents", found, "lexical")
            return found


class TracedVectorIndex:
    """`VectorIndex` decorator: one RETRIEVER span per dense search."""

    __slots__ = ("_inner", "_tracer")

    def __init__(self, inner: VectorIndex, tracer: Tracer) -> None:
        self._inner = inner
        self._tracer = tracer

    def search(
        self, vector: Sequence[float], version: PatchVersion, limit: int
    ) -> Sequence[RetrievedChunk]:
        with self._tracer.start_as_current_span("dense.search") as span:
            span.set_attribute(SPAN_KIND, "RETRIEVER")
            span.set_attribute("poe2_rag.patch", str(version))
            span.set_attribute("poe2_rag.limit", limit)
            found = self._inner.search(vector, version, limit)
            _set_documents(span, "retrieval.documents", found, "dense")
            return found


class TracedReranker:
    """`Reranker` decorator: one RERANKER span with the candidates in and the order out."""

    __slots__ = ("_inner", "_tracer")

    def __init__(self, inner: Reranker, tracer: Tracer) -> None:
        self._inner = inner
        self._tracer = tracer

    def rerank(
        self, text: str, candidates: Sequence[RetrievedChunk], limit: int
    ) -> Sequence[RetrievedChunk]:
        with self._tracer.start_as_current_span("rerank") as span:
            span.set_attribute(SPAN_KIND, "RERANKER")
            span.set_attribute("reranker.query", text)
            span.set_attribute("reranker.top_k", limit)
            _set_documents(span, "reranker.input_documents", candidates, "fused")
            ranked = self._inner.rerank(text, candidates, limit)
            _set_documents(span, "reranker.output_documents", ranked, "rerank")
            return ranked


class TracedLanguageModel:
    """`LanguageModel` decorator: one LLM span with the model, the cited ids and the token usage."""

    __slots__ = ("_inner", "_tracer")

    def __init__(self, inner: LanguageModel, tracer: Tracer) -> None:
        self._inner = inner
        self._tracer = tracer

    def generate(self, question: str, context: Sequence[RetrievedChunk]) -> GeneratedAnswer:
        with self._tracer.start_as_current_span("generate") as span:
            span.set_attribute(SPAN_KIND, "LLM")
            model = getattr(self._inner, "model", None)
            if isinstance(model, str):
                span.set_attribute("llm.model_name", model)
                span.set_attribute("gen_ai.request.model", model)
            span.set_attribute("input.value", question)
            span.set_attribute(
                "poe2_rag.context_chunk_ids", [item.chunk.chunk_id for item in context]
            )
            generated = self._inner.generate(question, context)
            span.set_attribute("output.value", generated.text)
            span.set_attribute(
                "poe2_rag.cited_chunk_ids", [citation.chunk_id for citation in generated.citations]
            )
            usage = generated.usage
            if usage is not None:
                total = usage.input_tokens + usage.output_tokens
                span.set_attribute("llm.token_count.prompt", usage.input_tokens)
                span.set_attribute("llm.token_count.completion", usage.output_tokens)
                span.set_attribute("llm.token_count.total", total)
                span.set_attribute("gen_ai.usage.input_tokens", usage.input_tokens)
                span.set_attribute("gen_ai.usage.output_tokens", usage.output_tokens)
            return generated


class TracedRetrieveContext(RetrieveContext):
    """`RetrieveContext` with a root CHAIN span per retrieval and every port wrapped in its span."""

    __slots__ = ("_tracer",)

    def __init__(
        self,
        *,
        tracer: Tracer,
        embedder: Embedder,
        lexical_index: LexicalIndex,
        vector_index: VectorIndex,
        reranker: Reranker,
        catalog: PatchCatalog,
        settings: RetrievalSettings,
    ) -> None:
        super().__init__(
            embedder=TracedEmbedder(embedder, tracer),
            lexical_index=TracedLexicalIndex(lexical_index, tracer),
            vector_index=TracedVectorIndex(vector_index, tracer),
            reranker=TracedReranker(reranker, tracer),
            catalog=catalog,
            settings=settings,
        )
        self._tracer = tracer

    def execute(self, text: str, version: PatchVersion | None = None) -> RetrievalResult:
        with self._tracer.start_as_current_span("retrieve_context") as span:
            span.set_attribute(SPAN_KIND, "CHAIN")
            span.set_attribute("input.value", text)
            if version is not None:
                span.set_attribute("poe2_rag.requested_patch", str(version))
            result = super().execute(text, version)
            span.set_attribute("poe2_rag.patch", str(result.target_version))
            _set_documents(span, "retrieval.documents", result.delivered, "rerank")
            return result


class TracedAnswerQuestion(AnswerQuestion):
    """`AnswerQuestion` with a root CHAIN span per question (`ask` and `eval --generation`)."""

    __slots__ = ("_tracer",)

    def __init__(
        self, *, tracer: Tracer, retrieve: RetrieveContext, language_model: LanguageModel
    ) -> None:
        super().__init__(
            retrieve=retrieve, language_model=TracedLanguageModel(language_model, tracer)
        )
        self._tracer = tracer

    def execute(self, text: str, version: PatchVersion | None = None) -> AnswerResult:
        with self._tracer.start_as_current_span("answer_question") as span:
            span.set_attribute(SPAN_KIND, "CHAIN")
            span.set_attribute("input.value", text)
            if version is not None:
                span.set_attribute("poe2_rag.requested_patch", str(version))
            result = super().execute(text, version)
            span.set_attribute("output.value", result.answer.text)
            span.set_attribute("poe2_rag.patch", str(result.target_version))
            span.set_attribute("poe2_rag.answer.supported", result.answer.supported)
            span.set_attribute(
                "poe2_rag.cited_chunk_ids",
                [citation.chunk_id for citation in result.answer.citations],
            )
            return result
