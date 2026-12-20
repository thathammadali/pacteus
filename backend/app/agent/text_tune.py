"""Tune the chat model to this app by measuring it on the app's own benchmark.

A slice of `agent/evaluation/benchmarks/suites.json` (intent routing and commitment extraction, run through the real prompts,
schemas and validators) is answered by the model under different settings, plus a few short plain-text replies. The settings
that score best are stored (`providers/text_profile.py`) and the provider reads them from then on. Local models only:
hosted vendors already work with the defaults.

About 40 calls, a minute or two on a local model. Background, one at a time, cancellable. Nothing is saved unless it finishes."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.agent.providers import config_service, registry, text_profile as tp
from app.agent.providers.base import ProviderResponse
from app.agent.providers.pydantic_ai_provider import PydanticAIProvider
from app.infrastructure import db as db_mod
from app.infrastructure.models import LLMConfig

log = logging.getLogger("pacteus.tune")

SUITES_PATH = Path(__file__).resolve().parent / "evaluation" / "benchmarks" / "suites.json"
N_INTENT, N_COMMIT = 6, 5
DEADLINE_S = 25 * 60
EST_CALLS = 42

PROSE_SYSTEM = (
    "You are Pacteus, a calm personal assistant. Reply in at most two short sentences of plain text. No lists, no markdown, no JSON."
)
PROSE_PROBES = (
    "I skipped the gym again today and I feel bad about it.",
    "Give me a one-sentence nudge to drink some water.",
    "In two sentences, what does it mean for a task to be urgent but not important?",
)


class _Stop(Exception):
    pass


class TuneError(Exception):
    pass


@dataclass
class Job:
    state: str = "idle"  # idle | running | done | error | cancelled
    phase: str = ""
    done: int = 0
    total: int = EST_CALLS
    lines: list[str] = field(default_factory=list)
    error: str = ""
    started: float = 0.0
    finished: float = 0.0
    cancel: bool = False
    task: asyncio.Task | None = None

    def tick(self, n: int = 1) -> None:
        self.done = min(self.done + n, max(self.total - 1, 0))

    def say(self, text: str) -> None:
        self.lines.append(text)


_job = Job()


def status() -> dict[str, Any]:
    j = _job
    end = j.finished or time.monotonic()
    return {"state": j.state, "phase": j.phase, "done": j.done, "total": j.total, "lines": list(j.lines), "error": j.error,
            "seconds": round(end - j.started, 1) if j.started else 0.0}


def start() -> dict[str, Any]:
    if _job.state == "running":
        return status()
    _job.__init__()  # type: ignore[misc]
    _job.state, _job.started = "running", time.monotonic()
    _job.task = asyncio.get_running_loop().create_task(_run(_job))
    return status()


def cancel() -> dict[str, Any]:
    if _job.state == "running":
        _job.cancel = True
    return status()


# ------------------------------------------------------------------------------------------------ measuring
class Meter:
    """A provider that records what every call cost, so the benchmark's own scoring functions can be reused as they are."""

    def __init__(self, job: Job, variant: dict[str, Any]) -> None:
        self.job = job
        self.inner = PydanticAIProvider(profile_override=variant)
        self.ms: list[float] = []
        self.tokens: list[int] = []
        self.failures = 0

    def _check(self) -> None:
        if self.job.cancel:
            raise _Stop("cancelled")
        if time.monotonic() - self.job.started > DEADLINE_S:
            raise _Stop("This model is too slow to measure here (over 25 minutes). A smaller or faster model may suit Pacteus better.")

    async def _timed(self, coro_factory) -> ProviderResponse:
        self._check()
        t0 = time.perf_counter()
        try:
            resp: ProviderResponse = await coro_factory()
        except Exception:
            self.failures += 1
            self.ms.append((time.perf_counter() - t0) * 1000)
            self.job.tick()
            raise
        self.ms.append(float(resp.latency_ms or (time.perf_counter() - t0) * 1000))
        self.tokens.append(int(resp.completion_tokens or 0))
        self.job.tick()
        return resp

    async def complete_json(self, **kw: Any) -> ProviderResponse:
        return await self._timed(lambda: self.inner.complete_json(**kw))

    async def complete_text(self, **kw: Any) -> ProviderResponse:
        return await self._timed(lambda: self.inner.complete_text(**kw))

    def row(self, n: int, ok: int) -> dict[str, Any]:
        return {"n": n, "ok": ok, "ms": tp.median_or(self.ms), "tokens": (sum(self.tokens) / len(self.tokens)) if self.tokens else 0.0,
                "max_tokens": max(self.tokens) if self.tokens else 0, "failures": self.failures}


def _pick(cases: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
    """Evenly spread cases: the suites mix positive and negative ones throughout."""
    if len(cases) <= n:
        return list(cases)
    step = len(cases) / n
    return [cases[int(i * step)] for i in range(n)]


async def _score_json(job: Job, variant: dict[str, Any], intents: list, commits: list) -> tuple[dict[str, Any], list[str]]:
    from app.agent.evaluation import benchmark_all as bench  # the app's own scoring of the app's own prompts

    meter = Meter(job, variant)
    r1, miss1 = await bench.eval_intent_routing(meter, intents)  # type: ignore[arg-type]
    r2, miss2 = await bench.eval_commitment_extraction(meter, commits)  # type: ignore[arg-type]
    ok = round(r1 * len(intents)) + round(r2 * len(commits))
    return meter.row(len(intents) + len(commits), ok), miss1 + miss2


async def _score_prose(job: Job, variant: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    meter = Meter(job, variant)
    passed, problems = 0, []
    for prompt in PROSE_PROBES:
        try:
            resp = await meter.complete_text(system_prompt=PROSE_SYSTEM, user_prompt=prompt, temperature=0.7)
            found = tp.prose_problems(resp.content)
        except _Stop:
            raise
        except Exception as exc:
            found = [f"no reply ({str(exc)[:80]})"]
        passed += not found
        problems += found
    row = meter.row(len(PROSE_PROBES), passed)
    row.update(passed=passed, total=len(PROSE_PROBES))
    return row, problems


async def _measure(job: Job, rt: registry.LLMRuntime) -> dict[str, Any]:
    suites = json.loads(SUITES_PATH.read_text(encoding="utf-8"))
    intents, commits = _pick(suites["intent_routing"], N_INTENT), _pick(suites["commitment_extraction"], N_COMMIT)
    notes: list[str] = []
    default_mode = rt.spec.structured if rt.spec.structured in tp.STRUCTURED else "native"

    job.phase = "Waking the model up"
    probe = Meter(job, {})
    try:
        warm = await probe.complete_text(system_prompt="Reply with one word.", user_prompt="Say OK.", temperature=0.0)
    except _Stop:
        raise
    except Exception as exc:
        raise TuneError(f"Could not get an answer from {rt.model}: {str(exc)[:200]}") from None
    job.say(f"Model answered in {warm.latency_ms / 1000:.1f}s (the first call includes loading it).")

    # 1. native (the server enforces the schema) or prompted (schema in the prompt, checked here)?
    job.phase = "Comparing structured-output modes"
    rows: dict[str, dict[str, Any]] = {}
    misses: dict[str, list[str]] = {}
    for mode in tp.STRUCTURED:
        rows[mode], misses[mode] = await _score_json(job, {"structured": mode}, intents, commits)
    structured, why = tp.choose_structured(rows, default_mode)
    job.say("Structured output: " + ", ".join(f"{m} {r['ok']}/{r['n']} right, {r['ms'] / 1000:.1f}s per call" for m, r in rows.items()) + f". Using {structured}: {why}.")
    if structured != default_mode:
        notes.append(f"Structured output uses the {structured} mode ({why}).")
    base = rows[structured]

    # 2. is it thinking out loud although it was told not to?
    job.phase = "Checking whether it thinks out loud"
    no_think = False
    if base["tokens"] > 120:
        variant_row, _m = await _score_json(job, {"structured": structured, "no_think": True}, intents, commits)
        no_think, why_nt = tp.adopt_no_think(base, variant_row)
        job.say(f"'Do not think' switch: {'adopted' if no_think else 'not needed'} ({why_nt}).")
        if no_think:
            notes.append(f"A do-not-think switch is sent with every request ({why_nt}).")
            base = variant_row
    else:
        job.say(f"It answers directly (about {base['tokens']:.0f} tokens per answer), so no switch is needed.")

    # 3. which sampling writes plain replies best?
    job.phase = "Trying sampling settings for plain replies"
    cands = tp.sampling_candidates(rt.model)
    prose: dict[str, dict[str, Any]] = {}
    problems: dict[str, list[str]] = {}
    for name, preset in cands:
        prose[name], problems[name] = await _score_prose(job, {"structured": structured, "no_think": no_think, "sampling": preset})
    order = [n for n, _p in cands]
    sampling_name, why_s = tp.choose_sampling(prose, order)
    preset = dict(next(p for n, p in cands if n == sampling_name))
    job.say("Plain replies: " + ", ".join(f"{n} {r['passed']}/{r['total']}" for n, r in prose.items()) + f". Using {sampling_name}: {why_s}.")
    for n, found in problems.items():
        if found and n != sampling_name:
            notes.append(f"{n} sampling failed a plain-reply check: {found[0]}.")

    json_cap = tp.clamp_json_tokens(base["max_tokens"])
    text_cap = tp.clamp_text_tokens(prose[sampling_name]["max_tokens"])
    wrong = misses[structured][:3]
    if wrong:
        notes.append(f"Still wrong on {len(misses[structured])} of {base['n']} benchmark cases (e.g. {wrong[0][:90]}).")
    score = f"{base['ok']}/{base['n']}"
    job.say(f"Benchmark slice: {score} correct. Answers are limited to {json_cap} (structured) and {text_cap} (plain) tokens.")
    return tp.new_profile(
        structured=structured, no_think=no_think, sampling=preset, sampling_name=sampling_name, max_tokens_json=json_cap,
        max_tokens_text=text_cap, score=score, notes=notes,
        evidence={"structured": rows, "prose": {n: {k: v for k, v in r.items() if k in ("passed", "total", "ms")} for n, r in prose.items()}},
    )


async def _run(job: Job) -> None:
    try:
        with db_mod.SessionLocal() as db:
            stored = config_service.load_stored(db)
        rt = registry.build_runtime({**stored, "adapt_text_to_model": False})  # nothing measured applies while measuring
        job.say(f"Tuning for {rt.model} ({rt.spec.label}).")
        prof = await _measure(job, rt)
        job.phase = "Saving"
        with db_mod.SessionLocal() as db:
            fresh = config_service.load_stored(db)
            tp.put(fresh, rt.provider, rt.model, prof)
            row = db.get(LLMConfig, "default")
            if row is None:
                row = LLMConfig(id="default", config={})
                db.add(row)
            row.config = fresh
            db.commit()
        registry.apply_stored(fresh)
        job.done, job.state, job.phase = job.total, "done", "Done"
    except _Stop as exc:
        if str(exc) == "cancelled":
            job.state, job.phase = "cancelled", "Cancelled"
        else:
            job.state, job.error, job.phase = "error", str(exc), "Stopped"
    except TuneError as exc:
        job.state, job.error, job.phase = "error", str(exc), "Stopped"
    except Exception:  # pragma: no cover
        log.exception("text tuning failed")
        job.state, job.error, job.phase = "error", "Tuning failed unexpectedly; see the server log.", "Stopped"
    finally:
        job.finished = time.monotonic()
