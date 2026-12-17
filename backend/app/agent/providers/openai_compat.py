"""OpenAI-compatible provider adapter (LM Studio, vLLM, llama.cpp server, etc.)."""
from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx

from app.agent.providers.base import ProviderHealth, ProviderResponse, ProviderUnavailableError, StructuredOutputError
from app.config import settings


THINKING_JSON_CAPABILITIES: set[str] = {
    "next_action_recommendation",
    "opportunity_evaluation",
}


def should_use_thinking(capability: str | None = None, *, explicit_reasoning: bool = False) -> bool:
    """Select Thinking vs fast Non-Thinking mode according to `settings.llm_reasoning_mode`."""
    mode = (settings.llm_reasoning_mode or "hybrid").strip().lower()
    if mode == "fast":
        return False
    if mode == "thinking":
        return True
    return explicit_reasoning or (capability in THINKING_JSON_CAPABILITIES)


def get_unsloth_sampling_params(*, use_thinking: bool, is_json: bool) -> dict[str, Any]:
    """Return deterministic greedy settings for structured JSON classifiers, and Unsloth prose sampling for replies."""
    if use_thinking:
        return {
            "temperature": 0.6 if is_json else 1.0,
            "top_p": 0.95,
            "top_k": settings.llm_top_k,
            "presence_penalty": 0.0 if is_json else settings.llm_presence_penalty,
            "max_tokens": 4096,
            "reasoning_effort": "low",
        }
    if is_json:
        return {
            "temperature": 0.0,
            "top_p": 1.0,
            "top_k": settings.llm_top_k,
            "presence_penalty": 0.0,
            "max_tokens": settings.llm_max_tokens_json,
            "reasoning_effort": "none",
        }
    return {
        "temperature": 0.7,
        "top_p": 0.8,
        "top_k": settings.llm_top_k,
        "presence_penalty": settings.llm_presence_penalty,
        "max_tokens": settings.llm_max_tokens_text,
        "reasoning_effort": "none",
    }


def extract_think_blocks(text: str) -> str | None:
    """Extract concatenated content inside any `<think>...</think>` blocks."""
    matches = re.findall(r"<think>(.*?)</think>", text, flags=re.IGNORECASE | re.DOTALL)
    joined = "\n\n".join(m.strip() for m in matches if m and m.strip())
    return joined or None


def strip_think_blocks(text: str) -> str:
    """Remove inline `<think>...</think>` reasoning blocks emitted by reasoning models."""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.IGNORECASE | re.DOTALL).strip()


def extract_json_object(text: str) -> dict[str, Any]:
    """Parse JSON from raw text or markdown code fences, stripping reasoning blocks."""
    cleaned = strip_think_blocks(text)
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise StructuredOutputError(f"Failed to parse JSON from model output: {exc}") from exc
    if not isinstance(parsed, dict):
        raise StructuredOutputError("Model output JSON must be an object")
    return parsed


class OpenAICompatibleProvider:
    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        self.base_url = (base_url or settings.llm_base_url).rstrip("/")
        self.api_key = api_key or settings.llm_api_key
        self.model = model or settings.llm_model
        self.timeout_seconds = timeout_seconds or settings.llm_timeout_seconds

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    async def health_check(self) -> ProviderHealth:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.get(f"{self.base_url}/models", headers=self._headers())
                resp.raise_for_status()
                data = resp.json()
                models = [m["id"] for m in data.get("data", []) if "id" in m]
                return ProviderHealth(
                    available=True,
                    provider="openai_compatible",
                    model=self.model,
                    available_models=models,
                )
        except Exception as exc:
            return ProviderHealth(
                available=False,
                provider="openai_compatible",
                model=self.model,
                error=str(exc),
            )

    async def _post_chat(self, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        last_err: Exception | None = None
        for attempt in range(2):
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    resp = await client.post(
                        f"{self.base_url}/chat/completions",
                        headers=self._headers(),
                        json=payload,
                    )
                    if resp.status_code == 400 and "response_format" in payload:
                        # Retry without strict json_schema if server rejects schema syntax
                        fallback = dict(payload)
                        fallback.pop("response_format", None)
                        resp = await client.post(
                            f"{self.base_url}/chat/completions",
                            headers=self._headers(),
                            json=fallback,
                        )
                    resp.raise_for_status()
                    return resp.json()
            except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError) as exc:
                last_err = exc
                if attempt == 0:
                    continue
        raise ProviderUnavailableError(f"LLM endpoint unavailable at {self.base_url}: {last_err}")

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
    ) -> ProviderResponse:
        schema_str = json.dumps(json_schema, separators=(",", ":"))
        messages: list[dict[str, str]] = [
            {
                "role": "system",
                "content": (
                    f"{system_prompt}\n"
                    f"Return ONLY valid JSON matching this JSON Schema (no extra keys, no markdown):\n{schema_str}"
                ),
            }
        ]
        for demo in demos or []:
            demo_in = {"input": demo.get("input", {}), "context": demo.get("context", {})}
            demo_out = demo.get("output", {})
            messages.append({"role": "user", "content": json.dumps(demo_in, ensure_ascii=False)})
            messages.append({"role": "assistant", "content": json.dumps(demo_out, ensure_ascii=False)})

        messages.append({"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)})

        use_thinking = should_use_thinking(capability)
        sampling = get_unsloth_sampling_params(use_thinking=use_thinking, is_json=True)
        body = {
            "model": self.model,
            "messages": messages,
            "temperature": sampling["temperature"] if temperature == 0.0 else temperature,
            "top_p": sampling["top_p"],
            "top_k": sampling["top_k"],
            "presence_penalty": sampling["presence_penalty"],
            "max_tokens": sampling["max_tokens"],
            "reasoning_effort": sampling["reasoning_effort"],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": capability,
                    "strict": True,
                    "schema": json_schema,
                },
            },
        }
        t0 = time.perf_counter()
        data = await self._post_chat(body, timeout or self.timeout_seconds)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        msg = data["choices"][0]["message"]
        raw_text = msg["content"] or ""
        reasoning = (msg.get("reasoning_content") or msg.get("reasoning") or extract_think_blocks(raw_text) or "").strip() or None
        usage = data.get("usage") or {}
        parsed = extract_json_object(raw_text)
        return ProviderResponse(
            content=parsed,
            model=data.get("model", self.model),
            latency_ms=round(latency_ms, 2),
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            reasoning_text=reasoning,
        )

    async def complete_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        timeout: float | None = None,
        reasoning: bool = False,
    ) -> ProviderResponse:
        use_thinking = should_use_thinking(None, explicit_reasoning=reasoning)
        sampling = get_unsloth_sampling_params(use_thinking=use_thinking, is_json=False)
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": sampling["temperature"],
            "top_p": sampling["top_p"],
            "top_k": sampling["top_k"],
            "presence_penalty": sampling["presence_penalty"],
            "max_tokens": sampling["max_tokens"],
            "reasoning_effort": sampling["reasoning_effort"],
        }
        t0 = time.perf_counter()
        data = await self._post_chat(body, timeout or self.timeout_seconds)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        msg = data["choices"][0]["message"]
        raw_text = msg["content"] or ""
        reasoning_text = (msg.get("reasoning_content") or msg.get("reasoning") or extract_think_blocks(raw_text) or "").strip() or None
        usage = data.get("usage") or {}
        return ProviderResponse(
            content=strip_think_blocks(raw_text),
            model=data.get("model", self.model),
            latency_ms=round(latency_ms, 2),
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            reasoning_text=reasoning_text,
        )

    async def embed_texts(self, texts: list[str], model: str | None = None) -> list[list[float]]:
        """Call OpenAI-compatible /embeddings endpoint (e.g. LM Studio nomic-embed-text)."""
        embed_model = model or settings.embedding_model
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    f"{self.base_url}/embeddings",
                    headers=self._headers(),
                    json={"model": embed_model, "input": texts},
                )
                resp.raise_for_status()
                data = resp.json()
                items = sorted(data.get("data", []), key=lambda x: x.get("index", 0))
                return [list(item["embedding"]) for item in items]
        except Exception as exc:
            raise ProviderUnavailableError(f"Embedding endpoint unavailable: {exc}") from exc
