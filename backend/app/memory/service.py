"""Memory lifecycle service: selective storage, deduplication, conflict preservation & pgvector hybrid search."""
from __future__ import annotations

from functools import lru_cache
import logging
import math
import re
import time
from typing import Any

from sqlalchemy.orm import Session

from app.agent.providers import local_embedder, transport
from app.agent.providers.registry import BUILTIN_EMBEDDINGS, LLMRuntime, get_runtime
from app.config import settings
from app.infrastructure.db import utc_now
from app.infrastructure.models import MemoryItem

logger = logging.getLogger(__name__)
_LAST_EMBEDDING_ERROR: str | None = None


def get_last_embedding_error() -> str | None:
    return _LAST_EMBEDDING_ERROR


_EMBED_RETRY_AFTER_SECONDS = 30.0
_embed_backoff_until: float = 0.0
_embed_backoff_key: tuple | None = None


@lru_cache(maxsize=512)
def _fetch_embedding_cached(endpoint_key: tuple, text: str) -> tuple[float, ...]:
    """One embedding, memoised per (embedding endpoint/model, text). Secrets are read from the live runtime, not the cache key."""
    rt = get_runtime()
    if embedding_cache_key(rt) != endpoint_key:
        raise RuntimeError("Embedding settings changed during the request")
    if rt.embedding_provider == BUILTIN_EMBEDDINGS:
        vec = local_embedder.LOCAL.embed([text], rt.embedding_model, rt.embedding_keep_loaded_s)[0]
        return tuple(transport.check_dim(vec, rt.embedding_model))
    url, headers, body = transport.embedding_request(rt, text)
    resp = transport.sync_client().post(url, headers=headers, json=body, timeout=8.0)
    resp.raise_for_status()
    vec = [float(x) for x in resp.json()["data"][0]["embedding"]]
    return tuple(transport.check_dim(vec, body["model"]))


def embedding_cache_key(rt: LLMRuntime) -> tuple:
    return (rt.embedding_provider, rt.embedding_base_url, rt.embedding_model, rt.embedding_api_key[-6:] if rt.embedding_api_key else "")


def embed_text(text: str) -> list[float] | None:
    """768-dim embedding from the engine chosen in Settings (built-in by default). None when off or unavailable."""
    global _LAST_EMBEDDING_ERROR, _embed_backoff_until, _embed_backoff_key
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    rt = get_runtime()
    if rt.embedding_provider is None:
        _LAST_EMBEDDING_ERROR = None
        return None  # embeddings turned off: memory search falls back to lexical ranking, zero network cost
    key = embedding_cache_key(rt)
    if key == _embed_backoff_key and time.monotonic() < _embed_backoff_until:
        return None  # endpoint failed recently; don't burn a timeout on every call
    try:
        vec = _fetch_embedding_cached(key, cleaned)
        _LAST_EMBEDDING_ERROR = None
        return list(vec)
    except Exception as exc:
        _embed_backoff_until = time.monotonic() + _EMBED_RETRY_AFTER_SECONDS
        _embed_backoff_key = key
        _LAST_EMBEDDING_ERROR = f"{type(exc).__name__}: {str(exc)[:200]}"
        logger.error("Embedding request failed (%s): %s", rt.embedding_model, _LAST_EMBEDDING_ERROR)
        return None


MEMORY_CATEGORY_META: dict[str, dict[str, str]] = {
    "identity_preference": {"label": "Identity & Preferences", "scope": "self"},
    "project": {"label": "Projects & Roles", "scope": "self"},
    "behavior_note": {"label": "Behavioral Patterns", "scope": "self"},
    "reflection": {"label": "Reflections & Lessons", "scope": "self"},
    "person_org": {"label": "People & Organizations", "scope": "other"},
    "event_decision": {"label": "Events & Decisions", "scope": "other"},
}
SELF_MEMORY_CATEGORIES: tuple[str, ...] = tuple(
    k for k, v in MEMORY_CATEGORY_META.items() if v["scope"] == "self"
)


def get_memory_type_info(category: str) -> tuple[str, str]:
    """Return standardized (human_label, scope) where scope is 'self' or 'other'."""
    meta = MEMORY_CATEGORY_META.get(category)
    if meta is not None:
        return meta["label"], meta["scope"]
    return category.replace("_", " ").title(), "other"


_SEARCH_STOPWORDS: set[str] = {
    "what", "who", "where", "when", "why", "how", "about", "know", "tell",
    "with", "from", "that", "this", "have", "has", "had", "are", "was",
    "were", "been", "for", "and", "the", "you", "your", "yours", "all", "any",
    "can", "could", "would", "should", "will", "into", "onto", "over", "some",
    "more", "very", "just", "also", "then", "than", "like", "me", "my", "mine",
    "do", "does", "did", "is", "am", "be", "to", "of", "in", "on", "at", "by",
    "as", "or", "if", "it", "its", "so", "no", "not", "up", "an", "us", "we",
    "he", "she", "they", "them", "their", "our", "his", "her", "myself",
    "yourself", "anything", "everything", "something", "nothing", "please",
    "really", "give", "make", "need", "want", "think", "feel",
}

_SELF_KNOWLEDGE_RE = re.compile(
    r"\b(?:"
    r"what\s+do\s+you\s+know\s+about\s+me|"
    r"tell\s+me\s+(?:about\s+myself|everything\s+you\s+know|what\s+you\s+know\s+about\s+me)|"
    r"who\s+am\s+i|"
    r"describe\s+(?:me|my\s+personality|myself)|"
    r"summar(?:ize|y)\s+(?:of\s+)?(?:me|what\s+you\s+know|my\s+personality|myself)|"
    r"(?:about|my)\s+personality|"
    r"what\s+(?:kind|type|sort)\s+of\s+person\s+am\s+i|"
    r"what\s+are\s+my\s+(?:traits|values|strengths|weaknesses|interests|cores|roles)"
    r")\b",
    re.IGNORECASE,
)


def is_self_knowledge_query(query: str) -> bool:
    return bool(query and _SELF_KNOWLEDGE_RE.search(query))


def _trim_clean(text: str | None, max_len: int) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= max_len:
        return cleaned
    cut = cleaned[: max_len - 1].rsplit(" ", 1)[0].rstrip(",;:")
    if len(cut) < max_len // 2:
        cut = cleaned[: max_len - 1].rstrip()
    return cut + "…"


def _extract_query_tokens(query: str) -> set[str]:
    return {
        w
        for w in re.findall(r"[a-z0-9]+", (query or "").lower())
        if len(w) >= 2 and w not in _SEARCH_STOPWORDS
    }


def cosine_similarity(a: list[float] | None, b: list[float] | None) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def list_memories(
    db: Session,
    status: str | None = None,
    category: str | None = None,
    scope: str | None = None,
) -> list[MemoryItem]:
    q = db.query(MemoryItem)
    if status:
        q = q.filter(MemoryItem.status == status)
    if category:
        q = q.filter(MemoryItem.category == category)
    if scope == "self":
        q = q.filter(MemoryItem.category.in_(SELF_MEMORY_CATEGORIES))
    elif scope == "other":
        q = q.filter(MemoryItem.category.notin_(SELF_MEMORY_CATEGORIES))
    return q.order_by(MemoryItem.created_at.desc()).all()


def search_memories(
    db: Session,
    query: str,
    *,
    category: str | None = None,
    scope: str | None = None,
    include_superseded: bool = False,
    query_embedding: list[float] | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """
    Hybrid structured + semantic memory retrieval returning provenance and validity periods (TRD §9.3).
    Uses native PostgreSQL pgvector cosine distance for semantic scoring.
    """
    tokens = _extract_query_tokens(query)
    q_vec = query_embedding if query_embedding is not None else (embed_text(query) if query.strip() else None)

    if q_vec is not None:
        dist_col = (1.0 - MemoryItem.embedding.cosine_distance(q_vec)).label("sem_sim")
        q = db.query(MemoryItem, dist_col)
    else:
        q = db.query(MemoryItem)

    if not include_superseded:
        q = q.filter(MemoryItem.status.in_(["active", "conflict_pending"]))
    if category:
        q = q.filter(MemoryItem.category == category)
    if scope == "self":
        q = q.filter(MemoryItem.category.in_(SELF_MEMORY_CATEGORIES))
    elif scope == "other":
        q = q.filter(MemoryItem.category.notin_(SELF_MEMORY_CATEGORIES))
    rows = q.order_by(MemoryItem.created_at.desc()).all()

    scored: list[tuple[float, MemoryItem]] = []
    for item in rows:
        if q_vec is not None:
            row, pg_sem = item
            sem_score = float(pg_sem) if pg_sem is not None else 0.0
        else:
            row = item
            sem_score = 0.0
        stmt_lower = row.statement.lower()
        cat_lower = row.category.lower()
        kw_hits = sum(1 for t in tokens if re.search(rf"\b{re.escape(t)}\b", stmt_lower) or t in cat_lower)
        kw_score = (kw_hits / len(tokens)) if tokens else 0.0
        if q_vec is not None:
            combined_raw = (
                0.60 * max(0.0, sem_score) + 0.40 * kw_score
                if tokens
                else max(0.0, sem_score)
            )
        else:
            combined_raw = kw_score
        combined = round(combined_raw, 4)
        if not query.strip() or kw_hits > 0 or sem_score >= 0.50:
            scored.append((combined, row))

    scored.sort(key=lambda pair: (-pair[0], pair[1].created_at), reverse=False)
    out: list[dict[str, Any]] = []
    for score, m in scored[:limit]:
        type_label, mem_scope = get_memory_type_info(m.category)
        out.append(
            {
                "id": m.id,
                "category": m.category,
                "memory_type_label": type_label,
                "memory_scope": mem_scope,
                "statement": m.statement,
                "basis": m.basis,
                "provenance": m.provenance,
                "status": m.status,
                "valid_from": m.valid_from.isoformat(),
                "valid_until": m.valid_until.isoformat() if m.valid_until else None,
                "relevance_score": score,
                "has_vector": m.embedding is not None,
            }
        )
    return out


def add_memory(
    db: Session,
    *,
    category: str,
    statement: str,
    basis: str = "user_stated",
    action: str = "add",
    target_id: str | None = None,
    provenance: str = "user_report",
    source_message_id: str | None = None,
    embedding: list[float] | None = None,
) -> tuple[MemoryItem, bool]:
    """
    Create or update memory preserving conflict history and storing vector embedding.
    Returns (memory_item, created_new).
    """
    normalized = " ".join(statement.lower().split()).strip(".")
    existing_active = db.query(MemoryItem).filter(MemoryItem.status == "active").all()
    for ex in existing_active:
        if " ".join(ex.statement.lower().split()).strip(".") == normalized:
            return ex, False

    vec = embedding if embedding is not None else embed_text(statement)

    if action == "ask":
        mem = MemoryItem(
            category=category,
            statement=statement,
            basis=basis,
            provenance=provenance,
            status="conflict_pending",
            superseded_by_id=target_id,
            source_message_id=source_message_id,
            embedding=vec,
        )
        db.add(mem)
        db.flush()
        return mem, True

    mem = MemoryItem(
        category=category,
        statement=statement,
        basis=basis,
        provenance=provenance,
        status="active",
        source_message_id=source_message_id,
        embedding=vec,
    )
    db.add(mem)
    db.flush()

    if action == "update" and target_id:
        old = db.query(MemoryItem).filter(MemoryItem.id == target_id).first()
        if old is not None:
            old.status = "superseded"
            old.valid_until = utc_now()
            old.superseded_by_id = mem.id
            db.flush()

    from app.memory import knowledge_index

    if action == "update" and target_id:
        knowledge_index.delete_entity_embedding(db, entity_type="memory", entity_id=target_id)
    if mem.status == "active":
        knowledge_index.upsert_entity_embedding(
            db,
            section="me",
            entity_type="memory",
            entity_id=mem.id,
            title=mem.category,
            content=mem.statement,
            metadata={"category": mem.category, "basis": mem.basis},
            embedding=mem.embedding,
        )

    return mem, True


def resolve_memory_conflict(db: Session, memory_id: str, decision: str) -> MemoryItem:
    mem = db.query(MemoryItem).filter(MemoryItem.id == memory_id).first()
    if mem is None:
        raise ValueError(f"Memory '{memory_id}' not found")
    if decision == "confirm_new":
        if mem.superseded_by_id:
            prior = db.query(MemoryItem).filter(MemoryItem.id == mem.superseded_by_id).first()
            if prior is not None:
                prior.status = "superseded"
                prior.valid_until = utc_now()
                prior.superseded_by_id = mem.id
        mem.status = "active"
        mem.superseded_by_id = None
    elif decision == "keep_prior":
        mem.status = "archived"
    else:
        raise ValueError("decision must be 'confirm_new' or 'keep_prior'")
    db.flush()
    return mem


def build_chat_context_bundle(
    db: Session,
    *,
    query: str,
    include_full_self: bool = False,
    turn_mode: str = "CONVERSATION",
    tz_name: str = "UTC",
    include_live_digest: bool = False,
) -> dict[str, Any]:
    """Assemble structured user persona, 4-section pgvector retrieval, numeric core scoreboard, and live digest."""
    from app.constitution import service as constitution_svc
    from app.cores import service as cores_svc
    from app.goals import service as goals_svc
    from app.identity import service as identity_svc
    from app.infrastructure.models import OngoingItem, Organization, Person
    from app.memory import knowledge_index

    profile = identity_svc.get_or_create_profile(db)
    prof_bits: list[str] = []
    if profile.name and profile.name != "Pacteus User":
        prof_bits.append(f"Name: {profile.name}")
    if profile.occupation:
        prof_bits.append(f"Role/Occupation: {profile.occupation}")
    if profile.education:
        prof_bits.append(f"Education: {profile.education}")

    core_items = cores_svc.list_cores_with_latest(db)
    scoreboard_parts: list[str] = []
    for c_item in core_items:
        la = c_item["latest_assessment"]
        score_val = round(float(la.score), 2) if la is not None else 0.0
        scoreboard_parts.append(f"{c_item['definition'].name}: {score_val:+.2f}")
    core_scoreboard_line = "Core scores (-100..+100): " + ", ".join(scoreboard_parts) if scoreboard_parts else ""

    if turn_mode == "CLARIFY_FIRST":
        return {
            "identity_block": " | ".join(prof_bits),
            "full_self_block": "",
            "core_scoreboard_line": core_scoreboard_line,
            "topic_memories": [],
            "topic_entities": [],
            "knowledge_hits": [],
            "live_digest": "",
        }

    notes = identity_svc.list_personality_descriptions(db)
    orgs = db.query(Organization).order_by(Organization.created_at.desc()).all()
    people = db.query(Person).order_by(Person.created_at.desc()).all()
    goals = [g for g in goals_svc.list_goals(db) if g.status == "active"]
    ongoing = db.query(OngoingItem).filter(OngoingItem.status == "active").order_by(OngoingItem.created_at.desc()).all()

    identity_lines: list[str] = []
    if prof_bits:
        identity_lines.append(" | ".join(prof_bits))
    if profile.background:
        identity_lines.append(
            "Background: " + (profile.background if include_full_self else _trim_clean(profile.background, 320))
        )
    if profile.interests:
        lim_i = 20 if include_full_self else 10
        identity_lines.append("Interests: " + ", ".join(str(x) for x in profile.interests[:lim_i]))
    if profile.personal_values:
        lim_v = 12 if include_full_self else 6
        identity_lines.append("Values: " + ", ".join(str(x) for x in profile.personal_values[:lim_v]))

    if orgs:
        org_strs = [f"{o.name} ({o.role})" if o.role else o.name for o in orgs[:10]]
        identity_lines.append("Organizations & roles: " + "; ".join(org_strs))

    if notes:
        lim_n = 14 if include_full_self else 5
        identity_lines.append("Personality & working style:")
        for d in notes[:lim_n]:
            identity_lines.append(f"- {_trim_clean(d.content, 180)}")

    if goals:
        lim_g = 10 if include_full_self else 5
        if include_full_self:
            identity_lines.append(
                "Active goals: "
                + "; ".join(
                    f"{g.title} ({_trim_clean(g.description, 90)})" if g.description else g.title
                    for g in goals[:lim_g]
                )
            )
        else:
            identity_lines.append("Active goals: " + "; ".join(g.title for g in goals[:lim_g]))

    if ongoing:
        lim_o = 10 if include_full_self else 5
        identity_lines.append(
            "Ongoing projects/initiatives: " + "; ".join(o.name for o in ongoing[:lim_o])
        )

    identity_block = "\n".join(identity_lines)

    full_self_lines: list[str] = []
    if include_full_self:
        core_lines: list[str] = []
        for c_item in core_items:
            la = c_item["latest_assessment"]
            if la is not None:
                core_lines.append(
                    f"- {c_item['definition'].name} ({float(la.score):+.2f}, {la.qualitative_state}): {_trim_clean(la.summary, 200)}"
                )
        if core_lines:
            full_self_lines.append("Eight Personal Cores:\n" + "\n".join(core_lines))

        # Balanced sample across all memory categories (not random recency/stopword hits)
        all_active = (
            db.query(MemoryItem)
            .filter(MemoryItem.status == "active")
            .order_by(MemoryItem.created_at.desc())
            .all()
        )
        sampled_mems: list[MemoryItem] = []
        per_cat: dict[str, int] = {}
        for m in all_active:
            c_cnt = per_cat.get(m.category, 0)
            if c_cnt >= 2:
                continue
            per_cat[m.category] = c_cnt + 1
            sampled_mems.append(m)
            if len(sampled_mems) >= 10:
                break
        if sampled_mems:
            full_self_lines.append(
                "Key remembered themes:\n"
                + "\n".join(
                    f"- [{get_memory_type_info(m.category)[0]}] {_trim_clean(m.statement, 180)}"
                    for m in sampled_mems
                )
            )

        rules = constitution_svc.list_rules(db, active_only=True)[:8]
        if rules:
            full_self_lines.append("Active Constitution rules: " + ", ".join(r.title for r in rules))

    full_self_block = "\n\n".join(full_self_lines)

    # Query-specific topic memories and structured entity matches across all 4 sections
    topic_memories = (
        [
            m
            for m in search_memories(db, query, limit=6)
            if float(m.get("relevance_score", 0.0)) >= 0.35
        ]
        if query.strip()
        else []
    )
    knowledge_hits = (
        knowledge_index.search_knowledge(db, query, limit=6)
        if query.strip() and not include_full_self
        else []
    )
    q_toks = _extract_query_tokens(query)
    topic_entities: list[str] = []
    if q_toks and not include_full_self:
        for p in people[:25]:
            blob = f"{p.name} {p.role_or_relation or ''} {p.notes or ''}".lower()
            if any(re.search(rf"\b{re.escape(t)}\b", blob) for t in q_toks):
                desc = f"Person: {p.name}" + (f" ({p.role_or_relation})" if p.role_or_relation else "")
                if p.notes:
                    desc += f" — {_trim_clean(p.notes, 100)}"
                topic_entities.append(desc)
        for o in orgs[:20]:
            blob = f"{o.name} {o.role or ''} {o.org_type or ''}".lower()
            if any(re.search(rf"\b{re.escape(t)}\b", blob) for t in q_toks):
                topic_entities.append(f"Organization: {o.name}" + (f" ({o.role})" if o.role else ""))
        for g in goals[:15]:
            blob = f"{g.title} {g.description or ''}".lower()
            if any(re.search(rf"\b{re.escape(t)}\b", blob) for t in q_toks):
                topic_entities.append(f"Goal: {g.title}" + (f" — {_trim_clean(g.description, 100)}" if g.description else ""))
        for d in notes[:20]:
            if any(re.search(rf"\b{re.escape(t)}\b", d.content.lower()) for t in q_toks):
                topic_entities.append(f"Personality note: {_trim_clean(d.content, 160)}")
        for kh in knowledge_hits:
            if kh["entity_type"] in {"decision", "moral_event", "hall_record", "opportunity", "ongoing", "constitution_rule"}:
                topic_entities.append(f"[{kh['section'].upper()}/{kh['entity_type']}] {kh['title']}: {_trim_clean(kh['content'], 140)}")
        topic_entities = list(dict.fromkeys(topic_entities))[:8]

    temporal_cue = bool(
        re.search(
            r"\b(?:today|yesterday|this\s+week|activity|screen|focus|spent|money|budget|score|scores|progress)\b",
            query or "",
            re.IGNORECASE,
        )
    )
    digest_text = ""
    if include_live_digest or turn_mode in {"PLANNING", "HISTORY_QUERY"} or temporal_cue:
        digest_text = knowledge_index.build_live_today_digest(db, tz_name=tz_name)["text"]

    return {
        "identity_block": identity_block,
        "full_self_block": full_self_block,
        "core_scoreboard_line": core_scoreboard_line,
        "topic_memories": topic_memories,
        "topic_entities": topic_entities,
        "knowledge_hits": knowledge_hits,
        "live_digest": digest_text,
    }
