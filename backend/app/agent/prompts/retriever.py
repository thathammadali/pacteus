"""Dynamic few-shot example retriever using local lexical/trigram matching."""
from __future__ import annotations

from functools import lru_cache
import hashlib
import math
import re
from typing import Any

from app.agent.prompts.loader import PromptProgramArtifact


def _compute_lexical_embedding(text: str, dim: int = 768) -> list[float]:
    vec = [0.0] * dim
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    features = list(tokens)
    for tok in tokens:
        if len(tok) >= 4:
            for i in range(len(tok) - 2):
                features.append(tok[i : i + 3])
    for feat in features:
        h = int(hashlib.blake2b(feat.encode("utf-8"), digest_size=8).hexdigest(), 16)
        idx = h % dim
        sign = 1.0 if ((h >> 16) & 1) == 0 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        vec = [v / norm for v in vec]
    return vec


def _cosine_similarity(a: list[float] | None, b: list[float] | None) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _payload_to_search_text(input_data: dict[str, Any], context_data: dict[str, Any]) -> str:
    parts: list[str] = []
    msg = input_data.get("message") or input_data.get("observation") or input_data.get("trigger") or ""
    if msg:
        parts.append(str(msg))
        parts.append(str(msg))  # Emphasize primary utterance over secondary metadata
    for k, v in input_data.items():
        if k not in {"message", "observation", "trigger"} and v not in (None, "", []):
            parts.append(f"{k}:{v}")

    if context_data:
        open_tasks = context_data.get("open_tasks")
        if isinstance(open_tasks, list) and open_tasks:
            titles = " ".join(str(t.get("title", "")) for t in open_tasks[:3] if isinstance(t, dict))
            parts.append(f"has_open_tasks {titles}")
        pending_props = context_data.get("pending_proposals") or context_data.get("pending_task_proposals")
        if isinstance(pending_props, list) and pending_props:
            titles = " ".join(str(p.get("title", "")) for p in pending_props[:3] if isinstance(p, dict))
            parts.append(f"has_pending_proposals {titles}")
        recent_hist = context_data.get("recent_history")
        if isinstance(recent_hist, list) and recent_hist:
            tail = " ".join(str(h.get("content", ""))[:120] for h in recent_hist[-2:] if isinstance(h, dict))
            parts.append(tail)
        for key in ("previous_assistant_message", "pending_assistant_question", "original_intent", "user_said"):
            val = context_data.get(key)
            if val:
                parts.append(str(val)[:140])
        if context_data.get("due_soon"):
            parts.append("due_soon")
        if context_data.get("focus_active"):
            parts.append("focus_active")
        if context_data.get("declared_break"):
            parts.append("declared_break")

    return " ".join(parts).strip()


@lru_cache(maxsize=512)
def _embed_cached(text: str) -> tuple[float, ...]:
    return tuple(_compute_lexical_embedding(text))


def select_relevant_demos(
    artifact: PromptProgramArtifact,
    query_payload: dict[str, Any],
    *,
    top_k: int = 4,
    min_similarity: float = 0.0,
) -> list[dict[str, Any]]:
    """
    Pick up to `top_k` most relevant examples from `artifact.demo_bank` (or `artifact.demos`),
    filtering out low-similarity noise when `min_similarity > 0`.
    """
    bank = artifact.demo_bank if artifact.demo_bank else artifact.demos
    if not bank:
        return []
    if len(bank) <= top_k and min_similarity <= 0.0:
        return list(bank)

    q_input = query_payload.get("input", query_payload) if isinstance(query_payload, dict) else {}
    q_ctx = query_payload.get("context", {}) if isinstance(query_payload, dict) else {}
    q_text = _payload_to_search_text(q_input if isinstance(q_input, dict) else {}, q_ctx if isinstance(q_ctx, dict) else {})
    if not q_text:
        return list(bank[:top_k])

    q_vec = _compute_lexical_embedding(q_text)
    scored: list[tuple[float, int, dict[str, Any]]] = []
    for idx, demo in enumerate(bank):
        d_input = demo.get("input", {})
        d_ctx = demo.get("context", {})
        d_text = _payload_to_search_text(
            d_input if isinstance(d_input, dict) else {},
            d_ctx if isinstance(d_ctx, dict) else {},
        )
        d_vec = _embed_cached(d_text) if d_text else ()
        sim = _cosine_similarity(q_vec, list(d_vec)) if d_vec else 0.0
        if sim >= min_similarity:
            scored.append((sim, -idx, demo))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in scored[:top_k]]
