# Pacteus evaluation foundation (v0.3.0)

372 synthetic examples for 13 LLM capabilities in Pacteus (PRD v1.2, TRD v0.2). **None has been human reviewed.** Treat this as a draft benchmark to correct, not as ground truth.

Supplemental training and validation rows are in `supplement/` and load by default. See `SUPPLEMENT_AUDIT.md`. Counts in `reports/` describe v1.

## Layout

| Path | Contents |
|---|---|
| `datasets/{training,validation,test}/<capability>.jsonl` | Records |
| `schemas/` | Record envelope, per-capability schemas, field documentation |
| `evaluation/metrics.py`, `metrics.md` | Deterministic scorers and their definitions |
| `evaluation/evaluation_rubrics.md` | Human rubrics for subjective outputs |
| `evaluation/deterministic_cases.jsonl` | Fixtures for code (policy, permissions, cooldowns). **Not** DSPy data |
| `scripts/` | `load_dspy.py`, `instructions.py`, `validate.py` |
| `reports/` | Capability analysis, coverage, quality, final report |

## Datasets

See `dataset_manifest.json` for counts and readiness.

| Dataset | Tests whether the model can |
|---|---|
| intent_routing | choose which extractors to run |
| commitment_extraction | separate promises from intentions, history and requests |
| finance_extraction | record only money that moved, without doing arithmetic |
| memory_extraction | keep durable user-stated facts and skip the rest |
| goal_extraction | capture goals and progress claims without inventing milestones |
| constitution_interpretation | judge cases that a rule matcher cannot |
| activity_interpretation | read behaviour against intent without assuming procrastination |
| intervention_assessment | propose a level and urgency |
| intervention_message | word an intervention within hard constraints |
| next_action_recommendation | pick a next step, including rest |
| core_evidence_classification | link reports to cores without moral overreach |
| opportunity_evaluation | rate fit (exploratory) |
| pattern_hypothesis_pilot | phrase tentative patterns (exploratory, evaluation only) |

## Splits

| Split | Use | Optimizer may read it |
|---|---|---|
| training | Bootstrapping demos and instruction proposals | Yes |
| validation | Choosing between prompts, programs and models | Selection only |
| test | One final report for a frozen program | **Never** |

Splits are by scenario `family`, so contrast pairs stay together. Scenarios quoted from the requirements are kept out of the test split.

## Load and use

```bash
pip install -r requirements.txt
python scripts/validate.py
python scripts/load_dspy.py commitment_extraction
```

```python
import sys; sys.path.insert(0, "scripts")
import dspy
from load_dspy import load, to_examples, program, metric

dspy.configure(lm=dspy.LM("openai/<model-id>", api_base="http://localhost:1234/v1",
                          api_key="lm-studio", temperature=0))
cap = "commitment_extraction"
train = to_examples(load(cap, "training"))     # excludes needs_human_review
dev = to_examples(load(cap, "validation"))

dspy.Evaluate(devset=dev, metric=metric)(program(cap))          # baseline
tuned = dspy.BootstrapFewShot(metric=metric, max_bootstrapped_demos=3,
                              max_labeled_demos=3).compile(program(cap), trainset=train)
dspy.Evaluate(devset=dev, metric=metric)(tuned)
tuned.save(f"{cap}.v1.json")
```

For full metrics, collect predictions as dicts and call `metrics.aggregate(rows, predictions)`.

DSPy is needed only in development. Production needs the saved instructions, demos and schema.

## What application code must do

- Resolve `due_phrase`, `date_phrase` and `target_phrase` to dates using the message timestamp and timezone. This resolver is **not included**; write it and unit-test it.
- Convert `amount_text` to minor units (`metrics.amount_minor` is a minimal reference) and apply the default currency.
- Attach provenance, timestamps and evidence IDs. The model never supplies them.
- Validate every output against its schema, then apply policy and permissions.

## Adding examples safely

1. Start as `validation_status: unreviewed`, or `needs_human_review` with a `review_note`.
2. Give related variants the same `family`, and put the whole family in one split.
3. Never move a record from test to training, or copy test text into instructions.
4. Run `python scripts/validate.py`.

### From real user corrections

A correction is a signal, not a label. It may be a preference, a mistake or a changed mind. Use this path: opt-in capture, local quarantine, removal or replacement of names, amounts, places and other identifiers, human confirmation of the label against the labelling instructions, then assignment to a family and split with `source: user_correction`. Keep real data out of any repository shared with others. Build the next test set mainly this way.

## Preventing test contamination

- `load(..., "test")` raises unless `allow_test=True`.
- Test hashes are frozen in the manifest and `validate.py` fails if they change. After a deliberate, reviewed change run `validate.py --freeze`, bump the version and do not compare scores across versions.
- Do not tune after reading test failures. If you do, that test set becomes validation data and you need a new one.
- These guards stop accidents only. Anyone can read the files.
