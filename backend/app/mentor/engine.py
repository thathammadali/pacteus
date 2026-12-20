"""The mentor: decides when to speak up, how firmly, and has the model say it in its own words.

How firm is not a setting; it follows the situation:
- how much is going wrong (more pressing signals allow more nudges per day, 2 to 5),
- how often the same thing was already raised without an answer (level 1 asks why, level 2 names the pattern and that it was
  asked before, level 3 holds them to it and asks for a decision: do it, move it, hand it off or drop it),
- what they answered before ("last time you said the landlord was away"), so it does not nag about something explained.
Good news is named too, at most every few days.

One question at a time: while a follow-up waits for an answer, no new one is opened; an unanswered one is raised again
(same thread, next level) after a pause. Nothing is sent in quiet hours. Delivery uses the normal intervention path, which
reaches the chat, the desktop notification and the mascot bubble; `speak` makes the desktop read it aloud, and the phone
app shows it as a notification.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.agent.core import settings as agent_settings
from app.agent.providers.base import ModelProvider, ProviderUnavailableError, StructuredOutputError
from app.agent.providers.pydantic_ai_models import MentorMessageOutput
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import Intervention
from app.mentor.signals import Signal, detect

log = logging.getLogger(__name__)

MIN_GAP = timedelta(minutes=90)
WAIT_FOR_ANSWER = timedelta(hours=4)
REPEAT_AFTER = {1: timedelta(hours=24), 2: timedelta(hours=36), 3: timedelta(hours=48)}
ANSWERED_REST = timedelta(days=3)
PRAISE_EVERY = timedelta(days=3)

TONE = {
    1: "First time raising this. Curious and kind: say what you noticed in one sentence, then ask why.",
    2: "You asked about this before and it has not changed. Be direct: name the pattern, mention you asked before, ask what is really going on.",
    3: "Raised several times without change. Firm but respectful, like a coach who believes in them: hold them to it and ask for a decision now (do it, move it to a real date, hand it off, or drop it). Offer one concrete next step.",
}

SYSTEM = """You are Pacteus, a personal mentor who knows the user's records. Write ONE short message (max 3 sentences, plain text, no lists) about the situation below.
{tone}
Use the facts exactly; never invent numbers or names. If they explained this before, build on what they said instead of asking the same thing.
If the earlier answer already covers it and nothing changed since, return send=false.
Return JSON {{"send": true|false, "message": "..."}}."""

PRAISE = "Something went well. Name it specifically in one or two sentences and ask what made it work. No lecture."


def _ago(now: datetime, dt: datetime | None) -> timedelta:
    d = ensure_utc(dt)
    return timedelta(days=9999) if d is None else now - d


def _history(db: Session, now: datetime) -> list[Intervention]:
    return (db.query(Intervention).filter(Intervention.category == "mentor", Intervention.created_at >= now - timedelta(days=30))
            .order_by(Intervention.created_at.desc()).all())


def _daily_cap(signals: list[Signal]) -> int:
    pressing = sum(1 for s in signals if s.priority >= 60 and not s.praise)
    return 2 + min(3, pressing // 2)


def choose(db: Session, signals: list[Signal], now: datetime, skips: dict[str, str]) -> tuple[Signal, int, list[str]] | None:
    """-> (signal, level, what they answered before) or None when it is better to stay quiet."""
    hist = _history(db, now)
    if not signals:
        return None
    if sum(1 for iv in hist if _ago(now, iv.updated_at) < timedelta(hours=24)) >= _daily_cap(signals):
        return None
    if hist and _ago(now, max(ensure_utc(iv.updated_at) for iv in hist)) < MIN_GAP:
        return None
    waiting = [iv for iv in hist if iv.lifecycle_state in ("active", "updated", "pending") and iv.requires_response]
    if waiting and all(_ago(now, iv.updated_at) < WAIT_FOR_ANSWER for iv in waiting):
        return None  # one open question at a time
    best: tuple[float, Signal, int, list[str]] | None = None
    last_praise = next((iv for iv in hist if (iv.source_context or {}).get("praise")), None)
    for s in signals:
        if s.praise and last_praise is not None and _ago(now, last_praise.created_at) < PRAISE_EVERY:
            continue
        if s.key in skips and _ago(now, datetime.fromisoformat(skips[s.key])) < REPEAT_AFTER[1]:
            continue
        mine = [iv for iv in hist if (iv.source_context or {}).get("signal") == s.key]
        answers = [str((iv.source_context or {}).get("answer")) for iv in mine if (iv.source_context or {}).get("answer")]
        last = mine[0] if mine else None
        unanswered = [iv for iv in mine if not (iv.source_context or {}).get("answer")]
        level = min(3, 1 + len(unanswered)) if not s.praise else 1
        if last is not None:
            if (last.source_context or {}).get("answer") and _ago(now, last.resolved_at or last.updated_at) < ANSWERED_REST:
                continue
            if _ago(now, last.updated_at) < REPEAT_AFTER[min(3, max(1, level - 1))]:
                continue
        score = s.priority * (1 + 0.15 * (level - 1))
        if best is None or score > best[0]:
            best = (score, s, level, answers[:3])
    return None if best is None else (best[1], best[2], best[3])


async def write(provider: ModelProvider, s: Signal, level: int, answers: list[str], memories: list[str]) -> str | None:
    system = SYSTEM.format(tone=PRAISE if s.praise else TONE[level])
    payload = {"situation": s.facts, "what_you_want_to_know": s.ask, "their_earlier_answers": answers, "related_memories": memories}
    try:
        resp = await provider.complete_json(capability="mentor_message", system_prompt=system, user_payload=payload,
                                            json_schema=MentorMessageOutput.model_json_schema(), demos=None, temperature=0.0)
        out = MentorMessageOutput.model_validate(resp.content)
    except (ProviderUnavailableError, StructuredOutputError, ValueError) as exc:
        log.info("mentor writing fell back to the plain wording: %s", exc)
        return f"{s.facts} {s.ask}"
    if not out.send:
        return None
    return out.message.strip() or f"{s.facts} {s.ask}"


async def tick(db: Session, provider: ModelProvider | None = None, *, now: datetime | None = None, force: bool = False) -> Intervention | None:
    """Called every few minutes by the background loop. Sends at most one follow-up."""
    from app.agent.providers.factory import get_default_provider
    from app.identity import service as identity_svc
    from app.interventions import service as intervention_svc
    from app.interventions.pipeline import is_in_quiet_hours
    from app.memory import service as memory_svc
    from app.infrastructure.telemetry import get_or_create_settings

    from app.config import settings as app_settings

    now = now or utc_now()
    cfg = agent_settings.load(db)
    mcfg = cfg["mentor"]
    if not mcfg.get("enabled", True) or (app_settings.chat_engine or "agent").lower() != "agent":
        return None
    st = get_or_create_settings(db)
    tz = identity_svc.get_or_create_profile(db).timezone or "UTC"
    if not force and is_in_quiet_hours(now, st.quiet_hours_start, st.quiet_hours_end, tz):
        return None
    _snap, signals = detect(db, now=now)
    skips: dict[str, str] = dict((cfg.get("mentor_skips") or {})) if isinstance(cfg.get("mentor_skips"), dict) else {}
    picked = choose(db, signals, now, skips)
    if picked is None:
        return None
    s, level, answers = picked
    try:
        mems = [m["statement"] for m in memory_svc.search_memories(db, s.facts, limit=4)]
    except Exception:  # noqa: BLE001
        mems = []
    text = await write(provider or get_default_provider(), s, level, answers, mems)
    if text is None:
        skips[s.key] = now.isoformat()
        _save_skips(db, skips)
        return None
    ctx: dict[str, Any] = {
        "signal": s.key, "kind": s.kind, "level": level, "praise": s.praise, "reason": s.facts[:300],
        "speak": bool(mcfg.get("speak")), "notify": bool(mcfg.get("notify")), "bubble": bool(mcfg.get("bubble")), "phone": bool(mcfg.get("phone")),
    }
    if s.record:
        ctx.update(record_type=s.record.get("type"), record_id=s.record.get("id"))
    return intervention_svc.upsert_intervention(
        db, dedupe_key=f"mentor:{s.key}", category="mentor", level=min(3, level + (0 if s.praise else 1)),
        urgency="high" if level >= 3 else ("medium" if level == 2 or s.priority >= 60 else "low"),
        message=text, explanation=s.facts[:300], cooldown_key=f"mentor:{s.key}", requires_response=not s.praise,
        source_context=ctx, max_chars=600, cooldown_minutes=0, force_decision="notify",
    )


def _save_skips(db: Session, skips: dict[str, str]) -> None:
    from app.agent.providers import config_service
    from app.infrastructure.models import LLMConfig

    stored = config_service.load_stored(db)
    agent = dict(stored.get("agent") or {})
    cutoff = utc_now() - timedelta(days=7)
    agent["mentor_skips"] = {k: v for k, v in skips.items() if datetime.fromisoformat(v) >= cutoff}
    stored["agent"] = agent
    row = db.get(LLMConfig, "default")
    if row is None:
        row = LLMConfig(id="default", config={})
        db.add(row)
    row.config = stored
    db.flush()
