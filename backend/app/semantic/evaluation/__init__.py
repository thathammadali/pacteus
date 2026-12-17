"""Evaluation dataset, metrics engine, and benchmark runner for Pacteus Semantic Layer."""
from __future__ import annotations

from app.semantic.evaluation.dataset import EvaluationExample, load_evaluation_dataset, validate_dataset_integrity
from app.semantic.evaluation.metrics import EvaluationReport, TurnPrediction, compute_evaluation_metrics

__all__ = [
    "EvaluationExample",
    "EvaluationReport",
    "TurnPrediction",
    "compute_evaluation_metrics",
    "load_evaluation_dataset",
    "validate_dataset_integrity",
]
