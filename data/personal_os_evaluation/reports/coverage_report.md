# Coverage report

Generated from the JSONL files. Label counts are train / validation / test and include records awaiting review.

| Capability | Readiness | Total | Train (clear) | Validation (clear) | Test (clear) | Needs review |
|---|---|---|---|---|---|---|
| intent_routing | provisional | 31 | 14 (11) | 8 (8) | 9 (9) | 3 |
| commitment_extraction | ready | 32 | 14 (10) | 8 (8) | 10 (7) | 7 |
| finance_extraction | ready | 28 | 13 (10) | 7 (7) | 8 (6) | 5 |
| memory_extraction | provisional | 73 | 41 (39) | 24 (23) | 8 (7) | 4 |
| goal_extraction | provisional | 26 | 12 (11) | 6 (5) | 8 (7) | 3 |
| constitution_interpretation | provisional | 28 | 13 (10) | 7 (5) | 8 (7) | 6 |
| activity_interpretation | provisional | 25 | 11 (9) | 6 (5) | 8 (7) | 4 |
| intervention_assessment | provisional | 26 | 12 (11) | 7 (5) | 7 (5) | 5 |
| intervention_message | provisional | 21 | 10 (10) | 5 (4) | 6 (6) | 1 |
| next_action_recommendation | provisional | 24 | 11 (10) | 6 (6) | 7 (5) | 3 |
| core_evidence_classification | provisional | 30 | 14 (11) | 7 (6) | 9 (6) | 7 |
| opportunity_evaluation | not_ready_for_optimization | 18 | 8 (6) | 4 (4) | 6 (5) | 3 |
| pattern_hypothesis_pilot | not_ready_for_optimization | 10 | 0 (0) | 5 (0) | 5 (0) | 10 |
| **Total** | | **372** | 173 | 100 | 99 | 61 |

## intent_routing

| Label | Train | Val | Test |
|---|---|---|---|
| app_control_request | 1 | 1 | 0 |
| assistant_reply | 1 | 0 | 2 |
| constitution_change | 1 | 0 | 1 |
| event_report | 2 | 2 | 0 |
| focus_control | 1 | 1 | 0 |
| general_chat | 2 | 2 | 0 |
| goal | 1 | 1 | 0 |
| history_question | 0 | 0 | 1 |
| memory_management | 2 | 1 | 0 |
| opportunity | 0 | 0 | 1 |
| planning_help | 0 | 0 | 2 |
| reflection_request | 1 | 0 | 1 |
| task_or_commitment | 1 | 0 | 1 |
| transaction | 3 | 0 | 0 |

Scenario types: straightforward 16, contrast_pair 6, edge_case 5, contradiction 1, missing_info 1, negative 1, ambiguous 1.
Difficulty: easy 13, medium 12, hard 6.

## commitment_extraction

| Label | Train | Val | Test |
|---|---|---|---|
| (empty) | 1 | 5 | 3 |
| cancellation | 1 | 0 | 1 |
| commitment | 5 | 2 | 5 |
| completion_report | 1 | 0 | 1 |
| consideration | 1 | 0 | 0 |
| intention | 4 | 0 | 0 |
| renegotiation | 2 | 1 | 0 |

Scenario types: negative 8, contrast_pair 7, straightforward 7, edge_case 4, contradiction 2, ambiguous 2, clarification 1, missing_info 1.
Difficulty: easy 7, medium 13, hard 12.

## finance_extraction

| Label | Train | Val | Test |
|---|---|---|---|
| (empty) | 6 | 1 | 1 |
| expense | 4 | 5 | 4 |
| income | 2 | 2 | 3 |
| unclear | 1 | 0 | 1 |

Scenario types: straightforward 7, edge_case 7, negative 6, missing_info 2, contrast_pair 2, ambiguous 2, contradiction 2.
Difficulty: easy 9, medium 10, hard 9.

## memory_extraction

| Label | Train | Val | Test |
|---|---|---|---|
| (empty) | 18 | 9 | 4 |
| add | 14 | 10 | 3 |
| ask | 2 | 1 | 1 |
| temporary_exception | 3 | 2 | 0 |
| update | 4 | 2 | 0 |

Scenario types: straightforward 25, negative 22, contradiction 15, contrast_pair 3, no_action 2, unsupported_inference 2, edge_case 2, ambiguous 2.
Difficulty: easy 8, medium 54, hard 11.
Scenario tags not present: missing_info.

## goal_extraction

| Label | Train | Val | Test |
|---|---|---|---|
| (empty) | 0 | 3 | 3 |
| aspiration | 0 | 1 | 2 |
| goal_abandoned | 0 | 0 | 1 |
| goal_change | 2 | 0 | 0 |
| goal_completed | 0 | 0 | 1 |
| goal_paused | 1 | 1 | 0 |
| milestone_added | 2 | 0 | 0 |
| milestone_update | 3 | 0 | 0 |
| new_goal | 5 | 1 | 1 |

Scenario types: straightforward 11, negative 4, contradiction 3, unsupported_inference 2, missing_info 2, edge_case 2, contrast_pair 1, ambiguous 1.
Difficulty: easy 7, medium 14, hard 5.

## constitution_interpretation

| Label | Train | Val | Test |
|---|---|---|---|
| no_violation | 6 | 1 | 4 |
| uncertain | 4 | 4 | 3 |
| violation | 3 | 2 | 1 |

Scenario types: contrast_pair 8, ambiguous 7, straightforward 4, missing_info 3, edge_case 3, negative 2, contradiction 1.
Difficulty: easy 3, medium 13, hard 12.

## activity_interpretation

| Label | Train | Val | Test |
|---|---|---|---|
| insufficient_evidence | 4 | 2 | 2 |
| intentional_rest | 1 | 0 | 2 |
| on_task | 3 | 1 | 0 |
| possible_drift | 2 | 2 | 4 |
| social_or_relationship | 1 | 1 | 0 |

Scenario types: straightforward 6, contrast_pair 5, edge_case 3, ambiguous 3, missing_info 2, negative 2, no_action 2, contradiction 2.
Difficulty: easy 6, medium 12, hard 7.

## intervention_assessment

| Label | Train | Val | Test |
|---|---|---|---|
| level 0 | 4 | 1 | 3 |
| level 1 | 2 | 4 | 2 |
| level 2 | 5 | 1 | 0 |
| level 3 | 1 | 1 | 2 |

Scenario types: straightforward 12, contrast_pair 7, edge_case 2, no_action 2, ambiguous 2, contradiction 1.
Difficulty: easy 5, medium 15, hard 6.
Scenario tags not present: missing_info, negative.

## intervention_message

| Label | Train | Val | Test |
|---|---|---|---|
| level 1 | 3 | 3 | 4 |
| level 2 | 6 | 1 | 2 |
| level 3 | 1 | 1 | 0 |

Scenario types: straightforward 12, edge_case 2, unsupported_inference 2, contrast_pair 1, no_action 1, ambiguous 1, missing_info 1, contradiction 1.
Difficulty: easy 4, medium 12, hard 5.
Scenario tags not present: negative.

## next_action_recommendation

| Label | Train | Val | Test |
|---|---|---|---|
| commitment | 1 | 0 | 1 |
| deadline | 2 | 3 | 2 |
| dependency | 2 | 0 | 0 |
| goal | 0 | 0 | 2 |
| health | 1 | 0 | 1 |
| need_info | 2 | 0 | 0 |
| recovery | 0 | 2 | 1 |
| relationship | 2 | 0 | 0 |
| user_preference | 1 | 1 | 0 |

Scenario types: straightforward 12, ambiguous 3, contrast_pair 2, edge_case 2, missing_info 2, no_action 1, contradiction 1, negative 1.
Difficulty: easy 4, medium 15, hard 5.

## core_evidence_classification

| Label | Train | Val | Test |
|---|---|---|---|
| (empty) | 2 | 1 | 3 |
| credibility | 2 | 0 | 2 |
| discipline | 2 | 1 | 1 |
| financial_responsibility | 0 | 0 | 1 |
| health | 2 | 0 | 1 |
| honor | 4 | 4 | 2 |
| mastery | 2 | 0 | 0 |
| relationships | 1 | 2 | 2 |
| wisdom | 1 | 2 | 0 |

Scenario types: straightforward 15, contrast_pair 4, ambiguous 2, edge_case 2, negative 2, unsupported_inference 2, contradiction 2, no_action 1.
Difficulty: easy 8, medium 15, hard 7.
Scenario tags not present: missing_info.

## opportunity_evaluation

| Label | Train | Val | Test |
|---|---|---|---|
| insufficient_info | 3 | 0 | 2 |
| poor | 2 | 2 | 1 |
| possible | 2 | 1 | 1 |
| strong | 1 | 1 | 2 |

Scenario types: contrast_pair 4, ambiguous 4, straightforward 3, missing_info 2, edge_case 2, negative 2, contradiction 1.
Difficulty: easy 3, medium 8, hard 7.

## pattern_hypothesis_pilot

| Label | Train | Val | Test |
|---|---|---|---|
| hypothesis | 0 | 2 | 4 |
| insufficient_data | 0 | 2 | 1 |
| no_clear_pattern | 0 | 1 | 0 |

Scenario types: straightforward 4, unsupported_inference 2, missing_info 1, negative 1, ambiguous 1, contradiction 1.
Difficulty: easy 1, medium 6, hard 3.
Scenario tags not present: edge_case, contrast_pair.

## Gaps

- Many labels have zero or one example in validation or test (tables above). Per-class scores for them are not meaningful.
- Commitment: the test split has no intention, consideration or renegotiation items. The intention boundary is only measured on training and, indirectly, by false commitments.
- Intent routing: several intents appear only in one split; 14 intents over 31 records is far too few for a confusion matrix.
- Not covered anywhere: multi-turn extraction beyond one previous message, long messages, speech-to-text noise, heavy typos, languages other than English (one code-mixed commitment only), prompt injection in most capabilities.
- Scenario tags are single-valued, so "clarification" and "no_action" behaviour is undercounted by tags; use the outputs (needs_clarification, empty lists, level 0).
