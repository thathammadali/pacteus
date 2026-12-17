# Semantic Pipeline Rollout, Shadow Mode & Rollback (`docs/architecture/rollout_and_rollback.md`)

**Configuration:** `semantic_pipeline_mode` in [config.py](file:///run/media/hammadali/work/personal_os/backend/app/config.py) (`PERSONAL_OS_SEMANTIC_PIPELINE_MODE`, promoted default: `"v2"`)  
**Shadow Implementation:** [shadow.py](file:///run/media/hammadali/work/personal_os/backend/app/semantic/shadow.py)  
**Diagnostics Endpoint:** `GET /api/v1/diagnostics/semantic-shadow` in [integrations_diagnostics.py](file:///run/media/hammadali/work/personal_os/backend/app/api/routes/integrations_diagnostics.py)

## 1. Supported Pipeline Modes

| Value | Authoritative Path | Stage 1+2 (`v2`) Behavior | Use Case |
|---|---|---|---|
| `v2` *(promoted default)* | Stage 1 Router + Stage 2 Dynamic Extraction | Materializes grounded candidates through `CommandProposal` registry | Promoted authoritative pipeline after beating `legacy` on all 250-example live metrics |
| `shadow` | Legacy (`intent_routing` + per-domain extractors) | Runs read-only after legacy extraction; zero DB writes or executions | Safe comparison & disagreement telemetry (`GET /api/v1/diagnostics/semantic-shadow`) |
| `legacy` | Legacy pipeline only | Completely disabled (`0` calls) | Instant zero-code rollback |

## 2. Shadow Mode Safety Guarantees

- **Strictly Read-Only:** `run_shadow_evaluation()` invokes `run_semantic_pipeline()` using existing read queries (`EntityContext`) without calling `_create_proposal`, `_upsert_or_create_live_proposal`, or `_execute_proposal_command`, and without applying `agent_preferences.update`.
- **Failure Isolation:** All exceptions inside `run_shadow_evaluation()` are caught and summarized by exception class name in the shadow buffer so shadow checks never fail a user chat turn.
- **Privacy-Safe Diagnostics:** Raw user message strings are never stored in `ShadowComparisonRecord` or telemetry; entries store a 12-char SHA-256 prefix, message character length, routed groups, command type diffs, memory counts prevented, rejection reasons, and stage latencies in a bounded 200-entry ring buffer.

## 3. Promotion Evidence (`shadow` -> `v2`)

Across all **250** reviewed examples executed live on `qwen3.5-4b` (`Q6_K` on RTX 5060 Ti 16GB) in [benchmark_report.md](file:///run/media/hammadali/work/personal_os/docs/evaluation/benchmark_report.md):
- Extraction precision improved from `0.3279` -> `0.8023` (`+47.44%`)
- Extraction recall improved from `0.6269` -> `0.7150` (`+8.81%`)
- False-positive proposal rate dropped from `0.5325` -> `0.1558` (`-37.67%`)
- Memory pollution dropped from `0.0588` -> `0.0000`
- LLM calls per turn dropped from `2.60` -> `1.59` (`-1.01`)
- Median latency (`p50`) dropped from `2791.25 ms` -> `1716.44 ms` (`-1074.81 ms`)

## 4. Inspecting Shadow Diagnostics & Instant Rollback

Inspect diagnostics at any time:
```bash
curl -s http://127.0.0.1:18420/api/v1/diagnostics/semantic-shadow | jq
```

To roll back immediately to `legacy` (or switch back to `shadow`) without code edits or DB changes:
```bash
PERSONAL_OS_SEMANTIC_PIPELINE_MODE=legacy systemctl --user restart personal-os-backend.service
```
(In [conftest.py](file:///run/media/hammadali/work/personal_os/backend/tests/conftest.py), legacy mock-provider unit tests pin `PERSONAL_OS_SEMANTIC_PIPELINE_MODE=legacy` while [test_semantic_architecture.py](file:///run/media/hammadali/work/personal_os/backend/tests/test_semantic_architecture.py) explicitly verifies `v2`, `shadow`, and `legacy` modes.)
