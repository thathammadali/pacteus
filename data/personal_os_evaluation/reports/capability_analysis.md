# Capability analysis

## Deterministic: no DSPy dataset

Explicit prohibitions against observed events; duration limits; rule approval, scope, schedule, version and exceptions that are explicit; deadline thresholds and Matrix urgency; date resolution; money parsing, sums, categories totals and weekly figures; feasibility arithmetic and duration estimates; cooldowns, quiet hours, deduplication, idempotency; permissions, level 4 enforcement and app control; strictness changes (Discipline only); status transitions; export and backup. Fixtures: `evaluation/deterministic_cases.jsonl`. They are specifications only; no code under test exists yet.

## LLM capabilities

Every model output is a proposal. The application validates it and nothing is executed or confirmed on the model's say-so.

| Capability | Why an LLM | Receives | Produces | Stays in code | Most harmful mistake | Dataset |
|---|---|---|---|---|---|---|
| Intent routing | Free-form, multi-intent messages | message, pending question | intents | UI commands, binding a "yes" to a proposal id | treating chat as approval or a rule change | own |
| Commitment extraction (includes task updates) | Modality and ownership are linguistic | message, prior assistant turn | typed items | dates, dedupe, record transitions | a false commitment that later counts against Credibility | own |
| Finance extraction | Varied phrasing | message, recent transactions | typed transactions | amounts, currency default, totals | invented or double-counted money | own |
| Memory extraction | Selectivity and conflict | message, related memories | candidates and action | storage, retrieval, history | inference stored as fact | own |
| Goal and milestone extraction | Goal versus wish versus task | message, active goals | goal changes | progress computation | marking a milestone complete | own |
| Constitution interpretation | Values, exceptions, accidents, ambiguity | event, one approved rule | result, reason | explicit matches, rule filtering | false violation | own |
| Activity interpretation | Intent and context | observation, intent, deadlines | label | aggregation, thresholds, purge of noise | calling legitimate time procrastination | own |
| Intervention assessment | Weighing context | filtered candidate | level, urgency | cooldown, quiet hours, channel, permission | needless or harsh interruption | own |
| Intervention message | Natural wording | level and verified facts | message | when and whether to send | shaming, invented fact, claimed action | own |
| Next action and prioritisation | Trade-offs among feasible options | code-filtered candidates | choice | scheduling, feasibility, urgency | inventing work, ignoring recovery | own |
| Core evidence (moral reflection) | Relevance of conduct to cores | one report | links | assessment snapshots, evidence ids | moral verdict from a one-sided account | own; Honor and Relationships share it because one event often feeds both |
| Opportunity evaluation | Eligibility and goal fit | listing, goals, computed clashes | fit, blockers | dates, calendar clashes | inferred attributes, auto-commitment | own |
| Pattern interpretation | Careful wording of statistics | computed statistics | hypothesis or none | all counting and thresholds | causal or character claim | pilot only |

## Failure conditions common to all

Invalid JSON, schema violation, timeout or model unavailable: create nothing, keep the source message, and offer manual entry or a later retry (TRD 3.2, 15.5). One retry at most for invalid output.

## Dependencies

```
message -> intent routing -> commitment / finance / memory / goal extraction
activity event -> code rules -> constitution interpretation (ambiguous only)
                             -> activity interpretation
candidates -> intervention assessment -> code policy -> intervention message
tasks, goals -> code feasibility filter -> next action
confirmed reports -> core evidence -> (future) core assessment
confirmed history -> code statistics -> pattern hypothesis
```
Errors propagate: a missed intent means an extractor never runs. Evaluate routing by recall per intent and also run an end-to-end set once two extractors work.

## Identified but not given a dataset

| Capability | Reason |
|---|---|
| Core assessment synthesis | No rubric, scale or evidence-weighting rule exists |
| Trajectory and scenario predictions | No ground truth; needs outcomes over time |
| Weekly review narrative | Needs computed figures first; evaluate by rubric and number-consistency checks |
| Personality description | No quality criteria; rubric after real memory exists |
| Roadmap and milestone proposal | Generative; needs human rating, kept apart from extraction |
| History question answering | Depends on the retrieval design |
| Decision Journal extraction | Only partly covered by memory category event_decision |
| Ongoing item and person linking | Depends on the entity-resolution design (TRD end-to-end scenario 2) |

## Specification gaps that block reliable labels

1. Accidental or non-playback opening under a music rule (PRD 5.3 ties the trigger to opening Spotify).
2. Whether unwilled or self-made music counts.
3. Whether renegotiation after a deadline satisfies "communicate".
4. No model for loans, repayments, refunds, own-account transfers or split bills.
5. No user-defined finance category list.
6. Conditional promises and recurring habits have no defined status.
7. Severity is not mapped to intervention levels.
8. No handling for user distress or wellbeing (PRD 18 only disclaims professional services).
9. No sensitive-data or third-party retention policy for memory.
10. Supported languages are unstated.
11. No thresholds for behavioural patterns.
12. No criteria for opportunity fit or scam risk.
