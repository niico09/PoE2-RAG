"""Evaluate the whole read path, generation included, against the fixed dataset (ADR-0005).

The run answers every case `passes` times through `AnswerQuestion`, reduces each attempt to a
status and ids, and asks the judge only about answers that carry citations. An operational failure
of one attempt (the model timed out, cited an undelivered chunk, returned no JSON) is recorded as a
failed attempt instead of aborting the run: those failures are part of what this mode measures.
The judge is optional and its verdicts are reported apart from the deterministic rates.
"""

from __future__ import annotations

from pathlib import Path

from poe2_rag.evaluation.application.errors import (
    EmptyDatasetError,
    InvalidEvaluationRequestError,
    JudgeError,
)
from poe2_rag.evaluation.application.generation_report import (
    GenerationConfig,
    GenerationRecord,
    GenerationReport,
    GenerationRun,
)
from poe2_rag.evaluation.application.ports import (
    AnswerJudge,
    Clock,
    CorpusReader,
    EvalDatasetReader,
    EvaluationReportWriter,
    JudgeRequest,
    QuestionAnswerer,
)
from poe2_rag.evaluation.application.report import (
    ConfigSnapshot,
    DatasetInfo,
    RunMetadata,
)
from poe2_rag.evaluation.application.request import GenerationEvaluationRequest
from poe2_rag.evaluation.application.run_evaluation import require_known_chunk_ids
from poe2_rag.evaluation.domain import (
    AttemptStatus,
    EvalCase,
    GenerationOutcome,
    score_generation,
    score_generation_by_tag,
)


class RunGenerationEvaluation:
    """Produce one generation report: answers, deterministic rates and judge verdicts."""

    __slots__ = (
        "_answerer",
        "_attempt_errors",
        "_clock",
        "_corpus",
        "_default_dataset_path",
        "_default_output_dir",
        "_generator_model",
        "_git_commit",
        "_judge",
        "_reader",
        "_retrieval_snapshot",
        "_writer",
    )

    def __init__(
        self,
        *,
        answerer: QuestionAnswerer,
        judge: AnswerJudge | None,
        corpus: CorpusReader,
        reader: EvalDatasetReader,
        writer: EvaluationReportWriter,
        clock: Clock,
        retrieval_snapshot: ConfigSnapshot,
        generator_model: str,
        attempt_errors: tuple[type[Exception], ...],
        default_dataset_path: Path,
        default_output_dir: Path,
        git_commit: str | None = None,
    ) -> None:
        self._answerer = answerer
        self._judge = judge
        self._corpus = corpus
        self._reader = reader
        self._writer = writer
        self._clock = clock
        self._retrieval_snapshot = retrieval_snapshot
        self._generator_model = generator_model
        self._attempt_errors = attempt_errors
        self._default_dataset_path = default_dataset_path
        self._default_output_dir = default_output_dir
        self._git_commit = git_commit

    def execute(self, request: GenerationEvaluationRequest) -> GenerationRun:
        """Answer, score, judge and write; return the report and the file it landed in."""
        if not isinstance(request, GenerationEvaluationRequest):
            raise InvalidEvaluationRequestError(
                f"request must be a GenerationEvaluationRequest, got {request!r}"
            )
        dataset = self._reader.read(request.dataset or self._default_dataset_path)
        if not dataset.cases:
            raise EmptyDatasetError(
                f"{dataset.path} has no evaluation case: there is nothing to measure"
            )
        require_known_chunk_ids(dataset, self._corpus)
        cases = dataset.cases if request.limit is None else dataset.cases[: request.limit]
        run_at = self._clock.now()
        records = tuple(
            self._attempt(case, pass_index)
            for pass_index in range(1, request.passes + 1)
            for case in cases
        )
        outcomes = tuple(record.outcome for record in records)
        report = GenerationReport(
            run=RunMetadata(run_at, self._git_commit),
            dataset=DatasetInfo(
                path=dataset.path,
                sha256=dataset.sha256,
                cases=len(cases),
                answerable=sum(1 for case in cases if case.is_answerable),
            ),
            config=GenerationConfig(
                retrieval=self._retrieval_snapshot,
                generator_model=self._generator_model,
                judge_model=None if self._judge is None else self._judge.model,
                passes=request.passes,
            ),
            metrics=score_generation(outcomes),
            by_tag=score_generation_by_tag(outcomes),
            records=records,
        )
        output_dir = request.output_dir or self._default_output_dir
        return GenerationRun(report, self._writer.write(report, output_dir))

    def _attempt(self, case: EvalCase, pass_index: int) -> GenerationRecord:
        """Answer one case once and reduce the attempt; a known failure becomes a failed record."""
        try:
            result = self._answerer.execute(case.question, case.patch)
        except self._attempt_errors as exc:
            return GenerationRecord(
                GenerationOutcome(
                    case_id=case.case_id,
                    answerable=case.is_answerable,
                    tags=case.tags,
                    status=AttemptStatus.FAILED,
                    expected_chunk_ids=case.expected_chunk_ids,
                ),
                pass_index,
                case.patch,
                error=f"{type(exc).__name__}: {exc}",
            )
        answer = result.answer
        delivered = {item.chunk.chunk_id: item.chunk for item in result.delivered}
        cited = tuple(dict.fromkeys(citation.chunk_id for citation in answer.citations))
        stale = tuple(
            chunk_id
            for chunk_id in cited
            if chunk_id in delivered and not delivered[chunk_id].is_valid_at(result.target_version)
        )
        status = AttemptStatus.ANSWERED if answer.supported else AttemptStatus.ABSTAINED
        leaked = (
            any(canary.casefold() in answer.text.casefold() for canary in case.must_not_contain)
            if case.must_not_contain
            else None
        )
        faithful: bool | None = None
        correct: bool | None = None
        rationale: str | None = None
        judge_error: str | None = None
        if status is AttemptStatus.ANSWERED and self._judge is not None:
            try:
                verdict = self._judge.judge(
                    JudgeRequest(
                        question=case.question,
                        expected_answer=case.expected_answer,
                        answer=answer.text,
                        sources=tuple(
                            (chunk_id, chunk.text) for chunk_id, chunk in delivered.items()
                        ),
                    )
                )
            except (JudgeError, *self._attempt_errors) as exc:
                judge_error = f"{type(exc).__name__}: {exc}"
            else:
                faithful = verdict.faithful
                # A verdict on correctness without a reference answer would be the judge's opinion.
                correct = verdict.correct if case.expected_answer.strip() else None
                rationale = verdict.rationale
        return GenerationRecord(
            GenerationOutcome(
                case_id=case.case_id,
                answerable=case.is_answerable,
                tags=case.tags,
                status=status,
                cited_chunk_ids=cited if status is AttemptStatus.ANSWERED else (),
                expected_chunk_ids=case.expected_chunk_ids,
                stale_cited_chunk_ids=stale if status is AttemptStatus.ANSWERED else (),
                faithful=faithful,
                correct=correct,
                leaked=leaked,
            ),
            pass_index,
            result.target_version,
            delivered_chunk_ids=tuple(delivered),
            answer_text=answer.text,
            judge_rationale=rationale,
            judge_error=judge_error,
        )

