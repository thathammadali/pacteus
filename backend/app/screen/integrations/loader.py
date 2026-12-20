"""Finds and reads integration files. Built-in ones ship with Pacteus (`builtin/`); yours live in the folder
`$PACTEUS_INTEGRATIONS_DIR`, default `~/.config/pacteus/integrations/`, on the machine that runs the Pacteus server.
A file that does not validate is skipped and reported, never half-used."""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from app.config import settings
from app.screen.integrations.schema import Integration

BUILTIN_DIR = Path(__file__).parent / "builtin"
SUFFIXES = (".yaml", ".yml", ".json")
MAX_FILE_BYTES = 200_000


class IntegrationError(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Loaded:
    integration: Integration
    source: str  # "builtin" | "user"
    path: str
    overrides_builtin: bool = False

    @property
    def trusted(self) -> bool:
        """Built-in integrations may run programs without further ado; yours need the user's OK in Settings."""
        return self.source == "builtin"


@dataclass
class Registry:
    items: dict[str, Loaded] = field(default_factory=dict)
    problems: list[dict[str, Any]] = field(default_factory=list)


def user_dir() -> Path:
    raw = getattr(settings, "integrations_dir", None) or os.environ.get("PACTEUS_INTEGRATIONS_DIR")
    if raw:
        return Path(raw).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "pacteus" / "integrations"


def _friendly(exc: ValidationError) -> list[str]:
    out = []
    for e in exc.errors():
        loc = ".".join(str(p) for p in e["loc"] if p != "__root__")
        msg = str(e["msg"]).removeprefix("Value error, ")
        out.append(f"{loc}: {msg}" if loc else msg)
    return out[:12]


def parse_text(text: str, filename: str = "integration.yaml") -> Integration:
    """Text of a YAML or JSON file -> a checked Integration. Raises IntegrationError listing every problem found."""
    if len(text.encode("utf-8", "ignore")) > MAX_FILE_BYTES:
        raise IntegrationError([f"the file is larger than {MAX_FILE_BYTES // 1000} KB"])
    try:
        data = json.loads(text) if filename.lower().endswith(".json") else yaml.safe_load(text)
    except (yaml.YAMLError, ValueError) as exc:
        detail = str(exc).splitlines()[0] if str(exc) else "invalid syntax"
        raise IntegrationError([f"the file is not valid {'JSON' if filename.lower().endswith('.json') else 'YAML'}: {detail}"]) from None
    if not isinstance(data, dict):
        raise IntegrationError(["the file must contain a mapping (id:, name:, match:, actions: …) at the top level"])
    try:
        return Integration.model_validate(data)
    except ValidationError as exc:
        raise IntegrationError(_friendly(exc)) from None


def _read_dir(folder: Path, source: str, out: Registry, builtin_ids: set[str]) -> None:
    if not folder.is_dir():
        return
    for path in sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in SUFFIXES and not p.name.startswith(("_", "."))):
        try:
            integ = parse_text(path.read_text(encoding="utf-8"), path.name)
        except (IntegrationError, OSError, UnicodeDecodeError) as exc:
            out.problems.append({"path": str(path), "source": source, "problems": exc.problems if isinstance(exc, IntegrationError) else [str(exc)]})
            continue
        if integ.id in out.items and out.items[integ.id].source == source:
            out.problems.append({"path": str(path), "source": source, "problems": [f"id '{integ.id}' is already used by {out.items[integ.id].path}"]})
            continue
        out.items[integ.id] = Loaded(integ, source, str(path), overrides_builtin=source == "user" and integ.id in builtin_ids)


_lock = threading.Lock()
_cache: tuple[tuple, Registry] | None = None


def _signature() -> tuple:
    sig = []
    for folder in (BUILTIN_DIR, user_dir()):
        try:
            for p in sorted(folder.iterdir()):
                if p.suffix.lower() in SUFFIXES:
                    st = p.stat()
                    sig.append((str(p), st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append((str(folder), 0, 0))
    return tuple(sig)


def load_all(force: bool = False) -> Registry:
    """Every integration found, re-read only when a file changed."""
    global _cache
    sig = _signature()
    with _lock:
        if not force and _cache is not None and _cache[0] == sig:
            return _cache[1]
        reg = Registry()
        _read_dir(BUILTIN_DIR, "builtin", reg, set())
        builtin_ids = set(reg.items)
        _read_dir(user_dir(), "user", reg, builtin_ids)
        _cache = (sig, reg)
        return reg
