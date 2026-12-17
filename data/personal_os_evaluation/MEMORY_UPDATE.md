# v0.2.0: memory extraction

## Why scores were stuck
The v0.1.0 validation set had 6 clear memory cases, 2 of them "store nothing". 2/6 = 0.333 is what an empty predictor scores, so the reported ceiling most likely means no stored fact was ever matched. Two causes on the dataset side: the instruction never defined the six categories, and the scorer treated a wrong category as a complete miss.

## Changes
- Instructions define categories, actions, statement style and skip rules.
- Scorer matches on statement meaning (inflections and filler ignored, negation respected); category is now a scored field.
- 45 synthetic examples added: 28 training, 17 validation. Clear cases are now 39 training (16 empty) and 23 validation (8 empty). Always-empty scores 0.348 on validation.
- Test file unchanged. Its scores are not comparable with v0.1.0 because the scorer changed.

## Run
    python scripts/memory_experiment.py --model meta-llama-3.1-8b-instruct
    python scripts/memory_experiment.py --model gpt-oss-20b

Compare F1, store (keep) recall and precision, and critical rate. Adopt two-stage only if it beats the best single-stage variant by more than one or two cases, since it adds a second call. Results with every prediction are written to `results/`.

## Caveat
The new instruction and examples were written by someone who had also written the test set. Build the next memory test set from your own phrasing.
