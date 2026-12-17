"""Unified 4-section pgvector Knowledge Index & Live Today Digest across Me, Present, Past, and Future."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, time as dt_time, timezone
import re
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.application.time_context import (
    format_local_clock,
    format_relative_datetime,
    format_time_until_midnight,
    resolve_user_tz,
)
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import (
    ActivityObservation,
    ConstitutionRule,
    DecisionRecord,
    FocusSession,
    Goal,
    HallRecord,
    KnowledgeEmbedding,
    MemoryItem,
    MoralEvent,
    OngoingItem,
    Opportunity,
    Organization,
    Person,
    PersonalityDescription,
    Task,
)
from app.memory.service import _extract_query_tokens, _trim_clean, embed_text


def upsert_entity_embedding(
    db: Session,
    *,
    section: str,
    entity_type: str,
    entity_id: str,
    title: str,
    content: str,
    metadata: dict[str, Any] | None = None,
    embedding: list[float] | None = None,
) -> KnowledgeEmbedding:
    """Create or update a 4-section pgvector knowledge entry, preserving resilience when embeddings are offline."""
    clean_title = (title or "").strip()[:240]
    clean_content = (content or "").strip()
    if not clean_content:
        clean_content = clean_title or entity_type

    existing = (
        db.query(KnowledgeEmbedding)
        .filter(
            KnowledgeEmbedding.entity_type == entity_type,
            KnowledgeEmbedding.entity_id == entity_id,
        )
        .first()
    )
    if existing is not None:
        text_changed = (existing.title != clean_title) or (existing.content != clean_content)
        existing.section = section
        existing.title = clean_title
        existing.content = clean_content
        if metadata is not None:
            existing.metadata_json = metadata
        if embedding is not None:
            existing.embedding = embedding
        elif text_changed or existing.embedding is None:
            vec = embed_text(f"{clean_title}\n{clean_content}".strip())
            if vec is not None:
                existing.embedding = vec
        db.flush()
        return existing

    vec = embedding if embedding is not None else embed_text(f"{clean_title}\n{clean_content}".strip())
    row = KnowledgeEmbedding(
        section=section,
        entity_type=entity_type,
        entity_id=entity_id,
        title=clean_title,
        content=clean_content,
        metadata_json=metadata or {},
        embedding=vec,
    )
    db.add(row)
    db.flush()
    return row


def delete_entity_embedding(db: Session, *, entity_type: str, entity_id: str) -> None:
    db.query(KnowledgeEmbedding).filter(
        KnowledgeEmbedding.entity_type == entity_type,
        KnowledgeEmbedding.entity_id == entity_id,
    ).delete(synchronize_session=False)
    db.flush()


def sync_all_knowledge_embeddings(db: Session, *, only_missing: bool = True) -> int:
    """Index entities across all 4 Pacteus sections into `knowledge_embeddings`."""
    from app.cores import service as cores_svc

    existing_map: dict[tuple[str, str], KnowledgeEmbedding] = {
        (row.entity_type, row.entity_id): row for row in db.query(KnowledgeEmbedding).all()
    }
    synced = 0

    def _sync_one(
        *,
        section: str,
        entity_type: str,
        entity_id: str,
        title: str,
        content: str,
        metadata: dict[str, Any] | None = None,
        precomputed_vec: list[float] | None = None,
    ) -> None:
        nonlocal synced
        cur = existing_map.get((entity_type, entity_id))
        clean_t = (title or "").strip()[:240]
        clean_c = (content or "").strip() or clean_t or entity_type
        if only_missing and cur is not None and cur.embedding is not None and cur.title == clean_t and cur.content == clean_c:
            return
        row = upsert_entity_embedding(
            db,
            section=section,
            entity_type=entity_type,
            entity_id=entity_id,
            title=clean_t,
            content=clean_c,
            metadata=metadata,
            embedding=precomputed_vec,
        )
        existing_map[(entity_type, entity_id)] = row
        synced += 1

    # ME
    for m in db.query(MemoryItem).filter(MemoryItem.status == "active").all():
        _sync_one(
            section="me",
            entity_type="memory",
            entity_id=m.id,
            title=m.category,
            content=m.statement,
            metadata={"category": m.category, "basis": m.basis},
            precomputed_vec=m.embedding,
        )
    for d in db.query(PersonalityDescription).filter(PersonalityDescription.is_active.is_(True)).all():
        _sync_one(
            section="me",
            entity_type="personality",
            entity_id=d.id,
            title=f"Personality ({d.kind})",
            content=d.content,
            metadata={"kind": d.kind},
        )
    for r in db.query(ConstitutionRule).filter(ConstitutionRule.active.is_(True)).all():
        _sync_one(
            section="me",
            entity_type="constitution_rule",
            entity_id=r.id,
            title=r.title,
            content=f"{r.rule_type}: {r.description}",
            metadata={"severity": r.severity, "rule_type": r.rule_type},
        )
    for c_item in cores_svc.list_cores_with_latest(db):
        la = c_item["latest_assessment"]
        defn = c_item["definition"]
        if la is not None:
            _sync_one(
                section="me",
                entity_type="core",
                entity_id=defn.slug,
                title=f"Core: {defn.name} ({la.score:+.2f}, {la.qualitative_state})",
                content=la.summary,
                metadata={"slug": defn.slug, "score": float(la.score), "state": la.qualitative_state},
            )

    # PRESENT
    for t in db.query(Task).filter(Task.status != "cancelled").all():
        parts = [t.description or ""]
        if t.counterparty:
            parts.append(f"with {t.counterparty}")
        if t.due_at:
            parts.append(f"due {t.due_at.isoformat()}")
        _sync_one(
            section="present",
            entity_type="task",
            entity_id=t.id,
            title=f"{t.kind.title()}: {t.title}",
            content=" | ".join(p for p in parts if p) or t.title,
            metadata={"status": t.status, "kind": t.kind},
        )
    for og in db.query(OngoingItem).filter(OngoingItem.status == "active").all():
        _sync_one(
            section="present",
            entity_type="ongoing",
            entity_id=og.id,
            title=f"Ongoing ({og.category}): {og.name}",
            content=og.description or og.name,
            metadata={"category": og.category, "status": og.status},
        )
    for opp in db.query(Opportunity).all():
        _sync_one(
            section="present",
            entity_type="opportunity",
            entity_id=opp.id,
            title=f"Opportunity ({opp.user_decision}): {opp.title}",
            content=opp.description or opp.title,
            metadata={"fit": opp.fit_assessment, "decision": opp.user_decision},
        )
    for p in db.query(Person).all():
        _sync_one(
            section="present",
            entity_type="person",
            entity_id=p.id,
            title=f"Person: {p.name}",
            content=" | ".join(x for x in [p.role_or_relation or "", p.notes or ""] if x) or p.name,
            metadata={"role": p.role_or_relation},
        )
    for org in db.query(Organization).all():
        _sync_one(
            section="present",
            entity_type="organization",
            entity_id=org.id,
            title=f"Organization: {org.name}",
            content=" | ".join(x for x in [org.org_type or "", org.role or ""] if x) or org.name,
            metadata={"org_type": org.org_type, "role": org.role},
        )

    # PAST
    for dec in db.query(DecisionRecord).all():
        body = f"Context: {dec.context}. Reasoning: {dec.reasoning}."
        if dec.actual_outcome:
            body += f" Outcome: {dec.actual_outcome}."
        if dec.lessons_learned:
            body += f" Lessons: {dec.lessons_learned}."
        _sync_one(
            section="past",
            entity_type="decision",
            entity_id=dec.id,
            title=f"Decision: {dec.title}",
            content=body,
            metadata={"has_outcome": bool(dec.actual_outcome)},
        )
    for me in db.query(MoralEvent).all():
        _sync_one(
            section="past",
            entity_type="moral_event",
            entity_id=me.id,
            title=f"Moral Event: {me.title}",
            content=f"{me.description}" + (f" | Reflection: {me.reflection}" if me.reflection else ""),
            metadata={"provenance": me.provenance},
        )
    for hr in db.query(HallRecord).all():
        _sync_one(
            section="past",
            entity_type="hall_record",
            entity_id=hr.id,
            title=f"Hall of {hr.kind.title()}: {hr.title}",
            content=f"{hr.description}" + (f" | Lesson: {hr.lesson}" if hr.lesson else ""),
            metadata={"kind": hr.kind},
        )

    # FUTURE
    for g in db.query(Goal).all():
        ms_titles = [m.title for m in g.milestones]
        body = g.description or g.motivation or g.title
        if ms_titles:
            body += " | Milestones: " + "; ".join(ms_titles[:8])
        _sync_one(
            section="future",
            entity_type="goal",
            entity_id=g.id,
            title=f"Goal ({g.status}, {g.progress_percent}%): {g.title}",
            content=body,
            metadata={"status": g.status, "progress_percent": g.progress_percent},
        )

    return synced


def search_knowledge(
    db: Session,
    query: str,
    *,
    sections: list[str] | None = None,
    entity_types: list[str] | None = None,
    limit: int = 8,
    query_embedding: list[float] | None = None,
) -> list[dict[str, Any]]:
    """Hybrid pgvector + keyword search across Me, Present, Past, and Future."""
    tokens = _extract_query_tokens(query)
    q_vec = query_embedding if query_embedding is not None else (embed_text(query) if query.strip() else None)

    if q_vec is not None:
        dist_col = (1.0 - KnowledgeEmbedding.embedding.cosine_distance(q_vec)).label("sem_sim")
        q = db.query(KnowledgeEmbedding, dist_col)
    else:
        q = db.query(KnowledgeEmbedding)

    if sections:
        q = q.filter(KnowledgeEmbedding.section.in_(sections))
    if entity_types:
        q = q.filter(KnowledgeEmbedding.entity_type.in_(entity_types))

    rows = q.order_by(KnowledgeEmbedding.updated_at.desc()).all()
    scored: list[tuple[float, KnowledgeEmbedding]] = []
    for item in rows:
        if q_vec is not None:
            row, pg_sem = item
            sem_score = float(pg_sem) if pg_sem is not None else 0.0
        else:
            row = item
            sem_score = 0.0
        blob = f"{row.title} {row.content}".lower()
        kw_hits = sum(1 for t in tokens if re.search(rf"\b{re.escape(t)}\b", blob))
        kw_score = (kw_hits / len(tokens)) if tokens else 0.0
        if q_vec is not None:
            combined_raw = (0.60 * max(0.0, sem_score) + 0.40 * kw_score) if tokens else max(0.0, sem_score)
        else:
            combined_raw = kw_score
        if not query.strip() or kw_hits > 0 or sem_score >= 0.48:
            scored.append((round(combined_raw, 4), row))

    scored.sort(key=lambda pair: (-pair[0], pair[1].entity_type, pair[1].title))
    return [
        {
            "section": r.section,
            "entity_type": r.entity_type,
            "entity_id": r.entity_id,
            "title": r.title,
            "content": r.content,
            "metadata": r.metadata_json,
            "score": sc,
        }
        for sc, r in scored[:limit]
    ]


def build_live_today_digest(
    db: Session,
    tz_name: str | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build a compact factual snapshot of Local Time, Today's Activity, Focus, Tasks, Reminders, Finance, and Core Scores."""
    from app.cores import service as cores_svc
    from app.finance import service as finance_svc
    from app.identity import service as identity_svc
    from app.reminders import service as reminders_svc
    from app.tasks import service as tasks_svc

    now_utc = ensure_utc(now) or utc_now()
    raw_tz = tz_name
    if not raw_tz:
        raw_tz = identity_svc.get_or_create_profile(db).timezone or "UTC"
    clean_tz, tz = resolve_user_tz(raw_tz)
    local_now = now_utc.astimezone(tz)
    local_midnight = datetime.combine(local_now.date(), dt_time.min, tzinfo=tz).astimezone(timezone.utc)
    local_clock_str = format_local_clock(now_utc, clean_tz)

    # 1. Today's ActivityWatch / Screenpipe observations
    app_secs: dict[str, int] = defaultdict(int)
    for obs in db.query(ActivityObservation).order_by(ActivityObservation.observed_at.desc()).limit(250).all():
        ts = ensure_utc(obs.observed_at)
        if ts and ts >= local_midnight:
            app_secs[obs.application] += max(0, int(obs.duration_seconds or 0))
    total_act_mins = round(sum(app_secs.values()) / 60)
    top_apps = sorted(app_secs.items(), key=lambda kv: -kv[1])[:4]
    activity_summary = (
        f"{total_act_mins}m tracked today (" + ", ".join(f"{app} {round(sec / 60)}m" for app, sec in top_apps) + ")"
        if top_apps
        else "No activity tracked yet today"
    )

    # 2. Focus sessions today + active focus
    active_focus = db.query(FocusSession).filter(FocusSession.status.in_(["active", "paused"])).first()
    today_focus_mins = 0
    today_focus_count = 0
    for fs in db.query(FocusSession).order_by(FocusSession.started_at.desc()).limit(30).all():
        st = ensure_utc(fs.started_at)
        if st and st >= local_midnight:
            today_focus_count += 1
            today_focus_mins += round(int(fs.elapsed_seconds or 0) / 60)
    focus_summary = (
        f"Active focus: '{active_focus.label}' ({active_focus.status}); {today_focus_count} session(s) / {today_focus_mins}m today"
        if active_focus
        else f"{today_focus_count} focus session(s) / {today_focus_mins}m today"
    )

    # 3. Open tasks & urgency (with temporal labels: OVERDUE / today HH:MM / tomorrow HH:MM)
    open_tasks = db.query(Task).filter(Task.status.in_(["open", "in_progress", "renegotiated"])).all()
    open_tasks.sort(key=lambda t: (t.due_at is None, ensure_utc(t.due_at) or now_utc))
    urgent_count = sum(1 for t in open_tasks if tasks_svc.is_task_urgent(t, now=now_utc))
    task_entries = [
        f"{t.title} ({format_relative_datetime(t.due_at, now_utc, clean_tz)})"
        if t.due_at is not None
        else t.title
        for t in open_tasks[:4]
    ]
    tasks_summary = f"{len(open_tasks)} open task(s) ({urgent_count} urgent/soon)" + (
        ": " + "; ".join(task_entries) if task_entries else ""
    )

    # 3b. Upcoming scheduled reminders
    sched_reminders = reminders_svc.list_reminders(db, status="scheduled")[:4]
    reminders_summary = (
        f"{len(sched_reminders)} scheduled: "
        + "; ".join(
            f"{r.title} ({format_relative_datetime(r.remind_at, now_utc, clean_tz, past_label='DUE/PASSED')})"
            for r in sched_reminders
        )
        if sched_reminders
        else "No scheduled reminders"
    )

    # 4. Weekly finance
    fin = finance_svc.get_weekly_review(db, days=7)
    fin_parts = [
        f"{curr} +{round(v['income_minor'] / 100, 2)} / -{round(v['expense_minor'] / 100, 2)} (net {round(v['net_minor'] / 100, 2)})"
        for curr, v in fin.get("totals_by_currency", {}).items()
    ]
    finance_summary = (
        f"{fin.get('transaction_count', 0)} tx (7d): " + ", ".join(fin_parts)
        if fin_parts
        else f"{fin.get('transaction_count', 0)} finance transaction(s) in last 7d"
    )

    # 5. Core scoreboard (compact numbers only)
    core_scoreboard: list[dict[str, Any]] = []
    for c_item in cores_svc.list_cores_with_latest(db):
        la = c_item["latest_assessment"]
        defn = c_item["definition"]
        score_val = round(float(la.score), 2) if la is not None else 0.0
        delta_val = round(float(la.delta), 2) if la is not None else 0.0
        state_val = la.qualitative_state if la is not None else "steady"
        core_scoreboard.append(
            {
                "slug": defn.slug,
                "name": defn.name,
                "score": score_val,
                "delta": delta_val,
                "qualitative_state": state_val,
            }
        )
    scoreboard_str = ", ".join(f"{c['name']} {c['score']:+.2f}" for c in core_scoreboard)

    time_left_today = format_time_until_midnight(now_utc, clean_tz)
    lines = [
        f"- Current Local Time: {local_clock_str}",
        f"- Time Left Today: {time_left_today}",
        f"- Today Activity: {_trim_clean(activity_summary, 180)}",
        f"- Focus: {_trim_clean(focus_summary, 160)}",
        f"- Open Tasks: {_trim_clean(tasks_summary, 240)}",
        f"- Scheduled Reminders: {_trim_clean(reminders_summary, 220)}",
        f"- 7d Finance: {_trim_clean(finance_summary, 160)}",
        f"- Core Scores (-100..+100): {scoreboard_str}",
    ]
    return {
        "current_local_time": local_clock_str,
        "time_left_today": time_left_today,
        "activity_summary": activity_summary,
        "focus_summary": focus_summary,
        "tasks_summary": tasks_summary,
        "reminders_summary": reminders_summary,
        "finance_summary": finance_summary,
        "core_scoreboard": core_scoreboard,
        "text": "\n".join(lines),
    }
