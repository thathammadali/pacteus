"""Internal LLM provider interface (TRD §3.2)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class ProviderUnavailableError(RuntimeError):
    """Raised when the configured model endpoint cannot be reached."""


class StructuredOutputError(RuntimeError):
    """Raised when the model response cannot be parsed or fails schema validation."""


@dataclass(frozen=True)
class ProviderHealth:
    available: bool
    provider: str
    model: str
    available_models: list[str] = field(default_factory=list)
    error: str | None = None


@dataclass(frozen=True)
class ProviderResponse:
    content: Any
    model: str
    latency_ms: float
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    reasoning_text: str | None = None


class ModelProvider(Protocol):
    async def health_check(self) -> ProviderHealth: ...

    async def complete_json(
        self,
        *,
        capability: str,
        system_prompt: str,
        user_payload: dict[str, Any],
        json_schema: dict[str, Any],
        demos: list[dict[str, Any]] | None = None,
        temperature: float = 0.0,
        timeout: float | None = None,
    ) -> ProviderResponse: ...

    async def complete_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        timeout: float | None = None,
    ) -> ProviderResponse: ...
