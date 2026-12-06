"""Command-line inbound adapter for measuring retrieval, and generation, against a fixed dataset."""

from poe2_rag.evaluation.adapters.inbound.cli.eval import (
    DEFAULT_KS,
    EvaluationRunner,
    run,
)
from poe2_rag.evaluation.adapters.inbound.cli.generation import (
    GenerationEvaluationRunner,
    run_generation,
)

__all__ = [
    "DEFAULT_KS",
    "EvaluationRunner",
    "GenerationEvaluationRunner",
    "run",
    "run_generation",
]
