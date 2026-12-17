# Pacteus Semantic Extraction Architecture (`docs/architecture/extraction_architecture.md`)

**Core Modules:**
- Stage 1 Router: [backend/app/semantic/router/](file:///run/media/hammadali/work/personal_os/backend/app/semantic/router/service.py)
- Stage 2 Dynamic Extraction & Orchestration: [backend/app/semantic/extraction/](file:///run/media/hammadali/work/personal_os/backend/app/semantic/extraction/orchestrator.py)
- Evidence Grounding & Entity Resolution: [backend/app/semantic/grounding/](file:///run/media/hammadali/work/personal_os/backend/app/semantic/grounding/evidence.py)
- Runtime Integration: [orchestrator.py](file:///run/media/hammadali/work/personal_os/backend/app/agent/runtime/orchestrator.py)

## 1. End-to-End Message Flow (`v2` Pipeline)

```text
User Message
   │
   ▼
Stage 0: Deterministic Pre-Checks
   ├─ fast_pure_close (<= 12 words app close without other intents)
   ├─ _detect_and_apply_agent_preferences (response_length, include_references, clarifying rules)
   ├─ _is_assistant_meta_feedback / is_self_knowledge_query
   ├─ _maybe_withdraw_pending_from_message / _parse_matrix_move_command / _parse_pure_deadline_followup
   ├─ _detect_direct_core_calibration / detect_unsubstantiated_core_claim
   │
   ▼ (skipped only for fast_pure_close or pure meta-feedback)
Stage 1: Lightweight Domain Router (`domain_router`, temp=0.0, minimal context)
   │  Context: current message, pending assistant question, <= 2 recent msgs, <= 6 T#/P# aliases
   │  Outputs: turn_kind, routing_groups[], pending_question_answered, explicit_memory_request, needs_clarification
   │
   ├─► Ordinary conversation OR pure KNOWLEDGE_QUERY -> 0 Stage-2 calls -> Reply Generation (1 semantic LLM call total)
   │
   ▼ (only when write groups or explicit_memory_request are present)
Scoped Entity Context Loader (`build_extraction_entity_context`)
   │  Loads strictly the open tasks/proposals/goals/ongoing/orgs/people/rules needed for `routing_groups`
   │
   ▼
Stage 2: Dynamic Specialized Extraction (`dynamic_extraction`, temp=0.0, 1 LLM call)
   │  Prompt constructed strictly from `CAPABILITY_REGISTRY` entries for `routing_groups` + active boundary rules
   │  Schema: flat strictly-typed `DynamicExtractionOutput` (PROPOSE | NO_ACTION | CLARIFY)
   │
   ▼
Deterministic Validation, Grounding & Memory Eligibility Gate (`validate_and_ground_candidates`)
   ├─ Verify capability belongs to routed groups
   ├─ Verify `validate_operation_authorization` (rejects UI/API-only & unmapped ops)
   ├─ Verify boundary guards (no aspirational core_evidence; no assistant-only constitution rules)
   ├─ Resolve aliases (`P1`, `T1`, `G1`, etc.), dates (`resolve_date_phrase`), money (`parse_money`)
   ├─ Verify `verify_evidence_grounding` (exact quote / normalized match / alias resolved; block invented nouns, amounts, dates, scores, quoted text)
   ├─ Enforce Memory Eligibility Policy (reject `memory.add` when a structured entity covers the fact)
   ├─ Validate slot completeness (`find_missing_slots` + ambiguous deadline/amount detection)
   │
   ▼
Existing Action Registry & Approval Flow
   ├─ `_upsert_or_create_live_proposal` / `_create_proposal` / `deduplicate_turn_proposals`
   └─ Never executes state changes directly without existing permission/approval rules
```

## 2. Semantic Boundaries Enforced

The Capability Registry prompts (`_BOUNDARY_RULES` in [prompt_builder.py](file:///run/media/hammadali/work/personal_os/backend/app/semantic/extraction/prompt_builder.py)) and deterministic validators in [service.py](file:///run/media/hammadali/work/personal_os/backend/app/semantic/extraction/service.py) separate:

1. **User vs Agent:** User work/lifestyle preferences -> `user_profile`/`personality`; assistant style/citation/clarification rules -> `agent_preferences`.
2. **Goals vs Tasks vs Commitments:** Multi-week/month outcomes -> `goals`; concrete immediate actions -> `tasks`; promises to named counterparties -> `commitments`.
3. **Core Evidence vs Goals vs Self-Judgment:** Expressions like *"I want to improve Discipline"* route to `goals` (aspiration) and are rejected by `_ASPIRATIONAL_ONLY_RE` if emitted as `core_evidence`. Broad labels (*"all my cores need attention"*) remain blocked by Stage 0.
4. **Personality vs Isolated Events:** One-off events (*"procrastinated last night"*) never become `personality` traits; multi-month/year recurring patterns do.
5. **Agent Instructions vs Constitution:** Assistant behavior (*"don't recommend Shorts"*) routes to `agent_preferences`; personal self-prohibitions/URL/app blockers route to `constitution_rules`.
6. **Temporal Dimensions (Me / Present / Past / Future):** Knowledge storage dimensions remain unchanged across PostgreSQL + pgvector (`knowledge_index.py`), independent of Stage 1 routing groups.
7. **Structured Records vs Generic Memory:** Generic `memory` is omitted from Stage 2 unless `explicit_memory_request` is set, and even then any `memory.add` overlapping an extracted structured entity (`tasks`, `commitments`, `finance_*`, `user_profile`, `organizations`, etc.) is rejected with `structured_entity_preferred_over_memory`.

## 3. Target Optimizations for Local Qwen 3.5 4B

- Maximum **1 semantic LLM call** for ordinary chat or read-only queries (`route_message` only).
- Maximum **2 semantic LLM calls** for state-changing or multi-intent messages (`route_message` + 1 unified `run_specialized_extraction`).
- Flat `CandidatePayload` schema avoids nested `dict`/`object` recursion so constrained JSON Schema decoding compiles reliably.
- Stage-level latency (`router_ms`, `context_prep_ms`, `extraction_ms`, `validation_ms`, `total_semantic_ms`, `llm_calls`, token counts) is captured via `record_telemetry` and attached to `assistant_msg.metadata_json["semantic_telemetry"]`.
