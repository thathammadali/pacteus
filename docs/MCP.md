# MCP: using the tools other assistants use

Pacteus can run **Model Context Protocol (MCP) servers**, the same small programs that give Claude Desktop, Claude Code, Cursor, VS Code
and Windsurf their abilities (browser tabs, files, GitHub, calendars…). Moving from one of those assistants to Pacteus means
**bringing your servers over**, not rebuilding them.

Everything is in **Settings → MCP tools**.

## What is supported

| You have | What Pacteus does |
|---|---|
| A server config from Claude Desktop (`claude_desktop_config.json`), Claude Code (`~/.claude.json`, `.mcp.json`), Cursor (`~/.cursor/mcp.json`), Windsurf, a VS Code `mcp.json`, OpenCode, or an Agent Plugin's `mcp.json` | Reads it. Pacteus lists the ones it finds on this computer, and you can also paste any config. Review, then add. |
| A `.mcpb` / `.dxt` extension file (what Claude Desktop installs with one click) | Reads the manifest, asks for its settings (folders, API keys), unpacks it and runs it. |
| A server in the official MCP Registry | Search in the app; "Add" builds the launch command (npm via `npx`, PyPI via `uvx`, Docker, or a remote URL). |
| A server that speaks stdio, Streamable HTTP or SSE | Runs. |

A server entry looks the same everywhere. For example, Firefox Control as Claude Desktop writes it:

```json
{"mcpServers": {"firefox-control": {
  "command": "node",
  "args": ["/path/to/browser-control-mcp/mcp-server/dist/server.js"],
  "env": {"EXTENSION_SECRET": "…", "EXTENSION_PORT": "8089"}
}}}
```

Paste that and it works here unchanged.

### What gets converted

* VS Code's `servers` key and OpenCode's `mcp` block are read as well as `mcpServers`.
* `${VAR}` and `${env:VAR}` are filled from the environment.
* `${input:…}` and `${workspaceFolder}` can only be filled by the editor they came from. Pacteus flags them, and the server cannot be
  turned on until you replace them.
* A name like `Firefox Control` becomes `firefox-control` (and the change is shown).

## Consent and safety

An MCP server is a program that runs **as you** and can do whatever you can. So:

* **Nothing is switched on by importing or installing.** Every server starts **Off**. Turning it **On** shows the exact command it
  will run, and you confirm. That click is the consent.
* **Secrets are write-only.** Environment values and headers (API keys, the Firefox Control secret) are never sent back to the
  screen, only whether they are set. They are also masked in logs, audit entries and the command shown.
* **Each server has a policy**: *read-only tools run, others ask* (the default), *ask for everything*, *run everything*, or *block
  everything*. You can set any single tool to *always allow*, *ask* or *block*.
* The *read-only* label comes from the server describing itself. It is a hint that decides how often Pacteus asks. It is **not** a
  security boundary: a malicious server can lie. Only turn on servers you trust.
* An action that needs asking is shown to you in the screen assistant (and the call is refused until you say yes).
* Pacteus only reads a bundle's files after checking them: no `..` paths, no absolute paths, no symlinks, size limits, and an
  atomic unpack.
* Servers stop when Pacteus stops, and idle ones stop after ten minutes.

## Is it linked?

Each switched-on server shows whether it is really linked: **● Linked · N tools · Last used: tool, time**, or **● Not linked**
with the reason (the program could not start, or it did not answer). Opening *Settings → MCP tools* checks every switched-on
server (it starts each one and asks for its tools; no tool is run), and **Check connections** does it again.

In the chat, the tools used are listed under the reply ("Tools used: firefox-devtools-mcp/navigate_page"); the screen
assistant says it in its bubble ("Used firefox-devtools-mcp · navigate_page").

> *firefox-devtools-mcp* drives Firefox through its remote protocol. If it shows *Not linked*, the reason under it usually says
> what is missing (Node.js, or Firefox not found).

## Setting up Firefox Control (the connector from Claude Desktop)

[Firefox Control](https://github.com/eyalzh/browser-control-mcp) (MIT) lets an assistant list and close tabs, open pages, read page
text and read your browsing history. It has two parts: a server and a Firefox add-on, and they share a secret.

1. In Firefox, install the **Browser Control** add-on from addons.mozilla.org. Open its settings and copy the **secret** and the
   **port**.
2. Get the server: clone the repository and build it (`npm install && npm run build` in `mcp-server`), or use the packaged
   server if you already have it from Claude Desktop.
3. In Pacteus, **Settings → MCP tools**:
   * paste your Claude Desktop config (or add the server by hand), naming it `firefox-control`;
   * set `EXTENSION_SECRET` and `EXTENSION_PORT` in the server's *Details* (they are saved write-only);
   * switch it **On** and press **Start and list tools**. You should see tools such as `get-list-of-open-tabs`.
4. In the screen assistant, say "list my tabs" or "search my history for invoices". The built-in Firefox integration uses this server
   for those requests, and uses shortcuts for everything else.

> The server only talks to the add-on over `localhost`, and only with the shared secret.

## How the assistants use MCP

**Every switched-on server is available to both assistants**, with no integration file needed:

* **Chat and voice**: each turn the assistant is told which servers are on (one line each). It calls `find_tools` to search
  their tools by what it needs, then `use_tool`. A tool that asks first becomes a card in the chat; it runs when you approve.
  Under the reply, "Tools used: server/tool" shows what was used.
* **Screen assistant**: before it plans, the tools that best match the request are put in front of the model with their
  arguments, so it checks them before anything else. In order of preference it uses: a matching MCP tool, the app's own
  shortcuts (integration), a short checked script, and only then the screen. What it used is shown in the assistant's bubble
  ("Used firefox-devtools-mcp · navigate_page"). A tool that asks first is confirmed on the desktop.

Tool lists are remembered between restarts. A server that was switched on but never started is started the first time a
plan needs it (switching it on was the consent).

Integration files can still name MCP tools for specific actions (useful for fast, no-model phrase matching):

An integration action gets MCP abilities with three fields (see [INTEGRATIONS.md](INTEGRATIONS.md#actions)):

```yaml
actions:
  list_open_tabs:
    title: List the open tabs
    phrases: [list my tabs, what tabs are open]
    mcp:
      - {server: [firefox-control, browser-control, firefox], tool: get-list-of-open-tabs}
    report: true            # say / show what the tool returned
    tip: "Click the small v at the right end of the tab strip."
```

* `mcp`: calls to make, in order. `server` is a **list of names** the server may have in Settings, because different people name
  the same server differently. `args` may use `{param}`.
* `steps` may be left out when `mcp` is present. Then the action exists **only** when a server is available, and otherwise Pacteus
  looks at the screen instead.
* `prefer_mcp: true` uses the server even if `steps` could also do it.
* `report: true` makes Pacteus tell the person what the tool returned.

## Switching from Claude Desktop, step by step

1. Open **Settings → MCP tools**. Servers found in your other assistants appear under *Found on this computer* (if Claude Desktop is
   not installed on this machine, paste its config instead).
2. **Review**, then **Add (switched off)**.
3. Open *Details* of each one: fill any settings it needs, choose what may run, then turn it **On**.
4. For extensions you installed in Claude Desktop from the directory, download the `.mcpb` file (or use the project's
   instructions) and use **Install an extension file**.

## Honest limits

* Not every Claude Desktop extension works here. Many list only macOS and Windows. Pacteus warns for Node and Python
  bundles (they often run fine on Linux) and refuses native binaries built for another system. The newer `uv` bundle type is not
  supported yet.
* Remote servers that need a browser sign-in (OAuth) are not supported yet. Servers that take a fixed token in a header are.
* Tools are found by matching words of the request against tool names and descriptions. A server whose tools are described
  poorly may be missed; `find_tools` lets the assistant search again with other words.
* Registry search needs internet access to `registry.modelcontextprotocol.io`.
* Tool *annotations* (read-only, destructive) are hints, as above.

## For developers

* Code: `backend/app/mcp/` (`spec` config parsing, `bundle` .mcpb, `manager` connections, `policy`, `registry`, `store`).
* API: `/api/v1/mcp/…` (list, discover, import, servers, test, call, bundles, registry). Calls to `/call` refuse a disabled
  server, refuse a blocked tool, and answer `409 needs_confirmation` until the caller repeats with `confirmed: true`.
* Settings live in `llm_config.config["mcp"]`. Unpacked bundles live in `~/.local/share/pacteus/mcp-bundles` (change with
  `PACTEUS_MCP_DIR`).
* Tests: `backend/tests/test_mcp.py` runs a real MCP server (`tests/fixtures/mcp_demo_server.py`) as a subprocess.
* The Python SDK is `mcp` 2.x (`from mcp.server.mcpserver import MCPServer` on the server side).
