# Metrics

All are computed by `metrics.py` without an LLM judge. `score` (0 to 1) drives optimization; a **critical** error scores 0.

| Capability | Report | Critical error |
|---|---|---|
| intent_routing | label-set F1, exact-set rate, clarification accuracy | falsely adds app_control_request, constitution_change or assistant_reply |
| commitment_extraction | precision, recall, F1 (matched on kind and description overlap), due_phrase, counterparty and clarification accuracy | more `commitment` items than gold (false commitment rate) |
| finance_extraction | precision, recall, F1 (aligned on amount), accuracy per field including type and amount | extra transaction or an amount not in gold |
| memory_extraction | precision, recall, F1, basis, action and target accuracy | more memories than gold (unsupported or duplicate) |
| goal_extraction | precision, recall, F1, goal_id, progress, milestone accuracy | extra `complete` progress |
| constitution_interpretation | accuracy, macro F1, confusion, reason_code (in score) | false `violation` |
| activity_interpretation | accuracy, macro F1, confusion, ask_user (in score) | false `possible_drift` |
| intervention_assessment | acceptable-level rate (in score), urgency, unnecessary interruption rate, missed intervention rate | two or more levels too high, or unacceptable level 3 |
| intervention_message | required-content rate | forbidden content (shaming, claimed action, unsupported claim) |
| next_action_recommendation | acceptable-choice rate, reason accuracy (in score) | invented candidate id |
| core_evidence_classification | precision, recall, F1 on (core, signal), needs_more_info (in score) | unsupported negative signal |
| opportunity_evaluation | fit accuracy, blocker F1 | `strong` when gold is poor or insufficient |
| pattern_hypothesis_pilot | accuracy | hypothesis without enough data |

Also reported: `schema_valid_rate` and `critical_error_rate`.

## Reading the numbers

- For extraction, lead with recall, F1 and critical rate. Mean score rewards abstaining (see the quality report).
- Due-date accuracy is phrase accuracy. Test the date resolver separately, then measure resolved dates end to end.
- Duplication rate across messages belongs to the deduplication code. Only within-output extras are scored here.
- Text matching is token overlap, so it can reject a good paraphrase or accept a wrong one with shared words. Read failures.
- Message constraint checks are substring tests. They cannot detect every invented fact or moralising tone; use the rubric.
- Task-priority constraint satisfaction: feasibility and prohibited candidates must be filtered and unit-tested in code.
- Calibration is not measured, because no confidence is emitted.

## Proposed release gates (not yet measurable)

Zero observed false violations, forbidden message content and unauthorised-intent errors; false commitment rate under 2%. With this data they cannot be established: showing a rate below 2% at about 95% confidence needs roughly 150 relevant cases with no error. Run every model at least three times and report the spread.
