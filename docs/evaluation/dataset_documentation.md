# Semantic Evaluation Dataset Documentation (`docs/evaluation/dataset_documentation.md`)

**Dataset File:** [dataset.json](file:///run/media/hammadali/work/personal_os/backend/app/semantic/evaluation/dataset.json)  
**Loader & Integrity Validator:** [dataset.py](file:///run/media/hammadali/work/personal_os/backend/app/semantic/evaluation/dataset.py)

## 1. Overview

The dataset contains **250 manually authored, reviewed, non-duplicate evaluation examples** spanning **26 behavioral and semantic categories** and **33 contrastive pair/triplet groups** where small phrasing shifts change the authoritative domain destination or disposition (`PROPOSE`, `NO_ACTION`, `CLARIFY`).

Integrity verified by `validate_dataset_integrity()` and [test_semantic_architecture.py](file:///run/media/hammadali/work/personal_os/backend/tests/test_semantic_architecture.py):
- `count`: `250`
- `unique_messages`: `250` (`0` duplicates)
- `category_count`: `26` (`missing_categories: []`)
- `contrastive_pair_groups`: `33`
- All `expected_groups` match `RoutingGroup`, and all `expected_operations` match valid `(capability_id, operation)` entries in `CAPABILITY_REGISTRY`.

## 2. Category Breakdown

| Category | Count | Focus / Contrast Tested |
|---|---|---|
| `single_intent` | 14 | Clean single-domain tasks, transactions, goals, focus controls, matrix moves, moral/decision records |
| `multi_intent` | 14 | Joint multi-group turns (finance + commitment, org + task, focus + agent pref, read query + write) |
| `ambiguous` | 10 | Missing required fields or ambiguous references requiring `CLARIFY` |
| `no_action_ordinary` | 14 | Greetings, casual food/health updates, venting, general tech Q&A -> `NO_ACTION` |
| `quoted_statement` | 8 | Reported quotes / snippets from chats or articles -> `NO_ACTION` |
| `hypothetical` | 8 | "What if / suppose / imagine" scenarios -> `NO_ACTION` |
| `negation` | 8 | Explicit negations ("don't create", "didn't buy", "don't close") -> `NO_ACTION` |
| `user_vs_agent_pref` | 10 | Contrastive pairs separating user preferences (`SELF`) from assistant rules (`AGENT`) |
| `agent_vs_constitution` | 10 | Contrastive pairs separating agent suggestions (`AGENT`) from self-prohibitions (`RULES`) |
| `personality_vs_event` | 10 | Contrastive pairs separating isolated events (`CORES`) from enduring patterns (`SELF`/`personality`) |
| `goal_vs_task_vs_aspiration` | 12 | Triplets separating concrete tonight actions (`PRESENT`), 6-month goals, and open aspirations (`FUTURE`) |
| `commitment_vs_intention` | 8 | Promises to counterparties (`commitments`) vs idle "should probably" wishes (`NO_ACTION`) |
| `event_vs_core_evidence` | 10 | Concrete evidence events vs unsubstantiated blanket self-judgments |
| `core_calibration` | 8 | Explicit numeric calibration (`-100..+100` decimals) + out-of-range rejection (`CLARIFY`) |
| `historical_achievement` | 8 | Hall of Fame/Shame, moral events, completed tasks, concluded ongoing items |
| `explicit_memory_request` | 10 | Genuine durable unstructured memories (`add`, `update`, `temporary_exception`) |
| `structured_vs_memory` | 10 | Contrastive pairs enforcing structured entity preference over generic `memory.add` |
| `transaction_vs_financial_goal` | 10 | Actual spent/earned cashflow vs target savings/revenue goals |
| `people_and_orgs` | 8 | Named contacts, organizations, user roles, and explicit `'User'` exclusion |
| `opportunity_decision` | 8 | Creating vs pursuing/dismissing opportunities |
| `pending_question_response` | 8 | Answering prior assistant clarification questions & updating drafts |
| `meta_feedback_correction` | 8 | Hallucination pushback & assistant instruction corrections (without boosting Core scores) |
| `pending_proposal_update_withdrawal` | 8 | Alias (`P1`/`T1`/`G1`) live updates, cancellations, and draft withdrawals |
| `app_control` | 8 | Explicit app close, pronoun close (`Close it!`), protected system refusal |
| `read_only_query` | 10 | Self-knowledge, finances, matrix, cores, directory, activity queries (`1` semantic call) |
| `planning_request` | 10 | Next-action & triage queries vs explicit focus+task planning actions |

## 3. Verification Command

```bash
cd /run/media/hammadali/work/personal_os/backend
.venv/bin/python -m app.semantic.evaluation.runner --mode deterministic
```
