"""Compare single-stage and two-stage (keep/skip gate -> extractor) memory extraction on one model.
Uses training and validation only.  python scripts/memory_experiment.py --model meta-llama-3.1-8b-instruct"""
import argparse, json, pathlib
import dspy
from load_dspy import ROOT, INSTRUCTIONS, load, to_examples, program, metric
from metrics import aggregate

CAP = "memory_extraction"
# Hand-picked, balanced training demos: 2 skips (one already-stored), add, update, temporary, ask.
DEMO_IDS = ["mem-111", "mem-123", "mem-101", "mem-124", "mem-126", "mem-128"]
GATE = ("Should this message add or change long-term memory about the user? store=true only for a new or changed durable fact, "
        "preference, role, relationship, decision, lesson or self-observation. store=false for moods, small talk, questions, tasks, "
        "money, goals, secrets, private health details of others, jokes, hypotheticals, guesses about others, harsh self-talk, "
        "and anything already in existing_memories.")

def gate_program():
    return dspy.Predict(dspy.Signature({"input": (dict, dspy.InputField()), "context": (dict, dspy.InputField()),
                                        "store": (bool, dspy.OutputField())}, GATE))

def with_demos(prog, rows, gate=False):
    key = lambda r: {"store": bool(r["expected_output"]["memories"])} if gate else {"output": r["expected_output"]}
    prog.demos = [dspy.Example(input=r["input"], context=r["context"], **key(r)).with_inputs("input", "context") for r in rows]
    return prog

def run(rows, gate, extract):
    preds, stored, errors = [], [], []
    for r in rows:
        kw = dict(input=r["input"], context=r["context"])
        try:
            keep = True if gate is None else gate(**kw).store
            out = extract(**kw).output if keep else {"memories": []}
        except Exception as e:                       # report separately: may be a server or parsing fault
            out, errors = None, errors + [{"id": r["id"], "error": f"{type(e).__name__}: {e}"[:300]}]
        preds.append(out)
        stored.append(bool(out and out.get("memories")))
    m = aggregate(rows, preds)
    gold = [bool(r["expected_output"]["memories"]) for r in rows]
    tp = sum(a and b for a, b in zip(gold, stored))
    m["store_recall"] = tp / max(1, sum(gold))
    m["store_precision"] = tp / sum(stored) if sum(stored) else None
    m["call_errors"] = len(errors)
    return m, [{"id": r["id"], "message": r["input"]["message"], "gold": r["expected_output"], "pred": p} for r, p in zip(rows, preds)], errors

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--api-base", default="http://localhost:1234/v1")
    ap.add_argument("--api-key", default="lm-studio")
    ap.add_argument("--max-tokens", type=int, default=1024)
    a = ap.parse_args()
    dspy.configure(lm=dspy.LM(f"openai/{a.model}", api_base=a.api_base, api_key=a.api_key,
                              temperature=0.0, max_tokens=a.max_tokens, cache=False))
    train, val = load(CAP, "training"), load(CAP, "validation")
    by_id = {r["id"]: r for r in train}
    demos = [by_id[i] for i in DEMO_IDS]
    positives = [r for r in demos if r["expected_output"]["memories"]]

    boot = dspy.BootstrapFewShot(metric=metric, max_bootstrapped_demos=3, max_labeled_demos=3).compile(
        program(CAP), trainset=to_examples(train))
    variants = {
        "single_zero_shot": (None, program(CAP)),
        "single_balanced_demos": (None, with_demos(program(CAP), demos)),
        "single_bootstrap": (None, boot),
        "two_stage_zero_shot": (gate_program(), program(CAP)),
        "two_stage_demos": (with_demos(gate_program(), demos, gate=True), with_demos(program(CAP), positives)),
    }
    empty = aggregate(val, [{"memories": []}] * len(val))
    report = {"model": a.model, "validation_count": len(val), "always_empty": empty, "variants": {}}
    print(f"{'variant':24} {'score':>6} {'F1':>5} {'recall':>6} {'keep_R':>6} {'keep_P':>6} {'crit':>5} {'errors':>6}")
    print(f"{'(always empty)':24} {empty['mean_score']:6.3f} {empty.get('f1', 0):5.2f} {0:6.2f}")
    for name, (gate, extract) in variants.items():
        m, preds, errors = run(val, gate, extract)
        report["variants"][name] = {"metrics": m, "predictions": preds, "errors": errors}
        kp = "   -" if m["store_precision"] is None else f"{m['store_precision']:.2f}"
        print(f"{name:24} {m['mean_score']:6.3f} {m.get('f1', 0):5.2f} {m.get('recall') or 0:6.2f} {m['store_recall']:6.2f} "
              f"{kp:>6} {m['critical_error_rate']:5.2f} {m['call_errors']:6d}")
    out = ROOT / "results"; out.mkdir(exist_ok=True)
    path = out / f"memory_experiment_{a.model.replace('/', '_')}.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print("predictions:", path)

if __name__ == "__main__":
    main()
