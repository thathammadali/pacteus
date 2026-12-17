"""Evidence grounding and auditable entity reference resolution."""
from app.semantic.grounding.entity_resolution import (
    EntityContext,
    build_extraction_entity_context,
    resolve_entity_reference,
)
from app.semantic.grounding.evidence import GroundingResult, verify_evidence_grounding

__all__ = [
    "EntityContext",
    "GroundingResult",
    "build_extraction_entity_context",
    "resolve_entity_reference",
    "verify_evidence_grounding",
]
