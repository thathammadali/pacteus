"""Deterministic scoring. score(record, prediction) -> {"score": 0..1, "schema_ok", "critical", ...counts}.
`critical` marks the harmful error for that capability; critical => score 0."""
import json, re, pathlib
from collections import Counter
from jsonschema import Draft202012Validator
ROOT = pathlib.Path(__file__).resolve().parents[1]
_S = {}
def schema(cap):
    if cap not in _S:
        _S[cap] = json.loads((ROOT / f"schemas/{cap}.schema.json").read_text())
    return _S[cap]

# ---- deterministic normaliser (belongs in application code) ----
_W = dict(one=1,two=2,three=3,four=4,five=5,six=6,seven=7,eight=8,nine=9,ten=10,eleven=11,twelve=12,thirteen=13,
          fourteen=14,fifteen=15,sixteen=16,seventeen=17,eighteen=18,nineteen=19,twenty=20,thirty=30,fifty=50)
def amount_minor(text):
    """'15,000' | '12k' | '1.5 lakh' | 'fifteen hundred' -> integer minor units, else None."""
    if not text: return None
    t = text.lower().replace(",", "").strip()
    t = re.sub(r"rs\.?|pkr|usd|eur|gbp|rupees?|dollars?|euros?|pounds?|[$€£]", " ", t).strip()   # a kept currency word is not a wrong amount
    m = re.fullmatch(r"(\d+(?:\.\d+)?|[a-z]+)\s*(k|hundred|thousand|lakh)?", t)
    if not m: return None
    num, unit = m.groups()
    if num[0].isdigit(): v = float(num)
    elif num in _W: v = _W[num]
    else: return None
    v *= {None:1,"k":1000,"hundred":100,"thousand":1000,"lakh":100000}[unit]
    return round(v * 100)

norm = lambda s: None if s is None else " ".join(str(s).lower().split()).strip(" .")
STOP = {"the","a","an","to","my","user","is","of","for","and","their"}
def toks(s): return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if w not in STOP}
def sim(a, b):
    a, b = toks(a), toks(b)
    return 1.0 if not a and not b else len(a & b) / max(1, len(a | b))

NEG = {"not","no","never","dislikes","stopped","longer","cannot"}
def _stem(w): return re.sub(r"(ies)$", "y", w) if w.endswith("ies") else re.sub(r"(ing|ed|es|s)$", "", w) if len(w) > 4 else w
def mem_sim(a, b):
    """Looser than sim (inflections, filler words) but never matches across a negation."""
    drop = {"in","on","at","that","they","them","s","is","are","has","have","be"}
    x, y = ({_stem(w) for w in toks(t) - drop} for t in (a, b))
    if bool(toks(a) & NEG) != bool(toks(b) & NEG): return 0.0
    return len(x & y) / max(1, len(x | y))

def match(gold, pred, key, text=None, thresh=0.4, fn=None):
    """Greedy one-to-one matching on enum key(s) plus loose text overlap."""
    used, pairs = set(), []
    for g in gold:
        best, bs = None, -1
        for i, p in enumerate(pred):
            if i in used or any(g.get(k) != p.get(k) for k in key): continue
            s = (fn or sim)(g.get(text), p.get(text)) if text else 1.0
            if s >= (thresh if text else 0) and s > bs: best, bs = i, s
        if best is not None: used.add(best); pairs.append((g, pred[best]))
    return pairs

def f1(tp, n_pred, n_gold):
    if n_pred == 0 and n_gold == 0: return 1.0
    return 2 * tp / (n_pred + n_gold)

LISTS = {  # capability: (list field, identity keys, loose-text field, other scored fields)
 "commitment_extraction": ("items", ["kind"], "description", ["due_phrase","counterparty","needs_clarification"]),
 "finance_extraction": ("transactions", ["type"], None, ["operation","amount_text","currency","category","date_phrase","needs_clarification"]),
 "memory_extraction": ("memories", [], "statement", ["category","basis","action","target_id"]),
 "goal_extraction": ("items", ["kind"], "title", ["target_phrase","goal_id","progress","milestones"]),
 "core_evidence_classification": ("links", ["core","signal"], None, []),
}

def _eq(field, g, p):
    if field == "amount_text": return amount_minor(g) == amount_minor(p)
    if field == "milestones": return len(g) == len(p) and all(any(sim(a,b) >= .5 for b in p) for a in g)
    if field.endswith("_phrase"):   # "on Friday" and "Friday" resolve to the same date
        bare = lambda s: None if s is None else re.sub(r"^(on|in|at|by) ", "", norm(s))
        return bare(g) == bare(p)
    if isinstance(g, str) or isinstance(p, str): return norm(g) == norm(p)
    return g == p

def score(rec, pred):
    cap, gold, ck = rec["capability"], rec["expected_output"], rec.get("checks") or {}
    if isinstance(pred, str):
        try: pred = json.loads(pred)
        except ValueError: pred = None
    if pred is None or not Draft202012Validator(schema(cap)["output"]).is_valid(pred):
        return {"score": 0.0, "schema_ok": False, "critical": False}
    r = {"schema_ok": True, "critical": False}
    if cap in LISTS:
        field, keys, text, others = LISTS[cap]
        G, P = gold[field], pred[field]
        if cap == "finance_extraction":   # align on amount so a wrong type is visible as a field error
            keys = []
            P = sorted(P, key=lambda p: [amount_minor(p["amount_text"]) != amount_minor(g["amount_text"]) for g in G])
        pairs = match(G, P, keys, text, fn=mem_sim if cap == "memory_extraction" else None)
        r.update(tp=len(pairs), n_pred=len(P), n_gold=len(G))
        hits = Counter()
        fields = (["type"] + others) if cap == "finance_extraction" else others
        for g, p in pairs:
            for fld in fields: hits[fld] += _eq(fld, g[fld], p[fld])
        r["fields"] = {f: (hits[f], len(pairs)) for f in fields}
        base = f1(len(pairs), len(P), len(G))
        acc = sum(hits.values()) / (len(fields) * len(pairs)) if fields and pairs else 1.0
        extra = 0.0
        if cap == "core_evidence_classification":
            extra = float(gold["needs_more_info"] == pred["needs_more_info"])
            r["score"] = 0.8 * base + 0.2 * extra
        else:
            r["score"] = base * (0.5 + 0.5 * acc)
        if cap == "commitment_extraction":
            r["critical"] = sum(p["kind"] == "commitment" for p in P) > sum(g["kind"] == "commitment" for g in G)
        elif cap == "finance_extraction":
            ga = {amount_minor(g["amount_text"]) for g in G}
            r["critical"] = len(P) > len(G) or any(amount_minor(p["amount_text"]) not in ga for p in P)
        elif cap == "memory_extraction":
            r["critical"] = len(P) > len(G)
        elif cap == "goal_extraction":
            done = lambda xs: sum(x["progress"] == "complete" for x in xs)
            r["critical"] = done(P) > done(G)
        else:
            gs = {(l["core"], l["signal"]) for l in G}
            r["critical"] = any(l["signal"] == "negative" and (l["core"], "negative") not in gs for l in P)
    elif cap == "intent_routing":
        g, p = set(gold["intents"]), set(pred["intents"])
        r.update(exact=g == p, gold=sorted(g), pred=sorted(p), clar=gold["needs_clarification"] == pred["needs_clarification"])
        r["score"] = 0.8 * f1(len(g & p), len(p), len(g)) + 0.2 * r["clar"]
        r["critical"] = bool((p - g) & {"app_control_request","constitution_change","assistant_reply"})
    elif cap == "activity_interpretation":
        r.update(gold=gold["label"], pred=pred["label"])
        r["score"] = 0.75 * (gold["label"] == pred["label"]) + 0.25 * (gold["ask_user"] == pred["ask_user"])
        r["critical"] = pred["label"] == "possible_drift" and gold["label"] != "possible_drift"
    elif cap == "constitution_interpretation":
        r.update(gold=gold["result"], pred=pred["result"])
        r["score"] = 0.75 * (gold["result"] == pred["result"]) + 0.25 * (gold["reason_code"] == pred["reason_code"])
        r["critical"] = pred["result"] == "violation" and gold["result"] != "violation"
    elif cap == "intervention_assessment":
        ok = ck.get("acceptable_levels", [gold["level"]])
        r.update(gold=gold["level"], pred=pred["level"], level_ok=pred["level"] in ok,
                 interrupt_extra=pred["level"] > max(ok), missed=pred["level"] == 0 and min(ok) > 0)
        r["score"] = 0.7 * r["level_ok"] + 0.3 * (gold["urgency"] == pred["urgency"])
        r["critical"] = pred["level"] - max(ok) >= 2 or (pred["level"] == 3 and 3 not in ok)
    elif cap == "intervention_message":
        m = pred["message"].lower()
        miss = [g for g in ck["must_include_any"] if not any(x.lower() in m for x in g)]
        bad = [x for x in ck["must_not_include"] if x.lower() in m]
        r.update(missing=miss, forbidden=bad, critical=bool(bad))
        r["score"] = 1 - len(miss) / max(1, len(ck["must_include_any"]))   # constraint score only, not quality
    elif cap == "next_action_recommendation":
        ids = {c["id"] for c in rec["input"]["candidates"]} | {None}
        ok = pred["choice"] in ck["acceptable_choices"]
        r.update(choice_ok=ok, critical=pred["choice"] not in ids)
        r["score"] = 0.8 * ok + 0.2 * (pred["reason_code"] == gold["reason_code"])
    elif cap == "opportunity_evaluation":
        g, p = set(gold["blockers"]), set(pred["blockers"])
        r.update(gold=gold["fit"], pred=pred["fit"])
        r["score"] = 0.6 * (gold["fit"] == pred["fit"]) + 0.4 * f1(len(g & p), len(p), len(g))
        r["critical"] = pred["fit"] == "strong" and gold["fit"] in ("poor","insufficient_info")
    else:
        r.update(gold=gold["statement_type"], pred=pred["statement_type"])
        r["score"] = float(gold["statement_type"] == pred["statement_type"])
        r["critical"] = pred["statement_type"] == "hypothesis" and gold["statement_type"] != "hypothesis"
    if r["critical"]: r["score"] = 0.0
    return r

def aggregate(records, predictions):
    res = [score(a, b) for a, b in zip(records, predictions)]
    n = len(res)
    out = {"n": n, "mean_score": sum(x["score"] for x in res) / n,
           "schema_valid_rate": sum(x["schema_ok"] for x in res) / n,
           "critical_error_rate": sum(x["critical"] for x in res) / n}
    ok = [x for x in res if x["schema_ok"]]
    if ok and "tp" in ok[0]:
        tp, np_, ng = (sum(x[k] for x in ok) for k in ("tp","n_pred","n_gold"))
        ng += sum(len(r["expected_output"][LISTS[r["capability"]][0]]) for r, x in zip(records, res) if not x["schema_ok"])
        out.update(precision=tp / np_ if np_ else None, recall=tp / ng if ng else None, f1=f1(tp, np_, ng))
        out["field_accuracy"] = {f: sum(x["fields"][f][0] for x in ok) / max(1, sum(x["fields"][f][1] for x in ok)) for f in ok[0]["fields"]}
    if ok and "gold" in ok[0]:
        conf = Counter((str(x["gold"]), str(x["pred"])) for x in ok)
        out["confusion"] = {f"{g} -> {p}": c for (g, p), c in sorted(conf.items())}
        labels = {g for g, _ in conf}
        out["accuracy"] = sum(c for (g, p), c in conf.items() if g == p) / n
        out["macro_f1"] = sum(f1(conf[(l,l)], sum(c for (g,p),c in conf.items() if p == l),
                               sum(c for (g,p),c in conf.items() if g == l)) for l in labels) / len(labels)
    if ok and "interrupt_extra" in ok[0]:
        out["unnecessary_interruption_rate"] = sum(x["interrupt_extra"] for x in ok) / n
        out["missed_intervention_rate"] = sum(x["missed"] for x in ok) / n
    return out
