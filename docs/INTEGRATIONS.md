# App integrations

An **integration** tells the screen assistant how to do things in one app **without looking at the screen**: which shortcut opens
a new tab, which command starts the app, what to type where. Where an app has an integration, Pacteus uses it first, which is
faster and more exact than finding buttons in a screenshot. It still looks at the screen for every other app, and for the parts
of a task inside a supported app that need eyes (such as "find the panda in the picture").

An integration is one small YAML (or JSON) file. This page is the complete format. **It is written so that an AI assistant that
has only this page can produce a file that loads**: see [Asking an AI to write one](#asking-an-ai-to-write-one).

Built in: **Firefox** (`backend/app/screen/integrations/builtin/firefox.yaml`).

- [How it is used](#how-it-is-used)
- [The format](#the-format)
- [Rules and limits](#rules-and-limits)
- [Trust](#trust)
- [A complete example](#a-complete-example)
- [Asking an AI to write one](#asking-an-ai-to-write-one)
- [Installing, checking and debugging](#installing-checking-and-debugging)
- [Other assistants' tools (MCP)](#other-assistants-tools-mcp)

## How it is used

For each request the assistant:

1. Finds the app in front (or an app named in the request that has a `launch:` command).
2. **Phrase match, no model.** Your request is compared with each action's `phrases`. "Open youtube.com, then new tab" becomes two
   actions. This costs nothing and takes milliseconds.
3. **Text model mapping.** If phrases did not cover it and the request mentions the app's actions, one call to the text model maps
   the request onto the actions (it only picks action ids and fills the parameters; it cannot invent new ones).
4. **Eyes.** Anything left over ("click the second result") is done by the vision loop, which is given the integration's
   `vision.notes` and `vision.tasks` so that it knows where the app's controls are.

After an action the result is checked (`expect`). If the check fails, or a shortcut did not go to the app, Pacteus falls back to
looking at the screen for that step. That counts as a retry, shown as "Retrying (1/10)".

In "show me / teach me" mode no action runs: the action's `tip` is shown instead ("Press Ctrl+T to open a new tab.").

## The format

A file has these top-level keys. `schema`, `id`, `name`, `match` are required; everything else is optional.

| Key | Type | Meaning |
|---|---|---|
| `schema` | `1` | Format version. Always `1`. |
| `id` | string | `a-z`, `0-9`, `-`, `_`; 2–40 characters. A user file with the same id as a built-in one replaces it. |
| `name` | string | Shown in Settings (≤ 60 characters). |
| `description` | string | One sentence (≤ 300). Shown in Settings and given to the planning model. |
| `version` | string or number | Your own version number. |
| `author` | string | |
| `platforms` | list of `linux`, `windows`, `macos` | Systems the shortcuts are right for. Default: all three. |
| `match` | object | How to recognise the app (below). |
| `launch` | object | How to start the app (below). |
| `actions` | map | The things Pacteus can do (below). Up to 60. |
| `vision` | object | Layout notes for the screen-reading model (below). |

### `match`

```yaml
match:
  apps: [firefox, navigator]       # required. Lower-case, ≥ 3 characters. Matched as a PART of the app name
                                   # that the system reports (process name or window class).
  windows: ["mozilla firefox"]     # optional. Part of the window title.
```

The app counts as "in front" when any entry matches. Use names the system really reports (on Linux X11 the window class of
Firefox is `Navigator`, so both are listed).

### `launch`

```yaml
launch:
  command: [firefox]               # argv, no shell. A bare program name found on PATH (no "/").
  wait_for_window: Mozilla Firefox # wait until a window title contains this
  timeout: 12000                   # ms, 500–30000
```

Used when the request names the app and it is not in front. Programs need [trust](#trust).

### `actions`

A map from an **action id** (`a-z`, `0-9`, `_`) to:

| Key | Type | Meaning |
|---|---|---|
| `title` | string (3–80) | What it does, as a short instruction. May use `{param}`. Shown to the user; if Pacteus has to look at the screen instead, this is the goal it is given. |
| `description` | string (≤ 300) | When to use it. This is what the planning model reads, so be clear. |
| `say` | string | What Pacteus says while doing it. Default: the title. |
| `params` | map | Values the action needs (below). |
| `phrases` | list (≤ 20) | Ways a person asks for exactly this. `{param}` marks where a value goes. Matched **without a model**, so keep them unambiguous. |
| `steps` | list (0–20) | What to do, in order (below). May be left out only when `mcp` is given. |
| `mcp` | list (≤ 6) | Tool calls to an MCP server instead of keys (below). |
| `prefer_mcp` | bool | Use the MCP server even when `steps` could do it. Default: shortcuts first. |
| `report` | bool | Tell the person what the tool returned (for actions that read something). |
| `expect` | object | How to tell it worked (below). |
| `needs_focus` | bool (default `true`) | The app's window must be in front. Set `false` for commands that work from anywhere. |
| `sensitive` | bool | Ask first even in Automatic mode: it closes, sends, deletes or cannot be undone. |
| `tip` | string | What to say to a person who only wants to be shown. |

#### `params`

```yaml
params:
  url: {type: url, description: "Web address, e.g. youtube.com"}
  count: {type: number, required: false, default: "1"}
  engine: {type: choice, choices: [google, duckduckgo], default: duckduckgo}
```

Types: `text` (any short text), `url` (https is added when missing; only `http`, `https` and `about:` are accepted), `number`,
`choice` (must be one of `choices`). `required` defaults to `true`. Every parameter must be used in `steps` or `phrases`, and
every `{placeholder}` must be declared.

#### `steps`

Each step is a map with **exactly one** of:

| Step | Example | Does |
|---|---|---|
| `key` | `key: ctrl+t` | Press a key or shortcut. Per platform: `key: {default: ctrl+t, macos: meta+t}`. |
| `type` | `type: "{url}"` | Type this text (≤ 500 characters). May use `{param}`. |
| `scroll` | `scroll: down` | Scroll `up` or `down`. |
| `wait` | `wait: 400` | Pause, in ms (50–15000), e.g. for a page to load. |
| `wait_for_window` | `wait_for_window: Open` (+ optional `timeout: 5000`) | Wait until the window title contains this. |
| `exec` | `exec: [firefox, --new-window, "{url}"]` | Run a program. argv list, no shell; the first item is a bare program name. Needs [trust](#trust). |
| `launch` | `launch: true` | Start the app with the integration's `launch.command`. Needs a top-level `launch:`. |

Allowed keys: letters, digits, `f1`–`f12`, `enter`, `tab`, `escape`, `space`, `backspace`, `delete`, `up`, `down`, `left`, `right`,
`home`, `end`, `pageup`, `pagedown`, optionally with `ctrl+` and `shift+` in front (`ctrl+shift+t`). `alt+` is only allowed for
`alt+left`, `alt+right`, `alt+home`, `alt+tab`, `alt+f4` and `alt+1`…`alt+9`. `ctrl+alt+…` is never allowed.
**Quote single letters that YAML turns into booleans**: `key: "y"`, `key: "n"` (a bare `n` is read as false).

#### `expect`

Optional checks, without a model. Any one that passes counts as success.

```yaml
expect: {window_changes: true}        # the window title is different afterwards
expect: {screen_changes: true}        # the picture is different afterwards
expect: {window_contains: "Settings"} # the window title contains this
```

Leave it out when nothing is reliably observable (for example `scroll`); an action that cannot be checked is trusted. If a check
fails, Pacteus falls back to looking at the screen and counts a retry.

#### `mcp`

For things no shortcut can do (reading the open tabs, the history), an action can call a tool of an **MCP server**, the same
servers Claude Desktop uses (see [MCP.md](MCP.md)):

```yaml
mcp:
  - {server: [firefox-control, browser-control], tool: get-recent-browser-history, args: {searchQuery: "{query}"}}
```

* `server`: one name or a list of names the server may have in Settings → MCP (lower-case, `a-z 0-9 - _`). List the likely ones.
* `tool`: the tool's name exactly as the server lists it. `args`: values may use `{param}`.
* An action with `mcp` and no `steps` exists only while a matching server is set up and switched on. Otherwise Pacteus looks at
  the screen. With both, shortcuts win unless `prefer_mcp: true`.
* The server's policy still applies: a tool that asks, asks. Add `sensitive: true` for tools that change things.

### `vision`

```yaml
vision:
  notes: >
    Where things are, top to bottom, and what they look like. "A small + button sits right after the last tab."
  tasks:
    - when: open a new tab by clicking
      hint: The new-tab button is a small "+" at the right end of the tab strip, never in the middle of the screen.
```

Given to the screen-reading model whenever this app is in front. This is where actions go that **cannot be a shortcut**: say where
a control is and what it looks like (shape, label, position relative to something that is easy to find). Keep each hint to one
or two sentences.

## Rules and limits

- One file = one app. File names end in `.yaml`, `.yml` or `.json`. Names starting with `_` or `.` are ignored.
- Unknown keys are **errors** (typos are caught instead of silently ignored).
- A file with any problem is skipped as a whole and the problems are listed in Settings → Screen assistant and by
  `check-integration.sh`. It is never half-used.
- Pacteus never types into password or secret fields, never presses payment buttons, and never types or clicks inside a terminal,
  whatever an integration says.
- Prefer actions that are idempotent and reversible. Mark anything that closes, sends, deletes, installs or pays as `sensitive: true`.
- Do not put secrets in a file.

## Trust

- **Built-in** integrations (shipped in the app) may run programs (`exec`, `launch`).
- **Your own** files (in `~/.config/pacteus/integrations/`, or the folder in `PACTEUS_INTEGRATIONS_DIR`) may press keys and type
  text, but may **not** run programs until you switch on *Settings → Screen assistant → Let integrations I added myself start
  programs*. Without it, an action that would run a program is not used: Pacteus says so and looks at the screen for that part instead.
- Programs are always started from an argument list, never through a shell, so `{url}` cannot inject a command.

## A complete example

`~/.config/pacteus/integrations/vlc.yaml`:

```yaml
schema: 1
id: vlc
name: VLC media player
description: Playback, volume and fullscreen in VLC with its keyboard shortcuts.
version: 1
author: me
platforms: [linux, windows]
match:
  apps: [vlc]
  windows: ["vlc media player"]
actions:
  play_pause:
    title: Play or pause
    phrases: [play, pause, resume, pause the video, play the video]
    steps: [{key: space}]
    tip: "Press Space."
  louder:
    title: Turn the volume up
    phrases: [volume up, louder, turn it up]
    steps: [{key: ctrl+up}, {key: ctrl+up}]
    tip: "Press Ctrl+Up."
  fullscreen:
    title: Toggle fullscreen
    phrases: [fullscreen, full screen, exit fullscreen]
    steps: [{key: f}]
    tip: "Press F."
  jump_forward:
    title: Skip forward a little
    phrases: [skip forward, jump ahead, go forward ten seconds]
    steps: [{key: shift+right}]
    tip: "Press Shift+Right to skip about ten seconds."
vision:
  notes: >
    The video fills the middle. A control bar along the bottom has a round play button at the far left and a volume
    slider at the far right; the long thin seek bar sits directly above them.
  tasks:
    - when: jump to a point in the video
      hint: Click a point on the long thin seek bar directly above the play button.
```

A ready-to-copy template with comments is in `backend/app/screen/integrations/builtin/_template.yaml`.

## Asking an AI to write one

Give any AI assistant **this page** and the following request. It needs no other context.

> Using the format in INTEGRATIONS.md, write a Pacteus app integration for **\<app name\>** on **\<Linux / Windows / macOS\>**.
> Cover the 15–25 things a person most often asks for. For each action give `title`, `description`, 4–8 natural `phrases`, `steps`
> with real keyboard shortcuts that exist in that app (do not invent shortcuts; leave an action out if you are not sure it exists),
> a `tip`, and `expect` only when it can be observed. Mark anything that closes, deletes, sends or pays as `sensitive: true`. Write
> the `vision` section describing where the main controls are. Use only the allowed keys. Output one YAML file and nothing else.
> Then I will run `bash tools/check-integration.sh file.yaml` and send you any problems to fix.

Why this works: the file is validated by a strict schema, so a wrong key, a missing parameter or a forbidden shortcut is reported
with its exact location, and the AI can correct itself from the message.

The machine-readable schema is `backend/app/screen/integrations/SCHEMA.json` (also served at `GET /api/v1/screen/integrations/schema`).
Regenerate it after changing the format: `cd backend && python -m app.screen.integrations.schema > app/screen/integrations/SCHEMA.json`.

## Installing, checking and debugging

```bash
bash tools/check-integration.sh path/to/vlc.yaml     # validate without installing; lists every problem
cp path/to/vlc.yaml ~/.config/pacteus/integrations/   # install (the folder is created on first run)
```

Changes are picked up automatically (the folder is re-read when a file changes). *Settings → Screen assistant → App integrations*
lists what loaded, lets you switch each integration off, and lists files that were skipped with the reason.

- *Nothing happens when I ask*: check that the app name in `match.apps` is what the system reports (it is the process name or
  window class, e.g. `xprop WM_CLASS` on X11 and `ActivityWatch` → Window watcher shows the same names). The app also has to be
  in front, or have a `launch:` section.
- *It presses the wrong key*: the shortcut differs by app version or keyboard layout. Fix the `key` and bump `version`.
- *It looked at the screen instead*: the `expect` check failed, or an action needing a program was skipped because your file is not
  trusted (see [Trust](#trust)).

## Other assistants' tools (MCP)

Integrations are Pacteus's own, small format for shortcuts. They are not the only way to give Pacteus abilities in an app: if a
**Model Context Protocol (MCP) server** exists for it (for example Firefox Control or Mozilla's Firefox DevTools MCP), Pacteus can
use that server's tools too. See [MCP.md](MCP.md) for how servers from Claude Desktop, Claude Code, Cursor or VS Code are brought over.
