"""Validate datasets. python scripts/validate.py  (exit 1 on any error)
--freeze  record new test-set hashes in the manifest (only after a reviewed, deliberate test change)."""
import json, sys, pathlib, hashlib, itertools, re, difflib, collections
from jsonschema import Draft202012Validator as V
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evaluation"))
from metrics import score, amount_minor
errors, warnings = [], []
rows = []
for split in ["training","validation","test"]:
    for p in sorted((ROOT/"datasets"/split).glob("*.jsonl")) + sorted((ROOT/"supplement"/split).glob("*.jsonl")):
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            try: r = json.loads(line)
            except ValueError as e: errors.append(f"{p.name}:{n} bad JSON {e}"); continue
            if r.get("capability") != p.stem: errors.append(f"{r.get('id')} capability/file mismatch")
            r["_split"] = split; rows.append(r)
env = V(json.loads((ROOT/"schemas/record.schema.json").read_text()))
S = {}
for r in rows:
    c = r["capability"]; S.setdefault(c, json.loads((ROOT/f"schemas/{c}.schema.json").read_text()))
    body = {k:v for k,v in r.items() if k != "_split"}
    for e in env.iter_errors(body): errors.append(f"{r['id']} record: {e.message}")
    for key, field in [("input","input"),("context","context"),("output","expected_output"),("checks","checks")]:
        if key in S[c] and r[field] is not None:
            for e in V(S[c][key]).iter_errors(r[field]): errors.append(f"{r['id']} {field}: {e.message}")
    if (r["validation_status"] == "needs_human_review") != bool(r["review_note"]):
        errors.append(f"{r['id']} review_note/status mismatch")
    # the reference answer must pass its own scorer
    s = score(body, r["expected_output"])
    if s["score"] < 0.999: errors.append(f"{r['id']} reference scores {s['score']:.2f} {s.get('missing','')} {s.get('forbidden','')}")
    # copied spans must really be in the message
    msg = (r["input"].get("message") or "") + " " + (r["context"].get("previous_assistant_message") or "")
    for item in r["expected_output"].get("items", []) + r["expected_output"].get("transactions", []):
        for k in ("due_phrase","date_phrase","target_phrase","amount_text"):
            if item.get(k) and item[k].lower() not in msg.lower(): errors.append(f"{r['id']} {k} '{item[k]}' not in message")
        if item.get("amount_text") and amount_minor(item["amount_text"]) is None:
            errors.append(f"{r['id']} amount_text not parseable")
    if c == "next_action_recommendation":
        ids = {x["id"] for x in r["input"]["candidates"]} | {None}
        if not set(r["checks"]["acceptable_choices"]) <= ids: errors.append(f"{r['id']} unknown choice id")
    # ids referenced must exist in context
    refs = [(m.get("target_id"), "existing_memories") for m in r["expected_output"].get("memories", [])]
    refs += [(m.get("goal_id"), "active_goals") for m in r["expected_output"].get("items", []) if c == "goal_extraction"]
    for ref, key in refs:
        if ref and ref not in {x["id"] for x in r["context"].get(key, [])}: errors.append(f"{r['id']} dangling id {ref}")
dup_ids = [i for i, n in collections.Counter(r["id"] for r in rows).items() if n > 1]
if dup_ids: errors.append(f"duplicate ids {dup_ids}")
canon = lambda o: json.dumps(o, sort_keys=True, ensure_ascii=False)
near = []
def leaves(o):
    if isinstance(o, dict): return " ".join(leaves(v) for v in o.values())
    if isinstance(o, list): return " ".join(leaves(v) for v in o)
    return "" if o is None else str(o).lower()
def sim_text(a, b):
    return difflib.SequenceMatcher(None, leaves(a), leaves(b), autojunk=False).ratio()
by_cap = collections.defaultdict(list)
for r in rows: by_cap[r["capability"]].append(r)
for c, rs in by_cap.items():
    for a, b in itertools.combinations(rs, 2):
        x, y = canon([a["input"], a["context"]]), canon([b["input"], b["context"]])
        if x == y:
            errors.append(f"{a['id']} / {b['id']} duplicate or contradictory (same input+context)")
            continue
        ratio = min(sim_text(a["input"], b["input"]), sim_text([a["input"], a["context"]], [b["input"], b["context"]]))
        if ratio >= 0.75:
            cross, fam = a["_split"] != b["_split"], a["family"] == b["family"]
            near.append((c, a["id"], b["id"], round(ratio,2), cross, fam))
    fams = collections.defaultdict(set)
    for r in rs: fams[r["family"]].add(r["_split"])
    errors += [f"{c} family {f} spans {s}" for f, s in fams.items() if len(s) > 1]
# manifest hashes for held-out files
mp = ROOT/"dataset_manifest.json"
hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted((ROOT/"datasets/test").glob("*.jsonl"))}
if mp.exists() and "--freeze" not in sys.argv:
    old = json.loads(mp.read_text()).get("test_sha256", {})
    errors += [f"held-out file changed: {k}" for k in set(old)|set(hashes) if old.get(k) != hashes.get(k)]
if "--freeze" in sys.argv and not errors:
    m = json.loads(mp.read_text()) if mp.exists() else {}
    m["test_sha256"] = hashes; mp.write_text(json.dumps(m, indent=2) + "\n")
print(f"records={len(rows)} errors={len(errors)} near_duplicate_pairs={len(near)} cross_split_near={sum(n[4] for n in near)}")
for e in errors: print("ERROR", e)
for n in near: print("NEAR", n[0], n[1], n[2], n[3], "CROSS-SPLIT" if n[4] else "same-split", "same-family" if n[5] else "different-family")
if __name__ == "__main__": sys.exit(1 if errors else 0)
