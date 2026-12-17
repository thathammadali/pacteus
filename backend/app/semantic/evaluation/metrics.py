"""All 14 required semantic evaluation metrics."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
from typing import Any

from app.semantic.evaluation.dataset import EvaluationExample


@dataclass
class PredictedOp:
    capability_id: str
    operation: str
    evidence: str = ""
    grounded: bool = True
    schema_valid: bool = True


@dataclass
class TurnPrediction:
    example_id: str
    predicted_turn_kind: str
    predicted_groups: list[str]
    predicted_decision: str  # PROPOSE | NO_ACTION | CLARIFY
    predicted_ops: list[PredictedOp] = field(default_factory=list)
    duplicate_count: int = 0
    schema_valid: bool = True
    latency_ms: float = 0.0
    llm_calls: int = 0


@dataclass
class EvaluationReport:
    dataset_size: int
    routing_precision: float
    routing_recall: float
    extraction_precision: float
    extraction_recall: float
    operation_accuracy: float
    schema_validity_rate: float
    evidence_grounding_rate: float
    false_positive_proposal_rate: float
    missed_record_rate: float
    memory_pollution_rate: float
    duplicate_proposal_rate: float
    clarification_accuracy: float
    latency_mean_ms: float
    latency_p50_ms: float
    latency_p95_ms: float
    llm_calls_per_turn: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(pct * len(ordered)) - 1))
    return round(ordered[idx], 2)


def compute_evaluation_metrics(
    examples: list[EvaluationExample],
    predictions: list[TurnPrediction],
) -> EvaluationReport:
    """Compute all 14 evaluation metrics over aligned (examples, predictions)."""
    pred_map = {p.example_id: p for p in predictions}
    if not examples:
        return EvaluationReport(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    route_tp = 0
    route_fp = 0
    route_fn = 0

    ext_tp = 0
    ext_fp = 0
    ext_fn = 0
    op_exact_hits = 0
    op_total = 0

    total_predicted_ops = 0
    grounded_ops = 0
    duplicate_ops = 0
    schema_valid_turns = 0

    fp_negative_turns = 0
    negative_turns = 0
    mem_polluted_turns = 0
    disallowed_mem_turns = 0
    clarify_correct = 0
    clarify_total = 0

    latencies: list[float] = []
    total_llm_calls = 0

    for ex in examples:
        pred = pred_map.get(ex.id)
        if pred is None:
            continue

        # Routing sets
        exp_g = set(ex.expected_groups)
        prd_g = set(pred.predicted_groups)
        route_tp += len(exp_g & prd_g)
        route_fp += len(prd_g - exp_g)
        route_fn += len(exp_g - prd_g)

        # Schema & grounding & duplicates
        if pred.schema_valid and all(o.schema_valid for o in pred.predicted_ops):
            schema_valid_turns += 1
        total_predicted_ops += len(pred.predicted_ops)
        grounded_ops += sum(1 for o in pred.predicted_ops if o.grounded)
        duplicate_ops += pred.duplicate_count

        # Capability & operation multiset matching
        exp_pairs = [(o.capability_id, o.operation) for o in ex.expected_operations]
        prd_pairs = [(o.capability_id, o.operation) for o in pred.predicted_ops]

        remaining_prd = list(prd_pairs)
        turn_tp = 0
        for ec, eo in exp_pairs:
            op_total += 1
            if (ec, eo) in remaining_prd:
                remaining_prd.remove((ec, eo))
                turn_tp += 1
                op_exact_hits += 1
            else:
                # Check capability match with wrong operation
                cap_match_idx = next((idx for idx, (pc, _) in enumerate(remaining_prd) if pc == ec), None)
                if cap_match_idx is not None:
                    remaining_prd.pop(cap_match_idx)
                    turn_tp += 1  # capability matched even though operation differed
        ext_tp += turn_tp
        ext_fp += len(remaining_prd)
        ext_fn += max(0, len(exp_pairs) - turn_tp)

        # False positive proposals on NO_ACTION / negative examples
        if not exp_pairs:
            negative_turns += 1
            if prd_pairs:
                fp_negative_turns += 1

        # Memory pollution: predicted memory.add when not allowed / expected
        exp_has_mem = any(o.capability_id == "memory" for o in ex.expected_operations) or ex.allow_memory_fallback
        if not exp_has_mem:
            disallowed_mem_turns += 1
            if any(o.capability_id == "memory" for o in pred.predicted_ops):
                mem_polluted_turns += 1

        # Clarification accuracy (both true CLARIFY and avoiding bogus CLARIFY on clear examples)
        clarify_total += 1
        if (ex.expected_decision == "CLARIFY") == (pred.predicted_decision == "CLARIFY"):
            clarify_correct += 1

        latencies.append(pred.latency_ms)
        total_llm_calls += pred.llm_calls

    n = len(examples)
    return EvaluationReport(
        dataset_size=n,
        routing_precision=round(route_tp / max(1, route_tp + route_fp), 4) if (route_tp + route_fp) else 1.0,
        routing_recall=round(route_tp / max(1, route_tp + route_fn), 4) if (route_tp + route_fn) else 1.0,
        extraction_precision=round(ext_tp / max(1, ext_tp + ext_fp), 4) if (ext_tp + ext_fp) else 1.0,
        extraction_recall=round(ext_tp / max(1, ext_tp + ext_fn), 4) if (ext_tp + ext_fn) else 1.0,
        operation_accuracy=round(op_exact_hits / max(1, op_total), 4) if op_total else 1.0,
        schema_validity_rate=round(schema_valid_turns / max(1, n), 4),
        evidence_grounding_rate=round(grounded_ops / max(1, total_predicted_ops), 4) if total_predicted_ops else 1.0,
        false_positive_proposal_rate=round(fp_negative_turns / max(1, negative_turns), 4) if negative_turns else 0.0,
        missed_record_rate=round(ext_fn / max(1, ext_tp + ext_fn), 4) if (ext_tp + ext_fn) else 0.0,
        memory_pollution_rate=round(mem_polluted_turns / max(1, disallowed_mem_turns), 4) if disallowed_mem_turns else 0.0,
        duplicate_proposal_rate=round(duplicate_ops / max(1, total_predicted_ops), 4) if total_predicted_ops else 0.0,
        clarification_accuracy=round(clarify_correct / max(1, clarify_total), 4),
        latency_mean_ms=round(sum(latencies) / max(1, len(latencies)), 2),
        latency_p50_ms=_percentile(latencies, 0.50),
        latency_p95_ms=_percentile(latencies, 0.95),
        llm_calls_per_turn=round(total_llm_calls / max(1, n), 2),
    )
