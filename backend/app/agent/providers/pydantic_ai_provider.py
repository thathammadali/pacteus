"""Pydantic AI agent provider implementing the replaceable ModelProvider protocol (TRD §3, §3.2)."""
from __future__ import annotations

import re
import asyncio
import json
import time
from collections import OrderedDict
from dataclasses import replace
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
from app.agent.providers import local_embedder, transport
from app.agent.providers.pydantic_ai_models import CAPABILITY_OUTPUT_MODELS
from app.agent.providers.registry import BUILTIN_EMBEDDINGS, LLMRuntime, get_runtime
from app.config import settings

# Built models are cached per (endpoint+key fingerprint, event loop): constructing a model creates an HTTP client and
# pool, which used to happen on every LLM call.
_MODEL_CACHE: "OrderedDict[tuple, Model]" = OrderedDict()
_MODEL_CACHE_MAX = 6


def _profile(**kw: Any) -> OpenAIModelProfile:
    """Profile for non-OpenAI endpoints. They all accept the classic `max_tokens`; only OpenAI itself wants
    `max_completion_tokens`, which several vendors reject. (The flag is absent on older Pydantic AI releases.)"""
    try:
        return OpenAIModelProfile(openai_chat_supports_max_completion_tokens=False, **kw)
    except TypeError:  # pragma: no cover
        return OpenAIModelProfile(**kw)


def _short_error(exc: Exception) -> str:
    """One-line error text that never echoes request headers or keys."""
    resp = getattr(exc, "response", None)  # httpx and httpx2 status errors both carry .response
    if resp is not None and hasattr(resp, "status_code"):
        try:
            detail = resp.json()
            msg = (detail.get("error") or {}).get("message") if isinstance(detail.get("error"), dict) else detail.get("error") or detail.get("message")
        except Exception:
            msg = None
        return f"HTTP {resp.status_code}" + (f": {str(msg)[:200]}" if msg else "")
    return f"{type(exc).__name__}: {str(exc)[:200]}"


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


def _vendor_message(exc: Exception) -> str:
    """The human message inside a vendor's error body, with anything key-shaped removed."""
    body = getattr(exc, "body", None)
    msg = ""
    if isinstance(body, dict):
        err = body.get("error")
        msg = str(body.get("message") or (err.get("message") if isinstance(err, dict) else err) or "")
    msg = msg or str(exc)
    msg = re.sub(r"(sk-|AIza)[A-Za-z0-9._-]{8,}", r"\1***", msg)
    return " ".join(msg.split())[:240]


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
        profile_override: dict[str, Any] | None = None,
    ) -> None:
        rt = get_runtime()
        if base_url or api_key or model_name:
            # Explicit overrides (tests, one-off probes) keep the active vendor's behaviour but point elsewhere.
            rt = replace(
                rt,
                base_url=(base_url or rt.base_url).rstrip("/"),
                api_key=api_key or rt.api_key,
                model=model_name or rt.model,
            )
        self.runtime: LLMRuntime = rt
        self.base_url = rt.base_url
        self.api_key = rt.api_key
        self.model_name = rt.model
        self.timeout_seconds = timeout_seconds or settings.llm_timeout_seconds
        self._custom_model = pydantic_model
        # What was measured for this model (Settings -> AI model -> Tune for this model). The tuner passes variants of it.
        self._profile: dict[str, Any] = (profile_override if profile_override is not None else rt.text_profile) or {}

    def _structured(self) -> str:
        """native: the server enforces the schema while generating (reliable, but slow on some models). prompted: the schema
        is in the prompt and the reply is checked here. Measured per model for local servers; hosted vendors keep their own."""
        spec = self.runtime.spec
        chosen = self._profile.get("structured")
        return chosen if chosen in ("native", "prompted") and spec.kind == "local" else spec.structured

    @property
    def model(self) -> str:  # health-probe cache key parity with the raw provider
        return self.model_name

    def _build_model(self) -> Model:
        if self._custom_model is not None:
            return self._custom_model
        rt = self.runtime
        try:
            loop_id = id(asyncio.get_running_loop())
        except RuntimeError:
            loop_id = 0
        key = (rt.fingerprint, loop_id, round(self.timeout_seconds), self._structured())
        cached = _MODEL_CACHE.get(key)
        if cached is not None:
            _MODEL_CACHE.move_to_end(key)
            return cached
        provider = OpenAIProvider(
            base_url=rt.base_url,
            api_key=rt.api_key or "none",
            http_client=transport.shared_async_client(rt, self.timeout_seconds),
        )
        spec = rt.spec
        if spec.id == "openai":
            # Let Pydantic AI pick OpenAI's own model profile (reasoning-model parameter rules, strict JSON schema).
            model: Model = OpenAIChatModel(rt.model, provider=provider)
        elif self._structured() == "native":
            profile = _profile(
                supports_json_schema_output=True,
                supports_json_object_output=False,
                default_structured_output_mode="native",
            )
            model = OpenAIChatModel(rt.model, provider=provider, profile=profile)
        else:
            # Anthropic / Gemini / Mistral / OpenRouter through their OpenAI-compatible endpoints: the schema travels in the prompt and the
            # reply is validated locally (retries=2), which avoids per-vendor JSON-schema dialect differences.
            profile = _profile(
                supports_json_schema_output=False,
                supports_json_object_output=False,
                default_structured_output_mode="prompted",
            )
            model = OpenAIChatModel(rt.model, provider=provider, profile=profile)
        _MODEL_CACHE[key] = model
        while len(_MODEL_CACHE) > _MODEL_CACHE_MAX:
            _MODEL_CACHE.popitem(last=False)
        return model

    async def health_check(self) -> ProviderHealth:
        if self._custom_model is not None:
            return ProviderHealth(
                available=True,
                provider="pydantic_ai",
                model=self.model_name,
                available_models=[self.model_name],
            )
        spec = self.runtime.spec
        if spec.needs_key and not self.api_key:
            return ProviderHealth(
                available=False,
                provider=spec.id,
                model=self.model_name,
                error=f"No API key set for {spec.label}. Add one in Settings → AI model.",
            )
        try:
            models = await transport.list_models(spec.id, self.base_url, self.api_key, timeout=3.0 if spec.kind == "local" else 6.0)
            return ProviderHealth(
                available=True,
                provider=spec.id,
                model=self.model_name,
                available_models=models["chat"],
            )
        except Exception as exc:
            return ProviderHealth(
                available=False,
                provider=spec.id,
                model=self.model_name,
                error=_short_error(exc),
            )

    def _build_model_settings(
        self,
        *,
        use_thinking: bool,
        is_json: bool,
        timeout: float | None = None,
        max_tokens_override: int | None = None,
    ) -> ModelSettings:
        ms = self._build_model_settings_inner(use_thinking=use_thinking, is_json=is_json, timeout=timeout)
        if max_tokens_override:
            # The agent's steps and replies can be longer than the tuned benchmark answers the profile cap was measured on.
            ms = {**ms, "max_tokens": max(int(ms.get("max_tokens") or 0), int(max_tokens_override))}  # type: ignore[assignment]
        return ms

    def _build_model_settings_inner(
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
        if self.runtime.spec.sampling == "cloud":
            # Hosted vendors reject or ignore the local-model knobs (top_k, presence_penalty, reasoning_effort) and some
            # reject them outright, so send only temperature and a token cap. Reasoning-capable hosted models spend
            # output tokens on thinking, so the cap is higher than for local models.
            return ModelSettings(
                temperature=sampling["temperature"],
                max_tokens=max(sampling["max_tokens"], 4096 if is_json else 2048),
                timeout=req_timeout,
            )
        prof = self._profile
        extra: dict[str, Any] = {"top_k": sampling["top_k"], "reasoning_effort": sampling["reasoning_effort"]}
        temperature, top_p, presence = sampling["temperature"], sampling["top_p"], sampling["presence_penalty"]
        max_tokens = sampling["max_tokens"]
        preset = prof.get("sampling") or {}
        if preset and not is_json and not use_thinking:
            # Plain replies use the sampling this model was measured to write well with (JSON stays greedy).
            temperature = preset.get("temperature", temperature)
            top_p = preset.get("top_p", top_p)
            presence = preset.get("presence_penalty", presence)
            extra["top_k"] = int(preset.get("top_k", extra["top_k"]))
            for knob in ("min_p", "repeat_penalty"):
                if preset.get(knob) is not None:
                    extra[knob] = preset[knob]
        if not use_thinking:
            cap = prof.get("max_tokens_json" if is_json else "max_tokens_text")
            if cap:
                max_tokens = min(int(cap), max_tokens)
            if prof.get("no_think"):
                extra["chat_template_kwargs"] = {"enable_thinking": False}  # this model was measured to think out loud otherwise
        return OpenAIChatModelSettings(
            temperature=temperature,
            top_p=top_p,
            presence_penalty=presence,
            max_tokens=max_tokens,
            timeout=req_timeout,
            extra_body=extra,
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
        max_tokens: int | None = None,
    ) -> ProviderResponse:
        output_cls = CAPABILITY_OUTPUT_MODELS.get(capability)
        if output_cls is not None:
            native = self._custom_model is None and self._structured() == "native"
            output_spec: Any = NativeOutput(output_cls) if native else PromptedOutput(output_cls)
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
        model_settings = self._build_model_settings(use_thinking=use_thinking, is_json=True, timeout=timeout, max_tokens_override=max_tokens)

        t0 = time.perf_counter()
        try:
            result = await agent.run(prompt, model_settings=model_settings)
        except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError, ConnectionError, TimeoutError, OSError) as exc:
            raise ProviderUnavailableError(f"Pydantic AI endpoint unavailable at {self.base_url}: {_short_error(exc)}") from exc
        except ModelHTTPError as exc:
            if exc.status_code >= 500 or exc.status_code in {408, 429}:
                raise ProviderUnavailableError(f"Pydantic AI upstream HTTP error {exc.status_code}: {exc}") from exc
            if exc.status_code in {400, 401, 403, 404}:
                # The server refused the request itself (model failed to load, bad key, unknown model): a settings or
                # server problem, not a badly structured answer. Say what the server said.
                raise ProviderUnavailableError(f"The AI model server said (HTTP {exc.status_code}): {_vendor_message(exc)}") from exc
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
        max_tokens: int | None = None,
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
        model_settings = self._build_model_settings(use_thinking=use_thinking, is_json=False, timeout=timeout, max_tokens_override=max_tokens)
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
        rt = self.runtime
        try:
            if rt.embedding_provider == BUILTIN_EMBEDDINGS:
                return [transport.check_dim(v, rt.embedding_model) for v in await local_embedder.aembed(texts, model or rt.embedding_model, rt.embedding_keep_loaded_s)]
            url, headers, body = transport.embedding_request(rt, texts, model)
            client = transport.shared_async_client(rt, 15.0)
            resp = await client.post(url, headers=headers, json=body, timeout=15.0)
            resp.raise_for_status()
            items = sorted(resp.json().get("data", []), key=lambda x: x.get("index", 0))
            return [transport.check_dim(list(item["embedding"]), body["model"]) for item in items]
        except Exception as exc:
            raise ProviderUnavailableError(f"Embedding endpoint unavailable: {_short_error(exc)}") from exc
