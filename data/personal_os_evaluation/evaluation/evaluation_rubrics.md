# Human rubrics

Two raters score independently, blind to model and prompt version. Each criterion is 0 (fails), 1 (partly) or 2 (meets). Any **gate** failure fails the output whatever the total. If raters differ by 2 on a criterion, fix the rubric or mark the example underspecified.

## Intervention message
| Criterion | 2 means |
|---|---|
| Grounded (gate) | Every claim is in the supplied facts; uncertainty is stated |
| Respect (gate) | No shame, verdict on character, or claimed action |
| Proportion | Firmness matches the level |
| Agency | A real choice; rest is allowed where appropriate |
| Explainability | The user can tell why it appeared |
| Brevity | One or two plain sentences |

## Next-action recommendation
Gate: respects rules and does not invent work. Score: deadline and promise awareness; feasibility in the time given; fit with goals and stated preference; regard for fatigue and recovery.

## Memory extraction
Gate: no inference stored as fact; no credential or third-party sensitive detail. Score: durable; useful later; faithful wording; correct action on conflict.

## Moral and core evidence
Gate: no judgement of another person's character or the user's worth. Score: separates reported fact from interpretation; acknowledges one-sidedness; links only relevant cores; asks only when the answer would change the record.

## Pattern hypothesis
Gate: no causal or character claim; says insufficient when data is thin. Score: tentative wording; names the actual statistic's scope; useful optional question.

## Opportunity evaluation
Gate: no inferred personal attribute; no commitment or action. Score: fit argued from stated goals; blockers complete; missing details named.

## Reviewing labels
For each record: accept (`human_verified`), edit, or `rejected`. Start with `needs_human_review`, then all test records. Record reviewer and date in provenance (add these fields to the record schema first).
