"""Tracing of the read path: one root span per query, one child span per port, no chunk text.

Spans are captured in memory with the SDK's own exporter, so no collector, no file and no UI is
involved: the default suite stays offline.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from answering_fakes import (
    CallRecorder,
    FakeEmbedder,
    FakeLanguageModel,
    FakeLexicalIndex,
    FakeReranker,
    FakeVectorIndex,
)
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from poe2_rag.answering.application import (
    GeneratedAnswer,
    RetrievalSettings,
    TokenUsage,
)
from poe2_rag.answering.domain import Citation, RetrievedChunk, StageScores
from poe2_rag.shared.domain import (
    Chunk,
    EntityRef,
    InMemoryPatchCatalog,
    PatchRelease,
    PatchVersion,
    SourceRef,
    Validity,
)
from poe2_rag.tracing import (
    JsonlSpanExporter,
    TracedAnswerQuestion,
    TracedRetrieveContext,
    TracingSetupError,
    build_tracer_provider,
)

CURRENT = PatchVersion.parse("0.1.1")
SPARK = Chunk(
    entity=EntityRef("active_gem", "spark", "Spark"),
    validity=Validity(CURRENT),
    section="properties",
    text="Cost: 6 Mana. SECRET-CORPUS-TEXT",
    source=SourceRef("poe2db", "https://poe2db.tw/us/Spark", date(2026, 10, 29)),
)
FOUND = RetrievedChunk(SPARK, StageScores(lexical=2.0))
DENSE = RetrievedChunk(SPARK, StageScores(dense=0.5))
ANSWER = GeneratedAnswer(
    "Spark costs 6 mana.",
    (Citation(SPARK.chunk_id, "Cost: 6 Mana."),),
    TokenUsage(input_tokens=120, output_tokens=30),
)


def memory_tracer() -> tuple[TracerProvider, InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider, exporter


def traced_pipeline(provider: TracerProvider) -> tuple[TracedAnswerQuestion, TracedRetrieveContext]:
    tracer = provider.get_tracer("test")
    recorder = CallRecorder()
    retrieve = TracedRetrieveContext(
        tracer=tracer,
        embedder=FakeEmbedder(recorder),
        lexical_index=FakeLexicalIndex(recorder, (FOUND,)),
        vector_index=FakeVectorIndex(recorder, (DENSE,)),
        reranker=FakeReranker(recorder),
        catalog=InMemoryPatchCatalog([PatchRelease(CURRENT, date(2025, 1, 17))], current=CURRENT),
        settings=RetrievalSettings(lexical_top_n=10, dense_top_n=10, rerank_top_m=5, final_top_k=3),
    )
    answer = TracedAnswerQuestion(
        tracer=tracer, retrieve=retrieve, language_model=FakeLanguageModel(recorder, ANSWER)
    )
    return answer, retrieve


def by_name(spans: tuple[ReadableSpan, ...]) -> dict[str, ReadableSpan]:
    return {span.name: span for span in spans}


def test_a_question_is_one_trace_with_a_span_per_stage() -> None:
    provider, exporter = memory_tracer()
    answer, _ = traced_pipeline(provider)

    result = answer.execute("How much mana does Spark cost?")

    assert result.answer.supported
    spans = by_name(exporter.get_finished_spans())
    assert set(spans) == {
        "answer_question",
        "retrieve_context",
        "embed",
        "lexical.search",
        "dense.search",
        "rerank",
        "generate",
    }
    root = spans["answer_question"]
    assert root.parent is None
    assert {span_id(span, "trace") for span in spans.values()} == {span_id(root, "trace")}
    assert parent_id(spans["retrieve_context"]) == span_id(root)
    for stage in ("embed", "lexical.search", "dense.search", "rerank"):
        assert parent_id(spans[stage]) == span_id(spans["retrieve_context"])
    assert parent_id(spans["generate"]) == span_id(root)


def span_id(span: ReadableSpan, which: str = "span") -> int:
    context = span.context
    assert context is not None
    return context.trace_id if which == "trace" else context.span_id


def parent_id(span: ReadableSpan) -> int | None:
    return None if span.parent is None else span.parent.span_id


def test_spans_carry_openinference_kinds_ids_scores_and_tokens() -> None:
    provider, exporter = memory_tracer()
    answer, _ = traced_pipeline(provider)

    answer.execute("How much mana does Spark cost?")

    spans = by_name(exporter.get_finished_spans())
    kinds = {name: span.attributes["openinference.span.kind"] for name, span in spans.items()}  # type: ignore[index]
    assert kinds == {
        "answer_question": "CHAIN",
        "retrieve_context": "CHAIN",
        "embed": "EMBEDDING",
        "lexical.search": "RETRIEVER",
        "dense.search": "RETRIEVER",
        "rerank": "RERANKER",
        "generate": "LLM",
    }
    lexical = spans["lexical.search"].attributes or {}
    assert lexical["retrieval.documents.0.document.id"] == SPARK.chunk_id
    assert lexical["retrieval.documents.0.document.score"] == 2.0
    generate = spans["generate"].attributes or {}
    assert generate["llm.token_count.prompt"] == 120
    assert generate["llm.token_count.completion"] == 30
    assert generate["llm.token_count.total"] == 150
    assert generate["gen_ai.usage.input_tokens"] == 120
    assert generate["poe2_rag.cited_chunk_ids"] == (SPARK.chunk_id,)
    root = spans["answer_question"].attributes or {}
    assert root["poe2_rag.patch"] == "0.1.1"
    assert root["poe2_rag.answer.supported"] is True


def test_no_span_copies_chunk_text() -> None:
    provider, exporter = memory_tracer()
    answer, _ = traced_pipeline(provider)

    answer.execute("How much mana does Spark cost?")

    dumped = "".join(span.to_json() for span in exporter.get_finished_spans())
    assert "SECRET-CORPUS-TEXT" not in dumped


def test_a_retrieval_alone_is_its_own_root() -> None:
    """`eval` measures retrieval only: each case is one `retrieve_context` trace."""
    provider, exporter = memory_tracer()
    _, retrieve = traced_pipeline(provider)

    retrieve.execute("spark cost")

    spans = by_name(exporter.get_finished_spans())
    assert spans["retrieve_context"].parent is None
    assert "generate" not in spans
    assert retrieve.final_top_k == 3


def test_a_failing_stage_marks_its_span_as_an_error() -> None:
    provider, exporter = memory_tracer()
    tracer = provider.get_tracer("test")

    class Broken:
        def embed(self, text: str) -> tuple[float, ...]:
            raise RuntimeError("model missing")

    recorder = CallRecorder()
    retrieve = TracedRetrieveContext(
        tracer=tracer,
        embedder=Broken(),
        lexical_index=FakeLexicalIndex(recorder),
        vector_index=FakeVectorIndex(recorder),
        reranker=FakeReranker(recorder),
        catalog=InMemoryPatchCatalog([PatchRelease(CURRENT, date(2025, 1, 17))], current=CURRENT),
        settings=RetrievalSettings(lexical_top_n=10, dense_top_n=10, rerank_top_m=5, final_top_k=3),
    )

    with pytest.raises(RuntimeError):
        retrieve.execute("spark")

    spans = by_name(exporter.get_finished_spans())
    assert not spans["embed"].status.is_ok
    assert not spans["retrieve_context"].status.is_ok


def test_tracing_off_builds_no_provider(tmp_path: Path) -> None:
    assert build_tracer_provider("off", traces_dir=tmp_path, otlp_endpoint="http://x") is None


def test_file_tracing_appends_one_json_line_per_span(tmp_path: Path) -> None:
    provider = build_tracer_provider("file", traces_dir=tmp_path / "traces", otlp_endpoint="")
    assert provider is not None
    answer, _ = traced_pipeline(provider)

    answer.execute("How much mana does Spark cost?")
    provider.shutdown()

    files = list((tmp_path / "traces").glob("spans-*.jsonl"))
    assert len(files) == 1
    lines = files[0].read_text(encoding="utf-8").splitlines()
    assert len(lines) == 7
    names = {json.loads(line)["name"] for line in lines}
    assert "answer_question" in names


def test_an_unwritable_trace_directory_fails_the_export_not_the_query(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    exporter = JsonlSpanExporter(blocker / "traces")
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    answer, _ = traced_pipeline(provider)

    assert answer.execute("How much mana does Spark cost?").answer.supported


def test_an_unknown_mode_is_a_setup_error(tmp_path: Path) -> None:
    with pytest.raises(TracingSetupError):
        build_tracer_provider("jaeger", traces_dir=tmp_path, otlp_endpoint="")


def test_otlp_without_the_observability_group_names_the_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CI installs no observability group, so the error must say how to get the exporter."""
    import sys

    monkeypatch.setitem(sys.modules, "opentelemetry.exporter.otlp.proto.http.trace_exporter", None)

    with pytest.raises(TracingSetupError, match="uv sync --group observability"):
        build_tracer_provider("otlp", traces_dir=tmp_path, otlp_endpoint="http://localhost:6006")
