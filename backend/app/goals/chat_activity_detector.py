"""AI-powered natural chat detector for on-goal actions, drift/distractions, and subgoal completions."""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.goals import service as goals_svc
from app.goals import trajectory as trajectory_svc
from app.infrastructure.models import Goal, Milestone
from app.infrastructure.sse import sse_broker
from app.memory import knowledge_index

logger = logging.getLogger(__name__)

_PURE_GREETING_RE = re.compile(
    r"^\s*(hi|hello|hey|salam|assalam\w*|yo|ok|okay|thanks|thank you|shukriya|good morning|good night)\s*[!?.]*\s*$",
    re.IGNORECASE,
)

_DRIFT_KEYWORDS = (
    "youtube",
    "instagram",
    "tiktok",
    "netflix",
    "reddit",
    "twitter",
    "gaming",
    "reels",
    "shorts",
    "scroll",
    "scrolling",
    "wasted",
    "zaya",
    "timepass",
    "procrastinat",
    "distract",
    "binge",
    "pubg",
    "valorant",
)

_ACTION_CUE_RE = re.compile(
    r"(?:i\s+(?:want\s+to|wanna|plan\s+to|am\s+going\s+to|'m\s+going\s+to|just\s+worked|worked|studied|practiced|coded|built|finished|completed|done\s+with|spent\s+\d+|wasted|watched|scrolled)|"
    r"\b(?:aaj|abhi|maine|mene|ma|main|mein)\b.{1,60}\b(?:kiya|kia|ki|kr\s+liya|kar\s+liya|krna\s+chahta|karna\s+chahta|kaam|coding|parha|padha|zaya|dekha|dekh|banaya|complete|finish)\b)",
    re.IGNORECASE,
)

_COMPLETION_CUE_RE = re.compile(
    r"\b(finished|completed|done\s+with|shipped|wrapped\s+up|ho\s+gaya|kr\s+liya|kar\s+liya|mukammal|ban\s+gaya|complete\s+ho)\b",
    re.IGNORECASE,
)


@dataclass
class AutoDetectedActivity:
    observation_id: str
    title: str
    alignment: str  # on_goal | off_track
    duration_minutes: int
    goal_id: str | None = None
    goal_title: str | None = None
    subgoal_id: str | None = None
    subgoal_title: str | None = None
    subgoal_marked_probable: bool = False


def _extract_json_object(raw: str) -> dict[str, Any] | None:
    if not raw:
        return None
    cleaned = raw.strip()
    # Strip markdown code fences if present
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        parsed = json.loads(cleaned[start : end + 1])
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _extract_duration_minutes(text: str) -> int:
    m = re.search(
        r"(\d+(?:\.\d+)?)\s*(min|mins|minute|minutes|hr|hrs|hour|hours|ghanta|ghante|ghantay)",
        text,
        flags=re.IGNORECASE,
    )
    if not m:
        return 30
    val = float(m.group(1))
    unit = m.group(2).lower()
    if unit.startswith("h") or unit.startswith("g"):
        return max(5, min(360, round(val * 60)))
    return max(5, min(360, round(val)))


def _heuristic_detect(content: str, goals: list[Goal]) -> dict[str, Any] | None:
    text = content.strip()
    if len(text) < 8 or _PURE_GREETING_RE.match(text):
        return None
    if text.endswith("?") and not _ACTION_CUE_RE.search(text):
        return None

    low = text.lower()
    is_drift = any(k in low for k in _DRIFT_KEYWORDS)
    has_action = bool(_ACTION_CUE_RE.search(text))
    if not is_drift and not has_action:
        return None

    alignment = "off_track" if is_drift else "on_goal"
    duration_minutes = _extract_duration_minutes(text)

    matched_goal: Goal | None = None
    matched_subgoal: Milestone | None = None
    best_score = 0
    for g in goals:
        g_words = [w for w in re.findall(r"[a-z0-9]+", g.title.lower()) if len(w) >= 3]
        score = sum(1 for w in g_words if w in low)
        for m in g.milestones:
            m_words = [w for w in re.findall(r"[a-z0-9]+", m.title.lower()) if len(w) >= 3]
            m_score = sum(1 for w in m_words if w in low)
            if m_score >= max(1, min(2, len(m_words))) and m_score + 1 > best_score:
                best_score = m_score + 1
                matched_goal = g
                matched_subgoal = m
        if score > best_score:
            best_score = score
            matched_goal = g

    if matched_goal is None and len(goals) == 1 and alignment == "on_goal":
        matched_goal = goals[0]

    completed_subgoal_id = None
    if matched_subgoal is not None and _COMPLETION_CUE_RE.search(text) and alignment == "on_goal":
        completed_subgoal_id = matched_subgoal.id

    return {
        "detected": True,
        "alignment": alignment,
        "title": text[:140],
        "duration_minutes": duration_minutes,
        "goal_id": matched_goal.id if matched_goal else None,
        "completed_subgoal_id": completed_subgoal_id,
    }


async def _llm_detect(llm: Any, content: str, goals: list[Goal]) -> dict[str, Any] | None:
    if llm is None or not hasattr(llm, "complete_text"):
        return None
    goals_payload = [
        {
            "id": g.id,
            "title": g.title,
            "subgoals": [
                {"id": m.id, "title": m.title, "status": m.verification_status}
                for m in g.milestones
            ],
        }
        for g in goals[:12]
    ]
    system_prompt = (
        "You are Pacteus's Activity & Trajectory Classifier. "
        "Analyze the user's chat message (English, Urdu, or Roman Urdu). "
        "Detect if the user is mentioning: (a) working on / planning / completing a goal-aligned action, "
        "OR (b) getting distracted / wasting time / drifting off-track (e.g. YouTube, Instagram, gaming, procrastination). "
        "Ignore pure greetings, questions without activity reports, or meta-feedback. "
        "Return ONLY valid JSON with keys: "
        '{"detected": boolean, "alignment": "on_goal"|"off_track", "title": string, '
        '"duration_minutes": integer, "goal_id": string|null, "completed_subgoal_id": string|null}. '
        "Only set goal_id / completed_subgoal_id to IDs from the provided Active Goals list."
    )
    user_prompt = (
        f"Active Goals:\n{json.dumps(goals_payload, ensure_ascii=False)}\n\n"
        f"User Message:\n{content}\n\n"
        "Respond with JSON only."
    )
    try:
        resp = await llm.complete_text(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=0.0,
            max_tokens=260,
        )
        raw = getattr(resp, "text", None) or (resp if isinstance(resp, str) else "")
        parsed = _extract_json_object(raw)
        if parsed and isinstance(parsed.get("detected"), bool):
            return parsed
    except Exception as exc:
        logger.debug("LLM activity auto-detection skipped/fallback: %s", exc)
    return None


async def auto_detect_and_apply_chat_activity(
    db: Session,
    llm: Any,
    content: str,
) -> AutoDetectedActivity | None:
    """Detect on-goal activity, drift, or subgoal completion from natural chat and auto-log it."""
    text = (content or "").strip()
    if len(text) < 6 or _PURE_GREETING_RE.match(text):
        return None

    active_goals = db.query(Goal).filter(Goal.status == "active").all()

    # Try AI LLM first; fall back to multilingual heuristic if LLM is unavailable
    detected = await _llm_detect(llm, text, active_goals)
    if detected is None:
        detected = _heuristic_detect(text, active_goals)

    if not detected or not detected.get("detected"):
        return None

    alignment = "off_track" if str(detected.get("alignment") or "").lower() in {"off_track", "drift", "distraction"} else "on_goal"
    title = str(detected.get("title") or text[:140]).strip()[:180]
    try:
        duration_minutes = max(5, min(360, int(detected.get("duration_minutes") or 30)))
    except Exception:
        duration_minutes = 30

    valid_goal_ids = {g.id: g for g in active_goals}
    raw_gid = detected.get("goal_id")
    matched_goal = valid_goal_ids.get(str(raw_gid)) if raw_gid else None

    obs = trajectory_svc.record_trajectory_pulse(
        db,
        title=title,
        alignment=alignment,
        duration_minutes=duration_minutes,
        goal_id=matched_goal.id if matched_goal else None,
    )
    try:
        knowledge_index.upsert_entity_embedding(
            db,
            section="past",
            entity_type="activity",
            entity_id=obs.id,
            title=f"Activity ({obs.interpretation_label}): {obs.window_title or obs.application}",
            content=f"{obs.application}: {obs.window_title or ''} ({duration_minutes}m)",
        )
    except Exception:
        pass

    # If a matching subgoal was completed, mark it probable_complete (user can confirm to verified_complete)
    subgoal_id: str | None = None
    subgoal_title: str | None = None
    subgoal_marked = False
    raw_sg_id = detected.get("completed_subgoal_id")
    if raw_sg_id and alignment == "on_goal":
        sg = db.query(Milestone).filter(Milestone.id == str(raw_sg_id)).first()
        if sg is not None and sg.verification_status == "unverified":
            goals_svc.update_milestone_status(db, sg.id, "probable_complete", actor="agent")
            subgoal_id = sg.id
            subgoal_title = sg.title
            subgoal_marked = True
            if matched_goal is None:
                matched_goal = valid_goal_ids.get(sg.goal_id)

    sse_broker.publish(
        "state.changed",
        {
            "entity": "activity",
            "id": obs.id,
            "alignment": alignment,
            "goal_id": matched_goal.id if matched_goal else None,
        },
    )

    return AutoDetectedActivity(
        observation_id=obs.id,
        title=title,
        alignment=alignment,
        duration_minutes=duration_minutes,
        goal_id=matched_goal.id if matched_goal else None,
        goal_title=matched_goal.title if matched_goal else None,
        subgoal_id=subgoal_id,
        subgoal_title=subgoal_title,
        subgoal_marked_probable=subgoal_marked,
    )
