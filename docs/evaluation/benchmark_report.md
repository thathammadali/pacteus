# Semantic Evaluation & Live Qwen 3.5 4B Benchmark Report (`docs/evaluation/benchmark_report.md`)

**Evaluation Runner:** [runner.py](file:///run/media/hammadali/work/personal_os/backend/app/semantic/evaluation/runner.py)  
**Metrics Engine:** [metrics.py](file:///run/media/hammadali/work/personal_os/backend/app/semantic/evaluation/metrics.py)  
**Dataset:** [dataset.json](file:///run/media/hammadali/work/personal_os/backend/app/semantic/evaluation/dataset.json) (`250` unique examples, `26` categories, `33` contrastive pair groups)  
**Raw Observed JSON Output:** [benchmark_results_qwen35_4b.json](file:///run/media/hammadali/work/personal_os/docs/evaluation/benchmark_results_qwen35_4b.json)

## 1. Live Model & Hardware Configuration

- **Status:** **COMPLETED** (`250 / 250` examples evaluated on BOTH `legacy` and `v2` under identical isolated PostgreSQL conditions + `20` stratified end-to-end turns with live `complete_text` reply generation)
- **Model Identifier:** `qwen3.5-4b` (`unsloth/Qwen3.5-4B-GGUF/Qwen3.5-4B-Q6_K.gguf`, `4.86 GB` / `Q6_K`, `maxContextLength=262144`)
- **Embedding Model Loaded:** `text-embedding-nomic-embed-text-v1.5` (`nomic-ai/nomic-embed-text-v1.5-GGUF/nomic-embed-text-v1.5.Q4_K_M.gguf`)
- **GPU:** `NVIDIA GeForce RTX 5060 Ti, 16311 MiB` (`15305 MiB` used during generation)
- **Inference Server & Structured Output:** LM Studio (`http://localhost:1234/v1`), `PydanticAIProvider` with `NativeOutput` JSON Schema decoding at `temperature=0.0` (`llm_reasoning_mode="hybrid"`)

## 2. Old (`legacy`) vs New (`v2`) Full 250-Example Live Benchmark Results

Command executed against isolated `personal_os_test` PostgreSQL DB:
```bash
/run/media/hammadali/work/personal_os/backend/.venv/bin/python -m app.semantic.evaluation.runner \
  --mode live --compare-legacy --e2e-limit 20 \
  --out /run/media/hammadali/work/personal_os/docs/evaluation/benchmark_results_qwen35_4b.json
```

| Metric | Old (`legacy`) | New (`v2`) | Delta (`v2 - legacy`) |
|---|---:|---:|---:|
| Dataset size | `250` | `250` | `0` |
| **Routing precision** | `0.5764` | **`0.8757`** | **`+0.2993`** |
| **Routing recall** | `0.5946` | **`0.7297`** | **`+0.1351`** |
| **Extraction precision** | `0.3279` | **`0.8023`** | **`+0.4744`** |
| **Extraction recall** | `0.6269` | **`0.7150`** | **`+0.0881`** |
| **Operation accuracy** | `0.6114` | **`0.7150`** | **`+0.1036`** |
| Schema validity rate | `1.0` | `1.0` | `0.0` |
| Evidence grounding rate | `1.0` | `1.0` | `0.0` |
| **False-positive proposal rate** | `0.5325` | **`0.1558`** | **`-0.3767`** |
| **Missed-record rate** | `0.3731` | **`0.2850`** | **`-0.0881`** |
| **Memory pollution rate** | `0.0588` | **`0.0000`** | **`-0.0588`** |
| Duplicate proposal rate | `0.0027` | `0.0116` | `+0.0089` |
| **Clarification accuracy** | `0.8520` | **`0.8920`** | **`+0.0400`** |
| Total turn mismatches (`/250`) | `168` | **`70`** | **`-98`** |
| **LLM calls per turn** | `2.60` | **`1.59`** | **`-1.01`** |
| Total input / output tokens (`250` turns) | `348,151` / `56,427` | `422,165` / `44,003` | `+74,014` in / `-12,424` out |

## 3. Observed Stage & End-to-End Latencies (Live `qwen3.5-4b` on RTX 5060 Ti)

- **`legacy` 250-turn semantic latency (without prose reply):** mean `3775.76 ms`, p50 `2791.25 ms`, p95 `5821.88 ms`.
- **`v2` 250-turn semantic latency (without prose reply):** mean `3474.09 ms` (`-301.67 ms`), p50 **`1716.44 ms`** (`-1074.81 ms`), p95 `19017.12 ms` *(note: p95 reflects `planning_request` turns correctly triggering `next_action_recommendation` in thinking mode)*.
- **`v2` Per-Stage Means:**
  - `router_mean`: **`541.80 ms`**
  - `context_prep_mean`: **`1.80 ms`**
  - `extraction_mean`: **`1598.81 ms`**
  - `validation_mean`: **`0.07 ms`**
- **Full End-to-End Latency (with live `complete_text` reply generation, `20` stratified examples):**
  - `legacy`: mean `3719.27 ms` (reply mean `749.07 ms`)
  - `v2`: mean **`3232.88 ms`** (`-486.39 ms`, reply mean `734.40 ms`)

## 4. Deterministic Pipeline Validation & Anti-Hallucination Harness

Command:
```bash
/run/media/hammadali/work/personal_os/backend/.venv/bin/python -m app.semantic.evaluation.runner --mode deterministic
```

- **Status:** `PASS` (`250` unique examples, `26` categories, `33` contrastive pair groups, `0` registry parity diffs, `0` prompt isolation failures, `5/5` adversarial probes blocked, `clarification_accuracy=1.0`, `false_positive_proposal_rate=0.0`, `memory_pollution_rate=0.0`).
