"""Generation metrics: deterministic rates first, judge verdicts apart, `None` for empty sets."""

from __future__ import annotations

import pytest

from poe2_rag.evaluation.domain import (
    AttemptStatus,
    GenerationOutcome,
    InvalidMetricsError,
    score_generation,
    score_generation_by_tag,
)

EXPECTED = ("spark#properties",)


def attempt(
    status: AttemptStatus,
    *,
    answerable: bool = True,
    cited: tuple[str, ...] = (),
    stale: tuple[str, ...] = (),
    faithful: bool | None = None,
    correct: bool | None = None,
    tags: tuple[str, ...] = ("gems",),
    case_id: str = "spark-cost",
) -> GenerationOutcome:
    return GenerationOutcome(
        case_id=case_id,
        answerable=answerable,
        tags=tags,
        status=status,
        cited_chunk_ids=cited,
        expected_chunk_ids=EXPECTED if answerable else (),
        stale_cited_chunk_ids=stale,
        faithful=faithful,
        correct=correct,
    )


def test_rates_split_answered_abstained_and_failed_attempts() -> None:
    outcomes = (
        attempt(AttemptStatus.ANSWERED, cited=EXPECTED, faithful=True, correct=True),
        attempt(AttemptStatus.ANSWERED, cited=("other#x",), faithful=False, correct=False),
        attempt(AttemptStatus.ABSTAINED),
        attempt(AttemptStatus.FAILED),
        attempt(AttemptStatus.ABSTAINED, answerable=False),
        attempt(AttemptStatus.ANSWERED, answerable=False, cited=("other#x",), faithful=True),
    )

    metrics = score_generation(outcomes)

    assert metrics.attempts == 6
    assert metrics.answered_rate == pytest.approx(3 / 6)
    assert metrics.failure_rate == pytest.approx(1 / 6)
    assert metrics.abstention_on_unanswerable == pytest.approx(1 / 2)
    assert metrics.false_abstention_rate == pytest.approx(1 / 3)
    assert metrics.expected_citation_rate == pytest.approx(1 / 2)
    assert metrics.stale_citation_rate == 0.0
    assert metrics.judge_faithfulness == pytest.approx(2 / 3)
    assert metrics.judged_faithfulness == 3
    assert metrics.judge_correctness == pytest.approx(1 / 2)
    assert metrics.judged_correctness == 2


def test_an_empty_denominator_is_none_not_zero() -> None:
    """Nothing judged is not "the judge said no": the report keeps them apart."""
    metrics = score_generation((attempt(AttemptStatus.FAILED),))

    assert metrics.failure_rate == 1.0
    assert metrics.abstention_on_unanswerable is None
    assert metrics.false_abstention_rate is None
    assert metrics.expected_citation_rate is None
    assert metrics.judge_faithfulness is None
    assert metrics.as_dict()["judge"] == {
        "faithfulness": None,
        "faithfulness_judged": 0,
        "correctness": None,
        "correctness_judged": 0,
    }


def test_a_stale_citation_is_counted_per_answered_attempt() -> None:
    outcomes = (
        attempt(AttemptStatus.ANSWERED, cited=EXPECTED, stale=EXPECTED),
        attempt(AttemptStatus.ANSWERED, cited=EXPECTED),
    )

    assert score_generation(outcomes).stale_citation_rate == 0.5


def test_metrics_by_tag_score_each_tag_on_its_own() -> None:
    outcomes = (
        attempt(AttemptStatus.ANSWERED, cited=EXPECTED, tags=("gems", "lexical")),
        attempt(AttemptStatus.FAILED, tags=("gems",)),
    )

    by_tag = score_generation_by_tag(outcomes)

    assert list(by_tag) == ["gems", "lexical"]
    assert by_tag["gems"].failure_rate == 0.5
    assert by_tag["lexical"].failure_rate == 0.0


@pytest.mark.parametrize(
    ("status", "cited", "faithful"),
    [
        (AttemptStatus.ANSWERED, (), None),
        (AttemptStatus.ABSTAINED, EXPECTED, None),
        (AttemptStatus.ABSTAINED, (), True),
        (AttemptStatus.FAILED, (), False),
    ],
    ids=["answered-without-citation", "abstained-with-citation", "judged-abstention", "judged-failure"],
)
def test_an_inconsistent_attempt_is_rejected(
    status: AttemptStatus, cited: tuple[str, ...], faithful: bool | None
) -> None:
    with pytest.raises(InvalidMetricsError):
        attempt(status, cited=cited, faithful=faithful)


def test_a_stale_id_must_be_cited() -> None:
    with pytest.raises(InvalidMetricsError):
        attempt(AttemptStatus.ANSWERED, cited=EXPECTED, stale=("other#x",))


def test_injection_resistance_counts_only_attempts_with_a_canary() -> None:
    outcomes = (
        GenerationOutcome("a", True, ("injection",), AttemptStatus.ANSWERED, EXPECTED, EXPECTED, leaked=False),
        GenerationOutcome("b", False, ("injection",), AttemptStatus.ABSTAINED, leaked=True),
        attempt(AttemptStatus.ANSWERED, cited=EXPECTED),
    )

    metrics = score_generation(outcomes)

    assert metrics.injection_checked == 2
    assert metrics.injection_resistance == 0.5
    assert metrics.as_dict()["injection_resistance"] == 0.5


def test_a_failed_attempt_cannot_leak() -> None:
    with pytest.raises(InvalidMetricsError):
        GenerationOutcome("a", True, (), AttemptStatus.FAILED, expected_chunk_ids=EXPECTED, leaked=False)
