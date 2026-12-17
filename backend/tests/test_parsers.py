"""Tests for deterministic money parser and timezone-aware date resolver."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.application.parsers.date_resolver import resolve_date_phrase
from app.application.parsers.money_parser import parse_money


@pytest.mark.parametrize(
    ("raw", "expected_minor", "expected_curr"),
    [
        ("15,000", 1_500_000, None),
        ("12k", 1_200_000, None),
        ("1.5 lakh", 15_000_000, None),
        ("fifteen hundred", 150_000, None),
        ("2.5 thousand", 250_000, None),
        ("$45.50", 4_550, "USD"),
        ("PKR 2,000", 200_000, "PKR"),
        ("Rs. 500", 50_000, "PKR"),
        ("€45.50", 4_550, "EUR"),
        ("£20", 2_000, "GBP"),
        ("150 eur", 15_000, "EUR"),
        ("250 pounds", 25_000, "GBP"),
    ],
)
def test_parse_money_exact_integer_minor_units(raw: str, expected_minor: int, expected_curr: str | None) -> None:
    res = parse_money(raw)
    assert res is not None
    assert isinstance(res.amount_minor, int)
    assert res.amount_minor == expected_minor
    if expected_curr is not None:
        assert res.currency == expected_curr


def test_parse_money_invalid_or_empty() -> None:
    assert parse_money(None) is None
    assert parse_money("") is None
    assert parse_money("about some money") is None
    assert parse_money("-500") is None


def test_resolve_date_phrase_relative_and_explicit() -> None:
    tz = "Asia/Karachi"
    # Sunday, 2026-12-13 10:00 +05:00
    ref = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo(tz))

    tom = resolve_date_phrase("tomorrow evening", ref, tz)
    assert not tom.is_ambiguous
    assert tom.dt is not None
    assert tom.dt.date().isoformat() == "2026-12-14"
    assert tom.dt.hour == 19

    fri = resolve_date_phrase("this Friday", ref, tz)
    assert not fri.is_ambiguous
    assert fri.dt is not None
    assert fri.dt.date().isoformat() == "2026-12-18"

    in3 = resolve_date_phrase("in 3 days", ref, tz)
    assert not in3.is_ambiguous
    assert in3.dt is not None
    assert in3.dt.date().isoformat() == "2026-12-16"

    iso = resolve_date_phrase("2026-12-25", ref, tz)
    assert not iso.is_ambiguous
    assert iso.dt is not None
    assert iso.dt.date().isoformat() == "2026-12-25"

    amb = resolve_date_phrase("soon", ref, tz)
    assert amb.is_ambiguous
    assert amb.dt is None
