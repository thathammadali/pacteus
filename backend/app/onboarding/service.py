"""Protected Onboarding & Initial Personalization Service."""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.constitution import service as constitution_svc
from app.cores import service as cores_svc
from app.goals import service as goals_svc
from app.identity import service as identity_svc
from app.infrastructure.db import utc_now
from app.infrastructure.models import Conversation, Goal, Message
from app.infrastructure.sse import sse_broker
from app.memory import service as memory_svc
from app.ongoing import service as ongoing_svc
from app.permissions import service as permissions_svc
from app.relationships import service as rel_svc

ONBOARDING_WELCOME_TEXT = (
    "Welcome to Pacteus. This protected Onboarding chat helps calibrate your baseline across your 8 Personal Cores "
    "(using objective questions with neutral options), your memories & interests, your agent communication preferences "
    "(such as short replies or proper references), and your initial Goals and Distractions.\n\n"
    "Answer questions using the interactive card below — or message me directly at any time. "
    "This onboarding thread stays pinned and cannot be deleted so you can revisit setup whenever you need."
)

ONBOARDING_QUESTIONS: list[dict[str, Any]] = [
    {
        "id": "core_health",
        "section": "core",
        "core_slug": "health",
        "objective": True,
        "title": "Health Baseline",
        "prompt": "How would you objectively rate your physical health, sleep, and energy over the past 2–4 weeks?",
        "note_placeholder": "Optional details (e.g., 6 ft, 60 kg, recovering from illness, sleep hours)...",
        "options": [
            {"value": "strong", "label": "Healthy & energetic (good sleep, no ongoing illness)", "state": "improving"},
            {"value": "neutral", "label": "Neutral / Fairly steady (minor ups and downs)", "state": "steady"},
            {"value": "strained", "label": "Fatigued, unwell, or managing ongoing illness", "state": "needs_attention"},
            {"value": "skip", "label": "Neutral / Prefer not to rate right now", "state": "steady"},
        ],
    },
    {
        "id": "core_discipline",
        "section": "core",
        "core_slug": "discipline",
        "objective": True,
        "title": "Discipline Baseline",
        "prompt": "Over the past 7 days, how consistently did you follow planned work despite distractions or resistance?",
        "note_placeholder": "Optional context (e.g., focus blocks per day)...",
        "options": [
            {"value": "consistent", "label": "High (followed plan on most days)", "state": "improving"},
            {"value": "neutral", "label": "Neutral / Mixed (focused some days, drifted others)", "state": "steady"},
            {"value": "low", "label": "Low (frequent distraction or procrastination)", "state": "needs_attention"},
            {"value": "skip", "label": "Neutral / Baseline unknown", "state": "steady"},
        ],
    },
    {
        "id": "core_credibility",
        "section": "core",
        "core_slug": "credibility",
        "objective": True,
        "title": "Credibility & Commitments",
        "prompt": "How reliably are you keeping deadlines and communicating renegotiations ahead of time?",
        "note_placeholder": "Optional note on current workload...",
        "options": [
            {"value": "reliable", "label": "On track (delivering on time or renegotiating early)", "state": "improving"},
            {"value": "neutral", "label": "Neutral / Mostly keeping up with occasional slippage", "state": "steady"},
            {"value": "behind", "label": "Overcommitted (missed or overdue commitments)", "state": "needs_attention"},
            {"value": "skip", "label": "Neutral / No active deadlines to rate", "state": "steady"},
        ],
    },
    {
        "id": "core_mastery",
        "section": "core",
        "core_slug": "mastery",
        "objective": True,
        "title": "Mastery & Craft",
        "prompt": "How steadily did you invest deliberate practice in your main skills or craft over the past 2 weeks?",
        "note_placeholder": "Optional skill or project note...",
        "options": [
            {"value": "growing", "label": "Active progress (regular deliberate practice)", "state": "improving"},
            {"value": "neutral", "label": "Neutral / Maintaining steady pace", "state": "steady"},
            {"value": "stalled", "label": "Stalled (little deliberate practice lately)", "state": "needs_attention"},
            {"value": "skip", "label": "Neutral / N/A right now", "state": "steady"},
        ],
    },
    {
        "id": "core_financial",
        "section": "core",
        "core_slug": "financial_responsibility",
        "objective": True,
        "title": "Financial Responsibility",
        "prompt": "Objectively, how clear and disciplined is your current income/expense tracking?",
        "note_placeholder": "Optional budget target or currency note...",
        "options": [
            {"value": "disciplined", "label": "Tracked & within budget", "state": "improving"},
            {"value": "neutral", "label": "Neutral / Roughly balanced without strict logs", "state": "steady"},
            {"value": "tight", "label": "Strained or untracked spending", "state": "needs_attention"},
            {"value": "skip", "label": "Neutral / Prefer not to share", "state": "steady"},
        ],
    },
    {
        "id": "subj_agent_prefs",
        "section": "subjective",
        "core_slug": None,
        "objective": False,
        "title": "Agent Preferences",
        "prompt": "How should Pacteus respond to you? (e.g., short responses, detailed explanations, proper source references)",
        "note_placeholder": "Optional custom rule (e.g., Ask one question at a time, cite sources)...",
        "options": [
            {"value": "short_refs", "label": "Short responses + Proper references"},
            {"value": "short", "label": "Short, direct responses only"},
            {"value": "balanced_refs", "label": "Balanced responses + Proper references"},
            {"value": "detailed_refs", "label": "Detailed responses + Proper references"},
            {"value": "balanced", "label": "Balanced conversational style (default)"},
        ],
    },
    {
        "id": "subj_identity",
        "section": "subjective",
        "core_slug": None,
        "objective": False,
        "title": "Background, Role & Interests",
        "prompt": "Tell me about your main work/studies, creative hobbies, and things you want Pacteus to remember.",
        "note_placeholder": "e.g., CS student, 3D artist using Blender & Houdini, President of CS Society...",
        "options": [
            {"value": "student_builder", "label": "University student & software/creative builder"},
            {"value": "engineer_creator", "label": "Software / technical engineer or designer"},
            {"value": "researcher", "label": "Researcher / academic track"},
            {"value": "skip", "label": "Enter my own description below"},
        ],
    },
    {
        "id": "subj_goals",
        "section": "subjective",
        "core_slug": None,
        "objective": False,
        "title": "Active Goals & Roadmap",
        "prompt": "What 1–2 medium-to-long-term goals do you want to prioritize right now?",
        "note_placeholder": "Describe a goal (e.g., Master Houdini simulations, Recover stamina in 8 weeks)...",
        "options": [
            {"value": "skill_mastery", "label": "Skill mastery & portfolio project"},
            {"value": "health_recovery", "label": "Health, recovery & consistent energy"},
            {"value": "academic_leadership", "label": "Deliver key society / work milestones"},
            {"value": "skip", "label": "Neutral / I'll add custom goals manually"},
        ],
    },
    {
        "id": "subj_distractions",
        "section": "subjective",
        "core_slug": None,
        "objective": False,
        "title": "Dynamic Distractions & Guardrails",
        "prompt": "Which apps or feeds distract you most, and when should Pacteus step in?",
        "note_placeholder": "Comma-separated apps/keywords (e.g., Spotify, YouTube Shorts, Instagram)...",
        "options": [
            {"value": "shorts_focus", "label": "Guard YouTube Shorts / Reels during Focus sessions"},
            {"value": "music_always", "label": "Block music apps (e.g. Spotify) anytime"},
            {"value": "gaming_urgent", "label": "Warn on Gaming when urgent tasks are due"},
            {"value": "skip", "label": "Neutral / Observe only without blocking rules"},
        ],
    },
]

_QUESTION_MAP: dict[str, dict[str, Any]] = {q["id"]: q for q in ONBOARDING_QUESTIONS}

PERSONA_SCHEMA_VERSION = "personal_os_persona_v1"

CHATGPT_PERSONA_EXPORT_PROMPT = """Export everything you know about me from our conversation history and your memory into a SINGLE valid JSON block (wrapped in ```json ... ```) matching this exact schema so I can import my persona into Pacteus in one step.

Rules:
1. Do NOT invent, guess, or fill in details you do not actually know about me — omit unknown fields or set them to null / [].
2. Output ONLY the ```json code block (no extra prose needed).

```json
{
  "schema_version": "personal_os_persona_v1",
  "profile": {
    "name": "string or null",
    "age": null,
    "education": "string or null",
    "occupation": "string or null",
    "background": "concise summary of role, studies, projects, hobbies, and context",
    "timezone": "IANA timezone e.g. Asia/Karachi or null",
    "default_currency": "3-letter code e.g. PKR or USD, or null",
    "interests": ["string"],
    "personal_values": ["string"]
  },
  "personality_notes": [
    "Concise statements describing how I work, think, and communicate"
  ],
  "agent_preferences": {
    "response_length": "short | balanced | detailed",
    "include_references": true,
    "tone": "warm_direct | concise_direct | supportive | socratic",
    "proactivity": "minimal | balanced | high",
    "custom_rules": [
      "e.g. Never assume unstated details; always ask for clarification"
    ]
  },
  "cores": {
    "health": {"state": "improving | steady | needs_attention", "score": 0.0, "summary": "brief evidence summary or null"},
    "honor": {"state": "improving | steady | needs_attention", "score": 0.0, "summary": null},
    "credibility": {"state": "improving | steady | needs_attention", "score": 0.0, "summary": null},
    "discipline": {"state": "improving | steady | needs_attention", "score": 0.0, "summary": null},
    "wisdom": {"state": "improving | steady | needs_attention", "score": 0.0, "summary": null},
    "mastery": {"state": "improving | steady | needs_attention", "score": 0.0, "summary": null},
    "relationships": {"state": "improving | steady | needs_attention", "score": 0.0, "summary": null},
    "financial_responsibility": {"state": "improving | steady | needs_attention", "score": 0.0, "summary": null}
  },
  "organizations": [
    {"name": "Organization name", "org_type": "university_society | company | club | team", "role": "My role or null"}
  ],
  "people": [
    {"name": "Person name", "relation_type": "friend | mentor | advisor | colleague | family", "role_or_relation": "role/relation", "organization_name": "org or null", "notes": "short note"}
  ],
  "ongoing_items": [
    {"name": "Project or recurring initiative", "category": "project | event | society | work", "description": "short description", "associated_people": [], "associated_orgs": []}
  ],
  "goals": [
    {"title": "Active goal title", "description": "why it matters", "milestones": ["Concrete next milestone"]}
  ],
  "memories": [
    {"category": "identity_preference | project | behavior_note | reflection | person_org | event_decision", "statement": "Durable fact or preference worth remembering"}
  ],
  "distractions": [
    {"title": "Guardrail name e.g. No Instagram", "applications": ["Chrome", "Firefox"], "content_patterns": ["https://instagram.com/*"], "trigger_mode": "always | during_focus | after_minutes | when_urgent_due", "grace_minutes": 0, "severity": "high | medium | low", "allow_close": false}
  ]
}
```"""


def ensure_onboarding_conversation(db: Session) -> Conversation:
    conv = db.query(Conversation).filter(Conversation.kind == "onboarding").first()
    if conv is None:
        conv = Conversation(
            title="Onboarding & Setup",
            kind="onboarding",
            is_protected=True,
            metadata_json={"answered_ids": [], "completed": False},
        )
        db.add(conv)
        db.flush()
    else:
        changed = False
        if not conv.is_protected:
            conv.is_protected = True
            changed = True
        if conv.title != "Onboarding & Setup":
            conv.title = "Onboarding & Setup"
            changed = True
        if changed:
            db.flush()

    has_msg = db.query(Message.id).filter(Message.conversation_id == conv.id).first() is not None
    if not has_msg:
        db.add(
            Message(
                conversation_id=conv.id,
                role="assistant",
                message_type="assistant",
                content=ONBOARDING_WELCOME_TEXT,
                metadata_json={"kind": "onboarding_welcome"},
            )
        )
        db.flush()
    return conv


def get_onboarding_state(db: Session) -> dict[str, Any]:
    conv = ensure_onboarding_conversation(db)
    meta = dict(conv.metadata_json or {})
    answered_ids = [str(x) for x in meta.get("answered_ids", []) if str(x) in _QUESTION_MAP]
    answered_set = set(answered_ids)

    questions_out = []
    next_q = None
    for q in ONBOARDING_QUESTIONS:
        is_ans = q["id"] in answered_set
        item = {**q, "answered": is_ans}
        questions_out.append(item)
        if not is_ans and next_q is None:
            next_q = item

    return {
        "conversation_id": conv.id,
        "is_protected": True,
        "total_questions": len(ONBOARDING_QUESTIONS),
        "answered_count": len(answered_set),
        "completed": next_q is None,
        "answered_ids": answered_ids,
        "next_question": next_q,
        "questions": questions_out,
        "persona_schema_version": PERSONA_SCHEMA_VERSION,
        "chatgpt_import_prompt": CHATGPT_PERSONA_EXPORT_PROMPT,
    }


def reset_onboarding_progress(db: Session) -> dict[str, Any]:
    conv = ensure_onboarding_conversation(db)
    conv.metadata_json = {"answered_ids": [], "completed": False}
    conv.updated_at = utc_now()
    db.flush()
    return get_onboarding_state(db)


def submit_onboarding_answer(
    db: Session,
    *,
    question_id: str,
    selected_value: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    q = _QUESTION_MAP.get(question_id)
    if q is None:
        raise ValueError(f"Unknown onboarding question '{question_id}'")

    conv = ensure_onboarding_conversation(db)
    clean_note = (note or "").strip()
    opt = next((o for o in q["options"] if o["value"] == selected_value), None)
    answer_label = opt["label"] if opt else (selected_value or "Custom note")
    user_summary = f"[{q['title']}] {answer_label}" + (f" — {clean_note}" if clean_note else "")

    user_msg = Message(
        conversation_id=conv.id,
        role="user",
        message_type="user",
        content=user_summary,
        metadata_json={"kind": "onboarding_answer", "question_id": question_id, "selected_value": selected_value},
    )
    db.add(user_msg)
    db.flush()

    applied_actions: list[str] = []

    if q["section"] == "core" and q.get("core_slug"):
        core_slug = str(q["core_slug"])
        state = str(opt.get("state", "steady")) if opt else "steady"
        if selected_value != "skip" or clean_note:
            ev = cores_svc.create_evidence(
                db,
                evidence_type="onboarding_assessment",
                source_type="user_report",
                source_record_id=user_msg.id,
                summary=user_summary[:240],
                user_confirmed=True,
                related_entities={"onboarding_question": question_id, "selected": selected_value},
            )
            initial_score = cores_svc.STATE_INITIAL_SCORES.get(state, 0.0)
            cores_svc.record_assessment(
                db,
                core_slug=core_slug,
                summary=f"Onboarding baseline: {answer_label}" + (f" ({clean_note[:100]})" if clean_note else ""),
                qualitative_state=state,
                score=initial_score,
                previous_score=0.0,
                delta=initial_score,
                impact_scale="onboarding",
                event_source="onboarding",
                derive_state_from_score=False,
                confidence="high" if selected_value != "skip" else "low",
                uncertainty_note="User-reported objective onboarding baseline",
                rubric_version="v1.0",
                evidence_links=[(ev.id, f"Onboarding {q['title']}: {state}")],
            )
            applied_actions.append(f"Updated Core '{core_slug}' -> {state}")
            if clean_note and q["id"] == "core_health":
                memory_svc.add_memory(
                    db,
                    category="identity_preference",
                    statement=f"User health baseline note: {clean_note}",
                    basis="user_stated",
                    provenance="user_report",
                    source_message_id=user_msg.id,
                )
                applied_actions.append("Saved health context to Memory")
        else:
            applied_actions.append(f"Skipped '{q['title']}' (kept neutral)")

    elif question_id == "subj_agent_prefs":
        pref_map = {
            "short_refs": {"response_length": "short", "include_references": True},
            "short": {"response_length": "short", "include_references": False},
            "balanced_refs": {"response_length": "balanced", "include_references": True},
            "detailed_refs": {"response_length": "detailed", "include_references": True},
            "balanced": {"response_length": "balanced", "include_references": False},
        }
        patch = dict(pref_map.get(selected_value or "", {}))
        if clean_note:
            cur_prefs = identity_svc.get_agent_preferences(identity_svc.get_or_create_profile(db))
            rules = list(cur_prefs.get("custom_rules", []))
            if clean_note not in rules:
                rules.append(clean_note)
            patch["custom_rules"] = rules
        if patch:
            identity_svc.update_agent_preferences(db, patch, actor="user_onboarding")
            applied_actions.append("Saved Agent Preferences")

    elif question_id == "subj_identity":
        prof = identity_svc.get_or_create_profile(db)
        if clean_note:
            identity_svc.update_profile(db, {"background": clean_note})
            memory_svc.add_memory(
                db,
                category="identity_preference",
                statement=f"User background & interests: {clean_note}",
                basis="user_stated",
                provenance="user_report",
                source_message_id=user_msg.id,
            )
            applied_actions.append("Saved Profile background & Memory")
        elif selected_value and selected_value != "skip":
            identity_svc.update_profile(db, {"occupation": answer_label})
            memory_svc.add_memory(
                db,
                category="identity_preference",
                statement=f"User role: {answer_label}",
                basis="user_stated",
                provenance="user_report",
                source_message_id=user_msg.id,
            )
            applied_actions.append(f"Updated Profile occupation ({answer_label})")
        if prof.id:
            sse_broker.publish("profile.updated", {"source": "onboarding"})

    elif question_id == "subj_goals":
        goal_title = clean_note if clean_note else (answer_label if selected_value and selected_value != "skip" else "")
        if goal_title:
            g = goals_svc.create_goal(
                db,
                title=goal_title[:200],
                description=f"Added during onboarding ({answer_label})",
                kind="goal",
                milestones=["Define concrete first milestone"],
                provenance="user_report",
            )
            applied_actions.append(f"Created Goal: {g.title}")
        else:
            applied_actions.append("No initial goal added")

    elif question_id == "subj_distractions":
        custom_apps = [a.strip() for a in clean_note.split(",") if a.strip()] if clean_note else []
        if selected_value == "shorts_focus":
            constitution_svc.create_rule(
                db,
                title="Guard YouTube Shorts & Reels during focus",
                description="Challenge short-form video feeds while Focus Mode is active",
                rule_type="explicit_prohibition",
                scope={
                    "applications": ["Chrome", "Firefox"] + custom_apps,
                    "content_patterns": ["youtube.com/shorts", "#shorts", "instagram.com/reels"],
                    "trigger_mode": "during_focus",
                    "grace_minutes": 0,
                },
                severity="medium",
                user_approved=True,
                actor="user",
            )
            applied_actions.append("Added dynamic focus guardrail rule")
        elif selected_value == "music_always":
            apps = custom_apps or ["Spotify"]
            constitution_svc.create_rule(
                db,
                title="No distracting music apps",
                description="Block configured music apps",
                rule_type="explicit_prohibition",
                scope={"applications": apps, "trigger_mode": "always", "grace_minutes": 0, "allow_close": True},
                severity="high",
                user_approved=True,
                actor="user",
            )
            existing_grant = permissions_svc.authorize(db, "close_app", target=apps[0], actor="user_onboarding")
            if not existing_grant.allowed:
                grants = [g for g in permissions_svc.list_grants(db) if g.action_type == "close_app"]
                cur_allow = list(grants[0].allowlist) if grants else []
                for a in apps:
                    if a not in cur_allow:
                        cur_allow.append(a)
                permissions_svc.set_grant(db, "close_app", granted=True, auto_execute=False, allowlist=cur_allow, actor="user")
            applied_actions.append(f"Added distraction rule for {', '.join(apps)}")
        elif selected_value == "gaming_urgent":
            apps = custom_apps or ["Steam"]
            constitution_svc.create_rule(
                db,
                title="No gaming when urgent deadlines exist",
                description="Warn on gaming apps when urgent tasks are due soon or focus is active",
                rule_type="explicit_limit",
                scope={"applications": apps, "trigger_mode": "when_urgent_due", "grace_minutes": 5},
                severity="medium",
                user_approved=True,
                actor="user",
            )
            applied_actions.append("Added urgent-deadline gaming guardrail")
        elif custom_apps:
            constitution_svc.create_rule(
                db,
                title=f"Guard {', '.join(custom_apps[:3])}",
                description=f"User-defined distraction guardrail for {', '.join(custom_apps)}",
                rule_type="explicit_prohibition",
                scope={"applications": custom_apps, "trigger_mode": "during_focus", "grace_minutes": 2},
                severity="medium",
                user_approved=True,
                actor="user",
            )
            applied_actions.append(f"Added distraction rule for {', '.join(custom_apps)}")
        else:
            applied_actions.append("Kept observation-only mode (no blocking rules added)")

    meta = dict(conv.metadata_json or {})
    answered = [str(x) for x in meta.get("answered_ids", [])]
    if question_id not in answered:
        answered.append(question_id)
    all_done = all(item["id"] in answered for item in ONBOARDING_QUESTIONS)
    meta["answered_ids"] = answered
    meta["completed"] = all_done
    conv.metadata_json = meta
    flag_modified(conv, "metadata_json")
    conv.updated_at = utc_now()

    reply = "Saved: " + "; ".join(applied_actions) + "."
    if all_done:
        reply += " Your initial onboarding setup is complete — you can still update any answer or ask questions here anytime."

    assistant_msg = Message(
        conversation_id=conv.id,
        role="assistant",
        message_type="assistant",
        content=reply,
        metadata_json={"kind": "onboarding_ack", "question_id": question_id, "applied": applied_actions},
    )
    db.add(assistant_msg)
    db.flush()

    sse_broker.publish("chat.turn_completed", {"conversation_id": conv.id, "message_id": assistant_msg.id})
    return get_onboarding_state(db)


def _trim_word_boundary(text: str, max_len: int) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= max_len:
        return cleaned
    cut = cleaned[: max_len - 1].rsplit(" ", 1)[0].rstrip(",;:")
    if len(cut) < max_len // 2:
        cut = cleaned[: max_len - 1].rstrip()
    return cut + "…"


def _extract_persona_json(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Paste ChatGPT's JSON persona export first.")

    fence_matches = re.findall(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
    candidates: list[str] = [m.strip() for m in fence_matches if m.strip()]
    candidates.append(text)
    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidates.append(text[first_brace : last_brace + 1].strip())

    last_err: Exception | None = None
    for cand in candidates:
        try:
            parsed = json.loads(cand)
            if isinstance(parsed, dict):
                return parsed
        except Exception as exc:
            last_err = exc
    if last_err is not None:
        raise ValueError(f"Could not parse valid JSON object from ChatGPT response: {last_err}")
    raise ValueError("Persona payload must be a JSON object matching personal_os_persona_v1.")


def import_persona_from_chatgpt(
    db: Session,
    *,
    raw_text: str | None = None,
    persona: dict[str, Any] | None = None,
    mark_onboarding_complete: bool = True,
) -> dict[str, Any]:
    """One-step onboarding import from a ChatGPT-generated `personal_os_persona_v1` JSON payload."""
    data = dict(persona) if isinstance(persona, dict) else _extract_persona_json(raw_text or "")
    conv = ensure_onboarding_conversation(db)

    user_msg = Message(
        conversation_id=conv.id,
        role="user",
        message_type="user",
        content="[1-Step ChatGPT Persona Import]",
        metadata_json={"kind": "onboarding_persona_import", "schema_version": data.get("schema_version") or PERSONA_SCHEMA_VERSION},
    )
    db.add(user_msg)
    db.flush()

    summary: dict[str, Any] = {
        "profile_updated": False,
        "personality_notes_added": 0,
        "agent_preferences_updated": False,
        "cores_updated": [],
        "organizations_saved": 0,
        "people_saved": 0,
        "ongoing_items_saved": 0,
        "goals_created": 0,
        "memories_added": 0,
        "distractions_created": 0,
    }

    # 1. Profile
    raw_prof = data.get("profile")
    if isinstance(raw_prof, dict):
        prof_patch: dict[str, Any] = {}
        for k in ("name", "education", "occupation", "background", "timezone", "default_currency"):
            val = raw_prof.get(k)
            if isinstance(val, str) and val.strip():
                prof_patch[k] = val.strip()
        if isinstance(raw_prof.get("age"), int) and raw_prof["age"] > 0:
            prof_patch["age"] = raw_prof["age"]
        for list_k in ("interests", "personal_values"):
            items = raw_prof.get(list_k)
            if isinstance(items, list):
                cleaned = [str(x).strip() for x in items if str(x or "").strip()]
                if cleaned:
                    existing_prof = identity_svc.get_or_create_profile(db)
                    cur_list = list(getattr(existing_prof, list_k) or [])
                    seen = {s.lower() for s in cur_list}
                    for it in cleaned:
                        if it.lower() not in seen:
                            cur_list.append(it)
                            seen.add(it.lower())
                    prof_patch[list_k] = cur_list
        if prof_patch:
            identity_svc.update_profile(db, prof_patch)
            summary["profile_updated"] = True

    # 2. Personality descriptions
    raw_notes = data.get("personality_notes")
    if isinstance(raw_notes, list):
        existing_notes = {
            " ".join(d.content.lower().split()) for d in identity_svc.list_personality_descriptions(db)
        }
        for note in raw_notes:
            text_note = str(note or "").strip()
            norm = " ".join(text_note.lower().split())
            if text_note and norm not in existing_notes:
                identity_svc.add_personality_description(
                    db, kind="user_confirmed", content=text_note, provenance="user_report"
                )
                existing_notes.add(norm)
                summary["personality_notes_added"] += 1

    # 3. Agent preferences
    raw_prefs = data.get("agent_preferences")
    if isinstance(raw_prefs, dict):
        pref_patch: dict[str, Any] = {}
        if raw_prefs.get("response_length") in {"short", "balanced", "detailed"}:
            pref_patch["response_length"] = raw_prefs["response_length"]
        if isinstance(raw_prefs.get("include_references"), bool):
            pref_patch["include_references"] = raw_prefs["include_references"]
        if raw_prefs.get("tone") in {"warm_direct", "concise_direct", "supportive", "socratic"}:
            pref_patch["tone"] = raw_prefs["tone"]
        if raw_prefs.get("proactivity") in {"minimal", "balanced", "high"}:
            pref_patch["proactivity"] = raw_prefs["proactivity"]
        raw_rules = raw_prefs.get("custom_rules")
        if isinstance(raw_rules, list):
            cur_prefs = identity_svc.get_agent_preferences(identity_svc.get_or_create_profile(db))
            merged_rules = list(cur_prefs.get("custom_rules", []))
            seen_r = {r.lower() for r in merged_rules}
            for r in raw_rules:
                clean_r = str(r or "").strip()
                if clean_r and clean_r.lower() not in seen_r:
                    merged_rules.append(clean_r)
                    seen_r.add(clean_r.lower())
            if merged_rules != cur_prefs.get("custom_rules", []):
                pref_patch["custom_rules"] = merged_rules
        if pref_patch:
            identity_svc.update_agent_preferences(db, pref_patch, actor="user_onboarding_import")
            summary["agent_preferences_updated"] = True

    # 4. 8 Personal Cores baselines
    raw_cores = data.get("cores")
    valid_slugs = {
        "health",
        "honor",
        "credibility",
        "discipline",
        "wisdom",
        "mastery",
        "relationships",
        "financial_responsibility",
    }
    valid_states = {"improving", "steady", "needs_attention"}
    if isinstance(raw_cores, dict):
        for slug, payload in raw_cores.items():
            if slug not in valid_slugs or not isinstance(payload, dict):
                continue
            state = str(payload.get("state") or "").strip().lower()
            core_sum = str(payload.get("summary") or "").strip()
            if state not in valid_states and not core_sum:
                continue
            final_state = state if state in valid_states else "steady"
            final_sum = core_sum or f"Imported persona baseline: {final_state}"
            clean_ev_sum = _trim_word_boundary(f"[{slug}] {final_sum}", 1200)
            clean_core_sum = _trim_word_boundary(final_sum, 1200)
            ev = cores_svc.create_evidence(
                db,
                evidence_type="onboarding_persona_import",
                source_type="user_report",
                source_record_id=user_msg.id,
                summary=clean_ev_sum,
                user_confirmed=True,
                related_entities={"schema_version": PERSONA_SCHEMA_VERSION, "core_slug": slug},
            )
            raw_score = payload.get("score")
            if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool):
                init_score = round(max(-30.0, min(30.0, float(raw_score))), 2)
                if state not in valid_states:
                    final_state = cores_svc.score_to_qualitative_state(init_score)
            else:
                init_score = cores_svc.STATE_INITIAL_SCORES.get(final_state, 0.0)
            cores_svc.record_assessment(
                db,
                core_slug=slug,
                summary=clean_core_sum,
                qualitative_state=final_state,
                score=init_score,
                previous_score=0.0,
                delta=init_score,
                impact_scale="onboarding",
                event_source="persona_import",
                derive_state_from_score=(state not in valid_states),
                confidence="moderate",
                uncertainty_note="Imported from ChatGPT persona via 1-step onboarding",
                rubric_version="v1.0",
                evidence_links=[(ev.id, f"Persona import ({final_state}, {init_score:+.2f})")],
            )
            summary["cores_updated"].append(slug)

    # 5. Organizations, People, Ongoing Items
    if isinstance(data.get("organizations"), list):
        for org_in in data["organizations"]:
            if not isinstance(org_in, dict):
                continue
            name = str(org_in.get("name") or "").strip()
            if not name:
                continue
            rel_svc.upsert_organization(
                db,
                name=name,
                org_type=str(org_in["org_type"]).strip() if org_in.get("org_type") else None,
                role=str(org_in["role"]).strip() if org_in.get("role") else None,
            )
            summary["organizations_saved"] += 1

    if isinstance(data.get("people"), list):
        for p_in in data["people"]:
            if not isinstance(p_in, dict):
                continue
            name = str(p_in.get("name") or "").strip()
            if not name or name.lower() in {"user", "me", "myself"}:
                continue
            rel_svc.upsert_person(
                db,
                name=name,
                role_or_relation=str(p_in["role_or_relation"]).strip() if p_in.get("role_or_relation") else None,
                organization_name=str(p_in["organization_name"]).strip() if p_in.get("organization_name") else None,
                relation_type=str(p_in["relation_type"]).strip() if p_in.get("relation_type") else None,
                notes=str(p_in["notes"]).strip() if p_in.get("notes") else None,
                context_notes=str(p_in["notes"]).strip() if p_in.get("notes") else None,
            )
            summary["people_saved"] += 1

    if isinstance(data.get("ongoing_items"), list):
        for og_in in data["ongoing_items"]:
            if not isinstance(og_in, dict):
                continue
            name = str(og_in.get("name") or "").strip()
            if not name:
                continue
            ongoing_svc.upsert_ongoing_item(
                db,
                name=name,
                description=str(og_in["description"]).strip() if og_in.get("description") else None,
                category=str(og_in.get("category") or "initiative").strip() or "initiative",
                associated_people=[str(x).strip() for x in (og_in.get("associated_people") or []) if str(x or "").strip()],
                associated_orgs=[str(x).strip() for x in (og_in.get("associated_orgs") or []) if str(x or "").strip()],
            )
            summary["ongoing_items_saved"] += 1

    # 6. Goals
    if isinstance(data.get("goals"), list):
        existing_goal_titles = {g.title.strip().lower() for g in db.query(Goal).all()}
        for g_in in data["goals"]:
            if not isinstance(g_in, dict):
                continue
            title = str(g_in.get("title") or "").strip()[:200]
            if not title or title.lower() in existing_goal_titles:
                continue
            milestones = [str(m).strip() for m in (g_in.get("milestones") or []) if str(m or "").strip()]
            goals_svc.create_goal(
                db,
                title=title,
                description=str(g_in["description"]).strip() if g_in.get("description") else "Imported from ChatGPT persona",
                kind="goal",
                milestones=milestones or ["Define concrete first milestone"],
                provenance="user_report",
            )
            existing_goal_titles.add(title.lower())
            summary["goals_created"] += 1

    # 7. Memories
    if isinstance(data.get("memories"), list):
        for m_in in data["memories"]:
            if isinstance(m_in, str):
                stmt = m_in.strip()
                cat = "identity_preference"
            elif isinstance(m_in, dict):
                stmt = str(m_in.get("statement") or "").strip()
                raw_cat = str(m_in.get("category") or "identity_preference").strip()
                cat = raw_cat if raw_cat in memory_svc.MEMORY_CATEGORY_META else "identity_preference"
            else:
                continue
            if not stmt:
                continue
            _, created_mem = memory_svc.add_memory(
                db,
                category=cat,
                statement=stmt,
                basis="user_stated",
                provenance="user_report",
                source_message_id=user_msg.id,
            )
            if created_mem:
                summary["memories_added"] += 1

    # 8. Distractions & Constitution rules
    if isinstance(data.get("distractions"), list):
        existing_rule_titles = {r.title.strip().lower() for r in constitution_svc.list_rules(db, active_only=False)}
        grants = [g for g in permissions_svc.list_grants(db) if g.action_type == "close_app"]
        close_allow = list(grants[0].allowlist) if grants else []
        close_granted = bool(grants[0].granted) if grants else False
        close_auto = bool(grants[0].auto_execute) if grants else False
        allow_changed = False

        for d_in in data["distractions"]:
            if not isinstance(d_in, dict):
                continue
            title = str(d_in.get("title") or "").strip()[:160]
            if not title or title.lower() in existing_rule_titles:
                continue
            apps = [str(a).strip() for a in (d_in.get("applications") or []) if str(a or "").strip()]
            patterns = [str(p).strip() for p in (d_in.get("content_patterns") or []) if str(p or "").strip()]
            trig = str(d_in.get("trigger_mode") or "always").strip()
            if trig not in {"always", "during_focus", "after_minutes", "when_urgent_due"}:
                trig = "always"
            grace = max(0, int(d_in.get("grace_minutes") or 0))
            sev = str(d_in.get("severity") or "medium").strip().lower()
            if sev not in {"low", "medium", "high"}:
                sev = "medium"
            allow_close = bool(d_in.get("allow_close", False))
            rule_type = "explicit_limit" if grace > 0 or trig == "after_minutes" else "explicit_prohibition"
            constitution_svc.create_rule(
                db,
                title=title,
                description=f"Imported persona guardrail ({trig}, grace {grace}m)",
                rule_type=rule_type,
                scope={
                    "applications": apps,
                    "content_patterns": patterns,
                    "trigger_mode": trig,
                    "grace_minutes": grace,
                    "allow_close": allow_close,
                },
                severity=sev,
                user_approved=True,
                actor="user",
            )
            existing_rule_titles.add(title.lower())
            summary["distractions_created"] += 1
            if allow_close and apps:
                allow_low = {x.lower() for x in close_allow}
                for a in apps:
                    if a.lower() not in permissions_svc.PROTECTED_SYSTEM_TARGETS and a.lower() not in allow_low:
                        close_allow.append(a)
                        allow_low.add(a.lower())
                        allow_changed = True
                        close_granted = True

        if allow_changed:
            permissions_svc.set_grant(
                db,
                "close_app",
                granted=close_granted,
                auto_execute=close_auto,
                allowlist=close_allow,
                actor="user",
            )

    if mark_onboarding_complete:
        meta = dict(conv.metadata_json or {})
        meta["answered_ids"] = [q["id"] for q in ONBOARDING_QUESTIONS]
        meta["completed"] = True
        meta["persona_imported_at"] = utc_now().isoformat()
        conv.metadata_json = meta
        flag_modified(conv, "metadata_json")

    conv.updated_at = utc_now()
    highlights = [
        f"{summary['memories_added']} memories",
        f"{len(summary['cores_updated'])} cores",
        f"{summary['organizations_saved']} orgs",
        f"{summary['people_saved']} people",
        f"{summary['goals_created']} goals",
        f"{summary['distractions_created']} rules",
    ]
    reply = (
        f"Imported your persona cleanly: `{', '.join(highlights)}` "
        + ("(profile & preferences updated). " if (summary["profile_updated"] or summary["agent_preferences_updated"]) else ". ")
        + ("Onboarding setup is now complete!" if mark_onboarding_complete else "You can continue refining questions below.")
    )
    assistant_msg = Message(
        conversation_id=conv.id,
        role="assistant",
        message_type="assistant",
        content=reply,
        metadata_json={"kind": "onboarding_persona_ack", "imported": summary},
    )
    db.add(assistant_msg)
    db.flush()

    sse_broker.publish("profile.updated", {"source": "onboarding_persona_import"})
    sse_broker.publish("cores.updated", {"cores": summary["cores_updated"]})
    sse_broker.publish("context.updated", {"conversation_id": conv.id, "updates": ["persona_import"]})
    sse_broker.publish("chat.turn_completed", {"conversation_id": conv.id, "message_id": assistant_msg.id})

    return {
        "onboarding": get_onboarding_state(db),
        "imported": summary,
    }
