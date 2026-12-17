"""Typed models and enums for the Pacteus Central Capability Registry."""
from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class Namespace(str, Enum):
    ME = "ME"
    PRESENT = "PRESENT"
    PAST = "PAST"
    FUTURE = "FUTURE"
    SYSTEM = "SYSTEM"
    AGENT = "AGENT"


class RoutingGroup(str, Enum):
    """Domain routing groups exposed to Stage 1 Domain Router (never includes generic MEMORY fallback)."""

    SELF = "SELF"
    AGENT = "AGENT"
    PRESENT = "PRESENT"
    PAST = "PAST"
    FUTURE = "FUTURE"
    FINANCE = "FINANCE"
    RELATIONSHIPS = "RELATIONSHIPS"
    CORES = "CORES"
    RULES = "RULES"
    OPPORTUNITIES = "OPPORTUNITIES"
    SYSTEM = "SYSTEM"
    KNOWLEDGE_QUERY = "KNOWLEDGE_QUERY"


class ApprovalPolicy(str, Enum):
    REQUIRED = "required"
    DETERMINISTIC = "deterministic"
    UNSUPPORTED = "unsupported"


class ImplementationStatus(str, Enum):
    IMPLEMENTED = "implemented"
    PARTIAL = "partial"
    UI_API_ONLY = "ui_api_only"
    PLANNED = "planned"
    UNAVAILABLE = "unavailable"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ActionMapping(BaseModel):
    model_config = ConfigDict(frozen=True)

    operation: str
    command_type: str | None = None
    required_fields: tuple[str, ...] = ()
    approval_policy: ApprovalPolicy = ApprovalPolicy.REQUIRED
    chat_enabled: bool = True
    description: str = ""


class CapabilityDefinition(BaseModel):
    model_config = ConfigDict(frozen=True)

    capability_id: str
    namespace: Namespace
    routing_group: RoutingGroup | None = None
    entity_type: str
    description: str
    semantic_examples: tuple[str, ...] = ()
    negative_examples: tuple[str, ...] = ()
    supported_operations: tuple[str, ...] = ()
    read_capability: bool = True
    write_capability: bool = False
    chat_support: bool = False
    extractor_id: str | None = None
    output_schema: str | None = None
    required_fields: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    approval_policy: ApprovalPolicy = ApprovalPolicy.REQUIRED
    context_requirements: tuple[str, ...] = ()
    risk_level: RiskLevel = RiskLevel.LOW
    implementation_status: ImplementationStatus = ImplementationStatus.IMPLEMENTED
    action_mappings: dict[str, ActionMapping] = Field(default_factory=dict)
