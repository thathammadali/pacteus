"""Reviewed semantic classification & extraction evaluation dataset loader and integrity checks."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any

from app.semantic.registry.definitions import CAPABILITY_REGISTRY
from app.semantic.registry.models import RoutingGroup

DATASET_PATH = Path(__file__).resolve().parent / "dataset.json"

REQUIRED_CATEGORIES: frozenset[str] = frozenset(
    {
        "single_intent",
        "multi_intent",
        "ambiguous",
        "no_action_ordinary",
        "quoted_statement",
        "hypothetical",
        "negation",
        "user_vs_agent_pref",
        "agent_vs_constitution",
        "personality_vs_event",
        "goal_vs_task_vs_aspiration",
        "commitment_vs_intention",
        "event_vs_core_evidence",
        "core_calibration",
        "historical_achievement",
        "explicit_memory_request",
        "structured_vs_memory",
        "transaction_vs_financial_goal",
        "people_and_orgs",
        "opportunity_decision",
        "pending_question_response",
        "meta_feedback_correction",
        "pending_proposal_update_withdrawal",
        "app_control",
        "read_only_query",
        "planning_request",
    }
)


@dataclass(frozen=True)
class ExpectedOp:
    capability_id: str
    operation: str


@dataclass(frozen=True)
class EvaluationExample:
    id: str
    category: str
    contrastive_group: str | None
    message: str
    context: dict[str, Any] = field(default_factory=dict)
    expected_turn_kind: str = "conversation"
    expected_groups: list[str] = field(default_factory=list)
    expected_decision: str = "NO_ACTION"  # PROPOSE | NO_ACTION | CLARIFY
    expected_operations: list[ExpectedOp] = field(default_factory=list)
    allow_memory_fallback: bool = False
    notes: str = ""


def load_evaluation_dataset(path: Path | None = None) -> list[EvaluationExample]:
    target = path or DATASET_PATH
    raw = json.loads(target.read_text(encoding="utf-8"))
    examples: list[EvaluationExample] = []
    for row in raw:
        ops = [
            ExpectedOp(capability_id=o["capability_id"], operation=o["operation"])
            for o in row.get("expected_operations", [])
        ]
        examples.append(
            EvaluationExample(
                id=row["id"],
                category=row["category"],
                contrastive_group=row.get("contrastive_group"),
                message=row["message"],
                context=dict(row.get("context") or {}),
                expected_turn_kind=row["expected_turn_kind"],
                expected_groups=list(row.get("expected_groups") or []),
                expected_decision=row["expected_decision"],
                expected_operations=ops,
                allow_memory_fallback=bool(row.get("allow_memory_fallback", False)),
                notes=row.get("notes", ""),
            )
        )
    return examples


def validate_dataset_integrity(examples: list[EvaluationExample]) -> dict[str, Any]:
    """Verify minimum count (>=200), message uniqueness, valid categories/groups/operations."""
    errors: list[str] = []
    seen_ids: set[str] = set()
    seen_msgs: set[str] = set()
    categories_seen: set[str] = set()
    contrastive_groups: dict[str, int] = {}
    valid_groups = {g.value for g in RoutingGroup}

    for ex in examples:
        if ex.id in seen_ids:
            errors.append(f"Duplicate id: {ex.id}")
        seen_ids.add(ex.id)

        norm_msg = " ".join(ex.message.lower().split())
        if norm_msg in seen_msgs:
            errors.append(f"Duplicate message in {ex.id}: {ex.message!r}")
        seen_msgs.add(norm_msg)

        categories_seen.add(ex.category)
        if ex.contrastive_group:
            contrastive_groups[ex.contrastive_group] = contrastive_groups.get(ex.contrastive_group, 0) + 1

        for g in ex.expected_groups:
            if g not in valid_groups:
                errors.append(f"{ex.id}: invalid routing group {g!r}")

        for op in ex.expected_operations:
            cap = CAPABILITY_REGISTRY.get(op.capability_id)
            if cap is None:
                errors.append(f"{ex.id}: unknown capability_id {op.capability_id!r}")
            elif op.operation not in cap.supported_operations:
                errors.append(f"{ex.id}: unsupported operation {op.capability_id}.{op.operation}")

    missing_categories = sorted(REQUIRED_CATEGORIES - categories_seen)
    if missing_categories:
        errors.append(f"Missing required categories: {missing_categories}")
    if len(examples) < 200:
        errors.append(f"Dataset has {len(examples)} examples (< 200 required)")

    return {
        "valid": len(errors) == 0,
        "count": len(examples),
        "unique_messages": len(seen_msgs),
        "category_count": len(categories_seen),
        "contrastive_pair_groups": sum(1 for c in contrastive_groups.values() if c >= 2),
        "missing_categories": missing_categories,
        "errors": errors,
    }
