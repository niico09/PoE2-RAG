"""Composition root: one frozen config in, every adapter and use case out (§7).

Nothing here is built eagerly. Constructing a `Container` resolves no path, opens no index, loads no
model and creates no SDK client; each piece is built the first time a use case asks for it and is then
shared by both halves of the system. The write half (`ingest`) and the read half (`ask`) meet exactly
here: `ReindexCorpus` rebuilds the two indexes through the same adapters `AnswerQuestion` reads them
through, so an index is written and read with one identity (§5.3, §6).

The credential is not configuration: `Container` only checks that `ANTHROPIC_API_KEY` is present before
the generation stage is wired, and the SDK reads the value from the environment on its own. No field,
message or log line in this module ever carries it.
"""

from __future__ import annotations

import atexit
import os
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from poe2_rag.answering.adapters.outbound.dense.bge_embedder import (
    BgeEmbedder,
    EmbedderError,
)
from poe2_rag.answering.adapters.outbound.dense.chroma_index import (
    ChromaVectorIndex,
    VectorIndexError,
    VectorIndexReadError,
    VectorIndexWriteError,
)
from poe2_rag.answering.adapters.outbound.lexical.bm25_index import (
    Bm25Index,
    LexicalIndexError,
    LexicalIndexLoadError,
    LexicalIndexWriteError,
)
from poe2_rag.answering.adapters.outbound.llm.claude_language_model import (
    ClaudeLanguageModel,
)
from poe2_rag.answering.adapters.outbound.llm.errors import (
    LanguageModelError,
    LanguageModelRuntimeError,
)
from poe2_rag.answering.adapters.outbound.llm.opencode_language_model import (
    OpenCodeCompletion,
    OpenCodeLanguageModel,
)
from poe2_rag.answering.adapters.outbound.rerank.cross_encoder_reranker import (
    CrossEncoderReranker,
    RerankerError,
    RerankScoringError,
)
from poe2_rag.answering.application import (
    AnswerQuestion,
    AnswerQuestionError,
    LanguageModel,
    RetrievalSettings,
    RetrieveContext,
)
from poe2_rag.answering.domain.errors import InvalidCitationError, InvalidQueryError
from poe2_rag.config import (
    API_KEY_VARIABLE,
    AppConfig,
    ConfigurationError,
    MissingApiKeyError,
    load_config,
)
from poe2_rag.evaluation.adapters.outbound.git_commit import current_commit
from poe2_rag.evaluation.adapters.outbound.json_report_writer import JsonReportWriter
from poe2_rag.evaluation.adapters.outbound.jsonl_dataset_reader import (
    JsonlDatasetReader,
)
from poe2_rag.evaluation.adapters.outbound.llm_judge import LlmJudge
from poe2_rag.evaluation.adapters.outbound.system_clock import SystemClock
from poe2_rag.evaluation.application import (
    ConfigSnapshot,
    EvaluationError,
    RunEvaluation,
    RunGenerationEvaluation,
)
from poe2_rag.ingestion.adapters.inbound.cli.ingest import IngestSourceRunner
from poe2_rag.ingestion.adapters.outbound import patch_notes_parser
from poe2_rag.ingestion.adapters.outbound.http import (
    POE2DB_POLICY,
    HttpFetchError,
    HttpSourcePolicy,
    PathRule,
    PoliteHttpFetcher,
)
from poe2_rag.ingestion.adapters.outbound.json_chunk_repository import (
    ChunkRepositoryLoadError,
    ChunkRepositoryWriteError,
    JsonChunkRepository,
)
from poe2_rag.ingestion.adapters.outbound.local_file_fetcher import (
    LocalFileFetcher,
    LocalSnapshotError,
)
from poe2_rag.ingestion.adapters.outbound.locator_fetching import LocatorFetcher
from poe2_rag.ingestion.adapters.outbound.patch_notes_parser import (
    PatchNotesParseError,
    PatchNotesParser,
)
from poe2_rag.ingestion.adapters.outbound.poe2db import (
    Poe2dbPageParser,
    Poe2dbParseError,
)
from poe2_rag.ingestion.application import (
    IngestionError,
    IngestSource,
    RawDocument,
    ReindexCorpus,
    SourceFetcher,
)
from poe2_rag.shared.adapters.outbound.toml_patch_catalog import (
    PatchCatalogLoadError,
    TomlPatchCatalog,
)
from poe2_rag.shared.domain import PatchNotReleasedError, is_blank
from poe2_rag.tracing import (
    TracedAnswerQuestion,
    TracedRetrieveContext,
    build_tracer_provider,
)

if TYPE_CHECKING:
    import httpx2
    from anthropic import Anthropic
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.trace import Tracer

CHROMA_DIRECTORY_NAME = "chroma"
"""The dense index lives beside `bm25.json`, under `<index_dir>/chroma` (§7)."""

DEFAULT_RETRIEVAL_SETTINGS = RetrievalSettings(
    lexical_top_n=50,
    dense_top_n=50,
    rerank_top_m=20,
    final_top_k=5,
)
"""Per-stage budgets for the MVP: 50 lexical and 50 dense candidates, 20 fused and reranked, 5 delivered.

These are a policy choice, not a consequence of the wiring: they decide how much of the corpus the
prompt can see, and the CLI feature was not allowed to invent a budget *variable*. They live here only
because the composition root is the one place that must choose concrete values to build `AnswerQuestion`,
and `tests/unit/test_bootstrap.py` pins each number so a change is a decision rather than an edit.
`RetrievalSettings` independently validates the `final_top_k <= rerank_top_m` invariant.
"""

FORUM_POLICY = HttpSourcePolicy(
    host="www.pathofexile.com",
    path=PathRule(
        prefix="/forum/view-thread/",
        slug=re.compile(r"\d+"),
        slug_message="thread id must be digits",
    ),
    source_type=patch_notes_parser.SOURCE_TYPE,
    cache_directory="patch_notes",
)
"""The two forum rules this project may fetch: the official patch-notes threads and nothing else.

It is built here, in the one module that already knows both the parser and the fetcher, and handed to
`PoliteHttpFetcher` as a value. No adapter imports another, so importing the CLI cannot drag the
beautifulsoup parser in through a policy (ADR-0006).
"""

EXPECTED_ERRORS: tuple[type[Exception], ...] = (
    # configuration: unusable values, an unreadable catalog file, the missing credential
    ConfigurationError,
    PatchCatalogLoadError,
    # ingestion: the write path and the files it reads
    IngestionError,
    PatchNotesParseError,
    LocalSnapshotError,
    HttpFetchError,
    Poe2dbParseError,
    # A cached capture older than the first known release: the catalog cannot date it, and the
    # operator has to add the patch or discard the cache, so it is reported, not a traceback.
    PatchNotReleasedError,
    ChunkRepositoryLoadError,
    ChunkRepositoryWriteError,
    # answering: retrieval, the index rebuilds `ingest` performs through it, and the model that scored
    # the candidates. `InvalidQueryError` is caught on purpose even though it also covers type
    # invariants (`catalog must be a PatchCatalog`): its user-facing cases — a blank question or a
    # well-formed version the catalog does not know — are the most likely input errors, and the domain
    # offers no finer split yet. Every other domain error stays out and still propagates.
    AnswerQuestionError,
    InvalidQueryError,
    LexicalIndexError,
    LexicalIndexLoadError,
    LexicalIndexWriteError,
    VectorIndexError,
    VectorIndexReadError,
    VectorIndexWriteError,
    EmbedderError,
    RerankerError,
    RerankScoringError,
    # generation: the adapter's own failures, refusal and truncation included
    LanguageModelError,
    LanguageModelRuntimeError,
    # evaluation: an unreadable or drifted dataset, an unusable request, an unwritable report.
    # `ReportWriteError` is a subclass, so the family covers it without a second entry.
    EvaluationError,
)
"""Every failure the wired adapters declare as operational, in one place the CLI can ask for.

It lives in the composition root, not in the CLI, because only this module knows which adapters exist:
a new adapter adds its errors here, and the inbound boundary keeps receiving a container instead of a
list of hierarchies (ADR-0006, §7). A model that cannot load is deliberately *not* here: `BgeEmbedder`
lets the loader's `OSError` escape, and catching `OSError` at the boundary would report a permission or
disk fault as if it were a model problem. Closing that needs the loader wrapped in a dedicated adapter
error first.
"""

GENERATION_ATTEMPT_ERRORS: tuple[type[Exception], ...] = (
    AnswerQuestionError,
    InvalidCitationError,
    LanguageModelError,
    LanguageModelRuntimeError,
)
"""What `eval --generation` records as a failed attempt instead of aborting the run.

These are the failures of one answer: the model timed out, returned no JSON, cited an undelivered
chunk. A broken index or a missing credential is not here: it would fail every case the same way,
so it still stops the run with one line, like `ask` does.
"""

ClientFactory = Callable[[], "Anthropic"]
"""Builds the SDK client on demand, so its import and its credential stay out of every other path."""

_MODEL_LOADING_NOISE_ENVIRONMENT = {
    "HF_HUB_DISABLE_PROGRESS_BARS": "1",
    "HF_HUB_VERBOSITY": "error",
    "TRANSFORMERS_VERBOSITY": "error",
}
"""What silences the two local model loaders without hiding a real failure.

`transformers/utils/logging.py` computes its `_tqdm_active` flag from the Hub progress-bar setting
and `huggingface_hub/constants.py` reads it, both at import time, so these values have to be in the
environment before either library is imported. That is what `silence_model_loading_noise`
guarantees: every adapter that loads a model imports its library lazily, and the composition root
runs first. The level is `error` and not something harsher on purpose — a progress bar and an
unauthenticated-Hub notice are noise, a failed download or a missing weight file is not.
"""


def silence_model_loading_noise() -> None:
    """Turn off the loaders' progress bars and informational logs for this process.

    The values are assigned, not defaulted: the CLI owns this output, so an inherited value that
    re-enabled the bars would break the command's contract. It is called by the CLI entry point and
    never by `build_container`, which stays a pure function of the mapping it is given.
    """
    for name, value in _MODEL_LOADING_NOISE_ENVIRONMENT.items():
        os.environ[name] = value


def build_container(environ: Mapping[str, str] | None = None) -> Container:
    """Build the container from `environ` (the process environment when it is omitted).

    This function only reads its argument and mutates nothing: silencing the model loaders is the
    process-wide concern of the CLI entry point, which calls `silence_model_loading_noise` itself.
    """
    source = os.environ if environ is None else environ
    return Container(load_config(source), environ=source)


class Container:
    """Every adapter of one run, built on first use and then shared.

    Its public surface is the write half (`ingest_source`, one method for every source, with
    `reindex_corpus`), the read half (`answer_question`) and the shared adapters in between, so a test
    can assert that both halves really use one instance per port.
    """

    __slots__ = (
        "_answer_question",
        "_chunk_repository",
        "_client_factory",
        "_config",
        "_embedder",
        "_evaluation",
        "_generation_evaluation",
        "_has_api_key",
        "_http_client_instance",
        "_injected_http_client",
        "_language_model",
        "_lexical_index",
        "_patch_catalog",
        "_patch_notes_ingest",
        "_patch_notes_refresh_ingest",
        "_poe2db_ingest",
        "_poe2db_refresh_ingest",
        "_reindex_corpus",
        "_reranker",
        "_retrieve_context",
        "_tracer",
        "_tracer_provider",
        "_vector_index",
    )

    def __init__(
        self,
        config: AppConfig,
        *,
        environ: Mapping[str, str] | None = None,
        client_factory: ClientFactory | None = None,
        language_model: LanguageModel | None = None,
        http_client: httpx2.Client | None = None,
        tracer_provider: TracerProvider | None = None,
    ) -> None:
        self._config = config
        # The environment is reduced to one flag while the container is built: the mapping itself is
        # not retained, so the credential cannot travel in an attribute that a repr, a log line or a
        # traceback frame would print. Only presence is ever consulted; the value is never read.
        self._has_api_key = not is_blank((os.environ if environ is None else environ).get(API_KEY_VARIABLE))
        self._client_factory = (
            _default_anthropic_client if client_factory is None else client_factory
        )
        self._language_model = language_model
        self._patch_catalog: TomlPatchCatalog | None = None
        self._chunk_repository: JsonChunkRepository | None = None
        self._embedder: BgeEmbedder | None = None
        self._lexical_index: Bm25Index | None = None
        self._vector_index: ChromaVectorIndex | None = None
        self._reranker: CrossEncoderReranker | None = None
        self._patch_notes_ingest: IngestSource | None = None
        self._patch_notes_refresh_ingest: IngestSource | None = None
        self._poe2db_ingest: IngestSource | None = None
        self._poe2db_refresh_ingest: IngestSource | None = None
        self._injected_http_client = http_client
        self._http_client_instance: httpx2.Client | None = None
        self._reindex_corpus: ReindexCorpus | None = None
        self._retrieve_context: RetrieveContext | None = None
        self._evaluation: RunEvaluation | None = None
        self._generation_evaluation: RunGenerationEvaluation | None = None
        self._answer_question: AnswerQuestion | None = None
        self._tracer_provider: TracerProvider | None = tracer_provider
        self._tracer: Tracer | None = None

    @property
    def config(self) -> AppConfig:
        """The configuration every adapter below was built from."""
        return self._config

    @property
    def expected_errors(self) -> tuple[type[Exception], ...]:
        """The failures the wired adapters declare as operational: what the CLI reports as one line."""
        return EXPECTED_ERRORS

    @property
    def tracer(self) -> Tracer | None:
        """The tracer of this run, or `None` when `POE2_RAG_TRACING` is off (the default).

        An injected provider wins, which is how a test captures spans in memory. Otherwise the provider
        is built from the configuration on first use and flushed when the process exits, so the last
        spans of a short CLI run still reach the file or the collector.
        """
        if self._tracer is None:
            provider = self._tracer_provider
            if provider is None:
                provider = build_tracer_provider(
                    self._config.tracing,
                    traces_dir=self._config.traces_dir,
                    otlp_endpoint=self._config.otlp_endpoint,
                )
                if provider is None:
                    return None
                atexit.register(provider.shutdown)
                self._tracer_provider = provider
            self._tracer = provider.get_tracer("poe2_rag")
        return self._tracer

    @property
    def patch_catalog(self) -> TomlPatchCatalog:
        """The patches `config/patches.toml` declares, and which one is current."""
        if self._patch_catalog is None:
            self._patch_catalog = TomlPatchCatalog(self._config.patch_catalog_path)
        return self._patch_catalog

    @property
    def chunk_repository(self) -> JsonChunkRepository:
        """The processed corpus on disk."""
        if self._chunk_repository is None:
            self._chunk_repository = JsonChunkRepository(self._config.processed_dir)
        return self._chunk_repository

    @property
    def embedder(self) -> BgeEmbedder:
        """One embedder for both sides: queries with the instruction, documents without it."""
        if self._embedder is None:
            self._embedder = BgeEmbedder(self._config.embedder_model_id)
        return self._embedder

    @property
    def lexical_index(self) -> Bm25Index:
        """The BM25 index, written by `reindex_corpus` and searched by `answer_question`."""
        if self._lexical_index is None:
            self._lexical_index = Bm25Index(self._config.index_dir)
        return self._lexical_index

    @property
    def vector_index(self) -> ChromaVectorIndex:
        """The Chroma index, written by `reindex_corpus` and searched by `answer_question`."""
        if self._vector_index is None:
            self._vector_index = ChromaVectorIndex(
                self._config.index_dir / CHROMA_DIRECTORY_NAME,
                embedder=self.embedder,
            )
        return self._vector_index

    @property
    def reranker(self) -> CrossEncoderReranker:
        """The cross-encoder that reorders the fused candidates."""
        if self._reranker is None:
            self._reranker = CrossEncoderReranker(self._config.reranker_model_id)
        return self._reranker

    @property
    def language_model(self) -> LanguageModel:
        """The generation adapter, built lazily when asked for, with a credential only when the provider needs one."""
        if self._language_model is None:
            # `AppConfig.__post_init__` rejects any provider outside `LLM_PROVIDERS`, and
            # `_LLM_BUILDERS` is pinned to those same keys by a test: a missing entry would be a
            # broken invariant, so the plain lookup is the whole rule, not one of three guards.
            self._language_model = _LLM_BUILDERS[self._config.llm_provider](self)
        return self._language_model

    def _build_claude_language_model(self) -> LanguageModel:
        """Build the Anthropic adapter; the API key must be present."""
        self._require_api_key()
        return ClaudeLanguageModel(
            self._client_factory(),
            self._config.llm_model,
            max_tokens=self._config.llm_max_tokens,
            effort=self._config.llm_effort,
        )

    def _build_opencode_language_model(self) -> LanguageModel:
        """Build the local OpenCode CLI adapter; no API key is required."""
        return OpenCodeLanguageModel(
            self._config.llm_model,
            timeout=self._config.llm_timeout,
        )

    def ingest_source(self, *, source: str, refresh: bool) -> IngestSourceRunner:
        """Return the runner that ingests `source`, bypassing its cache when `refresh` is true.

        One source-aware entry point for every published source: the CLI asks which runner a source
        gets instead of casting the container to a per-source protocol, so the composition root stays
        the only place that knows which fetcher, parser and cache policy a source receives. An unknown
        name fails here, before any adapter is built, with the same shape the inbound adapter uses.

        One runner per cache policy: `refresh` is a property of the fetcher, so a cached run and a
        forced run cannot share one instance without one of them changing the other's behaviour. Both
        runners of a source share the corpus and the catalog.
        """
        builder = _INGEST_BUILDERS.get(source)
        if builder is None:
            raise ValueError(f"unknown source: {source!r}")
        return builder(self, refresh)

    def _build_patch_notes_runner(self, refresh: bool) -> IngestSource:
        """Ingest a local snapshot or a forum thread URL through the locator dispatcher.

        The local branch resolves a relative locator against `POE2_RAG_RAW_DIR` and keeps an absolute
        one as given; the URL branch is the polite fetcher under the closed forum policy. The HTTP
        branch is built on the first URL and not before, so a local snapshot still needs no
        `POE2_RAG_HTTP_CONTACT`.
        """
        existing = self._patch_notes_refresh_ingest if refresh else self._patch_notes_ingest
        if existing is not None:
            return existing
        runner = IngestSource(
            fetcher=LocatorFetcher(
                local=_RawDirectoryFetcher(
                    self._config.raw_dir,
                    LocalFileFetcher(source_type=patch_notes_parser.SOURCE_TYPE),
                ),
                http=lambda: self._forum_fetcher(refresh),
            ),
            parser=PatchNotesParser(),
            repository=self.chunk_repository,
            catalog=self.patch_catalog,
        )
        if refresh:
            self._patch_notes_refresh_ingest = runner
        else:
            self._patch_notes_ingest = runner
        return runner

    def _build_poe2db_runner(self, refresh: bool) -> IngestSource:
        """Fetch one poe2db page over HTTP, parse it and upsert the chunks it produces."""
        existing = self._poe2db_refresh_ingest if refresh else self._poe2db_ingest
        if existing is not None:
            return existing
        runner = IngestSource(
            fetcher=self._poe2db_fetcher(refresh),
            parser=Poe2dbPageParser(self.patch_catalog),
            repository=self.chunk_repository,
            catalog=self.patch_catalog,
        )
        if refresh:
            self._poe2db_refresh_ingest = runner
        else:
            self._poe2db_ingest = runner
        return runner

    def _forum_fetcher(self, refresh: bool) -> PoliteHttpFetcher:
        """The polite fetcher restricted to official patch-notes threads."""
        return PoliteHttpFetcher(
            policy=FORUM_POLICY,
            client=self._http_client(),
            cache_dir=self._config.raw_dir,
            contact=self._config.http_contact,
            request_interval=self._config.http_request_interval,
            timeout=self._config.http_timeout,
            refresh=refresh,
        )

    def _poe2db_fetcher(self, refresh: bool) -> PoliteHttpFetcher:
        """The polite fetcher restricted by the explicit, unchanged poe2db URL policy."""
        return PoliteHttpFetcher(
            policy=POE2DB_POLICY,
            client=self._http_client(),
            cache_dir=self._config.raw_dir,
            contact=self._config.http_contact,
            request_interval=self._config.http_request_interval,
            timeout=self._config.http_timeout,
            refresh=refresh,
        )

    def _http_client(self) -> httpx2.Client:
        """Build the HTTP client on first use, or return the one a test injected."""
        if self._injected_http_client is not None:
            return self._injected_http_client
        if self._http_client_instance is None:
            import httpx2

            self._http_client_instance = httpx2.Client(timeout=self._config.http_timeout)
        return self._http_client_instance

    @property
    def reindex_corpus(self) -> ReindexCorpus:
        """Rebuild both indexes from the processed corpus, embedding before either write (§5.3)."""
        if self._reindex_corpus is None:
            self._reindex_corpus = ReindexCorpus(
                self.chunk_repository,
                self.lexical_index,
                document_embedder=self.embedder,
                vector_writer=self.vector_index,
            )
        return self._reindex_corpus

    @property
    def retrieve_context(self) -> RetrieveContext:
        """The deterministic half of the read path, sharing every port with `answer_question`.

        `RunEvaluation` depends on this use case and never on the language model (ADR-0005): the
        retrieval is what a fixed dataset can measure without spending a token.
        """
        if self._retrieve_context is None:
            tracer = self.tracer
            if tracer is None:
                self._retrieve_context = RetrieveContext(
                    embedder=self.embedder,
                    lexical_index=self.lexical_index,
                    vector_index=self.vector_index,
                    reranker=self.reranker,
                    catalog=self.patch_catalog,
                    settings=DEFAULT_RETRIEVAL_SETTINGS,
                )
            else:
                # Same ports, each wrapped in its span, plus a root span per retrieval.
                self._retrieve_context = TracedRetrieveContext(
                    tracer=tracer,
                    embedder=self.embedder,
                    lexical_index=self.lexical_index,
                    vector_index=self.vector_index,
                    reranker=self.reranker,
                    catalog=self.patch_catalog,
                    settings=DEFAULT_RETRIEVAL_SETTINGS,
                )
        return self._retrieve_context

    @property
    def evaluation(self) -> RunEvaluation:
        """Measure retrieval against the fixed dataset: one report, no model, no credential (D4).

        It reads the corpus, so `eval` needs the indexes built by `ingest`, and it shares the retrieval
        use case with `answer_question` instead of rebuilding the pipeline. The commit id is read here,
        in the composition root, and passed in: the use case never runs git. Missing git is not an
        error, so a report outside a repository simply carries no commit.
        """
        if self._evaluation is None:
            self._evaluation = RunEvaluation(
                retriever=self.retrieve_context,
                corpus=self.chunk_repository,
                reader=JsonlDatasetReader(),
                writer=JsonReportWriter(),
                clock=SystemClock(),
                config_snapshot=ConfigSnapshot(
                    embedder_model=self._config.embedder_model_id,
                    reranker_model=self._config.reranker_model_id,
                    retrieval=DEFAULT_RETRIEVAL_SETTINGS,
                ),
                default_dataset_path=self._config.eval_dataset_path,
                default_output_dir=self._config.eval_runs_dir,
                git_commit=current_commit(self._config.project_root),
            )
        return self._evaluation

    @property
    def generation_evaluation(self) -> RunGenerationEvaluation:
        """Answer the dataset through the full read path and judge it with OpenCode (ADR-0005, ADR-0007).

        The generator is the configured provider; the judge is always the OpenCode CLI with its
        default model, so judging never needs an API key. Nothing is built until `eval --generation`
        asks for it, and the default test suite never does.
        """
        if self._generation_evaluation is None:
            self._generation_evaluation = RunGenerationEvaluation(
                answerer=self.answer_question,
                judge=LlmJudge(OpenCodeCompletion(timeout=self._config.llm_timeout)),
                corpus=self.chunk_repository,
                reader=JsonlDatasetReader(),
                writer=JsonReportWriter(),
                clock=SystemClock(),
                retrieval_snapshot=ConfigSnapshot(
                    embedder_model=self._config.embedder_model_id,
                    reranker_model=self._config.reranker_model_id,
                    retrieval=DEFAULT_RETRIEVAL_SETTINGS,
                ),
                generator_model=f"{self._config.llm_provider}:{self._config.llm_model}",
                attempt_errors=GENERATION_ATTEMPT_ERRORS,
                default_dataset_path=self._config.eval_dataset_path,
                default_output_dir=self._config.eval_runs_dir,
                git_commit=current_commit(self._config.project_root),
            )
        return self._generation_evaluation

    @property
    def answer_question(self) -> AnswerQuestion:
        """Retrieve, fuse, rerank, generate and validate: the whole read path in one use case."""
        if self._answer_question is None:
            tracer = self.tracer
            if tracer is None:
                self._answer_question = AnswerQuestion(
                    retrieve=self.retrieve_context,
                    language_model=self.language_model,
                )
            else:
                self._answer_question = TracedAnswerQuestion(
                    tracer=tracer,
                    retrieve=self.retrieve_context,
                    language_model=self.language_model,
                )
        return self._answer_question

    def _require_api_key(self) -> None:
        """Fail before retrieval when generation has no credential, and never echo the value.

        Asking for the answer is what needs the key, so the presence flag is *checked* here and not at
        construction: `ingest` has to work on a machine that never calls the API. Raising before the
        first port call keeps a missing key from paying for an embedding, two index scans and a rerank.
        """
        if not self._has_api_key:
            raise MissingApiKeyError(
                f"{API_KEY_VARIABLE} is not set. Export it, or pass it with "
                f"`uv run --env-file .env ...` (see .env.example)."
            )


_LLM_BUILDERS: dict[str, Callable[[Container], LanguageModel]] = {
    "opencode": Container._build_opencode_language_model,
    "claude": Container._build_claude_language_model,
}
"""The one table that maps a configured provider to the builder of its adapter.

Its keys must match `config.LLM_PROVIDERS`; `tests/unit/test_bootstrap.py` pins that equality so a
new provider cannot be accepted by configuration without a matching builder here.
"""


_INGEST_BUILDERS: dict[str, Callable[[Container, bool], IngestSource]] = {
    "patch-notes": Container._build_patch_notes_runner,
    "poe2db": Container._build_poe2db_runner,
}
"""The one table that maps a published source name to the builder of its runner.

Its keys are the names `ingest_cli.SOURCES` publishes, and a test parametrized over that tuple keeps
the two layers from drifting. `Container.ingest_source` is the only caller.
"""


class _RawDirectoryFetcher:
    """Read a snapshot from the configured raw directory, so `POE2_RAG_RAW_DIR` is not a dead knob.

    `LocalFileFetcher` reads the locator it is handed, relative to the working directory. Where snapshots
    live is configuration, so it is resolved here in the composition root rather than in the adapter:
    `ingest patch-notes patch-notes-0.1.1.html` finds the file under the configured raw directory from
    any working directory, an absolute locator keeps working exactly as given, and the report echoes the
    path that was actually read.
    """

    __slots__ = ("_fetcher", "_root")

    def __init__(self, root: Path, fetcher: SourceFetcher) -> None:
        self._root = root
        self._fetcher = fetcher

    def fetch(self, locator: str) -> RawDocument:
        """Fetch `locator`, resolving a relative path against the raw directory."""
        path = Path(locator)
        return self._fetcher.fetch(str(path if path.is_absolute() else self._root / path))


def _default_anthropic_client() -> Anthropic:
    """Create the SDK client at the moment the generation stage needs it.

    The import sits inside the function so `bootstrap` itself never imports the SDK: the composition
    root wires the generation adapter, and only that adapter's module owns `anthropic` (§7, ADR-0005).
    """
    import anthropic

    return anthropic.Anthropic()
