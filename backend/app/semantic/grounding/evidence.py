"""Deterministic evidence grounding & anti-fabrication validation."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

_WORD_RE = re.compile(r"[a-z0-9]+")
_PROPER_NOUN_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "about", "user",
    "task", "tasks", "goal", "goals", "rule", "core", "cores", "today", "tomorrow",
    "tonight", "next", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
    "sunday", "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december", "do", "now", "schedule", "delegate",
    "eliminate", "high", "medium", "low", "always", "focus", "fame", "shame",
    "income", "expense", "pkr", "usd", "eur", "gbp", "president", "vice", "general",
    "secretary", "advisor", "mentor", "friend", "colleague", "hall", "health", "honor",
    "credibility", "discipline", "wisdom", "mastery", "relationships", "financial",
    "emergency", "fund", "society", "university", "focus", "session", "personal", "system",
    "systems", "engineer", "computer", "science", "software",
}
_SKIP_CAPS = {"I", "OK", "AM", "PM", "AI", "OS", "TV", "PC", "CSS", "UMT"}

_QUOTED_WRAPPER_RE = re.compile(r"^\s*[\"'].*[\"']\s*$")


@dataclass(frozen=True)
class GroundingResult:
    grounded: bool
    mode: str  # exact_quote | normalized_match | alias_resolved | rejected
    reason: str


def _tokens(text: str | None) -> set[str]:
    return {w for w in _WORD_RE.findall((text or "").lower()) if len(w) >= 2}


def _find_ungrounded_proper_nouns(candidate_text: str | None, corpus_text: str) -> list[str]:
    if not candidate_text or not candidate_text.strip():
        return []
    corpus_low = corpus_text.lower()
    ungrounded: list[str] = []
    for sent in re.split(r"[.!?]+", candidate_text):
        words = re.findall(r"\b[A-Za-z0-9']+\b", sent.strip())
        for idx, tok in enumerate(words):
            clean = tok.split("'")[0]
            low = clean.lower()
            if len(clean) < 3 or low in _PROPER_NOUN_STOPWORDS or clean in _SKIP_CAPS:
                continue
            has_internal_cap = any(c.isupper() for c in clean[1:])
            is_title_case = clean[0].isupper() and any(c.islower() for c in clean[1:])
            if (has_internal_cap or is_title_case) and low not in corpus_low:
                if idx == 0 and not has_internal_cap:
                    continue
                ungrounded.append(clean)
    return ungrounded


def verify_evidence_grounding(
    evidence: str | None,
    *,
    user_message: str,
    allowed_context: str = "",
    payload: dict[str, Any] | None = None,
    has_resolved_alias: bool = False,
) -> GroundingResult:
    """
    Verify that a state-changing candidate's evidence and key payload fields are
    genuinely supported by `user_message` or explicitly permitted `allowed_context`.
    """
    ev_clean = " ".join((evidence or "").split()).strip()
    msg_clean = " ".join((user_message or "").split()).strip()
    full_corpus = f"{msg_clean}\n{allowed_context}".strip()

    if not ev_clean:
        return GroundingResult(False, "rejected", "missing_evidence")

    # 1. Substring quote check (exact quote in user message)
    if ev_clean.lower() in msg_clean.lower():
        grounding_mode = "exact_quote"
    else:
        ev_toks = _tokens(ev_clean)
        corpus_toks = _tokens(full_corpus)
        overlap = len(ev_toks & corpus_toks) / max(1, len(ev_toks))
        if ev_toks and overlap >= 0.65:
            grounding_mode = "normalized_match"
        elif has_resolved_alias and len(ev_toks & corpus_toks) >= 1:
            grounding_mode = "alias_resolved"
        else:
            return GroundingResult(False, "rejected", "evidence_not_grounded_in_source")

    # 2. Purely quoted string check or reported third-party quote check (e.g. `My friend texted: "I'll pay..."`)
    if _QUOTED_WRAPPER_RE.match(msg_clean):
        return GroundingResult(False, "rejected", "pure_quoted_utterance")
    rep_quote = re.search(
        r"(?:\b(?:said|texted|wrote|commented|joked|tweeted|posted|asked|states)\b[^\"']{0,25}|\bpdf\b[^\"']{0,20})[\"']([^\"']{4,})[\"']",
        msg_clean,
        re.IGNORECASE,
    )
    if rep_quote and ev_clean.lower() in rep_quote.group(1).lower():
        return GroundingResult(False, "rejected", "reported_third_party_quote")

    data = payload or {}

    # 3. Validate explicit numbers / amounts / scores against source message
    amt_txt = str(data.get("amount_text") or "").strip()
    if amt_txt:
        digits_in_amt = re.findall(r"\d+", amt_txt)
        digits_in_msg = re.findall(r"\d+", msg_clean.replace(",", ""))
        if digits_in_amt and not all(d in digits_in_msg or any(d in dm for dm in digits_in_msg) for d in digits_in_amt):
            return GroundingResult(False, "rejected", f"fabricated_amount:{amt_txt}")

    target_score = data.get("target_score")
    if isinstance(target_score, (int, float)) and not isinstance(target_score, bool):
        score_nums = re.findall(r"[+-]?\d+(?:\.\d+)?", msg_clean)
        if not any(abs(float(n) - float(target_score)) < 0.01 for n in score_nums):
            return GroundingResult(False, "rejected", f"fabricated_target_score:{target_score}")

    # 4. Reject ungrounded proper nouns fabricated in entity names/titles/counterparties
    for field_key in ("title", "name", "counterparty", "organization_name"):
        val = data.get(field_key)
        if isinstance(val, str) and val.strip():
            bad_nouns = _find_ungrounded_proper_nouns(val, full_corpus)
            if bad_nouns:
                return GroundingResult(False, "rejected", f"fabricated_proper_noun:{field_key}:{','.join(bad_nouns)}")

    return GroundingResult(True, grounding_mode, "ok")
