"""MCP: importing other assistants' configs, .mcpb bundles, permissions, and calling a real server over stdio."""
from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import pytest

from app.mcp import bundle, policy, registry, spec
from app.mcp.manager import manager
from tests.test_llm_providers import api, vendor  # noqa: F401  (fixtures)

DEMO = str(Path(__file__).parent / "fixtures" / "mcp_demo_server.py")


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("PACTEUS_MCP_DIR", str(tmp_path / "bundles"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    yield


@pytest.fixture()
async def _cleanup():
    yield
    await manager.close_all()


def _entry(**kw):
    return {"command": sys.executable, "args": [DEMO], **kw}


# ------------------------------------------------------------------------------------------------ importing config files
def test_claude_desktop_config_is_read_as_it_is():
    r = spec.parse_config_text(json.dumps({"mcpServers": {
        "Firefox Control": {"command": "node", "args": ["/x/dist/server.js"], "env": {"EXTENSION_SECRET": "s3cret", "EXTENSION_PORT": "8089"}},
        "filesystem": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]},
    }}))
    assert [s.name for s in r["servers"]] == ["firefox-control", "filesystem"] and not r["problems"]
    assert all(s.enabled is False for s in r["servers"]), "an import must never switch a server on"
    ff = r["servers"][0]
    assert ff.env["EXTENSION_SECRET"] == "s3cret" and "renamed" in r["notes"]["firefox-control"][0]


def test_other_editors_formats_are_understood():
    vs = spec.parse_config_text('{"servers": {"a": {"type": "stdio", "command": "uvx", "args": ["x"]}, "b": {"type": "http", "url": "https://h.example/mcp"}}}')
    assert [(s.name, s.transport) for s in vs["servers"]] == [("a", "stdio"), ("b", "http")]
    nested = spec.parse_config_text('{"mcp": {"servers": {"a": {"command": "node", "args": ["x.js"]}}}}')
    assert nested["servers"][0].command == "node"
    opencode = spec.parse_config_text('{"mcp": {"x": {"type": "local", "command": ["uvx", "foo", "--bar"], "environment": {"A": "1"}}}}')
    s = opencode["servers"][0]
    assert (s.command, s.args, s.env) == ("uvx", ["foo", "--bar"], {"A": "1"})
    bare = spec.parse_config_text('{"x": {"command": "node"}}')
    assert bare["servers"][0].name == "x"
    sse = spec.parse_config_text('{"mcpServers": {"s": {"type": "sse", "url": "https://h.example/sse"}}}')
    assert sse["servers"][0].transport == "sse"


def test_bad_input_is_explained_not_guessed():
    assert "not valid JSON" in spec.parse_config_text("{nope")["problems"][0]
    assert spec.parse_config_text("{}")["servers"] == []
    r = spec.parse_config_text('{"mcpServers": {"x": {"args": ["a"]}, "y": {"url": "ftp://nope"}}}')
    assert not r["servers"] and len(r["problems"]) == 2


def test_placeholders_only_another_editor_can_fill_are_flagged():
    r = spec.parse_config_text('{"servers": {"a": {"command": "npx", "env": {"KEY": "${input:api-key}"}}}}')
    assert "${input:api-key}" in r["notes"]["a"][0]


def test_secrets_are_never_in_the_masked_view():
    s = spec.ServerSpec(name="a", command="node", args=["--token", "TOPSECRET"], env={"API_KEY": "TOPSECRET", "PORT": "1"},
                        headers={"Authorization": "Bearer TOPSECRET"}, secrets=["TOPSECRET"])
    view = json.dumps(spec.masked(s))
    assert "TOPSECRET" not in view
    assert spec.masked(s)["secret_names"] == ["API_KEY", "Authorization"]


def test_env_references_resolve_from_the_environment():
    assert spec.resolve_env_refs("a-${FOO}-${env:BAR}-${MISSING}", {"FOO": "1", "BAR": "2"}) == "a-1-2-"


# ------------------------------------------------------------------------------------------------ permissions
def test_policy_defaults_follow_the_servers_hints_but_the_user_wins():
    p = policy.clean(None)
    assert policy.decide(p, "read", True) == "allow"
    assert policy.decide(p, "write", False) == "ask" and policy.decide(p, "unknown", None) == "ask"
    assert policy.decide({"default": "ask"}, "read", True) == "ask"
    assert policy.decide({"default": "allow"}, "write", False) == "allow"
    assert policy.decide({"default": "deny"}, "read", True) == "deny"
    assert policy.decide({"default": "auto", "tools": {"write": "deny", "read": "ask"}}, "write", False) == "deny"
    assert policy.clean({"default": "bogus", "tools": {"x": "maybe", "y": "allow"}}) == {"default": "auto", "tools": {"y": "allow"}}


# ------------------------------------------------------------------------------------------------ the API, with a real server
def _add(client, name="demo", **kw):
    r = client.post("/api/v1/mcp/servers", json={"name": name, "command": sys.executable, "args": [DEMO], **kw})
    assert r.status_code == 200, r.text
    return r.json()


def test_a_server_must_be_switched_on_before_anything_runs(api):  # noqa: F811
    _add(api)
    assert api.post("/api/v1/mcp/servers/demo/test").status_code == 409
    r = api.post("/api/v1/mcp/call", json={"server": "demo", "tool": "echo", "args": {"text": "x"}})
    assert r.status_code == 403 and "switched off" in r.json()["detail"]


async def test_tools_are_listed_and_called_with_the_permission_rules(api, _cleanup):  # noqa: F811
    _add(api, env={"DEMO_SECRET": "hunter2"})
    assert api.put("/api/v1/mcp/servers/demo", json={"enabled": True}).json()["enabled"] is True
    t = api.post("/api/v1/mcp/servers/demo/test").json()
    assert t["ok"], t
    decisions = {x["name"]: x["decision"] for x in t["tools"]}
    assert decisions["echo"] == "allow" and decisions["shout"] == "ask" and "slow" in decisions

    ok = api.post("/api/v1/mcp/call", json={"server": "demo", "tool": "echo", "args": {"text": "hi"}}).json()
    assert ok == {"ok": True, "text": "echo:hi", "is_error": False}

    ask = api.post("/api/v1/mcp/call", json={"server": "demo", "tool": "shout", "args": {"text": "hi"}})
    assert ask.status_code == 409 and ask.json()["detail"]["needs_confirmation"] is True
    yes = api.post("/api/v1/mcp/call", json={"server": "demo", "tool": "shout", "args": {"text": "hi"}, "confirmed": True}).json()
    assert yes["text"] == "HI"

    # the env var reached the server, and its value is never shown back
    assert api.post("/api/v1/mcp/call", json={"server": "demo", "tool": "secret_env"}).json()["text"] == "set"
    assert "hunter2" not in json.dumps(api.get("/api/v1/mcp").json())

    # the user can block one tool, or everything
    api.put("/api/v1/mcp/servers/demo", json={"policy": {"default": "auto", "tools": {"echo": "deny"}}})
    assert api.post("/api/v1/mcp/call", json={"server": "demo", "tool": "echo", "args": {"text": "x"}}).status_code == 403
    assert api.post("/api/v1/mcp/call", json={"server": "demo", "tool": "nope"}).status_code == 404


async def test_a_tool_that_fails_reports_it_and_the_server_stays_usable(api, _cleanup):  # noqa: F811
    _add(api)
    api.put("/api/v1/mcp/servers/demo", json={"enabled": True})
    r = api.post("/api/v1/mcp/call", json={"server": "demo", "tool": "boom"}).json()
    assert r["is_error"] is True and "boom" in r["text"]
    assert api.post("/api/v1/mcp/call", json={"server": "demo", "tool": "echo", "args": {"text": "again"}}).json()["text"] == "echo:again"


async def test_a_slow_tool_is_cut_off_at_the_timeout(api, _cleanup):  # noqa: F811
    _add(api)
    api.put("/api/v1/mcp/servers/demo", json={"enabled": True})
    r = api.post("/api/v1/mcp/call", json={"server": "demo", "tool": "slow", "args": {"seconds": 6}, "timeout": 1})
    assert r.status_code == 502 and "did not finish" in r.json()["detail"]


async def test_a_server_that_cannot_start_says_why(api, _cleanup):  # noqa: F811
    _add(api, args=[DEMO, "--crash"])
    api.put("/api/v1/mcp/servers/demo", json={"enabled": True})
    t = api.post("/api/v1/mcp/servers/demo/test").json()
    assert t["ok"] is False and "missing configuration" in t["error"]


def test_a_missing_program_is_a_readable_error(api):  # noqa: F811
    _add(api, name="ghost", command="definitely-not-installed-xyz", args=[])
    api.put("/api/v1/mcp/servers/ghost", json={"enabled": True})
    t = api.post("/api/v1/mcp/servers/ghost/test").json()
    assert t["ok"] is False and t["error"]


def test_import_preview_import_and_edit(api):  # noqa: F811
    text = json.dumps({"mcpServers": {"demo": _entry(env={"DEMO_SECRET": "x"}), "other": {"command": "node", "args": ["a.js"], "env": {"K": "${input:k}"}}}})
    pv = api.post("/api/v1/mcp/import/preview", json={"text": text}).json()
    assert [s["name"] for s in pv["servers"]] == ["demo", "other"] and pv["servers"][0]["env"] == {"DEMO_SECRET": True}
    done = api.post("/api/v1/mcp/import", json={"text": text, "names": ["demo", "other"]}).json()
    assert done["added"] == ["demo", "other"]
    again = api.post("/api/v1/mcp/import", json={"text": text}).json()
    assert again["added"] == [] and again["already_there"] == ["demo", "other"]
    # an entry that needs a value from the other editor cannot be switched on until it is fixed
    assert api.put("/api/v1/mcp/servers/other", json={"enabled": True}).status_code == 400
    ok = api.put("/api/v1/mcp/servers/other", json={"env": {"K": "real"}, "enabled": True})
    assert ok.status_code == 200 and ok.json()["env"] == {"K": True}
    # removing one env var, keeping the other
    api.put("/api/v1/mcp/servers/demo", json={"env": {"A": "1"}})
    after = api.put("/api/v1/mcp/servers/demo", json={"env": {"DEMO_SECRET": None}}).json()
    assert after["env"] == {"A": True}
    assert api.delete("/api/v1/mcp/servers/other").json() == {"removed": "other"}


def test_discover_lists_other_assistants_config_files_without_importing(api, tmp_path, monkeypatch):  # noqa: F811
    home = tmp_path / "home"
    (home / ".cursor").mkdir()
    (home / ".cursor" / "mcp.json").write_text(json.dumps({"mcpServers": {"fs": {"command": "npx", "args": ["x"]}}}))
    found = api.get("/api/v1/mcp/discover").json()["found"]
    assert any(f["id"] == "cursor" and f["servers"] == ["fs"] for f in found)
    assert api.get("/api/v1/mcp").json()["servers"] == []
    done = api.post("/api/v1/mcp/import", json={"source": "cursor"}).json()
    assert done["added"] == ["fs"]
    assert api.post("/api/v1/mcp/import", json={"source": "../../etc/passwd"}).status_code == 400


# ------------------------------------------------------------------------------------------------ bundles (.mcpb)
def _make_bundle(path: Path, *, manifest: dict | None = None, extra: dict[str, bytes] | None = None) -> Path:
    m = manifest or {
        "manifest_version": "0.3", "name": "demo-ext", "display_name": "Demo extension", "version": "1.2.3", "description": "A demo",
        "author": {"name": "Me"},
        "server": {"type": "python", "entry_point": "server/main.py",
                   "mcp_config": {"command": sys.executable, "args": ["${__dirname}/server/main.py", "${user_config.port}"],
                                  "env": {"DEMO_SECRET": "${user_config.secret}"}}},
        "user_config": {
            "secret": {"type": "string", "title": "Secret", "sensitive": True, "required": True},
            "port": {"type": "number", "title": "Port", "default": 8089, "min": 1024, "max": 65535},
        },
        "compatibility": {"platforms": ["darwin", "win32", "linux"], "runtimes": {"python": ">=3.10"}},
    }
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("manifest.json", json.dumps(m))
        z.write(DEMO, "server/main.py")
        for k, v in (extra or {}).items():
            z.writestr(k, v)
    return path


def test_bundle_manifest_is_described_before_installing(tmp_path):
    b = _make_bundle(tmp_path / "demo.mcpb")
    d = bundle.inspect(b)
    assert d["title"] == "Demo extension" and d["server_type"] == "python" and not d["problems"]
    assert [(c["key"], c["sensitive"], c["required"]) for c in d["user_config"]] == [("secret", True, True), ("port", False, False)]


async def test_a_bundle_installs_runs_and_hides_its_secret(api, tmp_path, _cleanup):  # noqa: F811
    b = _make_bundle(tmp_path / "demo.mcpb")
    miss = api.post("/api/v1/mcp/bundles/install", json={"path": str(b), "config": {}})
    assert miss.status_code == 400 and "'Secret' is required" in miss.json()["detail"]
    bad = api.post("/api/v1/mcp/bundles/install", json={"path": str(b), "config": {"secret": "x", "port": 80}})
    assert bad.status_code == 400 and "between 1024 and 65535" in bad.json()["detail"]
    r = api.post("/api/v1/mcp/bundles/install", json={"path": str(b), "config": {"secret": "TOPSECRET-VALUE"}})
    assert r.status_code == 200, r.text
    s = r.json()["server"]
    assert s["name"] == "demo-ext" and s["enabled"] is False and s["source"] == "bundle"
    assert "TOPSECRET-VALUE" not in json.dumps(api.get("/api/v1/mcp").json())
    assert any("8089" in a for a in s["args"]), "the default setting is applied"
    api.put("/api/v1/mcp/servers/demo-ext", json={"enabled": True})
    assert api.post("/api/v1/mcp/call", json={"server": "demo-ext", "tool": "secret_env"}).json()["text"] == "set"
    assert api.delete("/api/v1/mcp/servers/demo-ext").status_code == 200
    assert not (Path(api.get("/api/v1/mcp").json()["bundles_dir"]) / "demo-ext").exists()


def test_a_bundle_can_be_uploaded_as_the_request_body(api, tmp_path):  # noqa: F811
    b = _make_bundle(tmp_path / "demo.mcpb")
    pv = api.post("/api/v1/mcp/bundles/upload/inspect", content=b.read_bytes())
    assert pv.status_code == 200 and pv.json()["name"] == "demo-ext"
    r = api.post("/api/v1/mcp/bundles/upload/install", content=b.read_bytes(), headers={"x-bundle-config": json.dumps({"secret": "s"})})
    assert r.status_code == 200 and r.json()["server"]["name"] == "demo-ext"


def test_unsafe_zips_are_refused(tmp_path):
    for evil in ("../../escape.txt", "/abs/escape.txt", "C:/escape.txt"):
        b = _make_bundle(tmp_path / "evil.mcpb", extra={evil: b"x"})
        with pytest.raises(bundle.BundleError, match="unsafe path"):
            bundle.install(b, tmp_path / "root", {"secret": "x"})
        assert not (tmp_path / "escape.txt").exists() and not list((tmp_path / "root").glob("demo-ext"))
    link = tmp_path / "link.mcpb"
    with zipfile.ZipFile(link, "w") as z:
        z.writestr("manifest.json", json.dumps({"manifest_version": "0.3", "name": "l", "version": "1", "description": "d",
                                                "server": {"type": "node", "entry_point": "a.js", "mcp_config": {"command": "node", "args": ["a.js"]}}}))
        info = zipfile.ZipInfo("a.js")
        info.external_attr = (0o120777 << 16)
        z.writestr(info, "/etc/passwd")
    with pytest.raises(bundle.BundleError, match="symbolic link"):
        bundle.install(link, tmp_path / "root2", {})


def test_not_a_bundle_and_unsupported_ones_are_explained(tmp_path):
    (tmp_path / "x.mcpb").write_bytes(b"not a zip")
    with pytest.raises(bundle.BundleError, match="not a zip"):
        bundle.read_manifest(tmp_path / "x.mcpb")
    with zipfile.ZipFile(tmp_path / "y.mcpb", "w") as z:
        z.writestr("readme.txt", "hi")
    with pytest.raises(bundle.BundleError, match="no manifest.json"):
        bundle.read_manifest(tmp_path / "y.mcpb")
    uv = _make_bundle(tmp_path / "uv.mcpb", manifest={"manifest_version": "0.4", "name": "u", "version": "1", "description": "d",
                                                      "server": {"type": "uv", "entry_point": "s.py"}})
    assert any("uv" in p for p in bundle.inspect(uv)["problems"])
    binary = _make_bundle(tmp_path / "bin.mcpb", manifest={
        "manifest_version": "0.3", "name": "b", "version": "1", "description": "d", "compatibility": {"platforms": ["darwin"]},
        "server": {"type": "binary", "entry_point": "server/main.py", "mcp_config": {"command": "${__dirname}/server/main.py"}}})
    assert any("built for darwin" in p for p in bundle.inspect(binary)["problems"])


def test_manifest_variables_and_platform_overrides(tmp_path, monkeypatch):
    m = {"manifest_version": "0.3", "name": "v", "version": "1", "description": "d",
         "server": {"type": "node", "entry_point": "i.js", "mcp_config": {
             "command": "node", "args": ["${__dirname}/i.js", "${user_config.dirs}", "--home", "${HOME}"], "env": {"FLAG": "${user_config.on}"},
             "platform_overrides": {"linux": {"command": "node-linux"}, "darwin": {"command": "node-mac"}, "win32": {"command": "node-win"}}}},
         "user_config": {"dirs": {"type": "directory", "multiple": True, "title": "Folders"}, "on": {"type": "boolean", "default": True}}}
    vals, bad = bundle.resolve_user_config(m, {"dirs": ["/a", "/b"]})
    assert not bad
    cmd, args, env, secrets = bundle.build_command(m, tmp_path / "x", vals)
    assert cmd.startswith("node-") and args[1:3] == ["/a", "/b"] and args[0].endswith("/i.js") and env == {"FLAG": "true"} and secrets == []
    with pytest.raises(bundle.BundleError, match="not a known variable"):
        bundle.build_command({**m, "server": {**m["server"], "mcp_config": {"command": "${nope}"}}}, tmp_path, {})


# ------------------------------------------------------------------------------------------------ registry
def test_registry_entries_become_ways_to_run_a_server():
    s = {"name": "io.github.x/firefox-thing", "description": "d", "version": "0.2.8",
         "packages": [{"registryType": "npm", "identifier": "firefox-thing", "version": "0.2.8", "transport": {"type": "stdio"},
                       "packageArguments": [{"type": "positional", "value": "mcp"}], "environmentVariables": [{"name": "TOKEN"}]},
                      {"registryType": "pypi", "identifier": "firefox_thing", "version": "1.0", "transport": {"type": "stdio"}},
                      {"registryType": "npm", "identifier": "only-http", "version": "1", "transport": {"type": "streamable-http"}}],
         "remotes": [{"type": "streamable-http", "url": "https://x.example/mcp"}]}
    opts = registry.summarize(s)["options"]
    kinds = [(o["server"]["transport"], o["server"]["command"]) for o in opts]
    assert kinds == [("http", ""), ("stdio", "npx"), ("stdio", "uvx")]
    npx = opts[1]["server"]
    assert npx["args"] == ["-y", "firefox-thing@0.2.8", "mcp"] and npx["env"] == {"TOKEN": ""} and npx["enabled"] is False
