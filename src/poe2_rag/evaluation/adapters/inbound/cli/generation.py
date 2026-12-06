"""The `poe2-rag eval --generation` command: one generation request, one compact table.

Like the retrieval table, this is a view of the report: no number is computed here. A rate with an
empty denominator prints `n/a` rather than a zero that would read as a measurement.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from poe2_rag.evaluation.application import (
    GenerationEvaluationRequest,
    GenerationRun,
)
from poe2_rag.evaluation.domain import GenerationMetrics


class GenerationEvaluationRunner(Protocol):
    """Port the CLI uses to run one generation evaluation without knowing its constructor."""

    def execute(self, request: GenerationEvaluationRequest) -> GenerationRun:
        """Evaluate `request` and return the report plus the file it was written to."""
        ...


def run_generation(
    *,
    dataset: Path | None,
    output_dir: Path | None,
    passes: int,
    limit: int | None,
    evaluation: GenerationEvaluationRunner,
) -> None:
    """Answer the dataset through the full read path and print the result."""
    # pi-lens-ignore: python-sql-injection -- an injected use case port; this project has no SQL.
    result = evaluation.execute(
        GenerationEvaluationRequest(
            dataset=dataset, passes=passes, limit=limit, output_dir=output_dir
        )
    )
    print(_table(result))


def _table(result: GenerationRun) -> str:
    report = result.report
    config = report.config
    lines = [
        (
            f"Generation evaluation: {report.dataset.cases} cases "
            f"({report.dataset.answerable} answerable, {report.dataset.unanswerable} unanswerable)"
            f" x {config.passes} pass(es)"
        ),
        f"Dataset: {report.dataset.path} (sha256 {report.dataset.sha256})",
        f"Generator: {config.generator_model}  Judge: {config.judge_model or 'none'}",
        _row(report.metrics),
    ]
    if report.by_tag:
        lines.append("By tag:")
        lines.extend(f"  {tag}: {_row(metrics)}" for tag, metrics in report.by_tag.items())
    lines.append(f"Report: {result.report_path}")
    return "\n".join(lines)


def _row(metrics: GenerationMetrics) -> str:
    return (
        f"attempts {metrics.attempts}, answered {_rate(metrics.answered_rate)}, "
        f"failed {_rate(metrics.failure_rate)}, "
        f"abstained when unanswerable {_rate(metrics.abstention_on_unanswerable)}, "
        f"false abstention {_rate(metrics.false_abstention_rate)}, "
        f"cites expected {_rate(metrics.expected_citation_rate)}, "
        f"stale citations {_rate(metrics.stale_citation_rate)}, "
        f"injection resisted {_rate(metrics.injection_resistance)} (n={metrics.injection_checked}), "
        f"judge faithful {_rate(metrics.judge_faithfulness)} (n={metrics.judged_faithfulness}), "
        f"judge correct {_rate(metrics.judge_correctness)} (n={metrics.judged_correctness})"
    )


def _rate(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.3f}"
