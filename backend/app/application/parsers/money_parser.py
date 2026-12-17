"""Deterministic money parser using Decimal (zero float arithmetic)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

WORD_NUMBERS: dict[str, int] = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}

UNIT_MULTIPLIERS: dict[str | None, Decimal] = {
    None: Decimal("1"),
    "k": Decimal("1000"),
    "hundred": Decimal("100"),
    "thousand": Decimal("1000"),
    "lakh": Decimal("100000"),
    "lac": Decimal("100000"),
    "million": Decimal("1000000"),
    "m": Decimal("1000000"),
}

CURRENCY_PREFIX_MAP = {
    "$": "USD",
    "usd": "USD",
    "us$": "USD",
    "€": "EUR",
    "eur": "EUR",
    "euro": "EUR",
    "euros": "EUR",
    "£": "GBP",
    "gbp": "GBP",
    "pound": "GBP",
    "pounds": "GBP",
    "rs": "PKR",
    "rs.": "PKR",
    "pkr": "PKR",
    "rupees": "PKR",
    "rupee": "PKR",
}


@dataclass(frozen=True)
class ParsedMoney:
    amount_minor: int
    currency: str | None
    raw_text: str


def parse_money(text: str | None, default_currency: str | None = None) -> ParsedMoney | None:
    """Parse natural monetary expressions like '15,000', '12k', '1.5 lakh', 'fifteen hundred', '$45.50'."""
    if not text or not text.strip():
        return None
    raw = text.strip()
    t = raw.lower().replace(",", " ").strip()
    t = re.sub(r"(?<=\d)\s+(?=\d{3}\b)", "", t)  # rejoin comma-separated digit groups like '15 000'
    t = re.sub(r"\s+", " ", t)

    detected_currency: str | None = None
    for prefix, curr in sorted(CURRENCY_PREFIX_MAP.items(), key=lambda x: -len(x[0])):
        if t.startswith(prefix + " ") or (t.startswith(prefix) and prefix in {"$", "€", "£"}):
            detected_currency = curr
            t = t[len(prefix) :].strip()
            break
        if t.endswith(" " + prefix):
            detected_currency = curr
            t = t[: -len(prefix)].strip()
            break

    # Handle hyphenated words like 'twenty-five hundred'
    t = t.replace("-", " ")

    # Strip optional trailing unit explicitly so multi-word numbers never swallow the unit
    unit: str | None = None
    for cand_unit in ("thousand", "hundred", "million", "lakh", "lac", "k", "m"):
        unit_m = re.fullmatch(rf"(.+?)\s*({cand_unit})", t)
        if unit_m and (cand_unit not in {"k", "m"} or unit_m.group(1)[-1].isdigit() or " " in t):
            t = unit_m.group(1).strip()
            unit = unit_m.group(2)
            break

    num_part = t
    if not num_part:
        return None
    base: Decimal | None = None

    if num_part[0].isdigit():
        try:
            base = Decimal(num_part)
        except InvalidOperation:
            return None
    else:
        tokens = num_part.split()
        if all(tok in WORD_NUMBERS for tok in tokens) and 1 <= len(tokens) <= 2:
            total = sum(WORD_NUMBERS[tok] for tok in tokens)
            base = Decimal(total)
        else:
            return None

    if base < 0:
        return None

    mult = UNIT_MULTIPLIERS[unit]
    minor_decimal = (base * mult * Decimal("100")).quantize(Decimal("1"))
    return ParsedMoney(
        amount_minor=int(minor_decimal),
        currency=detected_currency or default_currency,
        raw_text=raw,
    )
