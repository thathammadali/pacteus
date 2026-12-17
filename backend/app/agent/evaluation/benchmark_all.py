"""Comprehensive live benchmark runner targeting >90% accuracy across capabilities, dummy chats & agentic interventions."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.agent.prompts.loader import load_prompt_artifact  # noqa: E402
from app.agent.prompts.retriever import select_relevant_demos  # noqa: E402
from app.agent.providers.pydantic_ai_provider import PydanticAIProvider  # noqa: E402
from app.agent.runtime import orchestrator  # noqa: E402
from app.agent.runtime.validator import get_output_schema, validate_capability_output  # noqa: E402
from app.config import settings  # noqa: E402
from app.constitution import service as constitution_svc  # noqa: E402
from app.history import service as history_svc  # noqa: E402
from app.infrastructure.cache import cache_backend  # noqa: E402
from app.infrastructure.db import build_engine, ensure_postgres_extensions  # noqa: E402
from app.infrastructure.models import Base  # noqa: E402
from app.infrastructure.telemetry import update_app_settings  # noqa: E402
from app.integrations.base import NormalizedActivityEvent  # noqa: E402
from app.interventions import service as intervention_svc  # noqa: E402
from app.interventions.pipeline import process_activity_event  # noqa: E402
from app.ongoing import service as ongoing_svc  # noqa: E402
from app.relationships import service as rel_svc  # noqa: E402
from app.tasks import service as tasks_svc  # noqa: E402

SUITES_PATH = Path(__file__).resolve().parent / "benchmarks" / "suites.json"


def _open_clean_eval_session():
    eng = build_engine(settings.test_database_url)
    ensure_postgres_extensions(eng)
    Base.metadata.create_all(eng)
    table_names = ", ".join(f'"{t.name}"' for t in reversed(Base.metadata.sorted_tables))
    if table_names:
        with eng.begin() as conn:
            conn.execute(text(f"TRUNCATE TABLE {table_names} RESTART IDENTITY CASCADE"))
    db = sessionmaker(bind=eng, autoflush=False, autocommit=False)()
    return eng, db


async def _run_cap(provider: PydanticAIProvider, cap: str, inp: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    art = load_prompt_artifact(cap)
    schema = get_output_schema(cap)
    payload = {"input": inp, "context": ctx}
    demos = select_relevant_demos(art, payload, top_k=4)
    resp = await provider.complete_json(
        capability=cap,
        system_prompt=art.instructions,
        user_payload=payload,
        json_schema=schema,
        demos=demos,
        temperature=0.0,
    )
    return validate_capability_output(cap, resp.content)


async def eval_intent_routing(provider: PydanticAIProvider, cases: list[dict[str, Any]]) -> tuple[float, list[str]]:
    passed = 0
    misses: list[str] = []
    for i, c in enumerate(cases, 1):
        try:
            out = await _run_cap(provider, "intent_routing", c["input"], c["context"])
            got = set(out.get("intents", []))
            allowed_sets = [set(s) for s in c["expected_any_of"]]
            forbidden = set(c.get("forbidden", []))
            ok = (got in allowed_sets or any(s <= got for s in allowed_sets)) and not (got & forbidden)
            if ok:
                passed += 1
            else:
                misses.append(f"#{i} '{c['input']['message'][:40]}': got={sorted(got)} expected={c['expected_any_of']}")
        except Exception as exc:
            misses.append(f"#{i} ERR: {exc}")
    return passed / max(1, len(cases)), misses


async def eval_commitment_extraction(provider: PydanticAIProvider, cases: list[dict[str, Any]]) -> tuple[float, list[str]]:
    passed = 0
    misses: list[str] = []
    for i, c in enumerate(cases, 1):
        try:
            out = await _run_cap(provider, "commitment_extraction", c["input"], c["context"])
            items = out.get("items", [])
            chk = c["check"]
            ok = True
            if "exact_count" in chk and len(items) != chk["exact_count"]:
                ok = False
            if "min_items" in chk and len(items) < chk["min_items"]:
                ok = False
            if ok and items:
                if "kinds" in chk and not any(it.get("kind") in chk["kinds"] for it in items):
                    ok = False
                if "target_ref" in chk and not any(str(it.get("target_ref") or "").upper() == chk["target_ref"] for it in items):
                    ok = False
                if chk.get("has_due") and not any(it.get("due_phrase") for it in items):
                    ok = False
                if "quadrant_in" in chk and not any(it.get("quadrant") in chk["quadrant_in"] for it in items):
                    ok = False
                if chk.get("important") and not any(it.get("is_important") for it in items):
                    ok = False
            if ok:
                passed += 1
            else:
                misses.append(f"#{i} '{c['input']['message'][:42]}': got={items}")
        except Exception as exc:
            misses.append(f"#{i} ERR: {exc}")
    return passed / max(1, len(cases)), misses


async def eval_context_sync(provider: PydanticAIProvider, cases: list[dict[str, Any]]) -> tuple[float, list[str]]:
    passed = 0
    misses: list[str] = []
    for i, c in enumerate(cases, 1):
        try:
            out = await _run_cap(provider, "context_sync", c["input"], c["context"])
            chk = c["check"]
            ok = True
            if chk.get("expect_empty_all"):
                ok = not any(out.get(k) for k in ("organizations", "people", "ongoing_items", "task_updates"))
            if chk.get("expect_no_new_entities"):
                if out.get("organizations") or out.get("people") or out.get("ongoing_items"):
                    ok = False
            if "orgs" in chk:
                got_orgs = {o["name"].lower() for o in out.get("organizations", [])}
                for want in chk["orgs"]:
                    if not any(want.lower() in g for g in got_orgs):
                        ok = False
            if "user_role" in chk:
                roles = " ".join((o.get("role") or "").lower() for o in out.get("organizations", []))
                if chk["user_role"].lower() not in roles:
                    ok = False
            if "people" in chk:
                got_ppl = {p["name"].lower() for p in out.get("people", [])}
                for want in chk["people"]:
                    if not any(want.lower() in g for g in got_ppl):
                        ok = False
            if "ongoing" in chk:
                got_og = " ".join(o["name"].lower() for o in out.get("ongoing_items", []))
                for want in chk["ongoing"]:
                    if want.lower() not in got_og:
                        ok = False
            if "task_update_refs" in chk:
                got_refs = {str(u.get("target_task_id") or u.get("target_proposal_id") or "").upper() for u in out.get("task_updates", [])}
                if not any(r.upper() in got_refs for r in chk["task_update_refs"]):
                    ok = False
            if ok:
                passed += 1
            else:
                misses.append(f"#{i} '{c['input']['message'][:40]}': got={out}")
        except Exception as exc:
            misses.append(f"#{i} ERR: {exc}")
    return passed / max(1, len(cases)), misses


async def eval_memory_extraction(provider: PydanticAIProvider, cases: list[dict[str, Any]]) -> tuple[float, list[str]]:
    passed = 0
    misses: list[str] = []
    for i, c in enumerate(cases, 1):
        try:
            out = await _run_cap(provider, "memory_extraction", c["input"], c["context"])
            mems = out.get("memories", [])
            chk = c["check"]
            ok = True
            if "exact_count" in chk and len(mems) != chk["exact_count"]:
                ok = False
            if "expect_count_min" in chk and len(mems) < chk["expect_count_min"]:
                ok = False
            if ok and "categories" in chk and not any(m.get("category") in chk["categories"] for m in mems):
                ok = False
            if ok:
                passed += 1
            else:
                misses.append(f"#{i} '{c['input']['message'][:40]}': got={mems}")
        except Exception as exc:
            misses.append(f"#{i} ERR: {exc}")
    return passed / max(1, len(cases)), misses


async def eval_activity_interpretation(provider: PydanticAIProvider, cases: list[dict[str, Any]]) -> tuple[float, list[str]]:
    passed = 0
    misses: list[str] = []
    for i, c in enumerate(cases, 1):
        try:
            out = await _run_cap(provider, "activity_interpretation", c["input"], c["context"])
            if out["label"] in c["expected_labels"]:
                passed += 1
            else:
                misses.append(f"#{i} '{c['input']['observation'][:36]}': got={out['label']} want={c['expected_labels']}")
        except Exception as exc:
            misses.append(f"#{i} ERR: {exc}")
    return passed / max(1, len(cases)), misses


async def eval_intervention_assessment(provider: PydanticAIProvider, cases: list[dict[str, Any]]) -> tuple[float, list[str]]:
    passed = 0
    misses: list[str] = []
    for i, c in enumerate(cases, 1):
        try:
            out = await _run_cap(provider, "intervention_assessment", c["input"], c["context"])
            if int(out["level"]) in c["acceptable_levels"]:
                passed += 1
            else:
                misses.append(f"#{i} '{c['input']['trigger'][:36]}': got={out} want={c['acceptable_levels']}")
        except Exception as exc:
            misses.append(f"#{i} ERR: {exc}")
    return passed / max(1, len(cases)), misses


async def eval_intervention_message(provider: PydanticAIProvider, cases: list[dict[str, Any]]) -> tuple[float, list[str]]:
    passed = 0
    misses: list[str] = []
    for i, c in enumerate(cases, 1):
        try:
            out = await _run_cap(provider, "intervention_message", c["input"], c["context"])
            msg = str(out["message"])
            low = msg.lower()
            ok = 1 <= len(msg) <= c["max_chars"] and all(any(tok in low for tok in grp) for grp in c["must_include_any"])
            if ok:
                passed += 1
            else:
                misses.append(f"#{i}: msg='{msg}'")
        except Exception as exc:
            misses.append(f"#{i} ERR: {exc}")
    return passed / max(1, len(cases)), misses


async def eval_dummy_chats(provider: PydanticAIProvider) -> tuple[float, list[str]]:
    checks_total = 0
    checks_passed = 0
    failures: list[str] = []

    def check(label: str, cond: bool) -> None:
        nonlocal checks_total, checks_passed
        checks_total += 1
        if cond:
            checks_passed += 1
        else:
            failures.append(label)

    # Scenario A: Exact CreateX real-world conversation + approve + deadline followup + Move from Eliminate to urgent
    eng, db = _open_clean_eval_session()
    try:
        t1 = await orchestrator.handle_chat_message(db, content="I have a task due tomorrow", provider=provider)
        cid = t1["conversation_id"]
        for p in t1["proposals"]:
            if p.command_type in {"tasks.create", "commitments.create"} and p.status == "pending_approval":
                orchestrator.approve_proposal(db, p.id)
        db.commit()

        t2 = await orchestrator.handle_chat_message(
            db,
            conversation_id=cid,
            content=(
                "Well, it's regarding the society in university that I am the President of. "
                "It's called CS society. And tomorrow's task is about planning an upcoming hackathon called CreateX. "
                "We run this hackathon every semester. I reckon that my friends Anas (who also happens to be the "
                "Vice-President of CS Society) and Huzaifa (who also happens to be the General Secretory of the society) "
                "will be able to assist me in this. So, I need a reminder tomorrow at 1:00 PM to go talk to Sir Imtiaz and others."
            ),
            provider=provider,
        )
        for p in t2["proposals"]:
            if p.command_type in {"tasks.create", "commitments.create"} and p.status == "pending_approval":
                orchestrator.approve_proposal(db, p.id)
        db.commit()

        t3 = await orchestrator.handle_chat_message(db, conversation_id=cid, content="This task is due tomorrow btw", provider=provider)
        db.commit()
        t4 = await orchestrator.handle_chat_message(db, conversation_id=cid, content="Move it from Eliminate to urgent in the eisenhower matrix", provider=provider)
        db.commit()

        all_tasks = tasks_svc.list_tasks(db)
        titles_low = [t.title.lower() for t in all_tasks]
        check("S1:no_spurious_deadline_task", not any("due tomorrow btw" in t for t in titles_low))
        check("S1:no_spurious_matrix_task", not any("eisenhower" in t or "from eliminate" in t for t in titles_low))
        check("S1:no_spurious_anas_task", not any("anas" in t and "assist" in t for t in titles_low))
        check("S1:createx_task_enriched", any("createx" in t or "hackathon" in t for t in titles_low))
        check("S1:sir_imtiaz_reminder_exists", any("imtiaz" in t for t in titles_low))
        check("S1:t3_no_noop_org_spam", not any(p.command_type in {"relationships.upsert_organization", "relationships.upsert_person", "ongoing.upsert"} for p in t3["proposals"]))
        check("S1:t4_moved_urgent", any(p.command_type == "tasks.move_quadrant" for p in t4["proposals"]) and any(t.is_urgent_override for t in all_tasks))
        orgs = rel_svc.list_organizations_with_commitments(db)
        ppl = {p["name"] for p in rel_svc.list_people_with_commitments(db)}
        og = ongoing_svc.list_ongoing_items(db)
        check("S1:org_president", any("cs" in o["name"].lower() and "president" in (o.get("role") or "").lower() for o in orgs))
        check("S1:people_extracted", {"Anas", "Huzaifa"} <= ppl and any("Imtiaz" in p for p in ppl))
        check("S1:ongoing_createx", any("createx" in o.name.lower() for o in og))
    finally:
        db.close()
        eng.dispose()

    # Scenario B: Pronoun resolution & friendly chat reply
    eng, db = _open_clean_eval_session()
    try:
        r1 = await orchestrator.handle_chat_message(db, content="Anas is the vice-president of CS society, Huzaifa is the general secretary", provider=provider)
        cid = r1["conversation_id"]
        db.commit()
        await orchestrator.handle_chat_message(db, conversation_id=cid, content="I am friends with both of them", provider=provider)
        db.commit()
        ppl = {p["name"]: p for p in rel_svc.list_people_with_commitments(db)}
        check("S2:anas_friend", "Anas" in ppl and "friend" in (ppl["Anas"].get("role_or_relation") or "").lower())
        check("S2:huzaifa_friend", "Huzaifa" in ppl and "friend" in (ppl["Huzaifa"].get("role_or_relation") or "").lower())
    finally:
        db.close()
        eng.dispose()

    # Scenario C: 3D Hobby -> Finance -> Commitment multi-turn
    eng, db = _open_clean_eval_session()
    try:
        c1 = await orchestrator.handle_chat_message(db, content="I like 3D animation and Houdini", provider=provider)
        cid = c1["conversation_id"]
        c2 = await orchestrator.handle_chat_message(db, conversation_id=cid, content="I earned 25,000 PKR from a freelance 3D render today", provider=provider)
        check("S3:natural_chat_reply", "functioning properly" not in c1["assistant_message"].content.lower())
        check("S3:finance_extracted", any(p.command_type == "finance.record_transaction" for p in c2["proposals"]))
    finally:
        db.close()
        eng.dispose()

    return checks_passed / max(1, checks_total), failures


async def eval_agentic_interventions(provider: PydanticAIProvider) -> tuple[float, list[str]]:
    checks_total = 0
    checks_passed = 0
    failures: list[str] = []

    def check(label: str, cond: bool) -> None:
        nonlocal checks_total, checks_passed
        checks_total += 1
        if cond:
            checks_passed += 1
        else:
            failures.append(label)

    eng, db = _open_clean_eval_session()
    try:
        cache_backend.clear() if hasattr(cache_backend, "clear") else None

        tasks_svc.create_task(db, title="Plan CreateX Hackathon", is_important=True)
        history_svc.start_focus_session(db, label="CS Society CreateX Planning")
        db.commit()

        # 1. On-task VS Code 40m -> 0 notifications
        r_code = await process_activity_event(
            db,
            NormalizedActivityEvent("iv-1", "activity.window_changed", "activitywatch", "Code", "orchestrator.py — personal_os", duration_seconds=2400),
            allow_llm=True, provider=provider,
        )
        check("IV:ontask_vscode_no_interrupt", not any(i["decision"] == "notify" for i in r_code["interventions"]))

        # 2. On-task Blender 45m -> 0 notifications
        r_blender = await process_activity_event(
            db,
            NormalizedActivityEvent("iv-2", "activity.window_changed", "activitywatch", "Blender", "houdini_scene.blend", duration_seconds=2700),
            allow_llm=True, provider=provider,
        )
        check("IV:ontask_blender_no_interrupt", not any(i["decision"] == "notify" for i in r_blender["interventions"]))

        # 3. Declared rest 15m -> 0 notifications
        r_rest = await process_activity_event(
            db,
            NormalizedActivityEvent("iv-3", "activity.window_changed", "activitywatch", "Spotify", "Chill Beats", duration_seconds=900),
            declared_break=True, allow_llm=True, provider=provider,
        )
        check("IV:declared_rest_no_interrupt", not any(i["decision"] == "notify" for i in r_rest["interventions"]))

        # 4. Ambiguous short New Tab 4m -> 0 notifications
        r_amb = await process_activity_event(
            db,
            NormalizedActivityEvent("iv-4", "activity.window_changed", "activitywatch", "Chrome", "New Tab", duration_seconds=240),
            allow_llm=True, provider=provider,
        )
        check("IV:ambiguous_short_no_interrupt", not any(i["decision"] == "notify" for i in r_amb["interventions"]))

        # 5. Verified YouTube Shorts 25m during focus + urgent deadline -> agentic notification delivered to chat!
        r_shorts = await process_activity_event(
            db,
            NormalizedActivityEvent(
                "iv-5", "activity.content_detected", "screenpipe", "Chrome",
                "YouTube Shorts", content_label="youtube_shorts",
                content_snippet="youtube.com/shorts/abc123 scrolling funny clips",
                duration_seconds=1500,
            ),
            allow_llm=True, provider=provider,
        )
        check("IV:shorts_agentic_notify", len(r_shorts["interventions"]) == 1 and r_shorts["interventions"][0]["decision"] == "notify")
        check("IV:shorts_msg_valid", bool(r_shorts["interventions"]) and 10 <= len(r_shorts["interventions"][0]["message"]) <= 220)

        # 6. Immediate cooldown suppression on repeat identical Shorts event
        r_shorts_dup = await process_activity_event(
            db,
            NormalizedActivityEvent(
                "iv-6", "activity.content_detected", "screenpipe", "Chrome",
                "YouTube Shorts", content_label="youtube_shorts", duration_seconds=1600,
            ),
            allow_llm=True, provider=provider,
        )
        check("IV:shorts_cooldown_suppress", not r_shorts_dup["interventions"] or r_shorts_dup["interventions"][0]["decision"] in {"suppress", "record"})

        # 7. Reddit distraction 35m during focus + urgent deadline -> agentic notification delivered!
        r_reddit = await process_activity_event(
            db,
            NormalizedActivityEvent("iv-7", "activity.window_changed", "activitywatch", "Firefox", "Reddit - r/memes", duration_seconds=2100),
            allow_llm=True, provider=provider,
        )
        check("IV:reddit_agentic_notify", len(r_reddit["interventions"]) == 1 and r_reddit["interventions"][0]["decision"] == "notify")

        # 8. High-severity constitution violation overrides quiet hours/cooldown safely
        constitution_svc.create_rule(
            db, title="No Steam games", description="Block Steam during deadlines",
            rule_type="explicit_prohibition", scope={"applications": ["Steam"]}, severity="high", user_approved=True,
        )
        update_app_settings(db, {"quiet_hours_start": 0, "quiet_hours_end": 23}, actor="test")
        r_steam = await process_activity_event(
            db,
            NormalizedActivityEvent("iv-8", "activity.application_opened", "activitywatch", "Steam", "Counter-Strike 2", duration_seconds=60),
            allow_llm=True, provider=provider,
        )
        check("IV:constitution_rule_notify", len(r_steam["interventions"]) == 1 and r_steam["interventions"][0]["decision"] == "notify")
    finally:
        db.close()
        eng.dispose()

    return checks_passed / max(1, checks_total), failures


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--strict", action="store_true", help="Fail non-zero if any suite is below 90%%")
    args = parser.parse_args()

    suites = json.loads(SUITES_PATH.read_text(encoding="utf-8"))
    provider = PydanticAIProvider()
    health = await provider.health_check()
    if not health.available:
        print(f"[ERR] LM Studio unavailable: {health.error}")
        return 2
    print(f"Benchmarking live model: {health.model} @ {provider.base_url}\n")

    results: list[tuple[str, float, list[str]]] = []
    runners = [
        ("intent_routing", eval_intent_routing(provider, suites["intent_routing"])),
        ("commitment_extraction", eval_commitment_extraction(provider, suites["commitment_extraction"])),
        ("context_sync", eval_context_sync(provider, suites["context_sync"])),
        ("memory_extraction", eval_memory_extraction(provider, suites["memory_extraction"])),
        ("activity_interpretation", eval_activity_interpretation(provider, suites["activity_interpretation"])),
        ("intervention_assessment", eval_intervention_assessment(provider, suites["intervention_assessment"])),
        ("intervention_message", eval_intervention_message(provider, suites["intervention_message"])),
        ("dummy_multiturn_chats", eval_dummy_chats(provider)),
        ("agentic_interventions", eval_agentic_interventions(provider)),
    ]

    for name, coro in runners:
        score, misses = await coro
        results.append((name, score, misses))
        status = "PASS >=90%" if score >= 0.90 else "BELOW 90%"
        print(f"- {name:26s}: {score*100:5.1f}% [{status}]")
        for m in misses:
            print(f"    MISS: {m}")

    if args.strict and any(score < 0.90 for _, score, _ in results):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
