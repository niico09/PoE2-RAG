"""Outbound ports of `RunEvaluation`: read a dataset, read the corpus, retrieve, write a report.

Every port is a `typing.Protocol`, so an adapter only has to match the method signatures and the use
case runs against the in-memory fakes of `tests/unit/evaluation/application/evaluation_fakes.py` (§8).
The retrieval port is the `RetrieveContext` use case itself: evaluation depends on the deterministic
half of the read path and never on a `LanguageModel` (ADR-0005).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol, runtime_checkable

from poe2_rag.answering.application import AnswerResult, RetrievalResult
from poe2_rag.evaluation.application.report import (
    DatasetInfo,
    EvalDataset,
    RunMetadata,
)
from poe2_rag.shared.domain import Chunk, PatchVersion, is_blank


@runtime_checkable
class ContextRetriever(Protocol):
    """The retrieval use case, as evaluation consumes it: question in, delivered ids out."""

    @property
    def final_top_k(self) -> int:
        """How many chunks one retrieval delivers at most; no metric can measure beyond it."""
        ...

    def execute(self, text: str, version: PatchVersion | None = None) -> RetrievalResult:
        """Retrieve the context for `text` at `version`, or at the catalog's current patch."""
        ...


@runtime_checkable
class CorpusReader(Protocol):
    """The corpus as the drift check reads it: every stored chunk, or nothing when it is empty."""

    def all(self) -> Sequence[Chunk]:
        """Return every chunk of the current corpus."""
        ...


@runtime_checkable
class EvalDatasetReader(Protocol):
    """Turn a dataset file into cases plus the identity of the bytes that produced them."""

    def read(self, path: Path) -> EvalDataset:
        """Return the dataset at `path`, or fail with `InvalidDatasetError` naming the line.

        The returned dataset carries the file's SHA-256, so a report can be tied to the exact dataset
        that produced it without the use case touching the filesystem.
        """
        ...


class PersistableReport(Protocol):
    """What the writer needs from any report: its identity, a file label and its payload."""

    @property
    def run(self) -> RunMetadata: ...

    @property
    def dataset(self) -> DatasetInfo: ...

    @property
    def file_label(self) -> str: ...

    def as_dict(self) -> dict[str, object]: ...


@runtime_checkable
class EvaluationReportWriter(Protocol):
    """Persist one report under `directory` and return the path it wrote."""

    def write(self, report: PersistableReport, directory: Path) -> Path:
        """Write `report` into `directory`, atomically, and return the file it created."""
        ...


@runtime_checkable
class Clock(Protocol):
    """The source of the run timestamp, injected so a report payload is reproducible."""

    def now(self) -> datetime:
        """Return the current instant, with a timezone."""
        ...


@runtime_checkable
class QuestionAnswerer(Protocol):
    """The full read path, as the generation evaluation consumes it: question in, answer out."""

    def execute(self, text: str, version: PatchVersion | None = None) -> AnswerResult:
        """Answer `text` at `version`, or at the catalog's current patch."""
        ...


@dataclass(frozen=True, slots=True)
class JudgeRequest:
    """What the judge reads: the question, the reference answer, the answer and its sources.

    `expected_answer` is empty when the dataset has none; the judge then rates faithfulness only.
    `sources` maps each delivered chunk id to its text.
    """

    question: str
    expected_answer: str
    answer: str
    sources: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        if is_blank(self.question) or is_blank(self.answer):
            raise ValueError("question and answer must be non-blank strings")


@dataclass(frozen=True, slots=True)
class JudgeVerdict:
    """The judge's reading of one answer. `correct` is `None` when there was no reference."""

    faithful: bool
    correct: bool | None
    rationale: str


@runtime_checkable
class AnswerJudge(Protocol):
    """Rate one generated answer for faithfulness to its sources and correctness."""

    @property
    def model(self) -> str:
        """The model that judges, recorded in the report."""
        ...

    def judge(self, request: JudgeRequest) -> JudgeVerdict:
        """Return the verdict, or raise `JudgeError` when the reply is not a verdict."""
        ...
