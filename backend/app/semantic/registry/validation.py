"""Registry-driven authorization, payload field validation, and parity checks."""
from __future__ import annotations

from typing import Any

from app.agent.runtime.action_registry import ALLOWED_COMMAND_TYPES
from app.semantic.registry.definitions import CAPABILITY_REGISTRY, get_capability


NON_PROPOSAL_DETERMINISTIC_COMMANDS: frozenset[str] = frozenset({"agent_preferences.update"})


def validate_operation_authorization(
    capability_id: str,
    operation: str,
) -> tuple[bool, str | None, str | None]:
    """
    Independently verify that a proposed (capability_id, operation) pair exists,
    is enabled for conversational extraction, and maps to an allowlisted command.
    Returns (allowed, command_type, rejection_reason).
    """
    cap = get_capability(capability_id)
    if cap is None:
        return False, None, f"unknown_capability:{capability_id}"
    if not cap.chat_support:
        return False, None, f"chat_unsupported_capability:{capability_id}"
    if not cap.write_capability:
        return False, None, f"read_only_capability:{capability_id}"
    mapping = cap.action_mappings.get(operation)
    if mapping is None or not mapping.chat_enabled:
        return False, None, f"unsupported_operation:{capability_id}.{operation}"
    cmd = mapping.command_type
    if not cmd:
        return False, None, f"unmapped_command:{capability_id}.{operation}"
    if cmd not in ALLOWED_COMMAND_TYPES and cmd not in NON_PROPOSAL_DETERMINISTIC_COMMANDS:
        return False, None, f"command_not_in_action_registry:{cmd}"
    return True, cmd, None


def validate_candidate_fields(
    capability_id: str,
    operation: str,
    payload: dict[str, Any],
) -> list[str]:
    """Check required semantic fields for a validated (capability_id, operation)."""
    cap = get_capability(capability_id)
    if cap is None:
        return ["capability_id"]
    mapping = cap.action_mappings.get(operation)
    req = mapping.required_fields if mapping is not None else cap.required_fields.get(operation, ())
    missing: list[str] = []
    for field_name in req:
        val = payload.get(field_name)
        if field_name in ("amount_minor", "target_amount_minor"):
            # Accept non-empty amount_text during extraction validation (parsed deterministically into minor units).
            amt_txt = payload.get("amount_text")
            has_minor = isinstance(val, int) and val > 0
            has_txt = isinstance(amt_txt, str) and bool(amt_txt.strip())
            if not (has_minor or has_txt):
                missing.append(field_name)
        elif field_name == "target_score":
            if not isinstance(val, (int, float)) or isinstance(val, bool) or val < -100.0 or val > 100.0:
                missing.append(field_name)
        elif field_name == "tx_type":
            if not val or str(val) not in {"income", "expense"}:
                missing.append(field_name)
        elif field_name == "links":
            if not isinstance(val, list) or len(val) == 0:
                missing.append(field_name)
        elif field_name == "updates":
            has_profile_vals = any(
                payload.get(k) not in (None, "", [])
                for k in ("name", "age", "education", "occupation", "background", "interests", "personal_values", "timezone", "default_currency")
            )
            if not (isinstance(val, dict) and len(val) > 0) and not has_profile_vals:
                missing.append(field_name)
        elif field_name == "target_ref":
            has_ref = bool(val and str(val).strip()) or bool(payload.get("title") and str(payload["title"]).strip())
            if not has_ref:
                missing.append(field_name)
        elif not val or (isinstance(val, str) and not val.strip()):
            missing.append(field_name)
    return missing


def verify_registry_action_parity() -> dict[str, set[str]]:
    """
    Verify 1-to-1 parity between CAPABILITY_REGISTRY chat-enabled mappings
    and action_registry.ALLOWED_COMMAND_TYPES.
    """
    mapped_cmds: set[str] = set()
    for cap in CAPABILITY_REGISTRY.values():
        if not cap.chat_support or not cap.write_capability:
            continue
        for mapping in cap.action_mappings.values():
            if mapping.chat_enabled and mapping.command_type:
                if mapping.command_type not in NON_PROPOSAL_DETERMINISTIC_COMMANDS:
                    mapped_cmds.add(mapping.command_type)

    missing_from_registry = set(ALLOWED_COMMAND_TYPES) - mapped_cmds
    extra_in_registry = mapped_cmds - set(ALLOWED_COMMAND_TYPES)
    return {
        "missing_from_registry": missing_from_registry,
        "extra_in_registry": extra_in_registry,
    }
