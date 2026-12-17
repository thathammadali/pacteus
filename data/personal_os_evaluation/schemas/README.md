# Schemas

## Record envelope (`record.schema.json`)

| Field | Meaning |
|---|---|
| id | `<prefix>-NNN`, unique |
| capability, schema_version | File and contract identity |
| family | Leakage group; never spans splits |
| input, context | What the model sees |
| expected_output | Reference answer; exactly the model's output schema |
| checks | Scorer-only constraints (never shown to the model) or null |
| difficulty | easy, medium, hard |
| scenario_type | straightforward, ambiguous, edge_case, missing_info, contradiction, negative, contrast_pair, clarification, no_action, unsupported_inference |
| rationale | Why the label is right; never shown to the model |
| provenance | source (synthetic, user_correction), author, created, derived_from_requirements |
| validation_status | unreviewed, needs_human_review, human_verified, rejected |
| review_note | Open question, or null |

## Conventions

- Null means "not stated or not determinable". An empty list means "nothing to do". Optional context keys may be absent.
- No confidence number is requested from the model: it is not calibrated. The application derives certainty from `needs_clarification`, `uncertain` and `insufficient_*` values and the evidence source. This departs from the TRD 7.2 example; add the field back only with calibration data.
- Dates and amounts are copied as text and converted by code.

## Model outputs

| Capability | Output | Enums and notes |
|---|---|---|
| intent_routing | `{intents[], needs_clarification}` | task_or_commitment, transaction, goal, event_report, constitution_change, history_question, planning_help, general_chat, assistant_reply, opportunity, memory_management, app_control_request, focus_control, reflection_request |
| commitment_extraction | `{items[{kind, description, due_phrase, counterparty, needs_clarification}]}` | commitment, intention, consideration, completion_report, renegotiation, cancellation. For completion_report, due_phrase holds the stated completion time |
| finance_extraction | `{transactions[{operation, type, amount_text, currency, category, date_phrase, needs_clarification}]}` | record/correct; income/expense/unclear; PKR, USD, EUR, GBP or null; category list in schema. No free-text description: keep the source message |
| memory_extraction | `{memories[{category, statement, basis, action, target_id}]}` | basis: user_stated, user_hypothesis; action: add, update, temporary_exception, ask |
| goal_extraction | `{items[{kind, title, target_phrase, milestones[], goal_id, progress}]}` | progress: complete, partial, null |
| constitution_interpretation | `{result, reason_code}` | violation, no_violation, uncertain. The caller adds rule_id and evidence_ids (TRD 6.4) |
| activity_interpretation | `{label, ask_user}` | on_task, intentional_rest, social_or_relationship, possible_drift, insufficient_evidence |
| intervention_assessment | `{level, urgency}` | level 0 to 3. Level 4 is deliberately impossible |
| intervention_message | `{message}` | 220 characters maximum |
| next_action_recommendation | `{choice, reason_code}` | candidate id or null |
| core_evidence_classification | `{links[{core, signal}], needs_more_info}` | eight PRD cores; positive, negative, unclear |
| opportunity_evaluation | `{fit, blockers[]}` | strong, possible, poor, insufficient_info |
| pattern_hypothesis_pilot | `{statement_type, hypothesis, question}` | hypothesis, insufficient_data, no_clear_pattern |

Label definitions used for annotation and prompting are in `scripts/instructions.py`.
