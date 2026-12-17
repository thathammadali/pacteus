"""Shared local-time and relative-time formatting helpers for prompts, context, and proactive jobs."""
from __future__ import annotations

from datetime import datetime, time as dt_time, timedelta
import re
from zoneinfo import ZoneInfo

from app.infrastructure.db import ensure_utc, utc_now


def resolve_user_tz(tz_name: str | None) -> tuple[str, ZoneInfo]:
    """Resolve an IANA timezone name into `(clean_name, ZoneInfo)`, falling back safely to UTC."""
    candidate = (tz_name or "").strip() or "UTC"
    try:
        return candidate, ZoneInfo(candidate)
    except Exception:
        return "UTC", ZoneInfo("UTC")


def part_of_day(hour: int) -> str:
    """Return a concise human part-of-day label for a 24h local hour."""
    if 0 <= hour < 5:
        return "early morning"
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 17:
        return "afternoon"
    if 17 <= hour < 21:
        return "evening"
    return "night"


def format_local_clock(now: datetime | None, tz_name: str = "Asia/Karachi") -> str:
    """Format the current instant in the user's local timezone with weekday, time, zone, and part of day."""
    now_utc = ensure_utc(now) or utc_now()
    clean_tz, tz = resolve_user_tz(tz_name)
    local_dt = now_utc.astimezone(tz)
    pod = part_of_day(local_dt.hour)
    return f"{local_dt.strftime('%A, %Y-%m-%d %H:%M')} {clean_tz} ({pod})"


def format_duration_compact(delta_seconds: float) -> str:
    """Format a positive duration concisely (`<1m`, `14m`, `1h 23m`, `2d 4h`)."""
    sec = abs(float(delta_seconds))
    if sec < 60.0:
        return "<1m"
    total_mins = max(1, int(round(sec / 60.0)))
    if total_mins < 60:
        return f"{total_mins}m"
    total_hours, mins = divmod(total_mins, 60)
    if total_hours < 24:
        return f"{total_hours}h {mins}m" if mins else f"{total_hours}h"
    days, rem_hours = divmod(total_hours, 24)
    return f"{days}d {rem_hours}h" if rem_hours else f"{days}d"


def format_local_day_time(
    target_dt: datetime,
    now: datetime | None = None,
    tz_name: str = "Asia/Karachi",
) -> str:
    """Format `target_dt` relative to the local calendar day (`today at HH:MM`, `tomorrow at HH:MM`, etc.)."""
    now_utc = ensure_utc(now) or utc_now()
    target_utc = ensure_utc(target_dt)
    assert target_utc is not None
    _, tz = resolve_user_tz(tz_name)
    now_local = now_utc.astimezone(tz)
    target_local = target_utc.astimezone(tz)
    hhmm = target_local.strftime("%H:%M")
    day_diff = (target_local.date() - now_local.date()).days
    if day_diff == 0:
        return f"today at {hhmm}"
    if day_diff == 1:
        return f"tomorrow at {hhmm}"
    if day_diff == -1:
        return f"yesterday at {hhmm}"
    if 2 <= day_diff <= 6:
        return f"{target_local.strftime('%a %b %d')} at {hhmm}"
    return f"{target_local.strftime('%Y-%m-%d')} at {hhmm}"


def format_relative_datetime(
    target_dt: datetime | None,
    now: datetime | None = None,
    tz_name: str = "Asia/Karachi",
    *,
    past_label: str = "OVERDUE",
) -> str:
    """Format a scheduled or due datetime with explicit past/present/future temporal status."""
    if target_dt is None:
        return "no due time"
    now_utc = ensure_utc(now) or utc_now()
    target_utc = ensure_utc(target_dt)
    assert target_utc is not None
    day_time = format_local_day_time(target_utc, now_utc, tz_name)
    diff_sec = (target_utc - now_utc).total_seconds()
    if diff_sec < -60.0:
        compact = format_duration_compact(-diff_sec)
        if past_label == "OVERDUE":
            return f"OVERDUE by {compact} ({day_time})"
        return f"{past_label} {compact} ago ({day_time})"
    if diff_sec <= 60.0:
        return f"DUE NOW ({day_time})"
    return f"{day_time} (in {format_duration_compact(diff_sec)})"


def format_message_timestamp(
    created_at: datetime | None,
    now: datetime | None = None,
    tz_name: str = "Asia/Karachi",
) -> str:
    """Format a chat message timestamp concisely (`[20:50 · 2h ago]`, `[22:53 · just now]`, `[Yesterday 21:15]`)."""
    now_utc = ensure_utc(now) or utc_now()
    _, tz = resolve_user_tz(tz_name)
    now_local = now_utc.astimezone(tz)
    msg_utc = ensure_utc(created_at) or now_utc
    msg_local = msg_utc.astimezone(tz)
    hhmm = msg_local.strftime("%H:%M")
    day_diff = (msg_local.date() - now_local.date()).days
    if day_diff == 0:
        elapsed = max(0.0, (now_utc - msg_utc).total_seconds())
        if elapsed < 90.0:
            return f"[{hhmm} · just now]"
        return f"[{hhmm} · {format_duration_compact(elapsed)} ago]"
    if day_diff == -1:
        return f"[Yesterday {hhmm}]"
    return f"[{msg_local.strftime('%Y-%m-%d')} {hhmm}]"


_TIME_Q_TRIGGER_RE = re.compile(
    r"\b(?:how\s+(?:much\s+time|long|many\s+(?:hours?|hrs?|minutes?|mins?))|"
    r"time\s+(?:left|remaining|until|till|since)|"
    r"(?:left|remaining|got)\s+(?:today|until|till))\b",
    re.IGNORECASE,
)
_MIDNIGHT_CUE_RE = re.compile(
    r"\b(?:tomorrow|next\s+day|midnight|end\s+of\s+(?:the\s+)?day|left\s+today)\b",
    re.IGNORECASE,
)
_CLOCK_HM_RE = re.compile(r"\b(\d{1,2}):(\d{2})(?:\s*(am|pm))?\b", re.IGNORECASE)
_CLOCK_AMPM_RE = re.compile(r"\b(\d{1,2})\s*(am|pm)\b", re.IGNORECASE)


def format_time_until_midnight(
    now: datetime | None,
    tz_name: str = "Asia/Karachi",
) -> str:
    """Pre-compute exact remaining duration until local midnight (tomorrow 00:00)."""
    now_utc = ensure_utc(now) or utc_now()
    _, tz = resolve_user_tz(tz_name)
    now_min = now_utc.astimezone(tz).replace(second=0, microsecond=0)
    next_midnight = datetime.combine(now_min.date() + timedelta(days=1), dt_time.min, tzinfo=tz)
    secs_left = max(0.0, (next_midnight - now_min).total_seconds())
    return f"{format_duration_compact(secs_left)} until midnight ({next_midnight.strftime('%A, %Y-%m-%d')} 00:00)"


def _to_24h(hour: int, minute: int, ampm: str | None) -> tuple[int, int] | None:
    if minute < 0 or minute > 59:
        return None
    if ampm:
        ap = ampm.lower()
        if hour < 1 or hour > 12:
            return None
        if ap == "am":
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
        return hour, minute
    if hour < 0 or hour > 23:
        return None
    return hour, minute


def compute_time_question_facts(
    message: str,
    now: datetime | None,
    tz_name: str = "Asia/Karachi",
) -> list[str]:
    """Deterministically compute exact clock-difference facts when the user asks a time-delta question."""
    text = (message or "").strip()
    if not text or not _TIME_Q_TRIGGER_RE.search(text):
        return []

    now_utc = ensure_utc(now) or utc_now()
    _, tz = resolve_user_tz(tz_name)
    now_min = now_utc.astimezone(tz).replace(second=0, microsecond=0)

    facts: list[str] = []
    if _MIDNIGHT_CUE_RE.search(text):
        facts.append(f"Exact time remaining until tomorrow / midnight: {format_time_until_midnight(now_utc, tz_name)}")

    parsed_times: list[tuple[int, int]] = []
    seen_hm: set[tuple[int, int]] = set()
    for m in _CLOCK_HM_RE.finditer(text):
        hm = _to_24h(int(m.group(1)), int(m.group(2)), m.group(3))
        if hm and hm not in seen_hm:
            seen_hm.add(hm)
            parsed_times.append(hm)
    for m in _CLOCK_AMPM_RE.finditer(text):
        hm = _to_24h(int(m.group(1)), 0, m.group(2))
        if hm and hm not in seen_hm:
            seen_hm.add(hm)
            parsed_times.append(hm)

    is_elapsed_q = bool(re.search(r"\b(?:since|ago)\b", text, re.IGNORECASE))
    for hh, mm in parsed_times[:4]:
        cand_today = datetime.combine(now_min.date(), dt_time(hh, mm), tzinfo=tz)
        hhmm_str = f"{hh:02d}:{mm:02d}"
        if is_elapsed_q:
            if cand_today <= now_min:
                target_dt = cand_today
                day_word = "today"
            else:
                target_dt = cand_today - timedelta(days=1)
                day_word = "yesterday"
            diff_secs = max(0.0, (now_min - target_dt).total_seconds())
            facts.append(f"Exact time elapsed since {hhmm_str} ({day_word} at {hhmm_str}): {format_duration_compact(diff_secs)}")
        else:
            if cand_today > now_min:
                target_dt = cand_today
                day_word = "today"
            else:
                target_dt = cand_today + timedelta(days=1)
                day_word = "tomorrow"
            diff_secs = max(0.0, (target_dt - now_min).total_seconds())
            facts.append(f"Exact time until {hhmm_str} ({day_word} at {hhmm_str}): {format_duration_compact(diff_secs)}")

    return list(dict.fromkeys(facts))
