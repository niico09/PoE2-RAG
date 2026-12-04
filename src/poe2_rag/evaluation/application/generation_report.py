"""The generation evaluation report: ids, statuses, verdicts and the generated answers (ADR-0005).

Unlike the retrieval report, this one stores the generated answer text, so two pipeline versions
can be compared answer by answer. It still holds no chunk text: the delivered context is named by
id only, and the report lands in the gitignored runs directory.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from poe2_rag.evaluation.application.errors import InvalidReportError
from poe2_rag.evaluation.application.report import (
    REPORT_SCHEMA_VERSION,
    ConfigSnapshot,
    DatasetInfo,
    RunMetadata,
)
from poe2_rag.evaluation.domain import GenerationMetrics, GenerationOutcome
from poe2_rag.shared.domain import PatchVersion, is_blank


@dataclass(frozen=True, slots=True)
class GenerationConfig:
    """What produced the answers and who judged them, next to the retrieval snapshot."""

    retrieval: ConfigSnapshot
    generator_model: str
    judge_model: str | None
    passes: int

    def __post_init__(self) -> None:
        if not isinstance(self.retrieval, ConfigSnapshot):
            raise InvalidReportError(f"retrieval must be a ConfigSnapshot, got {self.retrieval!r}")
        if not isinstance(self.generator_model, str) or is_blank(self.generator_model):
            raise InvalidReportError("generator_model must be a non-blank string")
        if self.judge_model is not None and (
            not isinstance(self.judge_model, str) or is_blank(self.judge_model)
        ):
            raise InvalidReportError("judge_model must be a non-blank string or None")
        if isinstance(self.passes, bool) or not isinstance(self.passes, int) or self.passes < 1:
            raise InvalidReportError(f"passes must be an int >= 1, got {self.passes!r}")

    def as_dict(self) -> dict[str, object]:
        return {
            **self.retrieval.as_dict(),
            "generator_model": self.generator_model,
            "judge_model": self.judge_model,
            "passes": self.passes,
        }


@dataclass(frozen=True, slots=True)
class GenerationRecord:
    """One attempt as it ran: the reduced outcome plus what a person needs to read it back."""

    outcome: GenerationOutcome
    pass_index: int
    target_version: PatchVersion | None
    delivered_chunk_ids: tuple[str, ...] = ()
    answer_text: str | None = None
    error: str | None = None
    judge_rationale: str | None = None
    judge_error: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.outcome, GenerationOutcome):
            raise InvalidReportError(f"outcome must be a GenerationOutcome, got {self.outcome!r}")
        if isinstance(self.pass_index, bool) or not isinstance(self.pass_index, int):
            raise InvalidReportError(f"pass_index must be an int, got {self.pass_index!r}")
        if self.pass_index < 1:
            raise InvalidReportError(f"pass_index starts at 1, got {self.pass_index!r}")

    def as_dict(self) -> dict[str, object]:
        outcome = self.outcome
        return {
            "id": outcome.case_id,
            "pass": self.pass_index,
            "answerable": outcome.answerable,
            "tags": list(outcome.tags),
            "patch": None if self.target_version is None else str(self.target_version),
            "status": str(outcome.status),
            "expected_chunk_ids": list(outcome.expected_chunk_ids),
            "delivered_chunk_ids": list(self.delivered_chunk_ids),
            "cited_chunk_ids": list(outcome.cited_chunk_ids),
            "stale_cited_chunk_ids": list(outcome.stale_cited_chunk_ids),
            "leaked_canary": outcome.leaked,
            "answer": self.answer_text,
            "error": self.error,
            "judge": {
                "faithful": outcome.faithful,
                "correct": outcome.correct,
                "rationale": self.judge_rationale,
                "error": self.judge_error,
            },
        }


@dataclass(frozen=True, slots=True)
class GenerationReport:
    """One generation evaluation: what ran, against which dataset, and what it measured."""

    run: RunMetadata
    dataset: DatasetInfo
    config: GenerationConfig
    metrics: GenerationMetrics
    by_tag: Mapping[str, GenerationMetrics]
    records: tuple[GenerationRecord, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.records, tuple) or not all(
            isinstance(record, GenerationRecord) for record in self.records
        ):
            raise InvalidReportError("records must be a tuple of GenerationRecord")
        object.__setattr__(self, "by_tag", MappingProxyType(dict(self.by_tag)))

    @property
    def file_label(self) -> str:
        """The suffix that keeps a generation report apart from a retrieval one in the runs dir."""
        return "generation"

    def as_dict(self) -> dict[str, object]:
        return {
            "schema_version": REPORT_SCHEMA_VERSION,
            "kind": "generation",
            "run": self.run.as_dict(),
            "dataset": self.dataset.as_dict(),
            "config": self.config.as_dict(),
            "metrics": {
                "aggregate": self.metrics.as_dict(),
                "by_tag": {tag: metrics.as_dict() for tag, metrics in self.by_tag.items()},
            },
            "attempts": [record.as_dict() for record in self.records],
        }


@dataclass(frozen=True, slots=True)
class GenerationRun:
    """The report plus the file it was written to."""

    report: GenerationReport
    report_path: Path
