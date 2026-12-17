# Final report

## 1. Capabilities
Twelve from the candidate list plus intent routing, each with its reason for needing an LLM, are in `capability_analysis.md`. Task prioritisation is narrowed to choosing among code-filtered candidates; moral reflection is narrowed to evidence classification.

## 2 and 4. Datasets and splits
See MEMORY_UPDATE.md for the v0.2.0 memory changes. Current per-capability counts are in `coverage_report.md`.

## 3. Schemas
`schemas/README.md`.

## 5. Metrics
`../evaluation/metrics.md` and `evaluation_rubrics.md`.

## 6. Limitations
- No human review and no real-model run.
- Same author for instructions and all splits, so test is not independent.
- Test sets of 6 to 10 clear examples per capability show only large differences: 9 of 10 correct has a 95% interval of roughly 60% to 98%.
- Single-turn, clean English; see `coverage_report.md`.
- Policy-like labels (intervention level, next action, core signal) are one author's judgement.

## 7. Implement first
1. Schema validation, date resolver, money parsing and the deterministic fixtures.
2. Commitment and finance extraction (TRD Phase 0 asks for two critical small-model tasks).
3. Intent routing, then memory and goals (Phase 1).
4. Constitution interpretation with the rule engine, once gaps 1 to 3 are decided.
5. Activity, intervention and next action; core evidence after that.

## 8. First DSPy experiment
**Question:** does few-shot bootstrapping make your target small models more reliable at commitment and finance extraction than a hand-written schema prompt?

1. Review the labels for these two datasets (60 records). Decide the loan and conditional-promise questions.
2. Write at least 30 more validation messages per capability from real phrasing, many with no extractable item.
3. Choose two or three local models. Fix temperature 0 and structured output settings.
4. Baseline each with `program(cap)`, three runs.
5. Run `BootstrapFewShot` (3 bootstrapped, 3 labelled demos) on training only; compare on validation. Try `BootstrapFewShotWithRandomSearch` next. Leave larger instruction optimizers such as MIPROv2 until training has several times more data.
6. Accept a program only if recall and F1 improve, critical errors do not rise, schema validity does not fall, and latency and prompt length stay acceptable.
7. Freeze it, then run test once. Re-run when the model, quantisation or runtime changes.

If a small model still fails on a distinction, split the task (classify kind first, then extract fields) before adding prompt text.
