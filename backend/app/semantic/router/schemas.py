"""Compact typed schema for Stage 1 Lightweight Domain Router."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

TurnKind = Literal["conversation", "read_only_query", "state_change", "control", "mixed"]

RoutingGroupLiteral = Literal[
    "SELF",
    "AGENT",
    "PRESENT",
    "PAST",
    "FUTURE",
    "FINANCE",
    "RELATIONSHIPS",
    "CORES",
    "RULES",
    "OPPORTUNITIES",
    "SYSTEM",
    "KNOWLEDGE_QUERY",
]


class DomainRouterOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turn_kind: TurnKind
    routing_groups: list[RoutingGroupLiteral] = Field(default_factory=list)
    pending_question_answered: bool = False
    explicit_memory_request: bool = False
    needs_clarification: bool = False
