"""Strict JSON Schema validation for agent outputs (zero DSPy runtime dependency)."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from app.agent.providers.base import StructuredOutputError

SCHEMAS_DIR = Path(__file__).resolve().parents[1] / "schemas"


@lru_cache(maxsize=32)
def get_capability_schema(capability: str) -> dict[str, Any]:
    path = SCHEMAS_DIR / f"{capability}.schema.json"
    if not path.exists():
        raise FileNotFoundError(f"Schema not found for capability '{capability}' at {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def get_output_schema(capability: str) -> dict[str, Any]:
    return get_capability_schema(capability)["output"]


def validate_capability_output(capability: str, payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise StructuredOutputError(f"{capability}: output must be a JSON object")
    schema = get_output_schema(capability)
    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.path))
    if errors:
        msg = "; ".join(f"{'.'.join(str(p) for p in e.path) or '<root>'}: {e.message}" for e in errors[:3])
        raise StructuredOutputError(f"{capability} schema validation failed: {msg}")
    return payload
