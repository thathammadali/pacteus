"""Ask a vision model about one screenshot. Every vendor is reached through the OpenAI-compatible chat wire format already
used for text, so choosing a different vision vendor costs no extra dependency or memory."""
from __future__ import annotations

import base64
import contextvars
import io
import json
import logging
import re
import time
from typing import Any

import httpx

from app.agent.providers import registry
from app.agent.providers.transport import auth_headers
from app.screen import profile as model_profile
from app.screen.assistant import ScreenError, coerce_reply, resolve_vision

MAX_IMAGE_B64 = 6_000_000  # ~4.5 MB of JPEG; the desktop sends far less
log = logging.getLogger("pacteus.screen")

# Structured output makes small local models far more reliable, but vendors differ in what they accept. Try the strongest
# mode first, remember per vendor which one worked, and fall back to plain text (which coerce_reply can still read).
_STEP_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["point", "click", "double_click", "right_click", "type", "key", "scroll", "wait", "done", "ask"]},
        "element": {"type": ["integer", "null"]},
        "x": {"type": ["number", "null"]},
        "y": {"type": ["number", "null"]},
        "label": {"type": "string"},
        "text": {"type": "string"},
        "key": {"type": "string"},
        "say": {"type": "string"},
    },
    "required": ["action", "say"],
}
def _formats(name: str, schema: dict[str, Any]) -> dict[str, dict[str, Any] | None]:
    return {
        "schema": {"type": "json_schema", "json_schema": {"name": name, "schema": schema}},
        "object": {"type": "json_object"},
        "none": None,
    }


_working_format: dict[str, str] = {}  # vendor -> "schema" | "object" | "none"
# While a model is being measured, its stored profile must not influence the measurement. Holds the profile to use
# ({} = none), or None for the normal case: read it from the stored settings.
_PROFILE_OVERRIDE: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("pacteus_vision_profile", default=None)
# Generous until a model has been measured (a model that ignores "do not think" needs room); then the profile sets the limit.
STEP_TOKENS_LOCAL, STEP_TOKENS_CLOUD = 1500, 1500
SHORT_TOKENS_LOCAL, SHORT_TOKENS_CLOUD = 300, 300
_CELL_SCHEMA = {"type": "object", "properties": {"cell": {"type": ["string", "null"]}}, "required": ["cell"]}
_SPOT_SCHEMA = {"type": "object", "properties": {"x": {"type": ["number", "null"]}, "y": {"type": ["number", "null"]}}, "required": ["x", "y"]}


def active_profile(stored: dict[str, Any], provider: str, model: str) -> dict[str, Any] | None:
    """The measured profile for this model, unless the user turned adaptation off or a measurement is running."""
    override = _PROFILE_OVERRIDE.get()
    if override is not None:
        return override or None
    if ((stored or {}).get("screen_assistant") or {}).get("adapt_to_model") is False:
        return None
    return model_profile.get(stored, provider, model)


def prepare(image_b64: str, mime: str, max_side: int | None) -> tuple[str, str, int, int]:
    """Shrink a screenshot (never enlarge it) so its longest side is at most `max_side`: smaller pictures cost a vision model
    less time. -> (base64, mime, width, height) of what will be sent; width and height are 0 when the picture can't be read."""
    try:
        import PIL.Image as image
    except Exception:  # pragma: no cover - Pillow ships with fastembed
        return image_b64, mime, 0, 0
    try:
        img = image.open(io.BytesIO(base64.b64decode(image_b64)))
        w, h = img.size
        if not max_side or max(w, h) <= max_side:
            return image_b64, mime, w, h
        k = max_side / max(w, h)
        img.load()
        small = img.convert("RGB").resize((max(1, round(w * k)), max(1, round(h * k))), image.LANCZOS)
        buf = io.BytesIO()
        small.save(buf, "JPEG", quality=82)
        return base64.b64encode(buf.getvalue()).decode(), "image/jpeg", small.width, small.height
    except Exception:
        return image_b64, mime, 0, 0


def _msg(exc: httpx.HTTPStatusError, vendor: str) -> str:
    detail = ""
    try:
        body = exc.response.json()
        err = body.get("error") if isinstance(body, dict) else None
        detail = str((err.get("message") if isinstance(err, dict) else err) or (body.get("message") if isinstance(body, dict) else "") or "")
    except Exception:
        detail = exc.response.text[:200]
    detail = re.sub(r"(sk-|AIza)[A-Za-z0-9._-]{8,}", r"\1***", " ".join(detail.split()))[:220]
    code = exc.response.status_code
    if code in (401, 403):
        return f"{vendor} rejected the API key."
    if code == 429:
        return f"{vendor} is rate-limiting requests. Try again shortly."
    hint = " The selected model may not be able to read images; pick a vision model in Settings > Screen assistant." if code in (400, 404, 422) else ""
    return f"{vendor} said (HTTP {code}): {detail}.{hint}".replace("..", ".")


async def _post(client: httpx.AsyncClient, url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
    resp = await client.post(url, headers=headers, json=body)
    resp.raise_for_status()
    return resp.json()


def _reply_text(data: dict[str, Any]) -> str:
    msg = data["choices"][0]["message"]
    text = str(msg.get("content") or "")
    if not text.strip():
        # some local servers put everything in a separate reasoning field when the model "thinks"
        text = str(msg.get("reasoning_content") or msg.get("reasoning") or "")
    return text


async def _chat(
    stored: dict[str, Any], *, system: str, user_text: str, image_b64: str, mime: str, max_tokens: int | None = None,
    schema_name: str = "screen_step", schema: dict[str, Any] = _STEP_SCHEMA, force: str | None = None, short: bool = False,
) -> tuple[str, dict[str, Any], dict[str, Any], str, int]:
    """One vision request. -> (reply text, raw response, resolved vendor, response_format used, latency ms)."""
    if len(image_b64) > MAX_IMAGE_B64:
        raise ScreenError("The screenshot is too large.", 413)
    v = resolve_vision(stored)
    spec = registry.SPECS[v["provider"]]
    key, _ = registry.resolve_key(v["provider"], stored)
    if spec.needs_key and not key:
        raise ScreenError(f"Add your {spec.label} API key on the AI model tab first.", 412)
    prof = active_profile(stored, v["provider"], v["model"])
    local = v.get("kind") == "local" or v["provider"] in ("lmstudio", "ollama")
    if max_tokens is None:
        if short:
            max_tokens = SHORT_TOKENS_LOCAL if local else SHORT_TOKENS_CLOUD
        else:
            max_tokens = int((prof or {}).get("max_tokens") or (STEP_TOKENS_LOCAL if local else STEP_TOKENS_CLOUD))
    base_body: dict[str, Any] = {
        "model": v["model"],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": [
                {"type": "text", "text": user_text},
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image_b64}"}},
            ]},
        ],
        "temperature": 0.1,
        "max_tokens": max_tokens,
    }
    if local:
        # Local "thinking" models can spend the whole budget reasoning and never answer. We only need the step.
        base_body["chat_template_kwargs"] = {"enable_thinking": False}
    url = f"{v['base_url'].rstrip('/')}/chat/completions"
    headers = {"Content-Type": "application/json", **auth_headers(spec, key)}
    formats = _formats(schema_name, schema)
    t0 = time.perf_counter()
    if force:
        order = [force]
    else:
        first = (prof or {}).get("format") or _working_format.get(v["provider"])
        order = [first] + [m for m in ("schema", "object", "none") if m != first] if first else ["schema", "object", "none"]
    data: dict[str, Any] | None = None
    used = "none"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(150.0, connect=5.0)) as client:
            for i, mode in enumerate(order):
                body = dict(base_body)
                if formats[mode]:
                    body["response_format"] = formats[mode]
                try:
                    data = await _post(client, url, headers, body)
                    used = mode
                    break
                except httpx.HTTPStatusError as exc:
                    code = exc.response.status_code
                    if code in (400, 404, 422) and i < len(order) - 1:
                        continue  # this vendor does not take that response_format: try a gentler request
                    if code in (400, 422) and "chat_template_kwargs" in body:
                        # last resort: the extra local-model field may be what it rejects
                        base_body.pop("chat_template_kwargs", None)
                        body.pop("chat_template_kwargs", None)
                        data = await _post(client, url, headers, body)
                        used = mode
                        break
                    raise
    except httpx.HTTPStatusError as exc:
        raise ScreenError(_msg(exc, spec.label), 502) from None
    except httpx.TimeoutException:
        raise ScreenError(f"{spec.label} took too long to look at the screen. A smaller or faster vision model may help.", 504) from None
    except Exception:
        raise ScreenError(f"Could not reach {spec.label} at {v['base_url']}.", 502) from None
    if data is None:
        raise ScreenError(f"{spec.label} did not answer.", 502)
    if not force:
        _working_format[v["provider"]] = used
    try:
        raw = _reply_text(data)
    except Exception:
        raise ScreenError(f"{spec.label} returned an unexpected reply.", 502) from None
    return raw, data, v, used, round((time.perf_counter() - t0) * 1000)


async def look(stored: dict[str, Any], *, system: str, user_text: str, image_b64: str, mime: str = "image/jpeg") -> tuple[dict[str, Any], dict[str, Any]]:
    """-> (parsed reply, info). Raises ScreenError with a message the user can act on."""
    raw, data, v, used, ms = await _chat(stored, system=system, user_text=user_text, image_b64=image_b64, mime=mime)
    parsed = coerce_reply(raw)
    try:
        json.loads(raw.strip())
    except ValueError:
        # not clean JSON: worth a line in the service log, so a model that keeps doing this can be recognised
        log.warning("screen vision %s/%s (format=%s) did not answer in clean JSON; reply=%r", v["provider"], v["model"], used, raw[:300])
    if parsed is None:
        finish = ""
        try:
            finish = str(data["choices"][0].get("finish_reason") or "")
        except Exception:
            pass
        why = (
            "ran out of room while 'thinking'. Use a non-thinking vision model."
            if finish == "length"
            else "returned an empty answer. It may not be able to read images: pick a vision model in Settings > Screen assistant."
        )
        raise ScreenError(f"The vision model {why}", 502)
    return parsed, {"provider": v["provider"], "model": v["model"], "latency_ms": ms, "format": used,
                    "completion_tokens": int(((data.get("usage") or {}).get("completion_tokens")) or 0)}


async def ask_short(
    stored: dict[str, Any], *, system: str, user_text: str, image_b64: str, mime: str, kind: str,
) -> str:
    """A small follow-up question about an image (`kind`: "cell" or "spot"). Returns the model's text, which may be anything."""
    schema_name, schema = ("grid_cell", _CELL_SCHEMA) if kind == "cell" else ("spot", _SPOT_SCHEMA)
    raw, _data, v, _used, _ms = await _chat(
        stored, system=system, user_text=user_text, image_b64=image_b64, mime=mime, short=True, schema_name=schema_name, schema=schema,
    )
    log.info("screen vision %s/%s %s reply=%r", v["provider"], v["model"], kind, raw[:160])
    return raw


async def list_models(provider: str, stored: dict[str, Any], *, timeout: float = 8.0) -> list[dict[str, Any]]:
    """Chat models a vendor offers, vision-looking ones first."""
    from app.agent.providers import transport
    from app.screen.assistant import looks_vision_capable

    spec = registry.SPECS[provider]
    key, _ = registry.resolve_key(provider, stored)
    if spec.needs_key and not key:
        raise ScreenError(f"No API key set for {spec.label}.", 412)
    try:
        listed = await transport.list_models(provider, registry.resolved_base_url(provider, stored), key, timeout=timeout)
    except Exception:
        raise ScreenError(f"Could not list models from {spec.label}.", 502) from None
    told = set(listed.get("vision") or [])  # OpenRouter reports each model's input types
    items = [{"id": m, "vision": (m in told) if told else looks_vision_capable(provider, m)} for m in listed["chat"]]
    return sorted(items, key=lambda i: (not i["vision"], i["id"]))
