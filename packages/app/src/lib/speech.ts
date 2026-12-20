/**
 * Spoken replies. On the desktop app the Rust side plays the audio (no browser permission, works with the window hidden);
 * in a plain web browser the server's WAV is played through an <audio> element. Mobile does not speak yet.
 * Whether a typed reply is spoken at all is the server's `tts.mode`: only "always" speaks typed chats.
 */
import { apiFetch, apiFetchBlob } from "@pacteus/api";
import { invokeDesktop, invokeDesktopStrict, isDesktopApp } from "./native";

let current: { audio: HTMLAudioElement; url: string } | null = null;

function canPlayInBrowser(): boolean {
  return typeof Audio !== "undefined" && typeof URL !== "undefined" && typeof URL.createObjectURL === "function";
}

/** Stop any reply that is being read aloud. */
export function stopSpeaking(): void {
  if (isDesktopApp()) void invokeDesktop("voice_stop_speaking");
  if (current) {
    current.audio.pause();
    URL.revokeObjectURL(current.url);
    current = null;
  }
}

/**
 * Speak `text` through the configured engine. Without `force`, does nothing unless Settings > Voice > "Speak replies"
 * is "Always". Resolves to whether something was spoken; rejects with a readable message when the speech engine fails
 * (only worth showing when `force` is set, e.g. the "Test voice" button).
 */
export async function speakReply(text: string, force = false): Promise<boolean> {
  if (!text.trim()) return false;
  if (isDesktopApp()) return Boolean(await invokeDesktopStrict<boolean>("speak_reply", { text, force }));
  if (!canPlayInBrowser()) return false;
  if (!force) {
    const cfg = await apiFetch<{ mode: string }>("/api/v1/tts/config");
    if (cfg.mode !== "always") return false;
  }
  stopSpeaking();
  let blob: Blob | null;
  try {
    blob = await apiFetchBlob("/api/v1/tts/speak", { method: "POST", body: JSON.stringify({ text }) });
  } catch (e) {
    const raw = e instanceof Error ? e.message : "Speech failed";
    let msg = raw;
    try {
      msg = (JSON.parse(raw) as { detail?: string }).detail || raw;
    } catch {
      /* not JSON */
    }
    throw new Error(msg);
  }
  if (!blob) return false;
  const url = URL.createObjectURL(blob);
  const audio = new Audio(url);
  current = { audio, url };
  const done = () => {
    if (current?.audio === audio) {
      URL.revokeObjectURL(url);
      current = null;
    }
  };
  audio.addEventListener("ended", done);
  audio.addEventListener("error", done);
  await audio.play();
  return true;
}
