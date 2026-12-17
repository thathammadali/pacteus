"""Dynamic Stage 2 extraction prompt builder driven strictly by CAPABILITY_REGISTRY."""
from __future__ import annotations

from typing import Any

from app.semantic.registry.definitions import get_capabilities_for_groups
from app.semantic.registry.models import CapabilityDefinition, RoutingGroup


_CAPABILITY_PAYLOAD_HINTS: dict[str, str] = {
    "user_profile": "user_name, age, education, occupation, background, interests[], personal_values[], timezone, default_currency",
    "agent_preferences": "response_length ('short'|'balanced'|'detailed'), include_references (bool), tone, custom_rules[]",
    "personality": "content (enduring multi-year trait/preference string), kind='user_confirmed'",
    "memory": "statement, category, memory_basis='user_stated', target_ref (for update)",
    "constitution_rules": "title, description, rule_type ('explicit_prohibition'|'explicit_limit'|'value_principle'), applications[], content_patterns[], trigger_mode, grace_minutes, severity, allow_close, exceptions[]",
    "core_evidence": "summary (concrete event), links: [{core, signal ('positive'|'negative'), impact_scale}]",
    "core_calibration": "core_slug, target_score (-100..100 float), reason",
    "people": "name (another person, never 'User'), role_or_relation, organization_name, description",
    "organizations": "name, org_type, role (USER's own role in the organization)",
    "finance_transactions": "tx_type ('expense'|'income'), amount_text (exact money string e.g. '3,200 PKR'), currency, category, description",
    "finance_goals": "title, amount_text (exact target money string), currency, target_phrase",
    "tasks": "title, description, due_phrase, quadrant, subtasks[], target_ref ('T1'/'P1' for update/complete/cancel)",
    "reminders": "title, description (optional context note), remind_at_phrase (exact time/date phrase e.g. '21:00', 'in 30 minutes', 'tomorrow at 1 PM'), severity ('low'|'medium'|'high'), target_ref ('R1'/'P1' for update/cancel)",
    "commitments": "title, counterparty (person promised), organization_name, due_phrase, target_ref (for renegotiate)",
    "eisenhower_matrix": "target_ref ('T1'/'P1'), title, quadrant ('do_now'|'schedule'|'delegate'|'eliminate')",
    "focus_sessions": "label (for start); empty payload for end",
    "ongoing_items": "name, category, description (for upsert); target_ref, name, outcome ('completed'|'cancelled'|'abandoned'|'concluded') (for conclude)",
    "opportunities": "title, description, category, fit_assessment, blockers[] (for create); target_ref, title, decision ('pursue'|'dismiss'|'undecided') (for decide)",
    "moral_history": "title, description, polarity ('positive'|'negative'), impact_scale, reflection",
    "decision_journal": "title, context, reasoning, alternatives[], expected_outcome (for add); target_ref, title, actual_outcome, lessons_learned (for record_outcome)",
    "hall_of_fame_shame": "kind ('fame'|'shame'), title, description, lesson",
    "goals": "title, description, kind ('goal'|'aspiration'|'learning_track'), target_phrase, milestones[], target_ref, status ('active'|'paused'|'completed'|'abandoned')",
    "os_app_control": "target (app name e.g. 'Firefox', 'Discord', 'Steam')",
}


_BOUNDARY_RULES: dict[RoutingGroup, tuple[str, ...]] = {
    RoutingGroup.SELF: (
        "USER vs AGENT: 'user_profile'/'personality' describe the USER's life, education, occupation, values, or multi-year traits — NEVER assistant response rules.",
        "PERSONALITY vs ISOLATED EVENTS: One-off events ('I procrastinated yesterday') are NOT personality; multi-year patterns are.",
    ),
    RoutingGroup.AGENT: (
        "AGENT PREFERENCES: Assistant formatting, tone, citation, recommendation limits ('don't recommend X'), or length instructions -> capability_id='agent_preferences', operation='update'.",
    ),
    RoutingGroup.PRESENT: (
        "GOALS vs TASKS vs REMINDERS vs COMMITMENTS: Time-triggered alerts/pings/transitions ('remind me at 21:00', 'remind me in 30m', 'check in after chess at 9pm') -> `reminders` (NOT `tasks`); concrete deliverables/work -> `tasks`; promises made TO/WITH someone else -> `commitments`; ongoing multi-week initiatives/courses -> `ongoing_items`.",
        "CONTEXT UPDATES & FOLLOW-UPS: When `context.entities.pending_proposals` (`P1`), `open_tasks` (`T1`), or `scheduled_reminders` (`R1`) exist and the user gives a deadline, time change, subtasks, quadrant, cancellation, or completion, emit `update`/`complete`/`cancel` with `target_ref`.",
        "MULTI-ITEM LISTS: When the user lists multiple ongoing projects, client works, tasks, or items (numbered/bulleted or referenced from recent messages), emit ONE separate candidate per individual item using each project's specific name and description — NEVER collapse them into a single generic label like 'Ongoing Work'.",
    ),
    RoutingGroup.PAST: (
        "PAST vs PRESENT/FUTURE: Record Hall of Fame/Shame (`hall_of_fame_shame`) only when explicit achievements/failures with lessons are shared; use `decision_journal` for tradeoffs/outcomes and `moral_history` for explicit moral choices.",
    ),
    RoutingGroup.FUTURE: (
        "GOALS vs TASKS vs CORES: Multi-week/month outcomes or aspirations ('build portfolio in 6 months', 'improve Discipline') -> `goals`, NOT `tasks` and NOT `core_evidence`.",
    ),
    RoutingGroup.CORES: (
        "CORE EVIDENCE: Extract `core_evidence` (`record_evidence`) ONLY for concrete behavioral acts/health metrics ('sat down for 90 min math prep', 'procrastinated 3 hours yesterday'), NEVER for wishes ('I want to improve Discipline') or broad self-labels ('I am undisciplined').",
        "CORE CALIBRATION: Only `core_calibration` (`calibrate`) when user explicitly requests setting a Core to a number.",
    ),
    RoutingGroup.RULES: (
        "RULES vs AGENT: Personal self-prohibitions/limits/app-URL blockers -> `constitution_rules` (`propose_rule`); assistant suggestion rules -> `agent_preferences` (`update`).",
    ),
    RoutingGroup.FINANCE: (
        "FINANCE: Spent/earned money -> `finance_transactions` (`record`); savings/income targets -> `finance_goals` (`create`). If amount or tx_type is genuinely missing/ambiguous (e.g. 'spent some money', 'Transfer 10k to Sara'), emit the candidate with `disposition: 'CLARIFY'` and a specific `clarification_question`.",
    ),
    RoutingGroup.RELATIONSHIPS: (
        "RELATIONSHIPS: Extract named other people (`people` `upsert`, NEVER 'User'/'me') and organizations/societies with user's role (`organizations` `upsert`).",
    ),
    RoutingGroup.OPPORTUNITIES: (
        "OPPORTUNITIES: External roles, fellowships, talks, internships -> `opportunities` (`create` or `decide`).",
    ),
    RoutingGroup.SYSTEM: (
        "SYSTEM: Explicit command to close/quit an app -> `os_app_control` (`close_app`) with `payload.target`.",
    ),
}


def _summarize_capability(cap: CapabilityDefinition) -> dict[str, Any]:
    chat_ops = [
        {
            "operation": op,
            "required_fields": list(m.required_fields),
            "description": m.description,
        }
        for op, m in cap.action_mappings.items()
        if m.chat_enabled and op in cap.supported_operations
    ]
    return {
        "capability_id": cap.capability_id,
        "namespace": cap.namespace.value,
        "entity_type": cap.entity_type,
        "description": cap.description,
        "payload_keys": _CAPABILITY_PAYLOAD_HINTS.get(cap.capability_id, "title, description"),
        "operations": chat_ops,
        "positive_examples": list(cap.semantic_examples[:2]),
        "negative_examples": list(cap.negative_examples[:2]),
    }


def build_extraction_prompt_context(
    selected_groups: set[RoutingGroup],
    *,
    include_memory: bool = False,
) -> dict[str, Any]:
    """Return registry-backed definitions and boundary notes strictly for `selected_groups`."""
    caps = get_capabilities_for_groups(selected_groups, include_memory=include_memory, write_only=True)
    cap_specs = [_summarize_capability(c) for c in caps]

    notes: list[str] = []
    for g in sorted(selected_groups, key=lambda x: x.value):
        for note in _BOUNDARY_RULES.get(g, ()):
            if note not in notes:
                notes.append(note)

    if include_memory:
        notes.append(
            "MEMORY ELIGIBILITY POLICY: Prefer structured entities (user_profile, tasks, commitments, goals, "
            "finance_transactions, people, organizations, agent_preferences, constitution_rules) FIRST. "
            "Only emit `memory` when NO listed structured capability fits the durable fact."
        )

    return {
        "allowed_capabilities": cap_specs,
        "boundary_rules": notes,
    }


def build_extraction_system_prompt(
    selected_groups: set[RoutingGroup],
    *,
    include_memory: bool = False,
) -> str:
    """Construct concise Stage 2 system prompt strictly scoped to selected registry groups."""
    ctx = build_extraction_prompt_context(selected_groups, include_memory=include_memory)
    cap_lines: list[str] = []
    for c in ctx["allowed_capabilities"]:
        ops_str = ", ".join(
            f"{op['operation']}(req={op['required_fields']})"
            for op in c["operations"]
        )
        ex_pos = " | ".join(c["positive_examples"])
        line = (
            f"- capability_id=\"{c['capability_id']}\" (namespace={c['namespace']}): {c['description']}\n"
            f"  Allowed operations: {ops_str}\n"
            f"  Payload fields: {c['payload_keys']}"
        )
        if ex_pos:
            line += f"\n  Examples: {ex_pos}"
        cap_lines.append(line)

    boundaries = "\n".join(f"- {r}" for r in ctx["boundary_rules"])
    caps_block = "\n".join(cap_lines) if cap_lines else "- (none)"

    return (
        "You are Stage 2 Dynamic Extraction for Pacteus.\n"
        "Extract EVERY genuine state-changing action clearly expressed in `input.message` (or updating an open item in `context`) using ONLY the Allowed Capabilities below.\n\n"
        "RULES:\n"
        "1. Populate `candidates` with one object per real item (`decision: 'PROPOSE'`). Do NOT return `NO_ACTION` when the message clearly states a task, promise, expense, goal, profile fact, person/org role, core evidence/calibration, rule, opportunity, or agent preference.\n"
        "2. Return `decision: 'NO_ACTION', candidates: []` ONLY for greetings, small talk, third-party quoted speech ('My friend texted: \"...\"', 'He wrote: \"...\"'), hypotheticals ('what if...'), explicit negations ('don't / didn't'), casual lifestyle remarks ('eating more fruit recently'), or read-only questions.\n"
        "3. Return `decision: 'CLARIFY'` (either top-level or candidate `disposition: 'CLARIFY'`) with a concise `clarification_question` when the user clearly requests/reports an action but critical details are missing or ambiguous (e.g. missing task title, missing money amount, ambiguous transfer type, ambiguous 'soon' deadline).\n"
        "4. `capability_id` MUST be the exact bare identifier from `capability_id=\"...\"` (e.g. `tasks`, NEVER `tasks.create` and NEVER `tasks [PRESENT]`). Put the verb in `operation`.\n"
        "5. Every candidate MUST include `evidence`: an exact short quote from `input.message` (or the prior user/assistant turn when answering a question).\n"
        "6. NEVER invent dates, times, monetary amounts, scores, or proper names absent from `input.message` or `context`.\n"
        "7. Inside each candidate's `payload`, set ONLY the relevant fields listed under `Payload fields` for that capability (leave unrelated fields null/omitted).\n\n"
        "Output format example (multi-intent / follow-up):\n"
        '{"decision":"PROPOSE","clarification_question":null,"candidates":[{"capability_id":"<cap>","operation":"<op>","evidence":"<exact substring from message>","disposition":"PROPOSE","clarification_question":null,"payload":{"title":"...","due_phrase":"tomorrow"}}]}\n\n'
        f"ALLOWED CAPABILITIES FOR THIS TURN:\n{caps_block}\n\n"
        + (f"SEMANTIC BOUNDARY RULES:\n{boundaries}\n" if boundaries else "")
    )
