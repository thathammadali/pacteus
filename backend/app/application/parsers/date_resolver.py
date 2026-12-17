"""Deterministic timezone-aware date/time phrase resolver."""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from dateutil import parser as dateutil_parser

WEEKDAYS = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "tues": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
}

PERIOD_HOURS = {
    "morning": time(9, 0),
    "afternoon": time(14, 0),
    "evening": time(19, 0),
    "night": time(21, 0),
    "tonight": time(21, 0),
    "eod": time(18, 0),
    "end of day": time(18, 0),
}


@dataclass(frozen=True)
class ResolvedDate:
    dt: datetime | None
    granularity: str  # datetime | date | month | ambiguous
    is_ambiguous: bool
    raw_phrase: str


def _parse_time_component(text: str) -> tuple[time | None, str]:
    """Extract an explicit time like '5pm', '5:30 pm', '17:00', or 'evening'."""
    m = re.search(r"\b(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", text)
    if m:
        hour = int(m.group(1))
        minute = int(m.group(2) or 0)
        ampm = m.group(3)
        if ampm == "pm" and hour != 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            cleaned = (text[: m.start()] + " " + text[m.end() :]).strip()
            return time(hour, minute), cleaned

    m24 = re.search(r"\b(?:at\s+)?(\d{1,2}):(\d{2})\b", text)
    if m24:
        hour = int(m24.group(1))
        minute = int(m24.group(2))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            cleaned = (text[: m24.start()] + " " + text[m24.end() :]).strip()
            return time(hour, minute), cleaned

    for period, t in PERIOD_HOURS.items():
        if re.search(rf"\b{re.escape(period)}\b", text):
            cleaned = re.sub(rf"\b{re.escape(period)}\b", "", text).strip()
            return t, cleaned

    return None, text


def resolve_date_phrase(
    phrase: str | None,
    reference_time: datetime,
    tz_name: str = "Asia/Karachi",
) -> ResolvedDate:
    """Resolve natural phrases like 'tomorrow evening', 'this Friday', 'in 3 days', '2026-12-20'."""
    if not phrase or not phrase.strip():
        return ResolvedDate(dt=None, granularity="ambiguous", is_ambiguous=True, raw_phrase=phrase or "")

    raw = phrase.strip()
    tz = ZoneInfo(tz_name)
    ref = reference_time.astimezone(tz) if reference_time.tzinfo else reference_time.replace(tzinfo=tz)

    cleaned = re.sub(r"^(?:by|on|at|before|until|due|for)\s+", "", raw.lower().strip()).strip()

    # Ambiguous phrases
    if cleaned in {"soon", "later", "sometime", "eventually", "asap", "this week", "next week", "next month"}:
        return ResolvedDate(dt=None, granularity="ambiguous", is_ambiguous=True, raw_phrase=raw)

    # ISO date/datetime check first
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[tT ]\d{2}:\d{2}(?::\d{2})?(?:[+-]\d{2}:?\d{2}|[zZ])?)?", raw):
        try:
            parsed = dateutil_parser.isoparse(raw)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=tz)
            else:
                parsed = parsed.astimezone(tz)
            gran = "datetime" if ("t" in raw.lower() or ":" in raw) else "date"
            if gran == "date":
                parsed = parsed.replace(hour=18, minute=0, second=0, microsecond=0)
            return ResolvedDate(dt=parsed, granularity=gran, is_ambiguous=False, raw_phrase=raw)
        except ValueError:
            pass

    parsed_time, date_part = _parse_time_component(cleaned)
    date_part = re.sub(r"\s+", " ", date_part).strip(" ,.")

    # Pure time (e.g. '6pm', 'tonight')
    if not date_part and parsed_time is not None:
        candidate = ref.replace(hour=parsed_time.hour, minute=parsed_time.minute, second=0, microsecond=0)
        if candidate <= ref and "tonight" not in cleaned:
            candidate = candidate + timedelta(days=1)
        return ResolvedDate(dt=candidate, granularity="datetime", is_ambiguous=False, raw_phrase=raw)

    base_date = ref.date()
    granularity = "datetime" if parsed_time else "date"
    default_t = parsed_time or time(18, 0)

    if date_part in {"today", "this evening", "this morning", "this afternoon"}:
        dt = datetime.combine(base_date, default_t, tzinfo=tz)
        return ResolvedDate(dt=dt, granularity=granularity, is_ambiguous=False, raw_phrase=raw)

    if date_part == "tomorrow":
        dt = datetime.combine(base_date + timedelta(days=1), default_t, tzinfo=tz)
        return ResolvedDate(dt=dt, granularity=granularity, is_ambiguous=False, raw_phrase=raw)

    if date_part == "yesterday":
        dt = datetime.combine(base_date - timedelta(days=1), default_t, tzinfo=tz)
        return ResolvedDate(dt=dt, granularity=granularity, is_ambiguous=False, raw_phrase=raw)

    # Minute / fractional hour phrases ('in 30 minutes', 'in 15 mins', 'in half an hour', 'in 1h 30m')
    if date_part in {"in a minute", "in 1 minute", "a minute", "1 minute"}:
        return ResolvedDate(dt=ref + timedelta(minutes=1), granularity="datetime", is_ambiguous=False, raw_phrase=raw)
    if date_part in {"in an hour", "in 1 hour", "an hour"}:
        return ResolvedDate(dt=ref + timedelta(hours=1), granularity="datetime", is_ambiguous=False, raw_phrase=raw)
    if date_part in {"in half an hour", "half an hour", "in half hour"}:
        return ResolvedDate(dt=ref + timedelta(minutes=30), granularity="datetime", is_ambiguous=False, raw_phrase=raw)

    hm_m = re.fullmatch(
        r"(?:in\s+)?(\d+)\s*(?:hour|hours|hr|hrs)\s*(?:and\s+)?(\d+)\s*(?:minute|minutes|min|mins)",
        date_part,
    )
    if hm_m:
        hrs = int(hm_m.group(1))
        mins = int(hm_m.group(2))
        return ResolvedDate(dt=ref + timedelta(hours=hrs, minutes=mins), granularity="datetime", is_ambiguous=False, raw_phrase=raw)

    min_m = re.fullmatch(r"(?:in\s+)?(\d+)\s+(minute|minutes|min|mins)", date_part)
    if min_m:
        mins = int(min_m.group(1))
        return ResolvedDate(dt=ref + timedelta(minutes=mins), granularity="datetime", is_ambiguous=False, raw_phrase=raw)

    fhr_m = re.fullmatch(r"(?:in\s+)?(\d+\.\d+)\s+(hour|hours|hr|hrs)", date_part)
    if fhr_m:
        hrs_f = float(fhr_m.group(1))
        return ResolvedDate(dt=ref + timedelta(minutes=round(hrs_f * 60)), granularity="datetime", is_ambiguous=False, raw_phrase=raw)

    # 'in N days/weeks/hours'
    rel_m = re.fullmatch(r"in\s+(\d+)\s+(hour|hours|hr|hrs|day|days|week|weeks)", date_part)
    if rel_m:
        qty = int(rel_m.group(1))
        unit = rel_m.group(2)
        if unit.startswith(("hour", "hr")):
            return ResolvedDate(dt=ref + timedelta(hours=qty), granularity="datetime", is_ambiguous=False, raw_phrase=raw)
        days = qty * 7 if unit.startswith("week") else qty
        dt = datetime.combine(base_date + timedelta(days=days), default_t, tzinfo=tz)
        return ResolvedDate(dt=dt, granularity=granularity, is_ambiguous=False, raw_phrase=raw)

    if date_part in {"end of month", "end of the month", "eom"}:
        last_day = calendar.monthrange(base_date.year, base_date.month)[1]
        dt = datetime.combine(base_date.replace(day=last_day), default_t, tzinfo=tz)
        return ResolvedDate(dt=dt, granularity=granularity, is_ambiguous=False, raw_phrase=raw)

    # Weekday: 'this friday', 'next monday', 'friday'
    wd_m = re.fullmatch(r"(?:(this|next)\s+)?([a-z]+)", date_part)
    if wd_m and wd_m.group(2) in WEEKDAYS:
        mod = wd_m.group(1)
        target_wd = WEEKDAYS[wd_m.group(2)]
        days_ahead = (target_wd - base_date.weekday()) % 7
        if days_ahead == 0 and mod != "this":
            days_ahead = 7
        if mod == "next" and days_ahead <= 7:
            # 'next <day>' when today is earlier in the same week moves to next week's day
            if target_wd > base_date.weekday():
                days_ahead += 7
        dt = datetime.combine(base_date + timedelta(days=days_ahead), default_t, tzinfo=tz)
        return ResolvedDate(dt=dt, granularity=granularity, is_ambiguous=False, raw_phrase=raw)

    # Fallback dateutil for explicit calendar dates like 'Dec 20' or '20 Dec 2026'
    try:
        default_dt = datetime.combine(base_date, default_t, tzinfo=tz)
        parsed = dateutil_parser.parse(date_part, default=default_dt, fuzzy=False)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=tz)
        if parsed_time is not None:
            parsed = parsed.replace(hour=parsed_time.hour, minute=parsed_time.minute, second=0, microsecond=0)
        return ResolvedDate(dt=parsed, granularity=granularity, is_ambiguous=False, raw_phrase=raw)
    except (ValueError, OverflowError):
        return ResolvedDate(dt=None, granularity="ambiguous", is_ambiguous=True, raw_phrase=raw)
