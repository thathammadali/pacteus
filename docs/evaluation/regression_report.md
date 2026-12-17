# Semantic Redesign Regression Report (`docs/evaluation/regression_report.md`)

## 1. Full PostgreSQL + pgvector Suite Run

**Command Executed:**
```bash
/run/media/hammadali/work/personal_os/backend/.venv/bin/pytest /run/media/hammadali/work/personal_os/backend/tests -q
```

**Observed Output (after final edit promoting default `semantic_pipeline_mode = "v2"`):**
- **`143 passed in 12.68s`**
- Failed: `0`
- Skipped: `0`
- Database: Isolated PostgreSQL test database (`personal_os_test` with `pgvector` extension enabled per [conftest.py](file:///run/media/hammadali/work/personal_os/backend/tests/conftest.py))
- Note on test isolation: [conftest.py](file:///run/media/hammadali/work/personal_os/backend/tests/conftest.py) defaults `PERSONAL_OS_SEMANTIC_PIPELINE_MODE=legacy` so the 124 legacy-mocked tests (which hardcode mock JSON payloads for legacy `intent_routing`/`memory_extraction`) run deterministically without rewriting their mock harnesses, while [test_semantic_architecture.py](file:///run/media/hammadali/work/personal_os/backend/tests/test_semantic_architecture.py) verifies the promoted production default (`Settings.model_fields["semantic_pipeline_mode"].default == "v2"`), `v2`, `shadow`, and `legacy` modes explicitly.

## 2. Verified Regression Areas ([test_semantic_architecture.py](file:///run/media/hammadali/work/personal_os/backend/tests/test_semantic_architecture.py) + Existing 124 Tests)

| Area | Verification Evidence | Result |
|---|---|---|
| Capability Registry, Promoted `v2` Default & 1-to-1 Action Parity | `test_capability_registry_parity_and_namespaces` (`34` capabilities, `0` diffs vs `ALLOWED_COMMAND_TYPES`, default `"v2"`) | PASSED |
| Unauthorized / UI-only Op Rejection | 11 parametrized cases in `test_operation_authorization_blocks_ui_only_and_unknown` (`constitution_rules.delete/update`, `focus_sessions.pause`, `goals.add_dependency`, `personality.confirm`, `memory.resolve`, `current_trajectory`, unknown) | PASSED |
| Stage 2 Prompt Isolation | `test_dynamic_prompt_isolation_only_includes_routed_groups` | PASSED |
| Evidence Grounding & Anti-Fabrication | `test_grounding_modes_and_anti_fabrication_rejections` (`exact_quote`, `normalized_match`, blocks fabricated proper nouns, amounts, and quoted utterances) | PASSED |
| Semantic Boundaries, Memory Eligibility & Commitment-vs-Task Dedup | `test_semantic_boundaries_and_memory_deduplication` (blocks aspirational `core_evidence`, assistant-only `constitution_rules`, duplicate `memory.add`, and duplicate `tasks.create` beside `commitments.create`) | PASSED |
| Ordinary Chat & Read-Only Efficiency (`v2`) | `test_v2_ordinary_chat_and_readonly_use_single_semantic_call` (`llm_calls == 1`, zero `Goal` or `MemoryItem` records created) | PASSED |
| Multi-Intent Live Proposal Update, Approval, Core Cascade & Discipline Isolation (`v2`) | `test_v2_multi_intent_live_update_execution_and_core_cascade` (`llm_calls == 2`, `revision_count == 2`, PostgreSQL execution, Honor update leaves Discipline score & strictness unchanged) | PASSED |
| Shadow Mode Zero-Side-Effect & Diagnostics API | `test_shadow_mode_is_read_only_and_legacy_rollback_works` (`semantic_shadow` disagreement + `GET /api/v1/diagnostics/semantic-shadow` HTTP 200) | PASSED |
| Instant Legacy Rollback | `test_shadow_mode_is_read_only_and_legacy_rollback_works` (`semantic_pipeline_mode = "legacy"` runs `0` `domain_router`/`dynamic_extraction` calls) | PASSED |
| Full Dataset & Deterministic Harness | `test_evaluation_dataset_and_deterministic_runner` (`250` unique examples, `26` categories, `33` contrastive pair groups, `5/5` adversarial probes blocked) | PASSED |
| Existing Baseline Suite (Tasks, Matrix, Finance, Goals, Constitution, Daily Chat, Continuity, Collectors, Permissions, Strictness, Exports) | `124` pre-existing tests across all 14 other test files | ALL PASSED |
