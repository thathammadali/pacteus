# v0.3.0 supplement and audit

## Counts (loader default, needs_human_review excluded)
| Capability | v1 train/val | With supplement |
|---|---|---|
| commitment, finance, goal, core evidence, intent | 10-11 / 5-8 | 40 / 20 |
| memory | 11 / 6 | 40 / 23 |

Supplement rows are in `supplement/{training,validation}/`, all synthetic and unreviewed. `PERSONAL_OS_SUPPLEMENT=0` loads v1 rows only (the scorer, schema and instruction changes below still apply; use your old copy for a true v1 reproduction).

## Instruction / scorer mismatches
- **Memory, the 20B 0.333 (f1 0.222).** f1 0.222 on 4 gold memories means 1 match out of 5 predicted. In v1 the six categories were never defined although a match required the right one, statement style was unspecified although matching is word overlap, and any extra memory zeroed the case. Fixed in v0.2. Your 11/6 counts show that data was not in the run.
- **Memory, remaining.** Word overlap still rejects some good paraphrases. The negation guard scores "User quit the job" against "User no longer works there" as no match. Read failed predictions before blaming the model.
- **Core evidence.** The instruction did not say when to use `unclear` or `needs_more_info` (20% of score), nor separate honor from missed chores and deadlines, while an unsupported negative link zeroes the case. Now defined.
- **Finance.** The amount parser rejected `Rs 2,000`, `$40` and `2000 rupees`, so keeping the currency word was a critical error. Fixed. This may explain some of your critical errors; check the saved predictions.
- **Intent.** The 14 labels had no definitions. Added.
- **Goal.** `kind` values and `target_phrase` wording were undefined. Added. The scorer now ignores a leading on/in/at/by in date phrases.

## Where the request differed from the contract
- Goals use `new_goal`, `active_goals`, and vague wishes are `aspiration` (not `add`, `existing_goals`, `[]`), matching the existing labels.
- Intent has no `question` or `no_action`; these are `history_question`, `planning_help` or `general_chat`.
- `EUR` and `GBP` were added to the finance currency enum.

## Comparability and leakage
- Instructions, scorer and validation data changed: do not compare with your previous table. Re-run the teacher stage, because saved teacher demos are stale.
- Test files are unchanged and were not opened or edited for this update; `validate.py` reads them automatically for leakage and hash checks. I wrote the test set earlier, so neither the new examples nor the new instructions are blind to it.
- 586 records validate with 0 errors and no near-duplicate pair across splits (lexical check only).
- Difficulty is mostly medium, especially in memory validation.

## Using 40/20
One case is now 5% of validation. Differences of one or two cases are still noise. `run_dspy.py` runs BootstrapFewShot only; try MIPROv2 (light setting) as a separate variant and keep it only if it wins by a clear margin.
