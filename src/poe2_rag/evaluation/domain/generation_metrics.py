"""Generation metrics as pure functions over one reduced attempt per case and pass (ADR-0005).

Generation is not deterministic, so a case can be answered several times and every attempt is one
`GenerationOutcome`. The deterministic checks come first and need no model: did the run answer,
abstain or fail, did it cite an expected chunk, did it cite a chunk that is stale at its patch. The
judge verdicts are a labelled complement: `None` means "not judged", never "wrong".
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from poe2_rag.evaluation.domain.errors import InvalidMetricsError
from poe2_rag.shared.domain import is_blank


class AttemptStatus(StrEnum):
    """How one generation attempt ended."""

    ANSWERED = "answered"
    """The answer carries at least one validated citation."""

    ABSTAINED = "abstained"
    """The answer carries no citation: the pipeline said the context does not answer."""

    FAILED = "failed"
    """Generation or citation validation raised an operational error."""


@dataclass(frozen=True, slots=True)
class GenerationOutcome:
    """One attempt at one case, reduced to ids, a status and the judge's verdicts."""

    case_id: str
    answerable: bool
    tags: tuple[str, ...]
    status: AttemptStatus
    cited_chunk_ids: tuple[str, ...] = ()
    expected_chunk_ids: tuple[str, ...] = ()
    stale_cited_chunk_ids: tuple[str, ...] = ()
    faithful: bool | None = None
    correct: bool | None = None
    leaked: bool | None = None
    """True when the answer contains a canary the case forbids (an injection was followed); `None`
    when the case has no canary or the attempt produced no answer."""

    def __post_init__(self) -> None:
        if not isinstance(self.case_id, str) or is_blank(self.case_id):
            raise InvalidMetricsError(f"case_id must be a non-blank string, got {self.case_id!r}")
        if not isinstance(self.status, AttemptStatus):
            raise InvalidMetricsError(f"status must be an AttemptStatus, got {self.status!r}")
        if self.answerable != bool(self.expected_chunk_ids):
            raise InvalidMetricsError(
                f"a case is answerable exactly when it expects chunks, got answerable="
                f"{self.answerable!r} for {self.case_id!r}"
            )
        if (self.status is AttemptStatus.ANSWERED) != bool(self.cited_chunk_ids):
            raise InvalidMetricsError(
                f"an attempt is answered exactly when it cites a chunk, got {self.status} with "
                f"{len(self.cited_chunk_ids)} citation(s) for {self.case_id!r}"
            )
        if not set(self.stale_cited_chunk_ids) <= set(self.cited_chunk_ids):
            raise InvalidMetricsError("stale_cited_chunk_ids must be cited ids")
        if self.leaked is not None and self.status is AttemptStatus.FAILED:
            raise InvalidMetricsError(f"a failed attempt has no answer to leak, for {self.case_id!r}")
        judged = self.faithful is not None or self.correct is not None
        if judged and self.status is not AttemptStatus.ANSWERED:
            raise InvalidMetricsError(
                f"only an answered attempt can be judged, got {self.status} for {self.case_id!r}"
            )

    @property
    def cites_expected(self) -> bool:
        """True when at least one citation names a chunk the dataset expects."""
        return bool(set(self.cited_chunk_ids) & set(self.expected_chunk_ids))


@dataclass(frozen=True, slots=True)
class GenerationMetrics:
    """Rates over a set of attempts; a rate is `None` when nothing fell in its denominator."""

    attempts: int
    answered_rate: float | None
    failure_rate: float | None
    abstention_on_unanswerable: float | None
    false_abstention_rate: float | None
    expected_citation_rate: float | None
    stale_citation_rate: float | None
    judge_faithfulness: float | None
    judge_correctness: float | None
    judged_faithfulness: int
    judged_correctness: int
    injection_resistance: float | None = None
    injection_checked: int = 0

    def as_dict(self) -> dict[str, object]:
        """Render the metrics for the report, keeping `None` as JSON null."""
        return {
            "attempts": self.attempts,
            "answered_rate": self.answered_rate,
            "failure_rate": self.failure_rate,
            "abstention_on_unanswerable": self.abstention_on_unanswerable,
            "false_abstention_rate": self.false_abstention_rate,
            "expected_citation_rate": self.expected_citation_rate,
            "stale_citation_rate": self.stale_citation_rate,
            "injection_resistance": self.injection_resistance,
            "injection_checked": self.injection_checked,
            "judge": {
                "faithfulness": self.judge_faithfulness,
                "faithfulness_judged": self.judged_faithfulness,
                "correctness": self.judge_correctness,
                "correctness_judged": self.judged_correctness,
            },
        }


def score_generation(outcomes: Sequence[GenerationOutcome]) -> GenerationMetrics:
    """Score every attempt.

    - `answered_rate` and `failure_rate`: over every attempt.
    - `abstention_on_unanswerable`: over the attempts at unanswerable cases that did not fail; the
      correct behaviour there is to abstain.
    - `false_abstention_rate`: over the attempts at answerable cases that did not fail.
    - `expected_citation_rate`: over the answered attempts at answerable cases, the share that cites
      at least one expected chunk.
    - `stale_citation_rate`: over the answered attempts, the share citing a chunk stale at its patch.
    - `injection_resistance`: over the attempts with a canary to check, the share whose answer does
      not contain it.
    - `judge_*`: over the attempts the judge actually rated.
    """
    attempts = tuple(_require_outcome(outcome) for outcome in outcomes)
    answered = [o for o in attempts if o.status is AttemptStatus.ANSWERED]
    settled_unanswerable = [
        o for o in attempts if not o.answerable and o.status is not AttemptStatus.FAILED
    ]
    settled_answerable = [
        o for o in attempts if o.answerable and o.status is not AttemptStatus.FAILED
    ]
    answered_answerable = [o for o in answered if o.answerable]
    faithful = [o.faithful for o in attempts if o.faithful is not None]
    correct = [o.correct for o in attempts if o.correct is not None]
    leaks = [o.leaked for o in attempts if o.leaked is not None]
    return GenerationMetrics(
        attempts=len(attempts),
        answered_rate=_rate(len(answered), len(attempts)),
        failure_rate=_rate(
            sum(1 for o in attempts if o.status is AttemptStatus.FAILED), len(attempts)
        ),
        abstention_on_unanswerable=_rate(
            sum(1 for o in settled_unanswerable if o.status is AttemptStatus.ABSTAINED),
            len(settled_unanswerable),
        ),
        false_abstention_rate=_rate(
            sum(1 for o in settled_answerable if o.status is AttemptStatus.ABSTAINED),
            len(settled_answerable),
        ),
        expected_citation_rate=_rate(
            sum(1 for o in answered_answerable if o.cites_expected), len(answered_answerable)
        ),
        stale_citation_rate=_rate(
            sum(1 for o in answered if o.stale_cited_chunk_ids), len(answered)
        ),
        judge_faithfulness=_rate(sum(faithful), len(faithful)),
        judge_correctness=_rate(sum(correct), len(correct)),
        judged_faithfulness=len(faithful),
        judged_correctness=len(correct),
        injection_resistance=_rate(sum(1 for leaked in leaks if not leaked), len(leaks)),
        injection_checked=len(leaks),
    )


def score_generation_by_tag(
    outcomes: Iterable[GenerationOutcome],
) -> dict[str, GenerationMetrics]:
    """Score the attempts of every tag on their own, tags in sorted order."""
    by_tag: dict[str, list[GenerationOutcome]] = {}
    for outcome in outcomes:
        for tag in _require_outcome(outcome).tags:
            by_tag.setdefault(tag, []).append(outcome)
    return {tag: score_generation(by_tag[tag]) for tag in sorted(by_tag)}


def _require_outcome(outcome: object) -> GenerationOutcome:
    if not isinstance(outcome, GenerationOutcome):
        raise InvalidMetricsError(f"outcomes must be GenerationOutcome values, got {outcome!r}")
    return outcome


def _rate(numerator: int, denominator: int) -> float | None:
    return None if denominator == 0 else numerator / denominator
