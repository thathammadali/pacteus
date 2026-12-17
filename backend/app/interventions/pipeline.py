"""Full Continuous Alignment & Intervention Engine Pipeline (TRD §6.1 - §6.6)."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.agent.prompts.loader import load_prompt_artifact
from app.agent.prompts.retriever import select_relevant_demos
from app.agent.providers.base import ModelProvider, ProviderUnavailableError, StructuredOutputError
from app.agent.runtime.validator import get_output_schema, validate_capability_output
from app.config import settings as app_cfg
from app.constitution import service as constitution_svc
from app.cores import service as cores_svc
from app.events.contracts import DomainEventEnvelope, ProvenanceMeta
from app.events.dispatcher import dispatcher
from app.history import service as history_svc
from app.identity import service as identity_svc
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import ActivityObservation, Intervention, InterventionCandidate, InterventionFeedback, Task
from app.infrastructure.sse import sse_broker
from app.infrastructure.telemetry import get_or_create_settings, record_telemetry
from app.integrations.base import NormalizedActivityEvent
from app.integrations.os.app_controller import request_graceful_close
from app.integrations.os.notifications import send_native_notification
from app.interventions import service as intervention_svc


def is_in_quiet_hours(now_utc: datetime, start_hour: int | None, end_hour: int | None, tz_name: str) -> bool:
    if start_hour is None or end_hour is None:
        return False
    local_hour = now_utc.astimezone(ZoneInfo(tz_name)).hour
    if start_hour <= end_hour:
        return start_hour <= local_hour < end_hour
    # Overnight window e.g. 22 -> 7
    return local_hour >= start_hour or local_hour < end_hour


def _recent_dismissal_count(db: Session, category: str, limit: int = 5) -> int:
    recent_ivs = (
        db.query(Intervention)
        .filter(Intervention.category == category)
        .order_by(Intervention.created_at.desc())
        .limit(limit)
        .all()
    )
    if not recent_ivs:
        return 0
    iv_ids = [i.id for i in recent_ivs]
    fbs = db.query(InterventionFeedback).filter(InterventionFeedback.intervention_id.in_(iv_ids)).all()
    return sum(1 for fb in fbs if fb.response == "dismissed")


async def process_activity_event(
    db: Session,
    event: NormalizedActivityEvent,
    *,
    exception_active: bool = False,
    stated_intent: str | None = None,
    intent_completed: bool = False,
    declared_break: bool = False,
    continuous_duration_seconds: int | None = None,
    urgent_tasks: list[str] | None = None,
    content_snippet: str | None = None,
    allow_llm: bool = False,
    provider: ModelProvider | None = None,
    send_os_notification: bool = False,
) -> dict[str, Any]:
    """
    Execute TRD §6.1 pipeline:
    Source event -> Normalize & deduplicate -> Persist observation -> Build bounded context ->
    Deterministic Constitution check -> Selective LLM interpretation (if ambiguous) ->
    Discipline strictness & dismissal dampening -> Cooldown/Quiet-hours/Focus policy ->
    Record InterventionCandidate + Intervention -> Deliver.
    """
    envelope = DomainEventEnvelope(
        event_id=event.event_id,
        event_type=event.event_type,
        occurred_at=event.occurred_at or utc_now(),
        source=event.source,
        payload={
            "application": event.application,
            "window_title": event.window_title,
            "content_label": event.content_label,
            "duration_seconds": event.duration_seconds,
            "is_afk": event.is_afk,
        },
        provenance=ProvenanceMeta(kind="observed", source_record_id=event.source_record_id),
    )
    _ev_row, created = dispatcher.emit(db, envelope)
    obs: ActivityObservation | None = None
    if not created:
        if event.duration_seconds > 0 and not event.is_afk:
            cutoff = utc_now() - timedelta(hours=2)
            q = db.query(ActivityObservation).filter(
                ActivityObservation.source == event.source,
                ActivityObservation.application == event.application,
                ActivityObservation.observed_at >= cutoff,
            )
            if event.window_title is None:
                q = q.filter(ActivityObservation.window_title.is_(None))
            else:
                q = q.filter(ActivityObservation.window_title == event.window_title)
            existing_obs = q.order_by(ActivityObservation.observed_at.desc()).first()
            if existing_obs is not None and event.duration_seconds > int(existing_obs.duration_seconds or 0):
                prev_dur = int(existing_obs.duration_seconds or 0)
                existing_obs.duration_seconds = event.duration_seconds
                newly_labeled = bool(event.content_label and not existing_obs.content_label)
                if newly_labeled:
                    existing_obs.content_label = event.content_label
                db.flush()
                crossed_60s = (event.duration_seconds // 60) > (prev_dur // 60)
                crossed_milestone = (event.duration_seconds // 300) > (prev_dur // 300)
                if not (crossed_60s or crossed_milestone or newly_labeled):
                    return {
                        "event_id": event.event_id,
                        "deduplicated": True,
                        "observation_id": existing_obs.id,
                        "candidates": [],
                        "interventions": [],
                    }
                obs = existing_obs
                re_eval_step_b = crossed_milestone or newly_labeled
        if obs is None:
            return {
                "event_id": event.event_id,
                "deduplicated": True,
                "observation_id": None,
                "candidates": [],
                "interventions": [],
            }
    else:
        re_eval_step_b = True
        # Raw observation stored separately from derived interpretation (TRD §5.2)
        obs = history_svc.record_activity(
            db,
            source=event.source,
            application=event.application,
            window_title=event.window_title,
            content_label=event.content_label,
            duration_seconds=event.duration_seconds,
            interpretation_label=None,
            provenance="direct_observation",
        )

    if event.is_afk:
        return {
            "event_id": event.event_id,
            "deduplicated": False,
            "observation_id": obs.id,
            "candidates": [],
            "interventions": [],
        }

    app_settings = get_or_create_settings(db)
    profile = identity_svc.get_or_create_profile(db)
    tz_name = profile.timezone or app_cfg.default_timezone
    quiet_active = is_in_quiet_hours(utc_now(), app_settings.quiet_hours_start, app_settings.quiet_hours_end, tz_name)
    active_focus = history_svc.get_active_focus_session(db)
    strictness = cores_svc.get_strictness_state(db)

    candidates_out: list[dict[str, Any]] = []
    interventions_out: list[dict[str, Any]] = []

    effective_duration = max(int(event.duration_seconds or 0), int(continuous_duration_seconds or 0))
    if urgent_tasks is None:
        now_utc = utc_now()
        soon_cutoff = now_utc + timedelta(hours=48)
        open_urgent = (
            db.query(Task)
            .filter(Task.status.in_(["open", "in_progress", "renegotiated"]))
            .order_by(Task.due_at.asc().nulls_last())
            .limit(15)
            .all()
        )
        due_soon_titles = [
            t.title
            for t in open_urgent
            if t.is_important or t.is_urgent_override or (ensure_utc(t.due_at) is not None and ensure_utc(t.due_at) <= soon_cutoff)
        ][:5]
    else:
        due_soon_titles = list(urgent_tasks)[:5]

    # Step A: Deterministic Constitution & Dynamic Distraction Compliance (zero LLM calls!)
    active_rules = constitution_svc.list_rules(db, active_only=True)
    matched_deterministic = False

    for rule in active_rules:
        eval_res = constitution_svc.evaluate_rule_against_observation(
            rule,
            app=event.application,
            content=event.content_label,
            exception_active=exception_active,
            window_title=event.window_title,
            continuous_duration_seconds=effective_duration,
            focus_active=(active_focus is not None),
            has_urgent_tasks=bool(due_soon_titles),
        )
        if eval_res.decision in {"no_violation", "rule_not_evaluated", "allowed_by_exception"}:
            continue

        matched_deterministic = True
        is_violation = eval_res.decision == "violation_detected"
        urgent_bypass = bool(is_violation and rule.severity == "high")

        # Level bounded by Discipline strictness (Honor never changes strictness)
        scope_dict = rule.scope if isinstance(rule.scope, dict) else {}
        allow_close_rule = bool(scope_dict.get("allow_close"))
        grace_mins = int(scope_dict.get("grace_minutes") or 0)
        if is_violation:
            base_level = min(strictness.ceiling_level, max(strictness.floor_level, 3 if rule.severity == "high" else strictness.current_level))
            category = "constitution"
            urgency = rule.severity
            message = f"`{rule.title}` {eval_res.explanation}"[:260]
        else:
            # Uncertain content (e.g., YouTube open without Shorts verified): gentle clarification ONLY
            base_level = 1
            category = "constitution_uncertain"
            urgency = "low"
            message = f"`{rule.title}` `{event.application}` is open, but content could not be verified. Are you staying within your rule?"[:260]

        dedupe_key = f"{category}:{rule.id}:{event.application.lower()}"
        existing_unresolved = (
            db.query(Intervention)
            .filter(
                Intervention.dedupe_key == dedupe_key,
                Intervention.lifecycle_state.in_(intervention_svc.UNRESOLVED_LIFECYCLE_STATES),
            )
            .order_by(Intervention.created_at.desc())
            .first()
        )
        prior_warning = existing_unresolved if (existing_unresolved and existing_unresolved.decision == "notify") else (
            db.query(Intervention)
            .filter(
                Intervention.rule_id == rule.id,
                Intervention.decision == "notify",
                Intervention.created_at >= utc_now() - timedelta(minutes=15),
            )
            .order_by(Intervention.created_at.desc())
            .first()
        )
        dismissals = _recent_dismissal_count(db, category)
        if dismissals >= 2 and not urgent_bypass:
            base_level = max(0, base_level - 1)

        policy = intervention_svc.evaluate_delivery_policy(
            db,
            cooldown_key=dedupe_key,
            same_event=True,
            quiet_hours=quiet_active or (active_focus is not None and not is_violation),
            urgent_bypass=urgent_bypass,
        )

        decision_map = {
            "allow": "notify" if base_level > 0 else "record",
            "suppress": "suppress",
            "queue": "queue",
        }
        decision = decision_map[policy.decision]
        close_action_meta: dict[str, Any] = {}
        app_closed_by_system = False
        if (decision == "notify" or existing_unresolved is not None) and is_violation and allow_close_rule and base_level >= 2:
            ready_to_close = prior_warning is not None and (
                base_level >= 3 or effective_duration >= max(120, grace_mins * 60 + 120)
            )
            if ready_to_close:
                ctrl_res = request_graceful_close(
                    db,
                    target=event.application,
                    actor="constitution_enforcement",
                    warned=True,
                )
                close_action_meta = {
                    "close_decision": ctrl_res.decision,
                    "close_target": ctrl_res.target,
                    "pids_signaled": ctrl_res.pids_signaled,
                }
                if ctrl_res.executed:
                    message = f"`{rule.title}` Closed `{ctrl_res.target}` gracefully after warning."[:260]
                    decision = "notify"
                    app_closed_by_system = True
                elif not created:
                    decision = "suppress"
            elif prior_warning is None:
                warn_suffix = f" Staying on it will close `{event.application}`."
                if len(message) + len(warn_suffix) <= 260:
                    message = message + warn_suffix
            elif not created and decision == "notify":
                decision = "suppress"
        elif decision == "notify" and not created and prior_warning is not None:
            decision = "suppress"

        if policy.decision == "suppress" or decision == "suppress":
            record_telemetry(db, metric_type="intervention_suppressed", component="intervention_pipeline", ok=True, detail_code=category)

        iv = intervention_svc.upsert_intervention(
            db,
            dedupe_key=dedupe_key,
            trigger_event_id=event.event_id,
            rule_id=rule.id,
            category=category,
            level=base_level,
            urgency=urgency,
            message=message,
            explanation=eval_res.explanation,
            urgent_bypass=urgent_bypass,
            is_critical=bool(is_violation and (rule.severity == "high" or base_level >= 3)),
            requires_response=(not app_closed_by_system) and (not is_violation or not allow_close_rule or True),
            duration_seconds=effective_duration,
            force_decision=("notify" if (existing_unresolved is not None and (app_closed_by_system or effective_duration > int((existing_unresolved.source_context or {}).get("duration_seconds") or 0))) else decision),
            cooldown_reason_override=policy.reason,
            source_context={
                "source_record_type": "activity_observation",
                "source_record_id": obs.id,
                "application": event.application,
                "window_title": event.window_title,
                "duration_seconds": effective_duration,
                "rule_id": rule.id,
                "rule_title": rule.title,
                "reason": eval_res.explanation,
                **close_action_meta,
            },
        )
        if app_closed_by_system:
            intervention_svc.resolve_intervention(
                db,
                iv.id,
                reason="system_action",
                actor="constitution_enforcement",
                note=f"Closed {event.application} gracefully",
            )
        if is_violation and iv.decision == "notify" and int(iv.version or 1) == 1:
            cores_svc.record_verified_event_shift(
                db,
                event_kind="constitution_violation",
                title=rule.title,
                record_id=iv.id,
                severity=rule.severity,
                rule_id=rule.id,
            )

        cand = InterventionCandidate(
            trigger_event_ids=[event.event_id],
            rule_ids=[rule.id],
            context_summary=f"app={event.application}, content={event.content_label}, focus={bool(active_focus)}, quiet={quiet_active}",
            evaluation_factors={
                "rule_decision": eval_res.decision,
                "strictness_level": strictness.current_level,
                "recent_dismissals": dismissals,
                "urgent_bypass": urgent_bypass,
                "llm_invoked": False,
            },
            confidence=eval_res.confidence,
            decision=iv.decision,
            chosen_level=base_level,
            urgency=urgency,
            cooldown_decision=policy.reason,
            intervention_id=iv.id,
        )
        db.add(cand)
        db.flush()

        if iv.decision == "notify":
            conv_id = iv.message_id
            if send_os_notification and iv.lifecycle_state in {"active", "updated"}:
                send_native_notification(f"Pacteus · {rule.title}", iv.message, urgency=urgency)
            interventions_out.append(
                {
                    "id": iv.id,
                    "decision": iv.decision,
                    "level": iv.level,
                    "message": iv.message,
                    "lifecycle_state": iv.lifecycle_state,
                    "resolution_reason": iv.resolution_reason,
                    "message_id": conv_id,
                }
            )
        else:
            interventions_out.append({"id": iv.id, "decision": iv.decision, "level": iv.level, "message": iv.message})

        candidates_out.append({"id": cand.id, "decision": cand.decision, "level": cand.chosen_level, "rule_id": rule.id})

    # Step B: Agentic Proactive Activity & Screen Assessment
    # Duration alone NEVER proves procrastination; requires context (focus, urgent deadlines, explicit content, or ended intent).

    focus_label = getattr(active_focus, "label", None) if active_focus is not None else None
    effective_intent = stated_intent or focus_label
    snippet = content_snippet or event.content_snippet
    should_assess = not matched_deterministic and re_eval_step_b and (
        (effective_duration >= 1200 and (intent_completed or stated_intent is not None))
        or (active_focus is not None and (effective_duration >= 300 or event.content_label is not None))
        or (bool(due_soon_titles) and (effective_duration >= 900 or event.content_label in {"youtube_shorts"}))
    )

    if should_assess:
        interpretation = "insufficient_evidence"
        ask_user = False
        llm_used = False
        obs_summary_parts = [event.application]
        if event.window_title:
            obs_summary_parts.append(event.window_title[:120])
        if event.content_label:
            obs_summary_parts.append(f"[{event.content_label}]")
        if snippet:
            obs_summary_parts.append(f"OCR: {snippet[:120]}")
        observation_text = " — ".join(obs_summary_parts)

        if allow_llm and provider is not None:
            # Release any pending SQLite write lock before awaiting local LLM HTTP inference
            db.commit()
            try:
                art = load_prompt_artifact("activity_interpretation")
                schema = get_output_schema("activity_interpretation")
                act_payload = {
                    "input": {
                        "observation": observation_text,
                        "duration_min": max(1, effective_duration // 60),
                    },
                    "context": {
                        "original_intent": effective_intent,
                        "user_said": snippet[:160] if snippet else None,
                        "due_soon": due_soon_titles,
                        "declared_break": bool(declared_break),
                    },
                }
                resp = await provider.complete_json(
                    capability="activity_interpretation",
                    system_prompt=art.instructions,
                    user_payload=act_payload,
                    json_schema=schema,
                    demos=select_relevant_demos(art, act_payload, top_k=4),
                    temperature=0.0,
                )
                validated = validate_capability_output("activity_interpretation", resp.content)
                interpretation = validated["label"]
                ask_user = bool(validated["ask_user"])
                llm_used = True
                record_telemetry(
                    db,
                    metric_type="llm_call",
                    component="activity_interpretation",
                    ok=True,
                    latency_ms=resp.latency_ms,
                    tokens_in=resp.prompt_tokens,
                    tokens_out=resp.completion_tokens,
                )
            except (ProviderUnavailableError, StructuredOutputError):
                record_telemetry(db, metric_type="schema_failure", component="activity_interpretation", ok=False)

        if not llm_used:
            if intent_completed and effective_duration >= 1500:
                interpretation = "possible_drift"
                ask_user = True
            elif event.content_label == "youtube_shorts" and (active_focus is not None or bool(due_soon_titles)):
                interpretation = "possible_drift"
                ask_user = True
            else:
                interpretation = "insufficient_evidence"

        obs.interpretation_label = interpretation
        db.flush()

        if interpretation == "possible_drift":
            category = "behavioral_drift"
            dismissals = _recent_dismissal_count(db, category)
            level = max(1, min(strictness.current_level, 2) - (1 if dismissals >= 2 else 0))
            iv_urgency = "low" if ask_user else "medium"
            assess_used = False

            if allow_llm and provider is not None:
                db.commit()
                try:
                    ass_art = load_prompt_artifact("intervention_assessment")
                    ass_schema = get_output_schema("intervention_assessment")
                    ass_payload = {
                        "input": {
                            "trigger": f"{interpretation} on {observation_text} ({max(1, effective_duration // 60)}m)",
                        },
                        "context": {
                            "label": interpretation,
                            "focus_active": bool(active_focus),
                            "recent_dismissals": dismissals,
                            "due_soon_count": len(due_soon_titles),
                            "due_soon": due_soon_titles,
                        },
                    }
                    ass_resp = await provider.complete_json(
                        capability="intervention_assessment",
                        system_prompt=ass_art.instructions,
                        user_payload=ass_payload,
                        json_schema=ass_schema,
                        demos=select_relevant_demos(ass_art, ass_payload, top_k=4),
                        temperature=0.0,
                    )
                    ass_val = validate_capability_output("intervention_assessment", ass_resp.content)
                    proposed_level = int(ass_val["level"])
                    if proposed_level == 0:
                        level = 0
                    else:
                        level = max(
                            strictness.floor_level,
                            min(strictness.ceiling_level, proposed_level - (1 if dismissals >= 2 else 0)),
                        )
                    iv_urgency = str(ass_val["urgency"])
                    assess_used = True
                except (ProviderUnavailableError, StructuredOutputError):
                    assess_used = False

            if level <= 0:
                decision = "record"
                policy_reason = "Assessed level 0; recorded without interruption"
                msg = f"Recorded activity observation for {event.application}."
            else:
                policy = intervention_svc.evaluate_delivery_policy(
                    db,
                    cooldown_key=f"drift:{event.application.lower()}",
                    same_event=True,
                    quiet_hours=quiet_active,
                    urgent_bypass=False,
                )
                decision = "notify" if policy.decision == "allow" else policy.decision
                policy_reason = policy.reason

                msg = (
                    f"You opened {event.application}"
                    + (f" for '{effective_intent}', which appears finished. " if (intent_completed and effective_intent) else ". ")
                    + (f"Urgent deadline: {due_soon_titles[0]}. " if due_soon_titles else "")
                    + f"You've been there {max(1, effective_duration // 60)}m. Switch back or take a deliberate 5m break?"
                )[:220]

                if allow_llm and provider is not None and decision == "notify":
                    try:
                        msg_art = load_prompt_artifact("intervention_message")
                        msg_schema = get_output_schema("intervention_message")
                        facts = [f"{event.application} open {max(1, effective_duration // 60)}m"]
                        if event.window_title:
                            facts.append(f"Window: {event.window_title[:80]}")
                        if effective_intent:
                            facts.append(f"Intent/Focus: {effective_intent[:80]}")
                        if due_soon_titles:
                            facts.append(f"Due soon: {due_soon_titles[0][:80]}")
                        msg_payload = {
                            "input": {"level": max(1, min(3, level)), "facts": facts},
                            "context": {
                                "rule": None,
                                "offer_options": ["Return to task", "Take a 5m break"],
                            },
                        }
                        msg_resp = await provider.complete_json(
                            capability="intervention_message",
                            system_prompt=msg_art.instructions,
                            user_payload=msg_payload,
                            json_schema=msg_schema,
                            demos=select_relevant_demos(msg_art, msg_payload, top_k=3),
                            temperature=0.2,
                        )
                        msg_val = validate_capability_output("intervention_message", msg_resp.content)
                        msg = str(msg_val["message"])[:220]
                    except (ProviderUnavailableError, StructuredOutputError):
                        pass

            drift_dedupe_key = f"behavioral_drift:{event.application.lower()}"
            iv = intervention_svc.upsert_intervention(
                db,
                dedupe_key=drift_dedupe_key,
                trigger_event_id=event.event_id,
                category=category,
                level=level,
                urgency=iv_urgency,
                message=msg,
                explanation=f"Interpretation={interpretation}; original_intent={effective_intent}; duration_s={effective_duration}",
                is_critical=False,
                requires_response=(decision == "notify"),
                duration_seconds=effective_duration,
                force_decision=decision,
                cooldown_reason_override=policy_reason,
                source_context={
                    "source_record_type": "activity_observation",
                    "source_record_id": obs.id,
                    "application": event.application,
                    "window_title": event.window_title,
                    "duration_seconds": effective_duration,
                    "stated_intent": effective_intent,
                    "reason": f"{interpretation} during {event.application} ({max(1, effective_duration // 60)}m)",
                },
            )
            cand = InterventionCandidate(
                trigger_event_ids=[event.event_id],
                rule_ids=[],
                context_summary=f"behavioral_drift app={event.application} dur={effective_duration}s due_soon={len(due_soon_titles)}",
                evaluation_factors={
                    "interpretation": interpretation,
                    "stated_intent": effective_intent,
                    "intent_completed": intent_completed,
                    "focus_active": bool(active_focus),
                    "due_soon": due_soon_titles,
                    "llm_invoked": llm_used,
                    "assessment_llm_invoked": assess_used,
                    "recent_dismissals": dismissals,
                },
                confidence=0.75 if llm_used else 0.65,
                decision=iv.decision,
                chosen_level=level,
                urgency=iv.urgency,
                cooldown_decision=policy_reason,
                intervention_id=iv.id,
            )
            db.add(cand)
            db.flush()
            if iv.decision == "notify":
                if send_os_notification and iv.lifecycle_state in {"active", "updated"}:
                    send_native_notification("Pacteus · Check-in", iv.message, urgency=iv_urgency)
                interventions_out.append(
                    {
                        "id": iv.id,
                        "decision": iv.decision,
                        "level": iv.level,
                        "message": iv.message,
                        "lifecycle_state": iv.lifecycle_state,
                        "message_id": iv.message_id,
                    }
                )
            else:
                interventions_out.append({"id": iv.id, "decision": iv.decision, "level": iv.level, "message": iv.message})
            candidates_out.append({"id": cand.id, "decision": cand.decision, "level": cand.chosen_level})

    return {
        "event_id": event.event_id,
        "deduplicated": False,
        "observation_id": obs.id,
        "candidates": candidates_out,
        "interventions": interventions_out,
    }
