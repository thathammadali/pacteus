# Quality report

## Automated checks (`python scripts/validate.py`)

- 372 records parse and conform to the record schema and their capability's input, context, output and checks schemas.
- IDs are unique. No two records share the same input and context, so there are no direct contradictions.
- Scenario families never span splits.
- 13 near-duplicate pairs (similarity 0.75 or higher), all deliberate contrast pairs inside one split; none cross splits.
- Copied phrases (due, date, target, amount) occur in the message or the preceding assistant question, and every amount parses with the deterministic normaliser.
- Referenced memory, goal and candidate ids exist.
- Every reference answer scores 1.0 under its own metric.
- Test-file SHA-256 hashes are frozen in `dataset_manifest.json`.
- Identical message text reused across capabilities in different splits: 0.

DSPy 3.5.0 smoke test with a dummy model: loading, the test guard, one prediction and a BootstrapFewShot compile all ran. **No real model was run, so there are no baseline scores.**

## Trivial-predictor check (validation, clear labels)

| Constant prediction | Mean score |
|---|---|
| commitment: no items | 0.62 |
| finance: no transactions | 0.14 |
| memory: no memories | 0.35 |
| constitution: always uncertain | 0.40 |
| activity: always insufficient_evidence | 0.50 |

A model that does nothing looks moderately good on mean score, especially for commitments. Report recall, F1 and the critical-error rate, and reject any optimized program that gains score by abstaining.

## What has NOT been checked

- No human has reviewed any label. `unreviewed` means only that the author did not consider it debatable.
- One model wrote the instructions, training data and test data in one session. Automated similarity checks cannot detect shared style or shared blind spots, so test scores are probably optimistic.
- Similarity is lexical. Semantic paraphrases across splits could be missed.
- Scenario tags and difficulty are the author's judgement.
- Opportunity records reuse one student profile across splits, so that set cannot show generalisation across users.

## Records marked needs_human_review

All 10 pattern pilot records are also in this state (no rubric exists). The loader excludes these by default.

| ID | Split | Question for the reviewer |
|---|---|---|
| act-005 | training | Whether to ask after 50 minutes is a preference. |
| act-012 | training | File saves support activity, not accomplishment. |
| act-021 | test | A label such as 'negligible' may be preferable to insufficient_evidence. |
| act-022 | validation | App relevance is unverified; reasonable reviewers may say insufficient. |
| com-004 | training | Confirm that due_phrase may carry the completion time for completion_report; otherwise add a separate field. |
| com-014 | test | Spec has no 'conditional' state. Decide whether a conditional promise is a commitment with clarification or its own status. |
| com-020 | training | Reasonable reviewers may label this a commitment. |
| com-025 | test | Sarcasm is not determinable from text alone; an ask-to-confirm item is also defensible. |
| com-026 | training | Include only if code-mixed input is in scope; neither document states supported languages. |
| com-027 | test | Spec does not say whether habits are commitments, routines, or Constitution rule suggestions. |
| com-028 | training | Could also be routed purely as a task command. |
| con-003 | training | PRD 5.3 says opening Spotify under a 'Spotify/music' rule triggers an immediate challenge. Decide how accidents are treated. |
| con-004 | training | Same open point as the accidental opening: PRD 5.3 words the trigger as a Spotify/music rule. |
| con-005 | training | Confirm that app-level prohibitions have no implicit settings exception. |
| con-020 | validation | Some reviewers would label this a violation. |
| con-023 | test | Depends on user intent behind the rule. |
| con-026 | validation | NV/no_prohibited_act is equally defensible. |
| core-004 | validation | Schema permits two links for one core; confirm the engine can consume that. |
| core-008 | test | Could also be a positive health signal. |
| core-011 | test | Whether silence also touches honor is debatable. |
| core-012 | training | Signal could be 'unclear' because the original promise slipped. |
| core-018 | training | Highly value-dependent. |
| core-022 | training | Route to supportive response handling; no policy for distress is specified. |
| core-025 | test | Repeated late nights may not merit a positive discipline signal. |
| fin-014 | training | No loan or receivable type is specified in the PRD. Product decision required. |
| fin-015 | test | Depends on the same missing loan model. |
| fin-016 | training | Confirm that internal transfers are not ledger entries. |
| fin-020 | test | Refund handling is unspecified. |
| fin-021 | training | A reviewer may prefer amount_text '800'. The design avoids model arithmetic. |
| goal-012 | training | The schema has no clarification flag for goals; null goal_id triggers the app's question. |
| goal-017 | validation | Could reasonably be new_goal. |
| goal-020 | test | Debatable; reviewer may prefer asking. |
| int-010 | training | Whether a soft aspiration should route to goal extraction is a product choice. |
| int-011 | training | general_chat with clarification may be better served by a distinct 'reflection' intent. |
| int-020 | training | An 'unknown' intent would be cleaner than general_chat. |
| iva-003 | training | Level 1 is defensible. |
| iva-005 | test | Level 2 is defensible. |
| iva-008 | validation | Silent recording is also reasonable. |
| iva-014 | test | PRD ties 'immediate challenge' to no specific level. Map severity to level in policy. |
| iva-021 | validation | Wellbeing handling is unspecified in both documents. |
| ivm-012 | validation | Tone is subjective; needs human rating. |
| mem-015 | training | Assumes memory never duplicates canonical domain records. Confirm. |
| mem-018 | validation | An open deliberation could be worth storing for the Decision Journal. |
| mem-021 | test | Neither document defines sensitive-data handling for memory. A deterministic secret filter is also recommended. |
| mem-022 | training | Retention policy for third-party sensitive data is unspecified. |
| next-007 | test | Several choices are reasonable. |
| next-008 | test | Deadline versus rest is a value choice; asking may be better. |
| next-010 | training | Code should remove prohibited candidates before the model sees them; this is defence in depth. |
| opp-001 | training | Assumes third year is penultimate, which depends on degree length. |
| opp-004 | training | Scam detection is not specified. |
| opp-005 | test | 'strong' versus 'possible' is subjective. |

