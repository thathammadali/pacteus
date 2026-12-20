"""OpenAI-compatible provider adapter (LM Studio, vLLM, llama.cpp server, etc.)."""
from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx

from app.agent.providers.base import ProviderHealth, ProviderResponse, ProviderUnavailableError, StructuredOutputError
from app.agent.providers import local_embedder, transport
from app.agent.providers.registry import BUILTIN_EMBEDDINGS, get_runtime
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
        rt = get_runtime()
        if base_url or api_key or model:
            from dataclasses import replace

            rt = replace(rt, base_url=(base_url or rt.base_url).rstrip("/"), api_key=api_key or rt.api_key, model=model or rt.model)
        self.runtime = rt
        self.base_url = rt.base_url
        self.api_key = rt.api_key
        self.model = rt.model
        self.timeout_seconds = timeout_seconds or settings.llm_timeout_seconds

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def _sampling_body(self, sampling: dict[str, Any]) -> dict[str, Any]:
        """Hosted vendors get only temperature + a token cap; local servers get the full tuned set."""
        if self.runtime.spec.sampling == "cloud":
            return {"temperature": sampling["temperature"], "max_tokens": max(sampling["max_tokens"], 2048)}
        return {
            "temperature": sampling["temperature"],
            "top_p": sampling["top_p"],
            "top_k": sampling["top_k"],
            "presence_penalty": sampling["presence_penalty"],
            "max_tokens": sampling["max_tokens"],
            "reasoning_effort": sampling["reasoning_effort"],
        }

    async def health_check(self) -> ProviderHealth:
        spec = self.runtime.spec
        if spec.needs_key and not self.api_key:
            return ProviderHealth(available=False, provider=spec.id, model=self.model, error=f"No API key set for {spec.label}.")
        try:
            models = await transport.list_models(spec.id, self.base_url, self.api_key, timeout=3.0 if spec.kind == "local" else 6.0)
            return ProviderHealth(available=True, provider=spec.id, model=self.model, available_models=models["chat"])
        except Exception as exc:
            return ProviderHealth(available=False, provider=spec.id, model=self.model, error=f"{type(exc).__name__}: {str(exc)[:200]}")

    async def _post_chat(self, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        last_err: Exception | None = None
        for attempt in range(2):
            try:
                client = transport.shared_async_client(self.runtime, timeout)
                resp = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers=self._headers(),
                    json=payload,
                    timeout=timeout,
                )
                if resp.status_code == 400 and "response_format" in payload:
                    # Retry without strict json_schema if server rejects schema syntax
                    fallback = dict(payload)
                    fallback.pop("response_format", None)
                    resp = await client.post(
                        f"{self.base_url}/chat/completions",
                        headers=self._headers(),
                        json=fallback,
                        timeout=timeout,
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
        max_tokens: int | None = None,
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
            **self._sampling_body(sampling),
        }
        if temperature != 0.0:
            body["temperature"] = temperature
        if max_tokens:
            body["max_tokens"] = max(int(body.get("max_tokens") or 0), int(max_tokens))
        if self.runtime.spec.structured == "native":
            # strict mode forbids open objects (the agent's tool arguments are one)
            strict = '"additionalProperties":true' not in schema_str
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": capability, "strict": strict, "schema": json_schema},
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
        max_tokens: int | None = None,
    ) -> ProviderResponse:
        use_thinking = should_use_thinking(None, explicit_reasoning=reasoning)
        sampling = get_unsloth_sampling_params(use_thinking=use_thinking, is_json=False)
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            **self._sampling_body(sampling),
        }
        if max_tokens:
            body["max_tokens"] = max(int(body.get("max_tokens") or 0), int(max_tokens))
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
        """Call the embeddings endpoint of the configured embedding vendor (768-d)."""
        try:
            if self.runtime.embedding_provider == BUILTIN_EMBEDDINGS:
                rt = self.runtime
                return [transport.check_dim(v, rt.embedding_model) for v in await local_embedder.aembed(texts, model or rt.embedding_model, rt.embedding_keep_loaded_s)]
            url, headers, body = transport.embedding_request(self.runtime, texts, model)
            client = transport.shared_async_client(self.runtime, 15.0)
            resp = await client.post(url, headers=headers, json=body, timeout=15.0)
            resp.raise_for_status()
            items = sorted(resp.json().get("data", []), key=lambda x: x.get("index", 0))
            return [transport.check_dim(list(item["embedding"]), body["model"]) for item in items]
        except Exception as exc:
            raise ProviderUnavailableError(f"Embedding endpoint unavailable: {exc}") from exc
