"""Deterministic Turn Planner & Anti-Assumption Directive Engine."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Iterable

from app.agent.runtime.action_registry import build_clarification_questions
from app.infrastructure.models import CommandProposal

_CORE_NAME_OR_GROUP_RE = re.compile(
    r"\b(?:"
    r"all\s+(?:of\s+)?my\s+cores?|"
    r"my\s+(?:personal\s+)?cores?|"
    r"every\s+core|"
    r"(?:health|honor|credibility|discipline|wisdom|mastery|relationships?|financial(?:\s+responsibility)?)"
    r"(?:\s+(?:core|and\s+(?:health|honor|credibility|discipline|wisdom|mastery|relationships?|financial(?:\s+responsibility)?)))?"
    r")\b",
    re.IGNORECASE,
)

_VAGUE_JUDGEMENT_RE = re.compile(
    r"\b(?:"
    r"needs?\s+(?:attention|work|help|focus|improvement)|"
    r"are\s+(?:bad|awful|terrible|struggling|slipping|failing|neglected|weak|low)|"
    r"is\s+(?:bad|awful|terrible|struggling|slipping|failing|neglected|weak|low)|"
    r"(?:feeling|feel)\s+(?:behind|neglected|off|overwhelmed|bad\s+about)|"
    r"falling\s+apart|"
    r"neglecting\s+(?:everything|my\s+cores?|myself)"
    r")\b",
    re.IGNORECASE,
)

_CONCRETE_EVENT_RE = re.compile(
    r"\b(?:"
    r"because\b|since\b|due\s+to\b|"
    r"skipped|missed|broke|violated|watched|scrolled|doomscrolled|gamed|binged|"
    r"worked\s+out|exercised|jogged|ran|slept|ate|cooked|"
    r"finished|completed|submitted|shipped|delivered|studied|practiced|meditated|"
    r"spent|paid|bought|earned|saved|borrowed|"
    r"lied|cheated|helped|donated|argued|apologized|"
    r"fever|headache|migraine|insomnia|cough|flu|sick|injured|"
    r"\d+\s*(?:hours?|hrs?|minutes?|mins?|kg|pkr|usd|rs|\$|%)"
    r")\b",
    re.IGNORECASE,
)


def detect_unsubstantiated_core_claim(
    content: str,
    prev_assistant_text: str | None = None,
) -> tuple[bool, str | None]:
    """
    Detect broad self-judgements or unsubstantiated claims about Personal Cores
    (e.g. 'Well, all my core needs attention', 'my discipline and health are slipping')
    that give NO concrete action, event, or reason yet.
    """
    text = (content or "").strip()
    if not text or text.endswith("?"):
        return False, None

    if _CONCRETE_EVENT_RE.search(text):
        return False, None

    # If the assistant just asked what happened regarding their cores and user replied concisely with context,
    # allow normal extraction unless this message ITSELF is another vague core claim.
    mentions_core = bool(_CORE_NAME_OR_GROUP_RE.search(text))
    vague_judgement = bool(_VAGUE_JUDGEMENT_RE.search(text))
    if not (mentions_core and vague_judgement):
        return False, None

    if prev_assistant_text and any(
        cue in prev_assistant_text.lower()
        for cue in ("what happened", "which area", "why do you feel", "tell me more")
    ) and len(text.split()) >= 14:
        return False, None

    return True, "User stated their core(s) need attention without sharing the concrete reason or event."


@dataclass(frozen=True)
class TurnPlan:
    mode: str  # CLARIFY_FIRST | SELF_OVERVIEW | ACTION_DRAFT | PLANNING | HISTORY_QUERY | APP_CONTROL | CONVERSATION
    clarify_reason: str | None = None
    clarify_questions: list[str] = field(default_factory=list)
    suppress_unsolicited_alerts: bool = False
    include_live_digest: bool = False
    directive_prompt: str = ""


def _summarize_core_previews(proposals: Iterable[CommandProposal]) -> list[str]:
    lines: list[str] = []
    for p in proposals:
        if p.command_type not in {"cores.record_evidence", "cores.calibrate"}:
            continue
        args = p.arguments_json or {}
        if p.command_type == "cores.calibrate":
            lines.append(f"{args.get('core_slug')}: target {args.get('target_score')}")
            continue
        for pv in args.get("score_previews") or []:
            lines.append(
                f"{pv['core_slug']}: {pv['current_score']:+.2f} -> {pv['projected_score']:+.2f} "
                f"({pv['projected_delta']:+.2f}, {pv['impact_scale']})"
            )
    return lines


def build_turn_plan(
    *,
    content: str,
    routed_intents: list[str],
    proposals: list[CommandProposal],
    is_self_query: bool,
    is_pure_app_control: bool,
    unsubstantiated_core_claim: tuple[bool, str | None] = (False, None),
) -> TurnPlan:
    """Select an unambiguous Turn Mode and composer directive before calling `complete_text`."""
    is_unsub, unsub_reason = unsubstantiated_core_claim
    if is_unsub:
        return TurnPlan(
            mode="CLARIFY_FIRST",
            clarify_reason=unsub_reason,
            clarify_questions=[
                "What specifically happened or made you feel your cores need attention right now?"
            ],
            suppress_unsolicited_alerts=True,
            include_live_digest=False,
            directive_prompt=(
                "\nTURN MODE: CLARIFY_FIRST.\n"
                "CRITICAL INSTRUCTION: The user made a broad self-assessment about their Personal Cores without explaining why or naming any concrete event. "
                "Do NOT lecture, do NOT bring up unrelated stored flags (like past habits, goals, or language study), and do NOT assume what went wrong. "
                "Respond warmly in 1 concise sentence and ask ONE clear clarifying question to find out what happened or which core is weighing on them most so you can evaluate and adjust scores together."
            ),
        )

    clar_props = [p for p in proposals if p.status == "needs_clarification"]
    if clar_props:
        qs = build_clarification_questions(clar_props)
        q_hint = " ".join(qs) if qs else "Ask for the single missing concrete detail needed to complete this draft."
        return TurnPlan(
            mode="CLARIFY_FIRST",
            clarify_reason="Pending draft has missing required details",
            clarify_questions=qs,
            suppress_unsolicited_alerts=True,
            include_live_digest=False,
            directive_prompt=(
                "\nTURN MODE: CLARIFY_FIRST.\n"
                "A draft action card was started, but key details are missing. "
                f"Do NOT invent or assume any missing topics, names, numbers, or deadlines. Ask this directly: {q_hint}"
            ),
        )

    if is_pure_app_control:
        return TurnPlan(mode="APP_CONTROL", suppress_unsolicited_alerts=True, include_live_digest=False)

    if is_self_query:
        return TurnPlan(
            mode="SELF_OVERVIEW",
            suppress_unsolicited_alerts=False,
            include_live_digest=False,
        )

    if proposals:
        core_pv = _summarize_core_previews(proposals)
        core_hint = (
            " Include these projected Core score shifts cleanly: " + "; ".join(core_pv) + "."
            if core_pv
            else ""
        )
        return TurnPlan(
            mode="ACTION_DRAFT",
            suppress_unsolicited_alerts=False,
            include_live_digest=False,
            directive_prompt=(
                "\nTURN MODE: ACTION_DRAFT.\n"
                "Briefly confirm the drafted/updated proposal card(s) shown below for the user's approval, "
                "state ONLY what the user actually said, and invite them to adjust or approve."
                + core_hint
            ),
        )

    if "planning_help" in routed_intents:
        return TurnPlan(
            mode="PLANNING",
            suppress_unsolicited_alerts=False,
            include_live_digest=True,
        )

    if "history_question" in routed_intents:
        return TurnPlan(
            mode="HISTORY_QUERY",
            suppress_unsolicited_alerts=False,
            include_live_digest=True,
        )

    return TurnPlan(
        mode="CONVERSATION",
        suppress_unsolicited_alerts=False,
        include_live_digest=False,
    )
