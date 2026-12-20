import React, { useCallback, useEffect, useRef, useState } from "react";
import { apiFetch, type TTSConfig, type TTSConfigUpdate, type TTSEngineId, type TTSLocalStatus, type TTSMode } from "@pacteus/api";
import { speakReply, stopSpeaking } from "../lib/speech";
import { Pressable, Select, SelectOption, Text, View } from "../ui";
import { AlertTriangle } from "../ui/icons";

const errText = (e: unknown): string => {
  const raw = e instanceof Error ? e.message : String(e);
  try {
    const parsed = JSON.parse(raw);
    if (typeof parsed?.detail === "string") return parsed.detail;
  } catch {
    /* not JSON */
  }
  return raw;
};

const MODES: [TTSMode, string, string][] = [
  ["voice", "When I talked to it", "Pacteus answers out loud after a voice message. Typed chats stay silent."],
  ["always", "Always", "Every reply you get in the app is read aloud."],
  ["off", "Never", "Replies are text only."],
];
const SPEED: [number, string][] = [
  [0.8, "Slower (0.8×)"],
  [1.0, "Normal"],
  [1.2, "Faster (1.2×)"],
  [1.5, "Much faster (1.5×)"],
];
const LENGTH: [number, string][] = [
  [300, "Short: about 2 sentences"],
  [600, "Medium: about a paragraph"],
  [1200, "Long: read most replies"],
];
const KEEP_LOADED: [number, string][] = [
  [0, "Unload right after each use (least memory, slower)"],
  [60, "1 minute"],
  [300, "5 minutes"],
  [900, "15 minutes (fastest, uses memory longer)"],
];

const BTN = "px-3 py-1.5 rounded-lg bg-[#303030] border border-white/[0.1] disabled:opacity-40";

/** Options plus the current value if it is custom, as Select entries. */
function withCurrent<T extends number>(opts: [T, string][], cur: T, unit: string): [T, string][] {
  return opts.some(([v]) => v === cur) ? opts : [[cur, `${cur}${unit}`], ...opts];
}

/** Settings → Voice → "Voice output": speak replies aloud (engine, voice, when). */
export function SpeechSettingsSection() {
  const [cfg, setCfg] = useState<TTSConfig | null>(null);
  const [local, setLocal] = useState<TTSLocalStatus | null>(null);
  const [msg, setMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [testing, setTesting] = useState(false);
  const poll = useRef<ReturnType<typeof setInterval> | null>(null);

  const load = useCallback(async () => {
    try {
      const c = await apiFetch<TTSConfig>("/api/v1/tts/config");
      setCfg(c);
      setLocal(c.local);
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    }
  }, []);

  useEffect(() => {
    void load();
    return () => {
      if (poll.current) clearInterval(poll.current);
    };
  }, [load]);

  async function update(change: TTSConfigUpdate) {
    setBusy(true);
    setMsg(null);
    try {
      const c = await apiFetch<TTSConfig>("/api/v1/tts/config", { method: "PUT", body: JSON.stringify(change) });
      setCfg(c);
      setLocal(c.local);
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    } finally {
      setBusy(false);
    }
  }

  async function downloadVoice() {
    setMsg(null);
    try {
      setLocal(await apiFetch<TTSLocalStatus>("/api/v1/tts/prepare", { method: "POST" }));
      if (poll.current) clearInterval(poll.current);
      poll.current = setInterval(async () => {
        try {
          const st = await apiFetch<TTSLocalStatus>("/api/v1/tts/status");
          setLocal(st);
          if (st.state !== "downloading") {
            if (poll.current) clearInterval(poll.current);
            void load();
          }
        } catch {
          /* keep polling */
        }
      }, 2000);
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    }
  }

  async function test() {
    setMsg(null);
    setTesting(true);
    try {
      await speakReply("Hello! This is how I will sound when I read your replies.", true);
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    } finally {
      setTesting(false);
    }
  }

  if (!cfg) return msg ? <Text className="text-xs text-rose-300">{msg.text}</Text> : null;

  const engine = cfg.engines.find((e) => e.id === cfg.engine)!;
  const models = engine.models.includes(cfg.model) ? engine.models : [cfg.model, ...engine.models];
  const cloudNeedsKey = engine.needs_key && !engine.has_key;
  const downloading = local?.state === "downloading";
  const mode = MODES.find(([m]) => m === cfg.mode) ?? MODES[0];

  return (
    <View className="space-y-3 text-xs">
      <View className="space-y-1">
        <Text className="text-[#ececec] font-semibold">Voice output</Text>
        <Text className="text-[#8e8e8e]">Pacteus can read its replies aloud. Only the first part of a long reply is spoken, with code and links left out.</Text>
      </View>

      <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-3">
        <View className="space-y-1">
          <Text className="text-[#b4b4b4]">Speak replies</Text>
          <Select value={cfg.mode} onValueChange={(m) => void update({ mode: m as TTSMode })}>
            {MODES.map(([m, l]) => (
              <SelectOption key={m} value={m}>
                {l}
              </SelectOption>
            ))}
          </Select>
          <Text className="text-[#8e8e8e]">{mode[2]}</Text>
        </View>

        <Text className="text-[#b4b4b4]">Speech engine</Text>
        <View className="flex flex-row flex-wrap gap-2">
          {cfg.engines.map((e) => (
            <Pressable
              key={e.id}
              onPress={() => void update({ engine: e.id as TTSEngineId })}
              className={`px-3 py-1.5 rounded-lg border ${cfg.engine === e.id ? "bg-[#ececec] border-[#ececec]" : "bg-[#303030] border-white/[0.08]"}`}
            >
              <Text className={`text-xs ${cfg.engine === e.id ? "text-[#202123] font-medium" : "text-[#b4b4b4]"}`}>{e.label}</Text>
            </Pressable>
          ))}
        </View>

        <View
          className={`flex flex-row items-start gap-2 rounded-lg px-3 py-2 ${
            engine.kind === "cloud" ? "bg-amber-950/40 border border-amber-600/40" : "bg-emerald-950/30 border border-emerald-700/30"
          }`}
        >
          {engine.kind === "cloud" ? <AlertTriangle className="w-3.5 h-3.5 text-amber-300 mt-0.5" /> : null}
          <Text className={`flex-1 ${engine.kind === "cloud" ? "text-amber-200" : "text-emerald-300"}`}>{engine.note}</Text>
        </View>

        <View className="space-y-1">
          <Text className="text-[#b4b4b4]">{engine.id === "local" ? "Voice" : "Model"}</Text>
          <Select value={cfg.model} onValueChange={(m) => void update({ model: m })}>
            {models.map((m) => (
              <SelectOption key={m} value={m}>
                {m}
              </SelectOption>
            ))}
          </Select>
          {engine.id === "local" ? (
            <Text className="text-[#8e8e8e]">English voices are built in. For Urdu, switch to OpenAI or Gemini: Piper has no Urdu voice.</Text>
          ) : null}
        </View>

        {engine.kind === "cloud" ? (
          <View className="space-y-1">
            <Text className="text-[#b4b4b4]">Voice</Text>
            <Select value={cfg.voice ?? engine.voices[0]} onValueChange={(v) => void update({ voice: v })}>
              {engine.voices.map((v) => (
                <SelectOption key={v} value={v}>
                  {v}
                </SelectOption>
              ))}
            </Select>
          </View>
        ) : null}

        {engine.id === "local" && local ? (
          !local.installed ? (
            <Text className="text-rose-300">
              Local speech is not installed on the server. Run <Text className="font-mono">backend/.venv/bin/pip install piper-tts</Text> and restart
              the backend.
            </Text>
          ) : (
            <View className="flex flex-row flex-wrap items-center gap-2">
              <Text className={local.downloaded ? "text-emerald-300" : "text-amber-200"}>
                {downloading ? local.message : local.downloaded ? "Voice downloaded." : "Voice not downloaded yet."}
              </Text>
              {!local.downloaded && !downloading ? (
                <Pressable onPress={() => void downloadVoice()} className={BTN}>
                  <Text className="text-[#ececec]">Download voice</Text>
                </Pressable>
              ) : null}
              {local.state === "error" ? <Text className="text-rose-300">{local.message}</Text> : null}
            </View>
          )
        ) : null}

        {cloudNeedsKey ? <Text className="text-amber-200">Add your {engine.label} API key in the “AI model” tab first. It is reused here.</Text> : null}

        <View className="space-y-1">
          <Text className="text-[#b4b4b4]">Speed</Text>
          <Select value={String(cfg.speed)} onValueChange={(v) => void update({ speed: Number(v) })}>
            {withCurrent(SPEED, cfg.speed, "×").map(([v, l]) => (
              <SelectOption key={v} value={String(v)}>
                {l}
              </SelectOption>
            ))}
          </Select>
        </View>

        <View className="space-y-1">
          <Text className="text-[#b4b4b4]">How much of a reply to read</Text>
          <Select value={String(cfg.max_chars)} onValueChange={(v) => void update({ max_chars: Number(v) })}>
            {withCurrent(LENGTH, cfg.max_chars, " characters").map(([v, l]) => (
              <SelectOption key={v} value={String(v)}>
                {l}
              </SelectOption>
            ))}
          </Select>
        </View>

        {engine.id === "local" ? (
          <View className="space-y-1">
            <Text className="text-[#b4b4b4]">Keep the voice in memory</Text>
            <Select value={String(cfg.keep_loaded_s)} onValueChange={(v) => void update({ keep_loaded_s: Number(v) })}>
              {withCurrent(KEEP_LOADED, cfg.keep_loaded_s, " s").map(([v, l]) => (
                <SelectOption key={v} value={String(v)}>
                  {l}
                </SelectOption>
              ))}
            </Select>
            <Text className="text-[#8e8e8e]">After this long without speaking the voice is unloaded and its memory is freed.</Text>
          </View>
        ) : null}

        <View className="flex flex-row items-center gap-2">
          <Pressable onPress={() => void test()} disabled={busy || testing || cloudNeedsKey} className={BTN}>
            <Text className="text-[#ececec]">{testing ? "Speaking…" : "Test voice"}</Text>
          </Pressable>
          <Pressable onPress={() => stopSpeaking()} className={BTN}>
            <Text className="text-[#ececec]">Stop</Text>
          </Pressable>
        </View>
      </View>

      {msg ? (
        <View className={`px-3 py-2 rounded border ${msg.kind === "ok" ? "bg-emerald-950/30 border-emerald-700/30" : "bg-rose-950/30 border-rose-700/40"}`}>
          <Text className={msg.kind === "ok" ? "text-emerald-300" : "text-rose-300"}>{msg.text}</Text>
        </View>
      ) : null}
    </View>
  );
}
