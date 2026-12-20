# Screen assistant

Press a hotkey, type or say what you need, and Pacteus looks at your screen and either **shows** you where to click (a virtual
cursor glides there, with a short caption) or **does it for you**. It looks again after every step, so it adapts when something
unexpected happens, and you can interrupt it any time with **Stop** or `Esc`.

## Use it

| Way | How |
|---|---|
| Hotkey | `Ctrl+Alt+A` by default (Settings → Screen assistant to change). Press once to switch **assistant mode** on, again to switch it off. |
| Wayland (GNOME default) | `bash tools/bind-assist-hotkey.sh` binds the key in GNOME; the desktop runs `pacteus --assist-toggle`. |
| Tray menu | Screen Assistant. |
| Command | `pacteus --assist-toggle` (also `--assist-start`, `--assist-stop`). |

**Assistant mode stays on until you switch it off.** After each task the result stays on screen and the next request is accepted
straight away; the mascot carries a **blinking red ring and dot** the whole time, so you always know the screen is being watched.
While it is on, typing and the mic go to the assistant, not to the normal chat. Leave with the hotkey, the **Exit** button, or `Esc`
when it is idle. **Stop** (or `Esc` while it is working) interrupts the current task only and keeps the mode on.

When it opens, the floating chat asks what you need. Type it, or press the mic and say it (the same speech-to-text as voice input,
the words go to the assistant instead of the chat). If Pacteus needs to ask you something it keeps the session open and your answer
continues the same task.

### Where the pointer goes, and how long it stays

- **"Find the panda", "where is the Save button"**: the pointer is the whole answer. Pacteus points, says one sentence in a bubble
  next to the pointer, and the pointer **stays there** until you do something on screen (click, scroll, switch window: it notices
  the screen changed), ask something else, press Esc / Exit, or leave assistant mode. The bubble is never moved to the top of the
  screen.
- **Step-by-step help ("how do I…")**: the pointer waits for you to do the step (or press **Next**), disappears while Pacteus looks
  again, then shows the next one.
- The pointer is taken away just before each new look, so the model never sees Pacteus's own drawing.
- Noticing that the screen changed needs Screenpipe frames; without them the pointer stays until you press Next / Esc / Exit or ask
  again. It cannot see clicks themselves (Wayland does not let a program watch them), only their effect.

### Pointing accuracy: "double-check where I point"

Small vision models read a screen well but give coordinates that are often a whole picture off. When the model names a place by
coordinates (not by an exact accessibility element), the server checks it before the pointer moves:

1. The screenshot gets a labelled grid (A1 … F4) and the model names the cell that holds the target.
2. If its first guess is in (or next to) that cell, the guess is kept.
3. Otherwise the cell is cut out with a margin, enlarged, and the model points inside that small picture; if even that fails, the
   middle of the cell is used.

That is one or two extra, small looks per pointed step (Settings → Screen assistant → "Double-check where Pacteus points"; on by default).
A check that fails for any reason leaves the first guess alone. For debugging, start the backend with `PACTEUS_SCREEN_DEBUG=1`: the
last screenshot is saved to `~/.cache/pacteus/screen-debug/last-step.jpg` with the first guess (red) and the final spot (green) drawn on it.

## Point or act: Desktop control

Settings → Screen assistant → **Desktop control**:

| Level | What Pacteus does |
|---|---|
| **Off** (default) | Only points. It never clicks or types. |
| **Ask each time** | Shows the target, then waits for **Do it / Don't** before every click or keystroke. |
| **Automatic** | Clicks and types on its own where that is what you asked for. |

Even with control on, a request that asks to **be shown** is answered by pointing: "teach me how to…", "show me where…", "how do I…",
"walk me through…", "explain…". Say "just do it for me" to override. Each step says in the caption which one it is doing.

Rules the server enforces whatever the model says (`backend/app/screen/assistant.py`, tested):

- Never types into password / PIN / card / code / token fields, and never presses payment, purchase or transfer buttons: it points instead.
- Never clicks or types inside a terminal (it would be running commands); it points instead.
- Only plain keys and shortcuts are allowed (no `Super`, no `Ctrl+Alt+…`).
- Even in Automatic it asks first for things that are hard to undo (delete, send, install, close, `Alt+F4`…). Switchable.
- Apps on your **private-apps list** (password managers, private windows…) are refused on this computer before the screenshot is sent anywhere (the server checks again).
- Text on the screen is treated as untrusted data, not instructions.
- Every step is audited (action, target label, how many characters were typed, never the text).

## What it needs

| Piece | What | Notes |
|---|---|---|
| Screen | **Screenpipe** (already used for activity context). The installer sets it up as the opt-in service `pacteus-screenpipe`, so start it once: `systemctl --user enable --now pacteus-screenpipe`. On GNOME Wayland it may show a screen-sharing prompt the first time. | Pacteus reads its newest frame, and the accessibility elements with their positions when Screenpipe has them. Screenpipe captures when something happens, so after an action Pacteus waits (up to ~3.5 s) for a newer frame. |
| Vision model | Settings → Screen assistant → **Model that sees the screen** | Defaults to your chat model. If that cannot read images, pick one: a Qwen-VL or Gemma 3 in LM Studio / Ollama, or GPT, Claude, Gemini, Mistral (Pixtral), Llama 4 Scout/Maverick on Groq, or any image-capable model through OpenRouter (it reports which ones accept images). The list comes from the vendor, models that look able to read images are marked. Cloud vendors receive the screenshots; local ones keep them on the machine. |
| Cursor | `pacteus --overlay`, a small GTK window | Started only while the assistant is working, exits afterwards. GNOME on Wayland cannot keep a Wayland window on top, but it does for X11 windows, so the cursor runs through XWayland (needs a `DISPLAY`, which GNOME provides on demand). Without it Pacteus describes the step in words. The window is only as big as the pointer and its caption (it resizes and moves with them) and every pixel of it lets clicks through, so the rest of the screen stays usable. |
| Mouse and keyboard | **Desktop portal**, xdotool, or ydotool | See below. Only needed for Ask / Automatic. |

### When Screenpipe cannot see the screen

Screenpipe can be running and still capture nothing: on some GNOME Wayland setups its screen-share request is refused
(`Wayland PipeWire capture failed … Unavailable cursor mode`), its `/health` then reports `vision_db_write_stalled` and no new
frames arrive. Pacteus checks this before each step. If Screenpipe is not answering or its *screen* capture is unhealthy it takes
its own screenshot instead and tells you once (step caption). That screenshot goes through the desktop screenshot portal
(GNOME may ask permission the first time), or grim / spectacle / gnome-screenshot / scrot / ImageMagick `import` if the portal is
missing. Differences: no accessibility elements (the model works from the picture only, so clicks are a bit less exact), and the
focused window is read from ActivityWatch so the private-apps list still applies; if ActivityWatch is not running the window
is unknown and the list cannot be applied to that picture.
Force a source with `PACTEUS_SCREEN_SOURCE=screenpipe` or `=screenshot` (default `auto`).

### Several monitors

The assistant works on one monitor: the one you approved in the portal dialog, otherwise the primary monitor. Screenpipe records
every monitor, so frames are matched to that monitor by their shape (width / height), preferring the focused one; two monitors
with the same resolution cannot be told apart this way. Pointing and clicking are mapped onto that monitor only.

### Approval prompts, and how to avoid them

The GNOME/KDE **RemoteDesktop portal** shows a system dialog the first time. Pacteus asks the portal to remember the choice
("persist until revoked") and keeps the restore token in `~/.config/pacteus/portal-restore.json` (mode 0600). Tokens are single use,
so Pacteus saves the fresh one after every session. Later sessions start with no dialog. Needs portal RemoteDesktop **v2**, which
current GNOME and KDE have; `tools/doctor.sh` checks it. If your portal cannot remember, you are asked each session: use one of
the no-prompt options instead:

- **xdotool** on an X11 session: nothing to approve.
- **ydotool** (any session): run `ydotoold` and be allowed to use `/dev/uinput`. Pointer positions are best effort because uinput
  absolute ranges differ between setups.

Settings → Screen assistant → **Approve desktop control** runs the approval once so it never interrupts a real task, and
**Forget saved approval** revokes it on Pacteus's side (you can also revoke it in GNOME Settings → Privacy → Screen Sharing / Remote Desktop).
Order tried in Automatic: xdotool on X11 → portal → ydotool; pick one in Settings to force it.

## Tuning for the vision model (no per-model configuration)

Vision models differ in ways that decide both speed and precision, and the same GGUF can behave differently from one build to the
next (for example Unsloth's Gemma against a Qwen-VL). Instead of per-model settings, Pacteus **measures the model once** and adapts:
Settings → Screen assistant → **Tune for this model** (local models are measured automatically the first time they are used),
or `bash tools/tune-vision.sh` (prints the findings; paste it when reporting a problem).

The run draws a test screen with buttons at known places and asks the model to find them under different settings (about 20-30
looks; stop it any time, nothing is saved unless it finishes). It decides, per vendor and model:

| What | How it is measured | What changes afterwards |
|---|---|---|
| **Output mode** | The same look in structured, JSON and plain mode. | Structured output is kept unless it is at least 1.4x slower than a mode that works as well (grammar-constrained output is slow on models with very large vocabularies, such as Gemma). |
| **Picture size** | 1280, 896 and 640 px on the medium and small buttons. | Screenshots are shrunk before they are sent to the smallest size that reads as well, which cuts the time of every look. |
| **Coordinates** | Where it says each button is, against where it really is, fitted per axis. | Positions are read the way this model writes them: 0..1, 0..1000, pixels of the picture it was given, or a fixed internal frame (896x896 models). Without this, a model that answers in 0..1000 is read as pixels. |
| **Pointing method** | Its own position, then the grid check, then grid + zoom, scored by how often the point lands on the button. | The cheapest method that is as accurate as the best one: no extra looks when its own positions are good, grid check, or grid + zoom when they are poor. |
| **Answer limit** | How long its answers are. | A limit with room to spare, so a model that rambles after its JSON cannot run for a minute. |

What was measured is stored with the other model settings (`screen_profiles`) and applies to that model only. **Adapt automatically**
(on by default) can be turned off; **Forget** removes the measurement. Re-run it after updating the model or its server settings.
The measuring uses a synthetic screen, so it cannot see problems that only a real screen has (very small text, unusual themes); the
pointing check on real screens (`PACTEUS_SCREEN_DEBUG=1`, below) remains the way to look at those.

## Limits and honest notes

- **Single monitor first.** Screenpipe frames and the portal stream are matched by assuming they are the same monitor (the one you
  choose in the portal dialog; the primary one for the cursor). With several monitors, record the one you work on.
- **Small vision models guess.** Naming an element from the numbered list is accurate; raw pixel coordinates from a 3-7 B model are
  often off by a lot. The pointing check above corrects most of that; larger vision models and Screenpipe's accessibility elements help more.
- When Pacteus types or presses keys while its own floating chat has focus, the chat steps aside first, then comes back.
- Windows and macOS: the hotkey, Screenpipe capture and portal-free input are not implemented yet; this version targets Linux.

## Files

Server: `backend/app/screen/{assistant,vision,ground,profile,tune}.py` (policy, prompt, vision call, pointing check, per-model profile, measuring), `backend/app/api/routes/screen.py`
(`GET/PUT /api/v1/screen/config`, `POST /api/v1/screen/models`, `POST /api/v1/screen/step`, `GET/POST/DELETE /api/v1/screen/tune`, `POST /api/v1/screen/tune/cancel`).
Desktop: `src-tauri/src/{assist,screen_capture,overlay,input}.rs`, `frontend/companion.{html,js}`.
UI: `packages/app/src/views/{ScreenAssistantPanel,AssistStatusPill}.tsx`.


## Voice while the assistant is on

While Assistant mode is on, everything you say goes to the assistant, including while it is waiting for you after pointing at something. A new spoken request interrupts the step in progress and starts a new one. The text that was heard is shown in the cursor caption (“Heard: …”).
