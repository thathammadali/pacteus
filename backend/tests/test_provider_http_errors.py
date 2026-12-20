"""A 4xx from the model server (e.g. LM Studio failing to load a model) is a settings problem, not 'bad structure'."""
import asyncio

import pytest
from pydantic_ai.exceptions import ModelHTTPError

from app.agent.providers.base import ProviderUnavailableError
from app.agent.providers.pydantic_ai_provider import _vendor_message


def test_vendor_message_extracts_text_and_hides_keys():
    exc = ModelHTTPError(400, "qwen3.5-4b", body={"message": 'Failed to load model "qwen3.5-4b". Engine aborted.', "type": "x"})
    assert "Failed to load model" in _vendor_message(exc)
    exc = ModelHTTPError(401, "m", body={"error": {"message": "Incorrect API key provided: sk-abcdef1234567890XYZ"}})
    out = _vendor_message(exc)
    assert "abcdef1234567890" not in out and "sk-***" in out
