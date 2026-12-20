"""Tests for Multi-Goal Trajectory, Chat Activity Auto-Detector, Smart Wisdom Rule, and Credibility Core."""
from __future__ import annotations

from datetime import timedelta

from app.cores import service as cores_svc
from app.goals import service as goals_svc
from app.goals import trajectory as trajectory_svc
from app.goals.chat_activity_detector import _heuristic_detect
from app.history import service as history_svc
from app.infrastructure.db import utc_now
from app.tasks import service as tasks_svc


def _core_score(db_session, slug: str) -> float:
    for item in cores_svc.list_cores_with_latest(db_session):
        if item["definition"].slug == slug:
            la = item["latest_assessment"]
            return round(float(la.score), 2) if la is not None else 0.0
    return 0.0


def test_multi_goal_trajectory_colors_and_dotted_drift(db_session):
    g1 = goals_svc.create_goal(db_session, title="Ship Pacteus Hackathon", milestones=["API", "UI"])
    g2 = goals_svc.create_goal(db_session, title="System Design Mastery", milestones=["Caching"])
    db_session.flush()

    trajectory_svc.record_trajectory_pulse(
        db_session,
        title="Built trajectory SVG graph",
        alignment="on_goal",
        duration_minutes=60,
        goal_id=g1.id,
    )
    trajectory_svc.record_trajectory_pulse(
        db_session,
        title="Watched YouTube shorts",
        alignment="off_track",
        duration_minutes=45,
        goal_id=g2.id,
    )
    db_session.flush()

    payload = trajectory_svc.build_trajectory_payload(db_session, days=14)
    assert len(payload["aggregate_series"]) == 14
    assert g1.id in payload["goal_series"]
    assert g2.id in payload["goal_series"]

    colors = [g["color"] for g in payload["goals"]]
    assert len(set(colors)) == 2

    g1_today = payload["goal_series"][g1.id][-1]
    g2_today = payload["goal_series"][g2.id][-1]
    assert g1_today["status"] == "on_goal" and g1_today["is_dotted"] is False
    assert g2_today["status"] == "off_track" and g2_today["is_dotted"] is True


def test_chat_activity_heuristic_english_and_roman_urdu(db_session):
    g1 = goals_svc.create_goal(db_session, title="Backend API Launch", milestones=["Auth endpoint"])
    db_session.flush()

    en = _heuristic_detect("I worked on backend API for 45 mins", [g1])
    assert en is not None
    assert en["alignment"] == "on_goal"
    assert en["duration_minutes"] == 45
    assert en["goal_id"] == g1.id

    ur_drift = _heuristic_detect("aaj 2 ghante youtube shorts dekh ke zaya kr diye", [g1])
    assert ur_drift is not None
    assert ur_drift["alignment"] == "off_track"
    assert ur_drift["duration_minutes"] == 120

    assert _heuristic_detect("salam", [g1]) is None


def test_decision_journal_smart_wisdom_rule(db_session):
    w0 = _core_score(db_session, "wisdom")

    d_pos = history_svc.create_decision(
        db_session,
        title="Use local pgvector",
        context="Architecture",
        alternatives=["Pinecone", "pgvector"],
        reasoning="Zero cloud cost",
    )
    history_svc.update_decision_outcome(
        db_session,
        d_pos.id,
        actual_outcome="Fast local search",
        lessons_learned="Local-first is simpler",
        outcome_polarity="positive",
    )
    w1 = _core_score(db_session, "wisdom")
    assert w1 > w0 and d_pos.wisdom_delta is not None and d_pos.wisdom_delta > 0

    d_neg_lessons = history_svc.create_decision(
        db_session,
        title="Skipped pre-demo check",
        context="Rush",
        alternatives=["Check", "Skip"],
        reasoning="Save time",
    )
    history_svc.update_decision_outcome(
        db_session,
        d_neg_lessons.id,
        actual_outcome="UI glitch during demo",
        lessons_learned="Always run typecheck first",
        outcome_polarity="negative",
    )
    w2 = _core_score(db_session, "wisdom")

    d_neg_no_lessons = history_svc.create_decision(
        db_session,
        title="Impulse rewrite",
        context="Late night",
        alternatives=["Keep", "Rewrite"],
        reasoning="Bored",
    )
    history_svc.update_decision_outcome(
        db_session,
        d_neg_no_lessons.id,
        actual_outcome="Lost 4 hours",
        lessons_learned=None,
        outcome_polarity="negative",
    )
    w3 = _core_score(db_session, "wisdom")

    # Negative with lessons drops less than negative without lessons
    assert w2 < w1
    assert w3 < w2
    assert (w1 - w2) < (w2 - w3)


def test_credibility_core_symmetric_scoring(db_session):
    c0 = _core_score(db_session, "credibility")

    t1 = tasks_svc.create_task(db_session, title="On-time delivery", kind="commitment", due_at=utc_now() + timedelta(days=1))
    tasks_svc.update_task(db_session, t1.id, {"status": "completed"})
    c1 = _core_score(db_session, "credibility")
    assert c1 > c0

    t2 = tasks_svc.create_task(db_session, title="Broken promise", kind="commitment", due_at=utc_now() + timedelta(days=1))
    tasks_svc.update_task(db_session, t2.id, {"status": "cancelled"})
    c2 = _core_score(db_session, "credibility")
    assert c2 < c1

    history_svc.create_hall_record(db_session, kind="fame", title="Shipped cleanly", description="On time")
    c3 = _core_score(db_session, "credibility")
    assert c3 > c2

    history_svc.create_hall_record(db_session, kind="shame", title="Missed standup", description="No notice")
    c4 = _core_score(db_session, "credibility")
    assert c4 < c3
