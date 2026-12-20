# Voice input and output

Press a hotkey, talk, press it again (or just stop talking). Pacteus shows **Listening**, transcribes what you said and sends it
to the assistant like any typed message.

## Use it

| Way | How |
|---|---|
| Hotkey | `Ctrl+Alt+Space` by default (Settings → Voice to change). Press once to start, again to finish. `Esc` cancels. |
| Mic button | In the floating chat, next to Send. |
| Tray menu | Start / Stop Voice Input. |
| Command | `pacteus --voice-toggle` (also `--voice-start`, `--voice-stop`, `--voice-cancel`). |

Listening also stops by itself after ~1.8 s of silence once you have spoken, after 8 s if nothing was said, and after 60 s.

### Wayland (GNOME on Ubuntu/Fedora default)

Applications are not allowed to register global hotkeys on native Wayland, so the in-app hotkey does nothing there. Let the
desktop run the command instead:

```bash
bash tools/bind-voice-hotkey.sh                # Ctrl+Alt+Space
bash tools/bind-voice-hotkey.sh '<Super>v'     # another key
bash tools/bind-voice-hotkey.sh --remove
```

Other desktops: bind any key to `pacteus --voice-toggle` in the desktop's keyboard settings. The running app listens on a private
socket (`$XDG_RUNTIME_DIR/pacteus-voice.sock`, mode 0600); the command just sends it one word.

## Engines (Settings → Voice)

| Engine | Where audio goes | Notes |
|---|---|---|
| Local Whisper (default) | Stays on the server | `faster-whisper`, CPU, int8, greedy decoding. Press **Download model** once. |
| OpenAI | Sent to OpenAI | Uses the key from the AI model tab. `gpt-4o-mini-transcribe`, `gpt-4o-transcribe`, `whisper-1`. |
| Gemini | Sent to Google | Uses the key from the AI model tab. |

Footprint: nothing is loaded until the first dictation. The local model is unloaded after **Keep the model in memory**
(default 1 minute; 0 = right after each use). Rough memory while loaded (int8): tiny ≈ 0.1 GB, base ≈ 0.2 GB, small ≈ 0.6 GB.
Set the **language** if you always speak one language; it is faster and more accurate than auto-detect for short phrases.

Install the local engine manually if needed: `backend/.venv/bin/pip install faster-whisper`.

## Spoken replies (text-to-speech)

Pacteus can read its replies aloud. Settings → Voice → **Voice output**.

| Setting | What it does |
|---|---|
| Speak replies | **When I talked to it** (default): a voice message gets a spoken answer, typed chats stay silent. **Always**: every reply is read. **Never**. |
| Engine | **Local (Piper)** runs on the server CPU, text stays on your machine. **OpenAI** (`gpt-4o-mini-tts`) and **Gemini** send the reply text to the vendor and reuse the key from the AI model tab. |
| Voice | Local: pick a Piper voice and press **Download voice** once (about 60 MB). Cloud: pick the vendor voice. |
| Speed / how much to read | Only the start of a long reply is spoken (default about a paragraph). Code blocks, links and markdown are dropped before speaking. |

- Silence it with `Esc` (floating chat), the **Stop** button (main window pill, Settings), or by starting to listen: talking over it cuts it off.
- On the desktop app the audio plays through the system speakers from the app itself; in a normal browser it plays through the page.
  Mobile does not speak yet. Proactive nudges from the floating companion are not spoken.
- Piper ships English and many other voices but **no Urdu**; choose OpenAI or Gemini for Urdu.
- Footprint: the Piper voice is loaded on the first reply and unloaded after **Keep the voice in memory** (default 1 minute; 0 = right after each reply).
  Install manually if needed: `backend/.venv/bin/pip install piper-tts`.

## Audio devices

Settings → Voice → *Audio devices (this computer)* has a drop-down for the microphone and one for the speakers (desktop app only). "System default" follows the desktop's choice; if a chosen device is unplugged Pacteus falls back to the default. Refresh re-reads the list.

## Privacy

- The microphone is opened only after you start a recording and closed the moment it ends.
- Recordings are not stored. The server transcribes them in memory.
- With a cloud engine the recording leaves your machine and goes to that vendor. The same holds for the text of a reply when a cloud speech engine is chosen.
- Synthesized speech is not stored; the server returns it and forgets it.

## Troubleshooting

- **"voice is not downloaded yet" when a reply should be spoken**: Settings → Voice → Voice output → Download voice.
- **No sound**: check the system output device; use **Test voice** in Settings. A message under the reply (floating chat) or the pill (main window) shows the reason.
- **"No microphone found / could not be opened"**: pick the right input in the system sound settings; another app may hold it.
- **"model is not downloaded yet"**: Settings → Voice → Download model (needs internet once).
- **Hotkey does nothing**: run `bash tools/doctor.sh` (Voice input section). On Wayland use `tools/bind-voice-hotkey.sh`.
- **Nothing happens after you stop**: the transcript is sent to the Pacteus server; check `systemctl --user status pacteus-backend`.
