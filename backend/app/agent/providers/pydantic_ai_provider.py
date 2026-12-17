"""Pydantic AI agent provider implementing the replaceable ModelProvider protocol (TRD §3, §3.2)."""
from __future__ import annotations

import json
import time
from typing import Any

import httpx
from pydantic_ai import Agent, NativeOutput, PromptedOutput
from pydantic_ai.exceptions import ModelHTTPError, UnexpectedModelBehavior
from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIChatModelSettings
from pydantic_ai.profiles.openai import OpenAIModelProfile
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings

from app.agent.providers.base import (
    ProviderHealth,
    ProviderResponse,
    ProviderUnavailableError,
    StructuredOutputError,
)
from app.agent.providers.openai_compat import (
    extract_think_blocks as _extract_think_blocks,
    get_unsloth_sampling_params,
    should_use_thinking,
    strip_think_blocks as _strip_think_blocks,
)
from app.agent.providers.pydantic_ai_models import CAPABILITY_OUTPUT_MODELS
from app.config import settings


def _format_user_prompt(
    user_payload: dict[str, Any],
    demos: list[dict[str, Any]] | None = None,
) -> str:
    blocks: list[str] = []
    if demos:
        blocks.append("Reference examples:")
        for idx, demo in enumerate(demos, 1):
            demo_in = {"input": demo.get("input", {}), "context": demo.get("context", {})}
            demo_out = demo.get("output", {})
            blocks.append(f"Example {idx} input: {json.dumps(demo_in, ensure_ascii=False)}")
            blocks.append(f"Example {idx} output: {json.dumps(demo_out, ensure_ascii=False)}")
    blocks.append(f"Now process this input:\n{json.dumps(user_payload, ensure_ascii=False)}")
    return "\n".join(blocks)


def _extract_reasoning_text(result: Any, fallback_raw: str | None = None) -> str | None:
    chunks: list[str] = []
    try:
        for msg in result.all_messages():
            for part in getattr(msg, "parts", ()):
                if getattr(part, "part_kind", None) == "thinking":
                    txt = str(getattr(part, "content", "") or "").strip()
                    if txt:
                        chunks.append(txt)
    except Exception:
        pass
    if chunks:
        return "\n\n".join(chunks)
    if fallback_raw:
        return _extract_think_blocks(fallback_raw)
    return None


class PydanticAIProvider:
    """
    Pydantic AI adapter behind Pacteus's internal ModelProvider boundary.
    - Uses typed Pydantic v2 output models (`CAPABILITY_OUTPUT_MODELS`) with `PromptedOutput` for
      high compatibility with local OpenAI-compatible runtimes (LM Studio, llama.cpp, vLLM).
    - Registers zero filesystem, shell, or raw-DB tools on any Agent (TRD §2.3, §7.1).
    - Accepts an injected `pydantic_ai.models.Model` (e.g., `TestModel` / `FunctionModel`) for testing.
    """

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        model_name: str | None = None,
        timeout_seconds: float | None = None,
        pydantic_model: Model | None = None,
    ) -> None:
        self.base_url = (base_url or settings.llm_base_url).rstrip("/")
        self.api_key = api_key or settings.llm_api_key
        self.model_name = model_name or settings.llm_model
        self.timeout_seconds = timeout_seconds or settings.llm_timeout_seconds
        self._custom_model = pydantic_model

    def _build_model(self) -> Model:
        if self._custom_model is not None:
            return self._custom_model
        provider = OpenAIProvider(base_url=self.base_url, api_key=self.api_key)
        profile = OpenAIModelProfile(
            supports_json_schema_output=True,
            supports_json_object_output=False,
            default_structured_output_mode="native",
        )
        return OpenAIChatModel(self.model_name, provider=provider, profile=profile)

    async def health_check(self) -> ProviderHealth:
        if self._custom_model is not None:
            return ProviderHealth(
                available=True,
                provider="pydantic_ai",
                model=self.model_name,
                available_models=[self.model_name],
            )
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.get(
                    f"{self.base_url}/models",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
                resp.raise_for_status()
                data = resp.json()
                models = [m["id"] for m in data.get("data", []) if "id" in m]
                return ProviderHealth(
                    available=True,
                    provider="pydantic_ai",
                    model=self.model_name,
                    available_models=models,
                )
        except Exception as exc:
            return ProviderHealth(
                available=False,
                provider="pydantic_ai",
                model=self.model_name,
                error=str(exc),
            )

    def _build_model_settings(
        self,
        *,
        use_thinking: bool,
        is_json: bool,
        timeout: float | None = None,
    ) -> ModelSettings:
        sampling = get_unsloth_sampling_params(use_thinking=use_thinking, is_json=is_json)
        req_timeout = timeout or self.timeout_seconds
        if self._custom_model is not None:
            return ModelSettings(
                temperature=sampling["temperature"],
                max_tokens=sampling["max_tokens"],
                timeout=req_timeout,
            )
        return OpenAIChatModelSettings(
            temperature=sampling["temperature"],
            top_p=sampling["top_p"],
            presence_penalty=sampling["presence_penalty"],
            max_tokens=sampling["max_tokens"],
            timeout=req_timeout,
            extra_body={
                "top_k": sampling["top_k"],
                "reasoning_effort": sampling["reasoning_effort"],
            },
        )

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
        output_cls = CAPABILITY_OUTPUT_MODELS.get(capability)
        if output_cls is not None:
            output_spec: Any = NativeOutput(output_cls) if self._custom_model is None else PromptedOutput(output_cls)
        else:
            output_spec = PromptedOutput(dict[str, Any])

        use_thinking = should_use_thinking(capability)
        inst = (
            f"{system_prompt}\nKeep internal reasoning brief and direct (2-4 short steps), then output valid JSON immediately."
            if use_thinking
            else system_prompt
        )
        agent: Agent[None, Any] = Agent(
            model=self._build_model(),
            output_type=output_spec,
            instructions=inst,
            retries=2,
            name=f"pacteus_{capability}",
        )
        prompt = _format_user_prompt(user_payload, demos=demos)
        model_settings = self._build_model_settings(use_thinking=use_thinking, is_json=True, timeout=timeout)

        t0 = time.perf_counter()
        try:
            result = await agent.run(prompt, model_settings=model_settings)
        except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError, ConnectionError, TimeoutError, OSError) as exc:
            raise ProviderUnavailableError(f"Pydantic AI endpoint unavailable at {self.base_url}: {exc}") from exc
        except ModelHTTPError as exc:
            if exc.status_code >= 500 or exc.status_code in {408, 429}:
                raise ProviderUnavailableError(f"Pydantic AI upstream HTTP error {exc.status_code}: {exc}") from exc
            raise StructuredOutputError(f"Pydantic AI HTTP {exc.status_code}: {exc}") from exc
        except UnexpectedModelBehavior as exc:
            raise StructuredOutputError(f"Pydantic AI output validation failed for {capability}: {exc}") from exc
        except Exception as exc:
            msg = str(exc).lower()
            if any(tok in msg for tok in ("connection", "connect", "refused", "timed out", "timeout", "unreachable")):
                raise ProviderUnavailableError(f"Pydantic AI endpoint unavailable: {exc}") from exc
            raise StructuredOutputError(f"Pydantic AI execution error for {capability}: {exc}") from exc

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        usage = result.usage
        output_obj = result.output
        payload_dict = output_obj.model_dump() if hasattr(output_obj, "model_dump") else output_obj
        if not isinstance(payload_dict, dict):
            raise StructuredOutputError(f"Pydantic AI returned non-object output for {capability}")

        return ProviderResponse(
            content=payload_dict,
            model=self.model_name,
            latency_ms=latency_ms,
            prompt_tokens=usage.input_tokens,
            completion_tokens=usage.output_tokens,
            reasoning_text=_extract_reasoning_text(result),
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
        inst = (
            f"{system_prompt}\nKeep internal reasoning brief and concise, then write a direct, natural reply."
            if use_thinking
            else system_prompt
        )
        agent: Agent[None, str] = Agent(
            model=self._build_model(),
            output_type=str,
            instructions=inst,
            retries=1,
            name="pacteus_companion_reply",
        )
        model_settings = self._build_model_settings(use_thinking=use_thinking, is_json=False, timeout=timeout)
        t0 = time.perf_counter()
        try:
            result = await agent.run(user_prompt, model_settings=model_settings)
        except Exception as exc:
            raise ProviderUnavailableError(f"Pydantic AI text completion failed: {exc}") from exc

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        usage = result.usage
        raw_out = str(result.output)
        return ProviderResponse(
            content=_strip_think_blocks(raw_out),
            model=self.model_name,
            latency_ms=latency_ms,
            prompt_tokens=usage.input_tokens,
            completion_tokens=usage.output_tokens,
            reasoning_text=_extract_reasoning_text(result, raw_out),
        )

    async def embed_texts(self, texts: list[str], model: str | None = None) -> list[list[float]]:
        embed_model = model or settings.embedding_model
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    f"{self.base_url}/embeddings",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json={"model": embed_model, "input": texts},
                )
                resp.raise_for_status()
                data = resp.json()
                items = sorted(data.get("data", []), key=lambda x: x.get("index", 0))
                return [list(item["embedding"]) for item in items]
        except Exception as exc:
            raise ProviderUnavailableError(f"Embedding endpoint unavailable: {exc}") from exc
