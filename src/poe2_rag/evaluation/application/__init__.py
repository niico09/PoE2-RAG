"""Evaluation application: `RunEvaluation` and its ports, over the retrieval use case (ADR-0005)."""

from poe2_rag.evaluation.application.errors import (
    DatasetDriftError,
    EmptyDatasetError,
    EvaluationError,
    InvalidDatasetError,
    InvalidEvaluationRequestError,
    InvalidReportError,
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
    ContextRetriever,
    CorpusReader,
    EvalDatasetReader,
    EvaluationReportWriter,
    JudgeRequest,
    JudgeVerdict,
    PersistableReport,
    QuestionAnswerer,
)
from poe2_rag.evaluation.application.report import (
    REPORT_SCHEMA_VERSION,
    CaseRecord,
    ConfigSnapshot,
    DatasetInfo,
    EvalDataset,
    EvaluationReport,
    EvaluationRun,
    RunMetadata,
)
from poe2_rag.evaluation.application.request import (
    DEFAULT_KS,
    EvaluationRequest,
    GenerationEvaluationRequest,
)
from poe2_rag.evaluation.application.run_evaluation import RunEvaluation
from poe2_rag.evaluation.application.run_generation_evaluation import (
    RunGenerationEvaluation,
)

__all__ = [
    "DEFAULT_KS",
    "REPORT_SCHEMA_VERSION",
    "AnswerJudge",
    "CaseRecord",
    "Clock",
    "ConfigSnapshot",
    "ContextRetriever",
    "CorpusReader",
    "DatasetDriftError",
    "DatasetInfo",
    "EmptyDatasetError",
    "EvalDataset",
    "EvalDatasetReader",
    "EvaluationError",
    "EvaluationReport",
    "EvaluationReportWriter",
    "EvaluationRequest",
    "EvaluationRun",
    "GenerationConfig",
    "GenerationEvaluationRequest",
    "GenerationRecord",
    "GenerationReport",
    "GenerationRun",
    "InvalidDatasetError",
    "InvalidEvaluationRequestError",
    "InvalidReportError",
    "JudgeError",
    "JudgeRequest",
    "JudgeVerdict",
    "PersistableReport",
    "QuestionAnswerer",
    "RunEvaluation",
    "RunGenerationEvaluation",
    "RunMetadata",
]
