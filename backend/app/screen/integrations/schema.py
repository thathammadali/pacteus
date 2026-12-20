"""The format of an app integration file (YAML or JSON). Written so that a person, or an AI that was only given
docs/INTEGRATIONS.md, can create a file that loads. Everything is validated here; a file that does not validate is
reported with the exact place of the problem and is never partly used.

An integration tells Pacteus how to do things in ONE app without looking at the screen: which shortcut opens a new tab,
which command starts the app, what to type where, and (for the things that really need eyes) where the controls are."""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.screen import assistant

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")
ACTION_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
PARAM_RE = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]*)\}")
PLATFORMS = ("linux", "windows", "macos")
SCHEMA_VERSION = 1

MAX_ACTIONS = 60
MAX_STEPS_PER_ACTION = 20
MAX_TYPE_CHARS = 500


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


# --------------------------------------------------------------------------------------------- pieces
class Param(_Strict):
    """A value the action needs, taken from what the user asked for ("go to {url}")."""

    type: Literal["text", "url", "number", "choice"] = Field(
        default="text", description="text: any short text | url: a web address (https is added, other schemes are refused) | number | choice: one of `choices`"
    )
    description: str = Field(default="", max_length=200, description="What this value is, for the planning model")
    required: bool = True
    default: str | None = Field(default=None, max_length=300, description="Used when the user did not give a value")
    choices: list[str] = Field(default_factory=list, max_length=30, description="Allowed values when type is choice")

    @model_validator(mode="after")
    def _check(self) -> "Param":
        if self.type == "choice" and not self.choices:
            raise ValueError("a 'choice' parameter needs a non-empty `choices` list")
        if self.type != "choice" and self.choices:
            raise ValueError("`choices` is only for type: choice")
        return self


class Op(_Strict):
    """One thing Pacteus does. Exactly one of the fields below."""

    key: str | dict[str, str] | None = Field(
        default=None, description="Press a key or shortcut, e.g. ctrl+t. Or per platform: {default: ctrl+t, macos: meta+t}"
    )
    type_: str | None = Field(default=None, alias="type", description="Type this text into the focused field. May use {param} values.")
    scroll: Literal["up", "down"] | None = Field(default=None, description="Scroll the focused area")
    wait: int | None = Field(default=None, ge=50, le=15000, description="Pause in milliseconds (let a page load)")
    wait_for_window: str | None = Field(
        default=None, max_length=80, description="Wait until the active window's title contains this text (up to `timeout` ms)"
    )
    timeout: int = Field(default=8000, ge=500, le=30000, description="Longest wait for `wait_for_window`, in ms")
    exec: list[str] | None = Field(
        default=None,
        max_length=12,
        description="Run a program: argv list, no shell. Only built-in integrations, or user integrations after the user allowed commands in Settings.",
    )
    launch: bool | None = Field(default=None, description="Start (or bring forward) the app using the integration's `launch.command`")

    @field_validator("key", mode="before")
    @classmethod
    def _key_not_bool(cls, v: Any) -> Any:
        if isinstance(v, bool):
            raise ValueError("write the key in quotes, e.g. key: \"n\" (YAML turns a bare y/n/on/off into true/false)")
        return v

    @model_validator(mode="after")
    def _one_kind(self) -> "Op":
        kinds = [n for n, v in (("key", self.key), ("type", self.type_), ("scroll", self.scroll), ("wait", self.wait),
                                ("wait_for_window", self.wait_for_window), ("exec", self.exec), ("launch", self.launch)) if v not in (None, False)]
        if len(kinds) != 1:
            raise ValueError(f"each step needs exactly one of key, type, scroll, wait, wait_for_window, exec, launch (found: {', '.join(kinds) or 'none'})")
        for k in self.keys():
            norm = assistant._norm_key(k)
            if not assistant.key_allowed(norm):
                raise ValueError(
                    f"the key '{k}' is not allowed. Allowed: letters, digits, F1-F12, enter, tab, escape, space, backspace, delete, arrows, "
                    "home, end, pageup, pagedown, optionally combined with ctrl+, shift+ (alt only for alt+left, alt+right, alt+home, alt+tab, alt+f4); ctrl+alt is never allowed"
                )
        if self.type_ is not None and (not self.type_ or len(self.type_) > MAX_TYPE_CHARS):
            raise ValueError(f"`type` must be 1-{MAX_TYPE_CHARS} characters")
        if self.exec is not None:
            if not self.exec or not all(isinstance(a, str) and a for a in self.exec):
                raise ValueError("`exec` must be a list of non-empty strings, the program first")
            if "/" in self.exec[0] or "\\" in self.exec[0] or self.exec[0].startswith("-"):
                raise ValueError("`exec` must start with a bare program name found on PATH (no folders), e.g. [firefox, --new-tab, \"{url}\"]")
        return self

    def keys(self) -> list[str]:
        if isinstance(self.key, str):
            return [self.key]
        if isinstance(self.key, dict):
            return list(self.key.values())
        return []

    def kind(self) -> str:
        for n, v in (("key", self.key), ("type", self.type_), ("scroll", self.scroll), ("wait", self.wait), ("wait_for_window", self.wait_for_window),
                     ("exec", self.exec), ("launch", self.launch)):
            if v not in (None, False):
                return n
        return "?"


class McpCall(_Strict):
    """Do this by calling a tool of an MCP server (the same servers Claude Desktop uses) instead of pressing keys.
    The server must be set up and switched on in Settings -> MCP; if it is not, the action is simply not available."""

    server: str | list[str] = Field(
        description="The name(s) the server may have in Settings -> MCP, in order of preference. Different people name the same server differently, so list the likely names."
    )
    tool: str = Field(min_length=1, max_length=120, description="The tool's name, exactly as the server lists it")
    args: dict[str, str | int | float | bool] = Field(default_factory=dict, description="Arguments of the tool. String values may use {param}.")

    @field_validator("server")
    @classmethod
    def _servers(cls, v: str | list[str]) -> list[str]:
        names = [v] if isinstance(v, str) else list(v)
        if not names or len(names) > 8:
            raise ValueError("give 1-8 server names")
        for n in names:
            if not re.match(r"^[a-z0-9][a-z0-9_-]{0,39}$", n):
                raise ValueError(f"server name '{n}' must be lower-case letters, digits, - or _ (as shown in Settings -> MCP)")
        return names


class Expect(_Strict):
    """How Pacteus notices that an action worked, without a model. Leave everything off when there is nothing reliable to check:
    an action that cannot be verified is trusted. A failed check makes Pacteus fall back to looking at the screen."""

    window_changes: bool = Field(default=False, description="The active window's title is different afterwards")
    screen_changes: bool = Field(default=False, description="The picture on screen is different afterwards")
    window_contains: str = Field(default="", max_length=80, description="The active window's title contains this text afterwards")


class Action(_Strict):
    title: str = Field(min_length=3, max_length=80, description="What it does, as a short instruction. Shown to the user; also the goal when Pacteus has to look instead.")
    description: str = Field(default="", max_length=300, description="When to use it, for the planning model")
    say: str = Field(default="", max_length=120, description="What Pacteus says while doing it (default: the title)")
    params: dict[str, Param] = Field(default_factory=dict)
    phrases: list[str] = Field(
        default_factory=list, max_length=20,
        description="Ways a person asks for exactly this, with {param} for values: 'new tab', 'go to {url}'. Matched without any AI model, so keep them unambiguous.",
    )
    steps: list[Op] = Field(default_factory=list, max_length=MAX_STEPS_PER_ACTION, description="Keys and commands that do it. May be empty when `mcp` does it.")
    mcp: list[McpCall] = Field(
        default_factory=list, max_length=6,
        description="Ways to do it through an MCP server, tried in order; the first whose server is switched on is used. An action with no `steps` needs one of these.",
    )
    prefer_mcp: bool = Field(default=False, description="Use the MCP tool even when `steps` exist (default: keys first, they need nothing set up)")
    report: bool = Field(default=False, description="Say what the tool returned (for actions that read something, like a list of tabs)")
    expect: Expect = Field(default_factory=Expect)
    needs_focus: bool = Field(default=True, description="The app's window must be in front. false for actions that work from anywhere (a command)")
    sensitive: bool = Field(default=False, description="Ask first even in Automatic (it closes, sends, deletes or cannot be undone), unless the user turned confirmations off")
    tip: str = Field(default="", max_length=160, description="What to tell a person who only wants to be shown: 'Press Ctrl+T.'")

    @field_validator("phrases")
    @classmethod
    def _phrases(cls, v: list[str]) -> list[str]:
        for p in v:
            if not 2 <= len(p.strip()) <= 80:
                raise ValueError(f"phrase '{p[:30]}…' must be 2-80 characters")
        return [p.strip() for p in v]

    @field_validator("params")
    @classmethod
    def _param_names(cls, v: dict[str, Param]) -> dict[str, Param]:
        for n in v:
            if not PARAM_RE.match(n):
                raise ValueError(f"parameter name '{n}' must be lower-case letters, digits or _ and start with a letter")
        return v


class Match(_Strict):
    apps: list[str] = Field(min_length=1, max_length=12, description="Lower-case names of the app as the system reports them (process or window class). Matched as a part of the name.")
    windows: list[str] = Field(default_factory=list, max_length=12, description="Text that appears in the window title of this app (optional extra match)")

    @field_validator("apps", "windows")
    @classmethod
    def _tokens(cls, v: list[str]) -> list[str]:
        out = []
        for t in v:
            t = t.strip().lower()
            if len(t) < 3:
                raise ValueError(f"'{t}' is too short to recognise an app (at least 3 characters)")
            out.append(t)
        return out


class Launch(_Strict):
    command: list[str] = Field(min_length=1, max_length=12, description="argv that starts the app or brings it forward, no shell")
    wait_for_window: str = Field(default="", max_length=80, description="Wait until a window title contains this after starting")
    timeout: int = Field(default=10000, ge=500, le=30000)

    @field_validator("command")
    @classmethod
    def _cmd(cls, v: list[str]) -> list[str]:
        if "/" in v[0] or "\\" in v[0] or v[0].startswith("-"):
            raise ValueError("the program must be a bare name found on PATH (no folders)")
        return v


class VisionTask(_Strict):
    when: str = Field(min_length=3, max_length=120, description="The kind of job this helps with, in plain words")
    hint: str = Field(min_length=3, max_length=300, description="Where the control is or how it behaves. Describe what it looks like and where it sits.")


class Vision(_Strict):
    notes: str = Field(default="", max_length=1500, description="Layout of the app for a model that sees a screenshot: where the main controls are and what they look like")
    tasks: list[VisionTask] = Field(default_factory=list, max_length=25)


class Integration(_Strict):
    schema_version: Literal[1] = Field(default=SCHEMA_VERSION, alias="schema", description="Format version. Always 1.")
    id: str = Field(description="Lower-case identifier, letters digits - _, 2-40 characters")
    name: str = Field(min_length=1, max_length=60)
    description: str = Field(default="", max_length=300)
    version: str | int | float = Field(default=1, description="Your own version of this file")
    author: str = Field(default="", max_length=80)
    platforms: list[Literal["linux", "windows", "macos"]] = Field(default_factory=lambda: ["linux", "windows", "macos"], description="Systems the shortcuts are right for")
    match: Match
    launch: Launch | None = None
    actions: dict[str, Action] = Field(default_factory=dict, max_length=MAX_ACTIONS)
    vision: Vision = Field(default_factory=Vision)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ID_RE.match(v):
            raise ValueError("id must be lower-case letters, digits, - or _ (2-40 characters, starting with a letter or digit)")
        return v

    @field_validator("actions")
    @classmethod
    def _action_names(cls, v: dict[str, Action]) -> dict[str, Action]:
        for n in v:
            if not ACTION_RE.match(n):
                raise ValueError(f"action name '{n}' must be lower-case letters, digits or _ and start with a letter (2-40 characters)")
        return v

    @model_validator(mode="after")
    def _cross(self) -> "Integration":
        problems: list[str] = []
        for aid, a in self.actions.items():
            declared = set(a.params)
            used: set[str] = set()
            if not a.steps and not a.mcp:
                problems.append(f"actions.{aid}: needs `steps` or `mcp` (nothing to do)")
            for c in a.mcp:
                for v in c.args.values():
                    if isinstance(v, str):
                        used |= set(PLACEHOLDER.findall(v))
            for i, op in enumerate(a.steps):
                texts = [op.type_ or ""] + list(op.exec or [])
                for t in texts:
                    used |= set(PLACEHOLDER.findall(t))
                if op.launch and self.launch is None:
                    problems.append(f"actions.{aid}.steps[{i}]: `launch` needs a top-level `launch:` section")
                if op.kind() == "exec" and op.exec and PLACEHOLDER.search(op.exec[0]):
                    problems.append(f"actions.{aid}.steps[{i}]: the program name cannot be a {{parameter}}")
            for p in a.phrases:
                found = set(PLACEHOLDER.findall(p))
                for f in found - declared:
                    problems.append(f"actions.{aid}.phrases: '{{{f}}}' is not declared under params")
                used |= set()
            for f in used - declared:
                problems.append(f"actions.{aid}.steps: '{{{f}}}' is not declared under params")
            for n, p in a.params.items():
                if p.required and p.default is None and n not in used and not any(f"{{{n}}}" in ph for ph in a.phrases):
                    problems.append(f"actions.{aid}.params.{n}: declared but never used in steps or phrases")
        if self.launch and not self.launch.command:
            problems.append("launch.command is empty")
        if problems:
            raise ValueError("; ".join(problems))
        return self


def json_schema() -> dict[str, Any]:
    """The JSON Schema of an integration file (also served at /api/v1/screen/integrations/schema)."""
    s = Integration.model_json_schema(by_alias=True)
    s["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    s["title"] = "Pacteus app integration"
    return s


if __name__ == "__main__":  # python -m app.screen.integrations.schema > app/screen/integrations/SCHEMA.json
    import json

    print(json.dumps(json_schema(), indent=2, sort_keys=True))
