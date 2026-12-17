# Pacteus Capability Registry (`docs/architecture/capability_registry.md`)

**Authoritative Source:** [definitions.py](file:///run/media/hammadali/work/personal_os/backend/app/semantic/registry/definitions.py), [models.py](file:///run/media/hammadali/work/personal_os/backend/app/semantic/registry/models.py), [validation.py](file:///run/media/hammadali/work/personal_os/backend/app/semantic/registry/validation.py)

## 1. Design Principle

Instead of duplicating supported actions, subtypes, required slots, and routing labels independently across classifier prompts, extractor schemas, and execution branches, `CAPABILITY_REGISTRY` acts as the single authoritative definition of what the Pacteus backend supports.

Every entry in `CAPABILITY_REGISTRY` is an immutable `CapabilityDefinition` dataclass typed with strict Python enums:

- `Namespace`: `ME`, `AGENT`, `PRESENT`, `PAST`, `FUTURE`, `SYSTEM`
- `RoutingGroup`: `SELF`, `AGENT`, `PRESENT`, `PAST`, `FUTURE`, `FINANCE`, `RELATIONSHIPS`, `CORES`, `RULES`, `OPPORTUNITIES`, `SYSTEM`, `KNOWLEDGE_QUERY` (note: `memory` sets `routing_group=None` so it is never a fallback routing group)
- `ApprovalPolicy`: `REQUIRED`, `DETERMINISTIC`, `UNSUPPORTED`
- `ImplementationStatus`: `IMPLEMENTED`, `PARTIAL`, `UI_API_ONLY`, `PLANNED`, `UNAVAILABLE`
- `RiskLevel`: `LOW`, `MEDIUM`, `HIGH`, `CRITICAL`

Each chat-writable operation maps via `ActionMapping` to:

- `operation`: canonical semantic operation identifier (e.g., `"create"`, `"update"`, `"add_milestone"`, `"close_app"`)
- `command_type`: exact `action_registry.ALLOWED_COMMAND_TYPES` key (or `"agent_preferences.update"` for deterministic preference persistence)
- `required_fields`: tuple of required semantic fields
- `approval_policy`: operation-level policy
- `chat_enabled`: boolean flag distinguishing chat-supported vs UI/API-only operations
- `description`: concise operation contract injected into Stage 2 dynamic prompts

## 2. How the Registry Drives the Pipeline

1. **Stage 1 Routing & Prompt Filtering:** `get_capabilities_for_groups(groups, include_memory=..., write_only=True)` returns only capabilities belonging to the Stage 1 router's selected `RoutingGroup`s (`memory` is included only when `explicit_memory_request` or explicit memory policy allows).
2. **Stage 2 Dynamic Extraction Prompt Builder:** [prompt_builder.py](file:///run/media/hammadali/work/personal_os/backend/app/semantic/extraction/prompt_builder.py) serializes only the active subset's `description`, `chat_enabled` operations, `required_fields`, positive examples, and negative examples. Unselected domains are excluded from the prompt.
3. **Independent Operation Authorization:** `validate_operation_authorization(capability_id, operation)` rejects any candidate whose `capability_id` is unknown, lacks `chat_support`, lacks `write_capability`, uses a `chat_enabled=False` operation, or maps to a command absent from `ALLOWED_COMMAND_TYPES`.
4. **Action Registry Parity Check:** `verify_registry_action_parity()` enforces 1-to-1 parity between all 33 command types in [action_registry.py](file:///run/media/hammadali/work/personal_os/backend/app/agent/runtime/action_registry.py) and chat-enabled `CAPABILITY_REGISTRY` mappings.
5. **Diagnostics & Implementation Reporting:** `get_status_report()` exposes total capabilities, status breakdown, and chat-supported count at `GET /api/v1/diagnostics/semantic-shadow`.

## 3. UI/API-Only & Unsupported Operations Explicitly Blocked in Chat

Even when backend routes or UI workflows exist, the registry blocks conversational LLM execution for:

- `constitution_rules`: `update`, `toggle`, `delete` (`chat_enabled=False`, mapped command `None`)
- `personality`: `confirm` (`chat_enabled=False`, mapped command `None`)
- `memory`: `resolve` (`chat_enabled=False`, mapped command `None`)
- `focus_sessions`: `pause`, `resume` (`chat_enabled=False`, mapped command `None`)
- `goals`: `add_dependency` (`chat_enabled=False`, mapped command `None`)
- `discipline_strictness`, `chats_workspaces`, `calendar`, `activity_history`, `core_history`, `current_trajectory`, `predictions_scenarios`, `interventions`, `onboarding_import`, `settings_permissions_logs`: `chat_support=False` (read-only/UI/API/planned modules)

## 4. Adding a Future Capability

1. Implement the domain service and (if approval-backed) add the command handler to `ACTION_REGISTRY` and `_execute_proposal_command`.
2. Register one `CapabilityDefinition` entry in `CAPABILITY_REGISTRY` inside [definitions.py](file:///run/media/hammadali/work/personal_os/backend/app/semantic/registry/definitions.py).
3. Add deterministic argument normalization in `_build_command_args` inside [service.py](file:///run/media/hammadali/work/personal_os/backend/app/semantic/extraction/service.py).
4. Run `verify_registry_action_parity()` and add evaluation examples + pytest cases.
