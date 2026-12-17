"""Load a split and convert it to DSPy examples. Run: python scripts/load_dspy.py commitment_extraction"""
import json, os, pathlib, sys
import dspy
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "evaluation"), str(ROOT / "scripts")]
from metrics import score, schema
from instructions import INSTRUCTIONS

def load(capability, split, allow_test=False, include_needs_review=False):
    if split == "test" and not allow_test:
        raise PermissionError("Test split is held out. Pass allow_test=True only for a final, frozen-program evaluation.")
    path = ROOT / "datasets" / split / f"{capability}.jsonl"
    paths = [path]
    extra = ROOT / "supplement" / split / f"{capability}.jsonl"
    if split != "test" and extra.exists() and os.getenv("PERSONAL_OS_SUPPLEMENT", "1") != "0":
        paths.append(extra)
    rows = [json.loads(l) for p in paths for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    return [r for r in rows if r["validation_status"] != "rejected"
            and (include_needs_review or r["validation_status"] != "needs_human_review")]

def to_examples(rows):
    return [dspy.Example(input=r["input"], context=r["context"], output=r["expected_output"],
                         record=r).with_inputs("input", "context") for r in rows]

def program(capability):
    fmt = json.dumps(schema(capability)["output"], separators=(",", ":"))
    sig = dspy.Signature(
        {"input": (dict, dspy.InputField()), "context": (dict, dspy.InputField()), "output": (dict, dspy.OutputField())},
        INSTRUCTIONS[capability] + " Output JSON schema: " + fmt)
    return dspy.Predict(sig)

def metric(example, pred, trace=None):
    s = score(example.record, pred.output)
    return s["score"] >= 0.99 if trace is not None else s["score"]   # strict when bootstrapping demos

if __name__ == "__main__":
    cap = sys.argv[1] if len(sys.argv) > 1 else "commitment_extraction"
    train = to_examples(load(cap, "training"))
    dev = to_examples(load(cap, "validation"))
    print(cap, "train", len(train), "validation", len(dev))
    print(train[0].inputs().toDict(), "->", train[0].output)
    # Local model (LM Studio example). Uncomment:
    # dspy.configure(lm=dspy.LM("openai/<model-id>", api_base="http://localhost:1234/v1", api_key="lm-studio", temperature=0))
    # evaluate = dspy.Evaluate(devset=dev, metric=metric)
    # evaluate(program(cap))                                   # 1. baseline first
    # opt = dspy.BootstrapFewShot(metric=metric, max_bootstrapped_demos=3, max_labeled_demos=3)
    # tuned = opt.compile(program(cap), trainset=train)        # 2. training split only
    # evaluate(tuned); tuned.save(f"{cap}.v1.json")            # 3. select on validation
