"""Tests for Health core self-reports, protected Onboarding, Agent Preferences, Dynamic Distractions & Goals."""
from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.agent.providers.base import ProviderHealth, ProviderResponse
from app.agent.runtime import orchestrator
from app.constitution import service as constitution_svc
from app.cores import service as cores_svc
from app.goals import service as goals_svc
from app.identity import service as identity_svc
from app.infrastructure.db import get_db
from app.integrations.os.app_controller import request_graceful_close
from app.main import app


class CaptureProvider:
    def __init__(self, responses: dict[str, Any] | None = None) -> None:
        self.responses = responses or {}
        self.prompts: list[tuple[str, str]] = []

    async def health_check(self) -> ProviderHealth:
        return ProviderHealth(available=True, provider="fake", model="fake-model")

    async def complete_json(self, *, capability: str, **_kwargs: Any) -> ProviderResponse:
        if capability in self.responses:
            return ProviderResponse(content=self.responses[capability], model="fake-model", latency_ms=2.0)
        raise KeyError(capability)

    async def complete_text(self, *, system_prompt: str, user_prompt: str, **_kwargs: Any) -> ProviderResponse:
        self.prompts.append((system_prompt, user_prompt))
        return ProviderResponse(content="Noted.", model="fake-model", latency_ms=2.0)


@pytest.mark.asyncio
async def test_health_statements_update_health_core_automatically(db_session) -> None:
    provider = CaptureProvider(
        responses={
            "intent_routing": {"intents": ["event_report"], "needs_clarification": False},
            # Even if LLM returns empty links for sickness, deterministic health cue proposes Health Core shift!
            "core_evidence_classification": {"links": [], "needs_more_info": False},
            "context_sync": {"organizations": [], "people": [], "ongoing_items": [], "task_updates": []},
            "memory_extraction": {"memories": []},
        }
    )

    turn1 = await orchestrator.handle_chat_message(
        db_session,
        content="I am 6 feet tall and 60 kg weight. I feel fairly healthy",
        provider=provider,
    )
    health_props1 = [p for p in turn1["proposals"] if p.command_type == "cores.record_evidence"]
    assert len(health_props1) == 1 and health_props1[0].status == "pending_approval"
    assert health_props1[0].arguments_json["score_previews"][0]["projected_delta"] > 0
    orchestrator.approve_proposal(db_session, health_props1[0].id)
    hist1 = cores_svc.get_core_history(db_session, "health")
    assert len(hist1) == 1
    assert hist1[0].score > 0
    assert hist1[0].qualitative_state == "steady"

    turn2 = await orchestrator.handle_chat_message(
        db_session,
        conversation_id=turn1["conversation_id"],
        content="I feel kind of sick. I have been sick for the past 4 months.",
        provider=provider,
    )
    health_props2 = [p for p in turn2["proposals"] if p.command_type == "cores.record_evidence"]
    assert len(health_props2) == 1 and health_props2[0].status == "pending_approval"
    assert health_props2[0].arguments_json["score_previews"][0]["projected_delta"] < 0
    orchestrator.approve_proposal(db_session, health_props2[0].id)
    hist2 = cores_svc.get_core_history(db_session, "health")
    assert len(hist2) == 2
    assert hist2[0].score < hist1[0].score


@pytest.mark.asyncio
async def test_agent_preferences_updated_from_chat_and_enforced_with_references(db_session) -> None:
    cores_svc.record_assessment(
        db_session,
        core_slug="health",
        summary="Recovering from 4 months illness",
        qualitative_state="needs_attention",
    )
    provider = CaptureProvider(
        responses={
            "intent_routing": {"intents": ["general_chat"], "needs_clarification": False},
            "memory_extraction": {"memories": []},
        }
    )
    await orchestrator.handle_chat_message(
        db_session,
        content="Please prefer short responses and always include proper references about my health",
        provider=provider,
    )
    prof = identity_svc.get_or_create_profile(db_session)
    prefs = identity_svc.get_agent_preferences(prof)
    assert prefs["response_length"] == "short"
    assert prefs["include_references"] is True

    sys_prompt, _user_prompt = provider.prompts[-1]
    assert "SHORT responses" in sys_prompt
    assert "PROPER REFERENCES" in sys_prompt
    assert "`Core > Health`" in sys_prompt


def test_onboarding_chat_protected_from_deletion_and_captures_objective_and_subjective_data(db_session) -> None:
    def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    try:
        client = TestClient(app)

        convs_resp = client.get("/api/v1/chat/conversations")
        assert convs_resp.status_code == 200
        convs = convs_resp.json()
        assert len(convs) >= 2
        assert convs[0]["kind"] == "daily"
        assert convs[0]["is_protected"] is True
        onb_conv = next(c for c in convs if c["kind"] == "onboarding")
        assert onb_conv["is_protected"] is True

        # Protected Daily Chat and Onboarding chat can NEVER be deleted
        assert client.delete(f"/api/v1/chat/conversations/{convs[0]['id']}").status_code == 403
        del_resp = client.delete(f"/api/v1/chat/conversations/{onb_conv['id']}")
        assert del_resp.status_code == 403

        state = client.get("/api/v1/onboarding").json()
        core_qs = [q for q in state["questions"] if q["section"] == "core"]
        assert all(q["objective"] is True for q in core_qs)
        assert all(any("neutral" in opt["label"].lower() for opt in q["options"]) for q in core_qs)

        # Answer objective health core question + subjective agent preferences question
        ans1 = client.post(
            "/api/v1/onboarding/answer",
            json={"question_id": "core_health", "selected_value": "strained", "note": "Sick 4 months, 6ft 60kg"},
        )
        assert ans1.status_code == 200
        assert cores_svc.get_core_history(db_session, "health")[0].qualitative_state == "needs_attention"

        ans2 = client.post(
            "/api/v1/onboarding/answer",
            json={"question_id": "subj_agent_prefs", "selected_value": "short_refs", "note": "No filler"},
        )
        assert ans2.status_code == 200
        prefs = client.get("/api/v1/profile/preferences").json()
        assert prefs["response_length"] == "short"
        assert prefs["include_references"] is True
        assert "No filler" in prefs["custom_rules"]
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_dynamic_distractions_and_dynamic_goals_api(db_session) -> None:
    def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    try:
        client = TestClient(app)

        # 1. Dynamic Distraction rule with during_focus & after_minutes evaluation + managed close
        cr = client.post(
            "/api/v1/distractions",
            json={
                "title": "Guard Reddit during focus",
                "applications": ["Chrome"],
                "content_patterns": ["reddit.com"],
                "trigger_mode": "during_focus",
                "grace_minutes": 5,
                "severity": "medium",
                "allow_close": True,
            },
        )
        assert cr.status_code == 200
        rule_id = cr.json()["id"]

        rule_obj = constitution_svc.list_rules(db_session, active_only=True)[0]
        # Outside focus -> allowed
        res_off = constitution_svc.evaluate_rule_against_observation(
            rule_obj, app="Chrome", window_title="reddit.com/r/python", focus_active=False, continuous_duration_seconds=600
        )
        assert res_off.decision == "no_violation"
        # Inside focus within grace -> allowed
        res_grace = constitution_svc.evaluate_rule_against_observation(
            rule_obj, app="Chrome", window_title="reddit.com/r/python", focus_active=True, continuous_duration_seconds=120
        )
        assert res_grace.decision == "no_violation"
        # Inside focus after grace -> violation_detected
        res_viol = constitution_svc.evaluate_rule_against_observation(
            rule_obj, app="Chrome", window_title="reddit.com/r/python", focus_active=True, continuous_duration_seconds=400
        )
        assert res_viol.decision == "violation_detected"

        # User distraction app is closeable (dry_run) once registered & allowlisted
        close_res = request_graceful_close(db_session, target="Chrome", dry_run=True)
        assert close_res.executed is True

        # Dynamic PATCH & DELETE
        pr = client.patch(f"/api/v1/distractions/{rule_id}", json={"trigger_mode": "always", "active": False})
        assert pr.status_code == 200
        assert pr.json()["active"] is False
        assert client.delete(f"/api/v1/distractions/{rule_id}").status_code == 200

        # 2. Dynamic Goals CRUD & Milestone Addition & Trajectory
        g_resp = client.post(
            "/api/v1/goals",
            json={"title": "Recover stamina", "motivation": "Consistent daily energy", "milestones": ["Walk 20m daily"]},
        )
        assert g_resp.status_code == 200
        gid = g_resp.json()["id"]

        ms_resp = client.post(f"/api/v1/goals/{gid}/milestones", json={"title": "Sleep before 11 PM"})
        assert ms_resp.status_code == 200

        up_resp = client.patch(f"/api/v1/goals/{gid}", json={"status": "paused", "target_phrase": "Next month"})
        assert up_resp.status_code == 200
        assert up_resp.json()["status"] == "paused"

        goals_list = client.get("/api/v1/goals").json()
        assert len(goals_list) == 1
        assert goals_list[0]["direction"] in {"early_stage", "stagnant_needs_action", "progressing", "on_track_completed"}
        assert len(goals_list[0]["milestones"]) == 2
        assert goals_svc.get_goal(db_session, gid).status == "paused"
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_onboarding_chatgpt_persona_one_step_import_and_validation(db_session) -> None:
    from app.ongoing import service as ongoing_svc
    from app.relationships import service as rel_svc

    def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    try:
        client = TestClient(app)
        ob = client.get("/api/v1/onboarding")
        assert ob.status_code == 200
        ob_data = ob.json()
        assert ob_data["persona_schema_version"] == "personal_os_persona_v1"
        assert "personal_os_persona_v1" in ob_data["chatgpt_import_prompt"]

        # Invalid JSON -> 400
        bad_resp = client.post("/api/v1/onboarding/import-persona", json={"raw_text": "not valid json"})
        assert bad_resp.status_code == 400

        raw_chatgpt_reply = """Here is your persona export:

```json
{
  "schema_version": "personal_os_persona_v1",
  "profile": {
    "name": "Hammad Ali",
    "education": "BS Computer Science at UMT Sialkot",
    "occupation": "President of CSS & Software Builder",
    "background": "Final-year CS student building Pacteus and leading Wing Heads in CSS.",
    "timezone": "Asia/Karachi",
    "default_currency": "PKR",
    "interests": ["3D Animation", "Houdini", "Systems Programming"],
    "personal_values": ["Directness", "Honesty"]
  },
  "personality_notes": [
    "Prefers deterministic systems and concise technical answers."
  ],
  "agent_preferences": {
    "response_length": "short",
    "include_references": true,
    "tone": "concise_direct",
    "custom_rules": ["Never assume unstated details; always ask for clarification."]
  },
  "cores": {
    "health": {"state": "steady", "summary": "Sleeping 7 hours consistently."},
    "mastery": {"state": "improving", "summary": "Daily FastAPI + Rust/Tauri development."}
  },
  "organizations": [
    {"name": "Computer Science Society (CSS)", "org_type": "university_society", "role": "President"}
  ],
  "people": [
    {"name": "Wing Heads", "relation_type": "team", "role_or_relation": "Society Leads", "organization_name": "Computer Science Society (CSS)", "notes": "Delegate society execution tasks"}
  ],
  "ongoing_items": [
    {"name": "Pacteus", "category": "project", "description": "Local-first life operating system"}
  ],
  "goals": [
    {"title": "Ship Pacteus v1", "description": "Reliable local assistant", "milestones": ["Verify pgvector + onboarding"]}
  ],
  "memories": [
    {"category": "identity_preference", "statement": "Hammad prefers PostgreSQL over SQLite for reliability."}
  ],
  "distractions": [
    {"title": "No Instagram", "applications": ["Chrome", "Firefox"], "content_patterns": ["https://instagram.com/*"], "trigger_mode": "always", "grace_minutes": 0, "severity": "high", "allow_close": true}
  ]
}
```"""

        imp_resp = client.post("/api/v1/onboarding/import-persona", json={"raw_text": raw_chatgpt_reply})
        assert imp_resp.status_code == 200
        body = imp_resp.json()
        assert body["onboarding"]["completed"] is True
        assert body["imported"]["profile_updated"] is True
        assert body["imported"]["personality_notes_added"] == 1
        assert body["imported"]["agent_preferences_updated"] is True
        assert set(body["imported"]["cores_updated"]) == {"health", "mastery"}
        assert body["imported"]["organizations_saved"] == 1
        assert body["imported"]["people_saved"] == 1
        assert body["imported"]["ongoing_items_saved"] == 1
        assert body["imported"]["goals_created"] == 1
        assert body["imported"]["memories_added"] == 1
        assert body["imported"]["distractions_created"] == 1

        prof = identity_svc.get_or_create_profile(db_session)
        assert prof.name == "Hammad Ali"
        assert "3D Animation" in (prof.interests or [])
        assert identity_svc.get_agent_preferences(prof)["response_length"] == "short"
        assert any(o["name"] == "Computer Science Society (CSS)" for o in rel_svc.list_organizations_with_commitments(db_session))
        assert any(og.name == "Pacteus" for og in ongoing_svc.list_ongoing_items(db_session))
        assert request_graceful_close(db_session, target="Firefox", dry_run=True).executed is True

        # Re-importing the exact same payload deduplicates cleanly without duplicating notes/goals/rules
        imp_again = client.post("/api/v1/onboarding/import-persona", json={"raw_text": raw_chatgpt_reply})
        assert imp_again.status_code == 200
        again = imp_again.json()["imported"]
        assert again["personality_notes_added"] == 0
        assert again["goals_created"] == 0
        assert again["memories_added"] == 0
        assert again["distractions_created"] == 0
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.mark.asyncio
async def test_self_knowledge_query_injects_full_persona_without_stopword_noise_or_hex_ids(db_session) -> None:
    import re
    from app.memory import service as memory_svc
    from app.onboarding import service as onboarding_svc
    from app.relationships import service as rel_svc

    long_wisdom_summary = (
        "Demonstrates strong analytical thinking, curiosity, and systems-level reasoning. "
        "Frequently evaluates technical architectures, career paths, educational opportunities, "
        "and long-term consequences before making decisions. Understands the importance of "
        "evidence-backed execution over hype."
    )
    identity_svc.update_profile(
        db_session,
        {
            "name": "Hammad Ali",
            "occupation": "President of CSS & Software Builder",
            "background": "CS undergrad building Pacteus and 3D pipelines.",
            "interests": ["Local LLMs", "Houdini", "Linux"],
            "personal_values": ["Directness", "Mastery"],
        },
    )
    identity_svc.update_agent_preferences(
        db_session,
        {
            "response_length": "short",
            "include_references": True,
            "custom_rules": [f"Custom rule {i}" for i in range(15)],
        },
        actor="user",
    )
    identity_svc.add_personality_description(
        db_session,
        kind="user_confirmed",
        content="Prefers deterministic architecture and direct honest feedback.",
    )
    rel_svc.upsert_organization(db_session, name="Computer Science Society (CSS)", org_type="university_society", role="President")
    goals_svc.create_goal(db_session, title="Ship Pacteus v1", milestones=["Verify pgvector"])
    memory_svc.add_memory(db_session, category="identity_preference", statement="Enjoys slow uplifting songs without romantic themes.")
    memory_svc.add_memory(db_session, category="project", statement="Exploring RDR2 mechanics.")

    res_imp = onboarding_svc.import_persona_from_chatgpt(
        db_session,
        persona={
            "cores": {
                "wisdom": {"state": "improving", "summary": long_wisdom_summary},
            }
        },
        mark_onboarding_complete=False,
    )
    assert "wisdom" in res_imp["imported"]["cores_updated"]
    wisdom_latest = next(
        c["latest_assessment"] for c in cores_svc.list_cores_with_latest(db_session) if c["definition"].slug == "wisdom"
    )
    assert wisdom_latest is not None
    assert "evidence-backed execution over hype." in wisdom_latest.summary

    # Stopword filtering: "What do you know about me? Personality and all" must not keyword-match "and"/"me"/"all"
    assert memory_svc._extract_query_tokens("What do you know about me? Personality and all") == {"personality"}

    provider = CaptureProvider(
        responses={
            "intent_routing": {"intents": ["history_question"], "needs_clarification": False},
        }
    )
    await orchestrator.handle_chat_message(
        db_session,
        content="What do you know about me? Personality and all",
        provider=provider,
    )
    sys_prompt, _ = provider.prompts[-1]
    assert "Hammad Ali" in sys_prompt
    assert "Prefers deterministic architecture and direct honest feedback." in sys_prompt
    assert "Computer Science Society (CSS) (President)" in sys_prompt
    assert "Ship Pacteus v1" in sys_prompt
    assert "Eight Personal Cores:" in sys_prompt
    # Self-overview relaxes 1-2 sentence truncation even when response_length is "short"
    assert "1-2 crisp sentences maximum" not in sys_prompt
    # Never leaks raw 8-hex memory IDs into reference context
    assert not re.search(r"\[Memory:[0-9a-f]{8}\]", sys_prompt)
    # Caps custom rules to avoid flooding small-model context
    assert "Custom rule 14" not in sys_prompt


