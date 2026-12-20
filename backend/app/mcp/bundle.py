"""Install an MCP extension bundle: .mcpb (formerly .dxt), the zip format Claude Desktop uses for one-click servers.

A bundle is a zip with manifest.json (https://github.com/modelcontextprotocol/mcpb, MANIFEST.md) and the server inside it.
We read the manifest, ask for the settings it declares (`user_config`), unpack the zip safely, and turn `server.mcp_config`
into a normal server entry. Nothing in the zip is run until the user turns the server on."""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from app.mcp.spec import NAME_RE, ServerSpec, clean_name

MAX_FILES = 20000
MAX_UNPACKED = 600 * 1024 * 1024
MAX_MANIFEST = 1024 * 1024
SUPPORTED_SERVER_TYPES = ("node", "python", "binary")
_PLATFORM = {"linux": "linux", "win32": "win32", "darwin": "darwin"}
_VAR = re.compile(r"\$\{([^}]+)\}")


class BundleError(Exception):
    def __init__(self, problems: list[str] | str):
        self.problems = [problems] if isinstance(problems, str) else list(problems)
        super().__init__("; ".join(self.problems))


def current_platform() -> str:
    return "win32" if sys.platform.startswith("win") else "darwin" if sys.platform == "darwin" else "linux"


def read_manifest(path: Path) -> dict[str, Any]:
    try:
        with zipfile.ZipFile(path) as z:
            try:
                info = z.getinfo("manifest.json")
            except KeyError:
                raise BundleError("this is not an MCP bundle: there is no manifest.json at the top of the zip") from None
            if info.file_size > MAX_MANIFEST:
                raise BundleError("manifest.json is unreasonably large")
            data = json.loads(z.read(info).decode("utf-8"))
    except zipfile.BadZipFile:
        raise BundleError("not a zip file (a .mcpb / .dxt bundle is a zip)") from None
    except json.JSONDecodeError as exc:
        raise BundleError(f"manifest.json is not valid JSON: {exc.msg} (line {exc.lineno})") from None
    if not isinstance(data, dict):
        raise BundleError("manifest.json must be a JSON object")
    return data


def describe(m: dict[str, Any]) -> dict[str, Any]:
    server = m.get("server") if isinstance(m.get("server"), dict) else {}
    cfg = m.get("user_config") if isinstance(m.get("user_config"), dict) else {}
    comp = m.get("compatibility") if isinstance(m.get("compatibility"), dict) else {}
    author = m.get("author")
    return {
        "name": m.get("name", ""),
        "title": m.get("display_name") or m.get("name", ""),
        "version": str(m.get("version", "")),
        "description": m.get("description", ""),
        "author": author.get("name", "") if isinstance(author, dict) else str(author or ""),
        "manifest_version": str(m.get("manifest_version") or m.get("dxt_version") or ""),
        "server_type": server.get("type", ""),
        "platforms": comp.get("platforms") or ["linux", "win32", "darwin"],
        "runtimes": comp.get("runtimes") or {},
        "tools": [t.get("name", "") for t in m.get("tools", []) if isinstance(t, dict)],
        "privacy_policies": m.get("privacy_policies") or [],
        "user_config": [
            {"key": k, "title": v.get("title") or k, "description": v.get("description", ""), "type": v.get("type", "string"),
             "required": bool(v.get("required", False)), "sensitive": bool(v.get("sensitive", False)), "default": v.get("default"),
             "multiple": bool(v.get("multiple", False)), "min": v.get("min"), "max": v.get("max")}
            for k, v in cfg.items() if isinstance(v, dict)
        ],
    }


def check_manifest(m: dict[str, Any]) -> list[str]:
    """Problems that stop the bundle from being used here (an empty list means it can be installed)."""
    out = []
    for f in ("name", "version", "description", "server"):
        if not m.get(f):
            out.append(f"manifest.json has no '{f}'")
    server = m.get("server")
    if isinstance(server, dict):
        t = server.get("type")
        cfgd = server.get("mcp_config")
        if t not in (*SUPPORTED_SERVER_TYPES, "uv"):
            out.append(f"server.type '{t}' is not one of node, python, binary")
        if t == "uv":
            out.append("server.type 'uv' is not supported here yet (it needs the host to install the dependencies)")
        if not isinstance(cfgd, dict) or not cfgd.get("command"):
            out.append("server.mcp_config.command is missing")
        elif t in SUPPORTED_SERVER_TYPES and not server.get("entry_point"):
            out.append("server.entry_point is missing")
    elif m.get("server"):
        out.append("'server' must be an object")
    platforms = (m.get("compatibility") or {}).get("platforms") if isinstance(m.get("compatibility"), dict) else None
    here = current_platform()
    if platforms and here not in platforms and isinstance(server, dict) and server.get("type") == "binary":
        out.append(f"this bundle's program is built for {', '.join(platforms)}, not {here}")
    return out


def warnings(m: dict[str, Any]) -> list[str]:
    out = []
    platforms = (m.get("compatibility") or {}).get("platforms") if isinstance(m.get("compatibility"), dict) else None
    here = current_platform()
    if platforms and here not in platforms and (m.get("server") or {}).get("type") != "binary":
        out.append(f"the author lists {', '.join(platforms)} but not {here}; it may still work, it has not been tested there")
    runtimes = (m.get("compatibility") or {}).get("runtimes") or {}
    for rt in ("node", "python"):
        if rt in runtimes and not shutil.which(rt if rt == "node" else "python3") and not shutil.which("python"):
            out.append(f"needs {rt} {runtimes[rt]} on your PATH, which was not found")
    for p in m.get("privacy_policies") or []:
        out.append(f"talks to an outside service; its privacy policy: {p}")
    return out


# ------------------------------------------------------------------------------------------------ settings -> values
def _home_vars() -> dict[str, str]:
    h = Path.home()
    return {"HOME": str(h), "DESKTOP": str(h / "Desktop"), "DOCUMENTS": str(h / "Documents"), "DOWNLOADS": str(h / "Downloads"),
            "pathSeparator": os.sep, "/": os.sep}


def _sub(text: str, variables: dict[str, str]) -> str:
    def one(m: re.Match[str]) -> str:
        k = m.group(1)
        if k not in variables:
            raise BundleError(f"the manifest uses '${{{k}}}', which is not a known variable")
        return variables[k]

    return _VAR.sub(one, text)


def resolve_user_config(m: dict[str, Any], given: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """-> (values, problems). Applies defaults, checks required, number ranges and types."""
    values: dict[str, Any] = {}
    problems: list[str] = []
    cfg = m.get("user_config") if isinstance(m.get("user_config"), dict) else {}
    hv = _home_vars()
    for key, d in cfg.items():
        if not isinstance(d, dict):
            continue
        title = d.get("title") or key
        v = given.get(key)
        if v in (None, "", []):
            v = d.get("default")
            if isinstance(v, str):
                v = _sub(v, hv)
        if v in (None, "", []):
            if d.get("required"):
                problems.append(f"'{title}' is required")
            continue
        typ = d.get("type", "string")
        if d.get("multiple"):
            v = v if isinstance(v, list) else [v]
        if typ == "number":
            try:
                num = float(v)
            except (TypeError, ValueError):
                problems.append(f"'{title}' must be a number")
                continue
            if d.get("min") is not None and num < d["min"] or d.get("max") is not None and num > d["max"]:
                problems.append(f"'{title}' must be between {d.get('min')} and {d.get('max')}")
                continue
            v = int(num) if num == int(num) else num
        elif typ == "boolean":
            v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
        elif typ in ("directory", "file"):
            items = v if isinstance(v, list) else [v]
            items = [os.path.expanduser(str(i)) for i in items]
            v = items if d.get("multiple") else items[0]
        values[key] = v
    for key in given:
        if key not in cfg:
            problems.append(f"'{key}' is not a setting of this bundle")
    return values, problems


def _text(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, list):
        return ",".join(str(i) for i in v)
    return str(v)


def build_command(m: dict[str, Any], folder: Path, values: dict[str, Any]) -> tuple[str, list[str], dict[str, str], list[str]]:
    """The command, args and env that start the server. Last item: the setting values that are sensitive (to hide)."""
    server = m["server"]
    mc = dict(server["mcp_config"])
    ov = (mc.get("platform_overrides") or {}).get(current_platform())
    if isinstance(ov, dict):
        mc.update({k: v for k, v in ov.items() if k in ("command", "args", "env")})
    variables = {**_home_vars(), "__dirname": str(folder)}
    for k, v in values.items():
        variables[f"user_config.{k}"] = _text(v)

    def single(s: str) -> list[str]:
        m1 = re.fullmatch(r"\$\{user_config\.([^}]+)\}", s)
        if m1 and isinstance(values.get(m1.group(1)), list):
            return [str(i) for i in values[m1.group(1)]]
        return [_sub(s, variables)]

    command = _sub(str(mc["command"]), variables)
    if server.get("type") == "binary" and current_platform() == "win32" and not command.lower().endswith(".exe"):
        command += ".exe"
    args = [a for raw in (mc.get("args") or []) for a in single(str(raw))]
    env: dict[str, str] = {}
    for k, v in (mc.get("env") or {}).items():
        try:
            env[str(k)] = _sub(str(v), variables)
        except BundleError:
            raise
    cfgdef = m.get("user_config") if isinstance(m.get("user_config"), dict) else {}
    secrets = [_text(values[k]) for k, d in cfgdef.items() if isinstance(d, dict) and d.get("sensitive") and k in values]
    return command, args, env, secrets


# ------------------------------------------------------------------------------------------------ unpacking
def _safe_extract(z: zipfile.ZipFile, dest: Path) -> None:
    infos = z.infolist()
    if len(infos) > MAX_FILES:
        raise BundleError(f"the bundle has {len(infos)} files (more than {MAX_FILES})")
    if sum(i.file_size for i in infos) > MAX_UNPACKED:
        raise BundleError("the bundle is larger than 600 MB once unpacked")
    root = dest.resolve()
    for i in infos:
        name = i.filename.replace("\\", "/")
        p = PurePosixPath(name)
        if p.is_absolute() or ".." in p.parts or re.match(r"^[A-Za-z]:", name):
            raise BundleError(f"unsafe path in the bundle: {i.filename!r}")
        mode = (i.external_attr >> 16) & 0xFFFF
        if stat.S_ISLNK(mode):
            raise BundleError(f"the bundle contains a symbolic link ({i.filename!r}); refused")
        target = (dest / name).resolve()
        if root != target and root not in target.parents:
            raise BundleError(f"unsafe path in the bundle: {i.filename!r}")
        if i.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with z.open(i) as src, open(target, "wb") as out:
            shutil.copyfileobj(src, out)
        if mode & 0o111:
            target.chmod(target.stat().st_mode | 0o111)


def inspect(path: Path) -> dict[str, Any]:
    """What the user is asked before installing: who, what, which settings, what it may need."""
    m = read_manifest(path)
    return {**describe(m), "problems": check_manifest(m), "warnings": warnings(m)}


def install(path: Path, root: Path, given: dict[str, Any]) -> tuple[ServerSpec, list[str]]:
    m = read_manifest(path)
    problems = check_manifest(m)
    if problems:
        raise BundleError(problems)
    name = clean_name(str(m["name"]))
    if not NAME_RE.match(name):
        raise BundleError(f"cannot use '{m['name']}' as a name")
    values, bad = resolve_user_config(m, given)
    if bad:
        raise BundleError(bad)
    root.mkdir(parents=True, exist_ok=True)
    final = root / name
    tmp = Path(tempfile.mkdtemp(prefix=f".{name}-", dir=root))
    try:
        with zipfile.ZipFile(path) as z:
            _safe_extract(z, tmp)
        server = m["server"]
        if server.get("type") in SUPPORTED_SERVER_TYPES and server.get("entry_point") and not (tmp / server["entry_point"]).exists():
            raise BundleError(f"server.entry_point '{server['entry_point']}' is not in the bundle")
        if server.get("type") == "binary" and server.get("entry_point"):
            ep = tmp / server["entry_point"]
            ep.chmod(ep.stat().st_mode | 0o111)
        if final.exists():
            shutil.rmtree(final)
        os.replace(tmp, final)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    command, args, env, secrets = build_command(m, final, values)
    spec = ServerSpec(
        name=name, transport="stdio", command=command, args=args, env=env, cwd=str(final), source="bundle", bundle=name,
        title=str(m.get("display_name") or m["name"]), description=str(m.get("description", "")), secrets=secrets,
    )
    return spec, warnings(m)


def remove(root: Path, name: str) -> None:
    if not NAME_RE.match(name):
        return
    target = (root / name).resolve()
    if root.resolve() in target.parents and target.is_dir():
        shutil.rmtree(target, ignore_errors=True)
