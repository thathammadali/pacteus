/**
 * Bridge to the Tauri v2 desktop shell. Everything here is a no-op on mobile and in a plain browser,
 * so shared screens can call it unconditionally.
 */
type TauriInvoke = (cmd: string, args?: Record<string, unknown>) => Promise<unknown>;

function tauriInvoke(): TauriInvoke | undefined {
  const g = globalThis as unknown as { __TAURI__?: { core?: { invoke?: TauriInvoke } } };
  return g.__TAURI__?.core?.invoke;
}

export function isDesktopApp(): boolean {
  return typeof tauriInvoke() === "function";
}

export async function invokeDesktop<T = unknown>(cmd: string, args?: Record<string, unknown>): Promise<T | undefined> {
  const invoke = tauriInvoke();
  if (!invoke) return undefined;
  try {
    return (await invoke(cmd, args)) as T;
  } catch {
    return undefined;
  }
}

export interface DesktopConfig {
  api_base?: string;
  token?: string | null;
  shortcut?: string;
}

/** Asks the desktop app's collector agent to push ActivityWatch / Screenpipe data to the server now. */
export async function syncCollectorsNow(): Promise<string> {
  const res = await invokeDesktop<string>("sync_collectors_now");
  return res ?? "Sync requested.";
}

/** Like invokeDesktop, but surfaces the desktop app's error message instead of swallowing it. */
export async function invokeDesktopStrict<T = unknown>(cmd: string, args?: Record<string, unknown>): Promise<T> {
  const invoke = tauriInvoke();
  if (!invoke) throw new Error("This is only available in the desktop app.");
  try {
    return (await invoke(cmd, args)) as T;
  } catch (e) {
    throw new Error(typeof e === "string" ? e : (e as Error)?.message || "Request failed");
  }
}

export interface VoiceSettings {
  enabled: boolean;
  hotkey: string;
  phase: "idle" | "listening" | "transcribing" | "sending";
  speaking: boolean;
  global_hotkey_supported: boolean;
  hotkey_error: string | null;
  trigger_command: string;
  default_hotkey: string;
  /** Chosen microphone / speakers; "" follows the system default. */
  input_device: string;
  output_device: string;
}

export interface AudioDevices {
  inputs: string[];
  outputs: string[];
  default_input: string | null;
  default_output: string | null;
}

export interface VoiceEvent {
  phase: "listening" | "transcribing" | "sending" | "done" | "error" | "cancelled" | "speaking" | "spoken" | "speech_error";
  text?: string;
  message?: string;
}

/** Subscribe to voice-input progress broadcast by the desktop app. Returns an unsubscribe function. */
export function listenVoice(cb: (e: VoiceEvent) => void): () => void {
  const g = globalThis as unknown as {
    __TAURI__?: { event?: { listen?: (name: string, h: (ev: { payload: VoiceEvent }) => void) => Promise<() => void> } };
  };
  const listen = g.__TAURI__?.event?.listen;
  if (!listen) return () => {};
  let off: (() => void) | undefined;
  let closed = false;
  listen("voice-state", (ev) => cb(ev.payload))
    .then((u) => {
      if (closed) u();
      else off = u;
    })
    .catch(() => {});
  return () => {
    closed = true;
    off?.();
  };
}

export interface AssistSettings {
  enabled: boolean;
  hotkey: string;
  input: "auto" | "portal" | "xdotool" | "ydotool";
  phase: "idle" | "awaiting" | "working";
  global_hotkey_supported: boolean;
  hotkey_error: string | null;
  trigger_command: string;
  default_hotkey: string;
}

export interface AssistStatus {
  screenpipe_ok: boolean;
  screenpipe_message: string;
  overlay_ok: boolean;
  overlay_message: string;
  session: "x11" | "wayland";
  has_saved_approval: boolean;
  xdotool: boolean;
  ydotool: boolean;
  backends: string[];
}

export interface AssistEvent {
  phase: "awaiting" | "looking" | "thinking" | "step" | "waiting" | "confirm" | "approval" | "note" | "done" | "stopped" | "error" | "exited";
  say?: string;
  label?: string;
  action?: string;
  mode?: "show" | "do";
  /** Failures so far in a row, 0 when nothing is going wrong. Only then does the UI say "Retrying (n/max)". */
  retry?: number;
  max_retries?: number;
  /** Requests waiting behind the current task. */
  queued?: number;
  text?: string;
  key?: string;
  question?: boolean;
}

/** Subscribe to screen-assistant progress broadcast by the desktop app. Returns an unsubscribe function. */
export function listenAssist(cb: (e: AssistEvent) => void): () => void {
  const g = globalThis as unknown as {
    __TAURI__?: { event?: { listen?: (name: string, h: (ev: { payload: AssistEvent }) => void) => Promise<() => void> } };
  };
  const listen = g.__TAURI__?.event?.listen;
  if (!listen) return () => {};
  let off: (() => void) | undefined;
  let closed = false;
  listen("assist-state", (ev) => cb(ev.payload))
    .then((u) => {
      if (closed) u();
      else off = u;
    })
    .catch(() => {});
  return () => {
    closed = true;
    off?.();
  };
}

/** Open a web address in the user's browser (desktop app: the system browser; web and phone: a new tab / the browser). */
export async function openExternal(url: string): Promise<void> {
  if (!/^https?:\/\//i.test(url)) return;
  if (isDesktopApp()) {
    await invokeDesktop("plugin:shell|open", { path: url });
    return;
  }
  const { Linking } = await import("react-native");
  await Linking.openURL(url);
}
