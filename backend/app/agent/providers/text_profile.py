"""What Pacteus has learned about one chat model (text), measured by `app/agent/text_tune.py`.

The prompts, schemas and sampling defaults of this app were written against one family of models. Other models, even the same
GGUF from another quantiser, can need a different structured-output mode, a switch that stops them "thinking" out loud, or
different sampling to write well. Instead of per-model settings, the model is run on a slice of the app's own benchmark and
the settings that scored best are stored here, per vendor and model. Everything in this module is pure: no network, no database."""
from __future__ import annotations

import re
import zlib
from statistics import median
from typing import Any

from app.config import settings

VERSION = 1
STRUCTURED = ("native", "prompted")
ACC_SLACK = 1  # cases: two settings within this many correct answers count as equally accurate
FASTER_BY = 1.3  # a setting must be this many times faster to be preferred over the default when accuracy is equal
NO_THINK_TOKEN_RATIO = 0.7  # the "do not think" switch is adopted when it cuts the tokens spent by at least this much

# Sampling that the model makers (via Unsloth's guides) recommend for chat, per family. Values are priors, not rules: the
# tuning run checks that a model writes sensibly with them, and keeps the app's own defaults if they do better.
PRESETS: dict[str, dict[str, float]] = {
    "gemma": {"temperature": 1.0, "top_p": 0.95, "top_k": 64, "min_p": 0.0, "presence_penalty": 0.0, "repeat_penalty": 1.0},
    "qwen": {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0, "presence_penalty": 1.5, "repeat_penalty": 1.0},
    "llama": {"temperature": 0.6, "top_p": 0.9, "top_k": 40, "min_p": 0.0, "presence_penalty": 0.0, "repeat_penalty": 1.0},
    "mistral": {"temperature": 0.3, "top_p": 0.95, "top_k": 40, "min_p": 0.0, "presence_penalty": 0.0, "repeat_penalty": 1.0},
    "gpt-oss": {"temperature": 1.0, "top_p": 1.0, "top_k": 0, "min_p": 0.0, "presence_penalty": 0.0, "repeat_penalty": 1.0},
    "neutral": {"temperature": 0.7, "top_p": 0.9, "top_k": 40, "min_p": 0.05, "presence_penalty": 0.0, "repeat_penalty": 1.0},
}
_FAMILIES = (("gemma", "gemma"), ("qwen", "qwen"), ("gpt-oss", "gpt-oss"), ("llama", "llama"), ("mistral|ministral|magistral|mixtral", "mistral"))


# ------------------------------------------------------------------------------------------------ storage
def key(provider: str, model: str) -> str:
    return f"{provider}|{model}"


def peek(stored: dict[str, Any] | None, provider: str, model: str) -> dict[str, Any] | None:
    """What is stored, whether or not it is switched on."""
    prof = ((stored or {}).get("text_profiles") or {}).get(key(provider, model))
    return prof if isinstance(prof, dict) and prof.get("version") == VERSION else None


def get(stored: dict[str, Any] | None, provider: str, model: str) -> dict[str, Any] | None:
    """What applies: the stored profile, unless the user switched adaptation off."""
    return None if (stored or {}).get("adapt_text_to_model") is False else peek(stored, provider, model)


def put(stored: dict[str, Any], provider: str, model: str, prof: dict[str, Any]) -> None:
    stored.setdefault("text_profiles", {})[key(provider, model)] = prof


def forget(stored: dict[str, Any], provider: str, model: str) -> bool:
    return bool((stored.get("text_profiles") or {}).pop(key(provider, model), None))


def summary(prof: dict[str, Any] | None) -> dict[str, Any] | None:
    if not prof:
        return None
    return {
        "measured_at": prof.get("measured_at"),
        "structured": prof.get("structured"),
        "no_think": bool(prof.get("no_think")),
        "sampling": prof.get("sampling_name"),
        "score": prof.get("score"),
        "notes": list(prof.get("notes") or [])[:8],
    }


def new_profile(**fields: Any) -> dict[str, Any]:
    import time

    return {"version": VERSION, "measured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **fields}


# ------------------------------------------------------------------------------------------------ sampling presets
def app_default() -> dict[str, float]:
    """What the app used before any measuring: Qwen-style non-thinking chat sampling from the settings."""
    return {"temperature": 0.7, "top_p": 0.8, "top_k": float(settings.llm_top_k), "min_p": 0.0,
            "presence_penalty": float(settings.llm_presence_penalty), "repeat_penalty": 1.0}


def family_of(model: str) -> str | None:
    m = (model or "").lower()
    for pattern, name in _FAMILIES:
        if re.search(pattern, m):
            return name
    return None


def sampling_candidates(model: str) -> list[tuple[str, dict[str, float]]]:
    """Presets to try, most promising first, without duplicates: the family's recommendation, the app default, a neutral one."""
    out: list[tuple[str, dict[str, float]]] = []
    fam = family_of(model)
    if fam:
        out.append((fam, dict(PRESETS[fam])))
    out.append(("app default", app_default()))
    out.append(("neutral", dict(PRESETS["neutral"])))
    seen: list[dict[str, float]] = []
    unique = []
    for name, p in out:
        if p not in seen:
            seen.append(p)
            unique.append((name, p))
    return unique


# ------------------------------------------------------------------------------------------------ judging plain replies
_LEAK = re.compile(r"<think>|</think>|<\|[^>]{1,40}\|>|<start_of_turn>|<end_of_turn>|\[/?INST\]|<s>|</s>|<\|im_", re.I)


def prose_problems(text: str, max_chars: int = 420) -> list[str]:
    """Why a short plain-text reply is not what the app wants (empty list: fine)."""
    t = (text or "").strip()
    if not t:
        return ["empty reply"]
    out: list[str] = []
    if _LEAK.search(t):
        out.append("leaked template or reasoning markup")
    if t[:1] in "{[`" or t.startswith("```"):
        out.append("answered with code or JSON instead of prose")
    if len(t) > max_chars:
        out.append(f"too long ({len(t)} characters for a two-sentence reply)")
    words = re.findall(r"\w+", t.lower())
    grams = [" ".join(words[i : i + 4]) for i in range(max(len(words) - 3, 0))]
    if grams and max(grams.count(g) for g in set(grams)) >= 3:
        out.append("repeats itself")
    elif len(t) > 160 and len(zlib.compress(t.encode())) / len(t.encode()) < 0.28:
        out.append("repeats itself")
    letters = [c for c in t if c.isalpha()]
    if letters and sum(c.isascii() for c in letters) / len(letters) < 0.85:
        out.append("drifted out of English")
    return out


# ------------------------------------------------------------------------------------------------ choices
def choose_structured(rows: dict[str, dict[str, Any]], default: str = "native") -> tuple[str, str]:
    """rows: mode -> {"n", "ok", "ms"}. The more accurate mode wins; when they are level the faster one does, but only if
    clearly faster (grammar-constrained output can be slow on models with very large vocabularies)."""
    have = {m: r for m, r in rows.items() if r.get("n")}
    if not have:
        return default, "no data"
    best = max(r["ok"] for r in have.values())
    level = {m: r for m, r in have.items() if r["ok"] >= best - ACC_SLACK}
    if len(level) == 1:
        m = next(iter(level))
        if m != default and default in have:
            return m, f"{m} answered {have[m]['ok']} of {have[m]['n']} correctly against {have[default]['ok']} for {default}"
        return m, "most accurate"
    base = default if default in level else next(iter(level))
    faster = min(level, key=lambda m: level[m]["ms"])
    if faster != base and level[faster]["ms"] * FASTER_BY <= level[base]["ms"]:
        return faster, f"as accurate as {base} and {level[base]['ms'] / max(level[faster]['ms'], 1):.1f}x faster"
    return base, "equally accurate; keeping the default"


def adopt_no_think(base: dict[str, Any], variant: dict[str, Any]) -> tuple[bool, str]:
    """The model may be 'thinking' out loud although it was told not to: adopt the switch that stops it when that clearly
    cuts the tokens spent without costing accuracy."""
    if not variant.get("n") or not base.get("n"):
        return False, "not measured"
    if variant["ok"] < base["ok"] - ACC_SLACK:
        return False, "the switch made answers worse"
    if base["tokens"] > 0 and variant["tokens"] <= base["tokens"] * NO_THINK_TOKEN_RATIO:
        return True, f"it spent {base['tokens']:.0f} tokens per answer, {variant['tokens']:.0f} with the switch"
    return False, "it was not thinking out loud"


def choose_sampling(rows: dict[str, dict[str, Any]], order: list[str]) -> tuple[str, str]:
    """rows: name -> {"passed", "total"}; the first in `order` among the best-scoring."""
    best = max(rows[n]["passed"] for n in order if n in rows)
    for n in order:
        if n in rows and rows[n]["passed"] >= best:
            return n, ("every preset wrote sensibly; using the recommended one" if all(r["passed"] >= best for r in rows.values()) else "wrote best")
    return order[0], "default"


def clamp_json_tokens(observed_max: int) -> int:
    return int(min(1536, max(384, observed_max * 4 + 128)))


def clamp_text_tokens(observed_max: int) -> int:
    return int(min(1024, max(256, observed_max * 4 + 64)))


def median_or(values: list[float], default: float = 0.0) -> float:
    return float(median(values)) if values else default
