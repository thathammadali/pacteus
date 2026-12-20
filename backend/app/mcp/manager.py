"""Runs MCP servers and calls their tools.

A server is started the first time it is needed and kept running while it is used (Firefox Control, for one, holds a link to
the browser add-on, and `npx` takes seconds to start), then stopped after it has been idle for a while. Each server lives in
its own task, so a hung or crashed server cannot take another one, or the API, down with it."""
from __future__ import annotations

import asyncio
import logging
import tempfile
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

from app.mcp.spec import ServerSpec, resolve_env_refs

log = logging.getLogger(__name__)

CONNECT_TIMEOUT = 120.0  # the first `npx -y` may download the package
CALL_TIMEOUT = 60.0
MAX_CALL_TIMEOUT = 300.0
IDLE_SECONDS = 600.0
MAX_RESULT_CHARS = 20000


class McpError(Exception):
    """A server could not be started, did not answer, or reported an error. The message is safe to show the user."""


@dataclass
class ToolInfo:
    name: str
    title: str
    description: str
    schema: dict[str, Any]
    read_only: bool | None = None
    destructive: bool | None = None
    idempotent: bool | None = None
    open_world: bool | None = None

    def public(self) -> dict[str, Any]:
        return {"name": self.name, "title": self.title, "description": self.description[:600], "schema": self.schema,
                "read_only": self.read_only, "destructive": self.destructive, "idempotent": self.idempotent, "open_world": self.open_world}


def _tool_info(t: Any) -> ToolInfo:
    a = getattr(t, "annotations", None)
    return ToolInfo(
        name=t.name, title=(getattr(a, "title", None) or getattr(t, "title", None) or t.name), description=t.description or "",
        schema=getattr(t, "input_schema", None) or {}, read_only=getattr(a, "read_only_hint", None), destructive=getattr(a, "destructive_hint", None),
        idempotent=getattr(a, "idempotent_hint", None), open_world=getattr(a, "open_world_hint", None),
    )


def result_text(res: Any) -> tuple[str, bool]:
    """-> (text for a person or a model, is_error). Images and other binary content are named, not pasted."""
    parts: list[str] = []
    for c in getattr(res, "content", None) or []:
        kind = getattr(c, "type", "")
        if kind == "text":
            parts.append(getattr(c, "text", ""))
        elif kind == "image":
            parts.append("[an image was returned]")
        elif kind == "audio":
            parts.append("[audio was returned]")
        elif kind == "resource":
            r = getattr(c, "resource", None)
            parts.append(getattr(r, "text", None) or f"[resource {getattr(r, 'uri', '')}]")
        else:
            parts.append(f"[{kind or 'content'}]")
    text = "\n".join(p for p in parts if p).strip()
    if not text and getattr(res, "structured_content", None):
        import json

        text = json.dumps(res.structured_content, ensure_ascii=False)[:MAX_RESULT_CHARS]
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + f"\n… (cut at {MAX_RESULT_CHARS} characters)"
    return text, bool(getattr(res, "is_error", False))


@dataclass
class _Conn:
    spec: ServerSpec
    session: Any = None
    tools: list[ToolInfo] = field(default_factory=list)
    task: asyncio.Task | None = None
    ready: asyncio.Future | None = None
    closing: asyncio.Event = field(default_factory=asyncio.Event)
    last_used: float = field(default_factory=time.monotonic)
    stderr: Any = None
    error: str = ""

    def stderr_tail(self, n: int = 600) -> str:
        try:
            self.stderr.flush()
            self.stderr.seek(0)
            return self.stderr.read()[-n:].strip()
        except Exception:
            return ""

    async def _open(self, stack: AsyncExitStack) -> tuple[Any, Any]:
        s = self.spec
        if s.transport == "stdio":
            from mcp import StdioServerParameters
            from mcp.client.stdio import stdio_client

            env = {k: resolve_env_refs(v) for k, v in s.env.items()}
            params = StdioServerParameters(command=resolve_env_refs(s.command), args=[resolve_env_refs(a) for a in s.args], env=env or None, cwd=s.cwd or None)
            return await stack.enter_async_context(stdio_client(params, errlog=self.stderr))
        headers = {k: resolve_env_refs(v) for k, v in s.headers.items()}
        if s.transport == "sse":
            from mcp.client.sse import sse_client

            return await stack.enter_async_context(sse_client(s.url, headers=headers or None))
        from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

        client = await stack.enter_async_context(create_mcp_http_client(headers=headers or None))
        return await stack.enter_async_context(streamable_http_client(s.url, http_client=client))

    async def run(self) -> None:
        from mcp import ClientSession

        try:
            async with AsyncExitStack() as stack:
                read, write = await self._open(stack)
                session = await stack.enter_async_context(ClientSession(read, write))
                await session.initialize()
                listed = await session.list_tools()
                self.tools = [_tool_info(t) for t in listed.tools]
                self.session = session
                if self.ready and not self.ready.done():
                    self.ready.set_result(True)
                await self.closing.wait()
        except BaseException as exc:  # noqa: BLE001 - reported to whoever is waiting; CancelledError re-raised below
            leaf = _leaf(exc)
            self.error = f"{type(leaf).__name__}: {leaf}" if str(leaf) else type(leaf).__name__
            if self.ready and not self.ready.done():
                self.ready.set_exception(McpError(self.error))
            if isinstance(exc, asyncio.CancelledError):
                raise
        finally:
            self.session = None
            if self.ready and not self.ready.done():
                self.ready.set_exception(McpError("the server stopped before it was ready"))


class McpManager:
    def __init__(self) -> None:
        self._conns: dict[str, _Conn] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._sweeper: asyncio.Task | None = None
        # per server: is it linked (started and answered), when it was checked, the last error, the last tool used
        self.status: dict[str, dict[str, Any]] = {}

    def _mark(self, name: str, **kw: Any) -> None:
        from datetime import datetime, timezone

        st = self.status.setdefault(name, {})
        st.update(kw)
        st["checked_at"] = datetime.now(timezone.utc).isoformat()

    # --------------------------------------------------------------------------------------------- connections
    async def _connect(self, spec: ServerSpec) -> _Conn:
        lock = self._locks.setdefault(spec.name, asyncio.Lock())
        async with lock:
            conn = self._conns.get(spec.name)
            if conn and conn.session is not None and conn.spec == spec and conn.task and not conn.task.done():
                conn.last_used = time.monotonic()
                return conn
            if conn:
                await self._stop(conn)
            conn = _Conn(spec=spec, stderr=tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace"))
            conn.ready = asyncio.get_running_loop().create_future()
            conn.task = asyncio.create_task(conn.run(), name=f"mcp:{spec.name}")
            self._conns[spec.name] = conn
            try:
                await asyncio.wait_for(asyncio.shield(conn.ready), CONNECT_TIMEOUT)
            except asyncio.TimeoutError:
                why = self._why(conn)  # read before the process is stopped and its log closed
                await self._stop(conn)
                self._conns.pop(spec.name, None)
                raise McpError(f"'{spec.name}' did not answer within {int(CONNECT_TIMEOUT)} s. {why}".strip()) from None
            except McpError as exc:
                why = self._why(conn)
                await self._stop(conn)
                self._conns.pop(spec.name, None)
                raise McpError(f"could not start '{spec.name}': {_plain(str(exc))}. {why}".strip()) from None
            if self._sweeper is None or self._sweeper.done():
                self._sweeper = asyncio.create_task(self._sweep(), name="mcp-sweeper")
            return conn

    @staticmethod
    def _why(conn: _Conn) -> str:
        tail = conn.stderr_tail()
        return f"The server said: {tail}" if tail else ""

    async def _stop(self, conn: _Conn) -> None:
        conn.closing.set()
        if conn.task and not conn.task.done():
            try:
                await asyncio.wait_for(asyncio.shield(conn.task), 5)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):  # noqa: BLE001
                conn.task.cancel()
                try:
                    await conn.task
                except BaseException:  # noqa: BLE001
                    pass
        try:
            conn.stderr.close()
        except Exception:
            pass

    async def _sweep(self) -> None:
        while self._conns:
            await asyncio.sleep(30)
            now = time.monotonic()
            for name, c in list(self._conns.items()):
                if now - c.last_used > IDLE_SECONDS or (c.task and c.task.done()):
                    self._conns.pop(name, None)
                    await self._stop(c)

    async def close(self, name: str) -> None:
        c = self._conns.pop(name, None)
        if c:
            await self._stop(c)

    async def close_all(self) -> None:
        for name in list(self._conns):
            await self.close(name)

    def running(self) -> list[str]:
        return [n for n, c in self._conns.items() if c.session is not None]

    # --------------------------------------------------------------------------------------------- use
    async def list_tools(self, spec: ServerSpec) -> list[ToolInfo]:
        try:
            tools = (await self._connect(spec)).tools
        except McpError as exc:
            self._mark(spec.name, state="failed", error=str(exc)[:600])
            raise
        self._mark(spec.name, state="linked", tools=len(tools), error="")
        return tools

    def cached_tools(self, name: str) -> list[ToolInfo] | None:
        c = self._conns.get(name)
        return c.tools if c and c.session is not None else None

    async def call(self, spec: ServerSpec, tool: str, args: dict[str, Any], timeout: float = CALL_TIMEOUT) -> tuple[str, bool]:
        from datetime import datetime, timezone

        try:
            text, is_error = await self._call(spec, tool, args, timeout)
        except McpError as exc:
            self.status.setdefault(spec.name, {})["last_used"] = {"tool": tool, "ok": False, "at": datetime.now(timezone.utc).isoformat(), "error": str(exc)[:300]}
            raise
        self.status.setdefault(spec.name, {})["last_used"] = {"tool": tool, "ok": not is_error, "at": datetime.now(timezone.utc).isoformat(),
                                                             "error": text[:300] if is_error else ""}
        return text, is_error

    async def _call(self, spec: ServerSpec, tool: str, args: dict[str, Any], timeout: float) -> tuple[str, bool]:
        conn = await self._connect(spec)
        if tool not in {t.name for t in conn.tools}:
            raise McpError(f"'{spec.name}' has no tool '{tool}'. It has: {', '.join(t.name for t in conn.tools) or 'none'}")
        conn.last_used = time.monotonic()
        timeout = max(1.0, min(float(timeout), MAX_CALL_TIMEOUT))
        try:
            res = await asyncio.wait_for(conn.session.call_tool(tool, args or {}), timeout)
        except asyncio.TimeoutError:
            raise McpError(f"'{tool}' did not finish within {int(timeout)} s") from None
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            why = self._why(conn)
            self._conns.pop(spec.name, None)
            await self._stop(conn)
            leaf = _leaf(exc)
            raise McpError(f"'{tool}' failed: {_plain(str(leaf) or type(leaf).__name__)}. {why}".strip()) from None
        conn.last_used = time.monotonic()
        return result_text(res)


def _leaf(exc: BaseException) -> BaseException:
    """The real error inside the exception groups that async task groups wrap it in."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def _plain(msg: str) -> str:
    return " ".join(msg.split())[:400]


manager = McpManager()
