import React, { useCallback, useEffect, useRef, useState } from "react";
import { apiFetch, type STTConfig, type STTConfigUpdate, type STTEngineId, type STTLocalStatus } from "@pacteus/api";
import { invokeDesktopStrict, isDesktopApp, type AudioDevices, type VoiceSettings } from "../lib/native";
import { Pressable, Select, SelectOption, Text, TextInput, View } from "../ui";
import { AlertTriangle } from "../ui/icons";
import { SpeechSettingsSection } from "./SpeechSettingsSection";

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

const KEEP_LOADED: [number, string][] = [
  [0, "Unload right after each use (least memory, slower)"],
  [30, "30 seconds"],
  [60, "1 minute"],
  [300, "5 minutes"],
  [900, "15 minutes (fastest, uses memory longer)"],
];
const SILENCE: [number, string][] = [
  [1000, "1.0 s"],
  [1800, "1.8 s"],
  [3000, "3 s"],
];

const INPUT = "bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2 text-xs text-[#ececec]";
const BTN = "px-3 py-1.5 rounded-lg bg-[#303030] border border-white/[0.1] disabled:opacity-40";

/** Settings → Voice: speech-to-text engine, model and (desktop app only) the hotkey. */
const DEFAULT_DEVICE = "__system_default__";

function DeviceSelect(props: {
  label: string;
  names: string[];
  systemDefault: string | null;
  chosen: string;
  loaded: boolean;
  onChange: (value: string) => void;
}) {
  const { names, chosen } = props;
  const missing = chosen && !names.includes(chosen);
  return (
    <View className="space-y-1">
      <Text className="text-[#b4b4b4]">{props.label}</Text>
      <Select value={chosen || DEFAULT_DEVICE} onValueChange={props.onChange}>
        <SelectOption value={DEFAULT_DEVICE}>
          {props.systemDefault ? `System default (${props.systemDefault})` : "System default"}
        </SelectOption>
        {missing ? <SelectOption value={chosen}>{`${chosen} (not connected)`}</SelectOption> : null}
        {names.map((n) => (
          <SelectOption key={n} value={n}>
            {n}
          </SelectOption>
        ))}
      </Select>
      {props.loaded && names.length === 0 ? <Text className="text-amber-200">No devices were found. Check your sound settings, then press Refresh.</Text> : null}
    </View>
  );
}

export function VoiceSettingsPanel() {
  const desktop = isDesktopApp();
  const [cfg, setCfg] = useState<STTConfig | null>(null);
  const [language, setLanguage] = useState("");
  const [msg, setMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [local, setLocal] = useState<STTLocalStatus | null>(null);
  const poll = useRef<ReturnType<typeof setInterval> | null>(null);

  const [vs, setVs] = useState<VoiceSettings | null>(null);
  const [hotkey, setHotkey] = useState("");
  const [hkEnabled, setHkEnabled] = useState(true);
  const [devices, setDevices] = useState<AudioDevices | null>(null);

  const loadDevices = useCallback(() => {
    invokeDesktopStrict<AudioDevices>("list_audio_devices")
      .then(setDevices)
      .catch(() => setDevices({ inputs: [], outputs: [], default_input: null, default_output: null }));
  }, []);

  const load = useCallback(async () => {
    try {
      const c = await apiFetch<STTConfig>("/api/v1/stt/config");
      setCfg(c);
      setLocal(c.local);
      setLanguage(c.language);
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    }
  }, []);

  useEffect(() => {
    void load();
    if (desktop) {
      invokeDesktopStrict<VoiceSettings>("get_voice_settings")
        .then((v) => {
          setVs(v);
          setHotkey(v.hotkey);
          setHkEnabled(v.enabled);
        })
        .catch(() => {});
      loadDevices();
    }
    return () => {
      if (poll.current) clearInterval(poll.current);
    };
  }, [load, desktop, loadDevices]);

  async function update(change: STTConfigUpdate, note?: string) {
    setBusy(true);
    setMsg(null);
    try {
      const c = await apiFetch<STTConfig>("/api/v1/stt/config", { method: "PUT", body: JSON.stringify(change) });
      setCfg(c);
      setLocal(c.local);
      setLanguage(c.language);
      if (note) setMsg({ kind: "ok", text: note });
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    } finally {
      setBusy(false);
    }
  }

  async function downloadModel() {
    setMsg(null);
    try {
      setLocal(await apiFetch<STTLocalStatus>("/api/v1/stt/prepare", { method: "POST" }));
      if (poll.current) clearInterval(poll.current);
      poll.current = setInterval(async () => {
        try {
          const st = await apiFetch<STTLocalStatus>("/api/v1/stt/status");
          setLocal(st);
          if (st.state === "ready" || st.state === "error" || st.state === "idle") {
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

  async function chooseDevice(kind: "input" | "output", value: string) {
    const device = value === DEFAULT_DEVICE ? "" : value;
    try {
      const v = await invokeDesktopStrict<VoiceSettings>("set_audio_devices", {
        inputDevice: kind === "input" ? device : (vs?.input_device ?? ""),
        outputDevice: kind === "output" ? device : (vs?.output_device ?? ""),
      });
      setVs(v);
      setMsg({ kind: "ok", text: kind === "input" ? "Microphone saved." : "Speakers saved." });
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    }
  }

  async function saveHotkey() {
    try {
      const v = await invokeDesktopStrict<VoiceSettings>("set_voice_settings", { enabled: hkEnabled, hotkey: hotkey.trim() });
      setVs(v);
      setMsg(v.hotkey_error ? { kind: "err", text: v.hotkey_error } : { kind: "ok", text: "Hotkey saved." });
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    }
  }

  if (!cfg) return <Text className="text-xs text-[#8e8e8e]">{msg ? msg.text : "Loading voice settings…"}</Text>;

  const engine = cfg.engines.find((e) => e.id === cfg.engine)!;
  const models = engine.models.includes(cfg.model) ? engine.models : [cfg.model, ...engine.models];
  const cloudNeedsKey = engine.needs_key && !engine.has_key;
  const downloading = local?.state === "downloading" || local?.state === "loading";

  return (
    <View className="space-y-4 text-xs">
      <View className="space-y-1">
        <Text className="text-[#ececec] font-semibold">Voice input</Text>
        <Text className="text-[#8e8e8e]">
          Press the hotkey, speak, press it again (or just stop talking). Your words are transcribed and sent to Pacteus.
        </Text>
      </View>

      <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-3">
        <Text className="text-[#b4b4b4]">Speech-to-text engine</Text>
        <View className="flex flex-row flex-wrap gap-2">
          {cfg.engines.map((e) => (
            <Pressable
              key={e.id}
              onPress={() => void update({ engine: e.id as STTEngineId })}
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
          <Text className="text-[#b4b4b4]">Model</Text>
          <Select value={cfg.model} onValueChange={(m) => void update({ model: m })}>
            {models.map((m) => (
              <SelectOption key={m} value={m}>
                {m}
              </SelectOption>
            ))}
          </Select>
          {engine.id === "local" ? (
            <Text className="text-[#8e8e8e]">
              tiny and base are fast and light. small is noticeably more accurate. Larger ones need a lot of memory and time on a CPU.
            </Text>
          ) : null}
        </View>

        {engine.id === "local" && local ? (
          <View className="space-y-2">
            {!local.installed ? (
              <Text className="text-rose-300">
                Local Whisper is not installed on the server. Run <Text className="font-mono">backend/.venv/bin/pip install faster-whisper</Text>{" "}
                and restart the backend.
              </Text>
            ) : (
              <View className="flex flex-row flex-wrap items-center gap-2">
                <Text className={local.downloaded ? "text-emerald-300" : "text-amber-200"}>
                  {downloading ? local.message : local.downloaded ? "Model downloaded." : "Model not downloaded yet."}
                </Text>
                {!local.downloaded && !downloading ? (
                  <Pressable onPress={() => void downloadModel()} className={BTN}>
                    <Text className="text-[#ececec]">Download model</Text>
                  </Pressable>
                ) : null}
                {local.state === "error" ? <Text className="text-rose-300">{local.message}</Text> : null}
              </View>
            )}
          </View>
        ) : null}

        {cloudNeedsKey ? (
          <Text className="text-amber-200">Add your {engine.label} API key in the “AI model” tab first. It is reused here.</Text>
        ) : null}

        <View className="space-y-1">
          <Text className="text-[#b4b4b4]">Language</Text>
          <View className="flex flex-row items-center gap-2">
            <TextInput
              value={language}
              onChangeText={setLanguage}
              placeholder="auto-detect (or e.g. en, ur, ar)"
              autoCapitalize="none"
              autoCorrect={false}
              className={`flex-1 ${INPUT}`}
            />
            <Pressable onPress={() => void update({ language: language.trim() }, "Language saved.")} disabled={busy} className={BTN}>
              <Text className="text-[#ececec]">Save</Text>
            </Pressable>
          </View>
          <Text className="text-[#8e8e8e]">Setting the language makes short phrases more reliable than auto-detect.</Text>
        </View>

        <View className="space-y-1">
          <Text className="text-[#b4b4b4]">Stop listening after you are silent for</Text>
          <Select value={String(cfg.silence_ms)} onValueChange={(v) => void update({ silence_ms: Number(v) })}>
            {(SILENCE.some(([v]) => v === cfg.silence_ms) ? SILENCE : [[cfg.silence_ms, `${cfg.silence_ms} ms`] as [number, string], ...SILENCE]).map(
              ([v, l]) => (
                <SelectOption key={v} value={String(v)}>
                  {l}
                </SelectOption>
              ),
            )}
          </Select>
        </View>

        {engine.id === "local" ? (
          <View className="space-y-1">
            <Text className="text-[#b4b4b4]">Keep the model in memory</Text>
            <Select value={String(cfg.keep_loaded_s)} onValueChange={(v) => void update({ keep_loaded_s: Number(v) })}>
              {(KEEP_LOADED.some(([v]) => v === cfg.keep_loaded_s) ? KEEP_LOADED : [[cfg.keep_loaded_s, `${cfg.keep_loaded_s} s`] as [number, string], ...KEEP_LOADED]).map(
                ([v, l]) => (
                  <SelectOption key={v} value={String(v)}>
                    {l}
                  </SelectOption>
                ),
              )}
            </Select>
            <Text className="text-[#8e8e8e]">After this long without voice input the model is unloaded and its memory is freed.</Text>
          </View>
        ) : null}
      </View>

      <SpeechSettingsSection />

      {desktop ? (
        <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-3">
          <View className="flex flex-row items-center justify-between">
            <Text className="text-[#ececec] font-semibold">Audio devices (this computer)</Text>
            <Pressable onPress={loadDevices} className={BTN}>
              <Text className="text-[#ececec]">Refresh</Text>
            </Pressable>
          </View>
          <DeviceSelect
            label="Microphone (input)"
            names={devices?.inputs ?? []}
            systemDefault={devices?.default_input ?? null}
            chosen={vs?.input_device ?? ""}
            loaded={devices !== null}
            onChange={(v) => void chooseDevice("input", v)}
          />
          <DeviceSelect
            label="Speakers (output)"
            names={devices?.outputs ?? []}
            systemDefault={devices?.default_output ?? null}
            chosen={vs?.output_device ?? ""}
            loaded={devices !== null}
            onChange={(v) => void chooseDevice("output", v)}
          />
          <Text className="text-[#8e8e8e]">
            Used for voice input, spoken replies and the screen assistant's voice. If the chosen device is unplugged, Pacteus uses the system default.
          </Text>
        </View>
      ) : null}

      {desktop ? (
        <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-3">
          <Text className="text-[#ececec] font-semibold">Hotkey (this computer)</Text>
          {vs && !vs.global_hotkey_supported ? (
            <View className="rounded-lg px-3 py-2 bg-amber-950/40 border border-amber-600/40 space-y-1">
              <Text className="text-amber-200">
                This desktop session does not allow apps to register a global hotkey (typical on Wayland). Bind a key yourself in your desktop's
                keyboard settings to this command:
              </Text>
              <Text className="font-mono text-[#ececec]">{vs.trigger_command}</Text>
              <Text className="text-amber-200">On GNOME, run <Text className="font-mono">bash tools/bind-voice-hotkey.sh</Text> to do it for you.</Text>
            </View>
          ) : null}
          <View className="flex flex-row items-center gap-2">
            <TextInput
              value={hotkey}
              onChangeText={setHotkey}
              placeholder={vs?.default_hotkey ?? "Ctrl+Alt+Space"}
              autoCapitalize="none"
              autoCorrect={false}
              className={`flex-1 ${INPUT}`}
            />
            <Pressable onPress={() => setHkEnabled((v) => !v)} className={BTN}>
              <Text className="text-[#ececec]">{hkEnabled ? "Enabled" : "Disabled"}</Text>
            </Pressable>
            <Pressable onPress={() => void saveHotkey()} className="px-4 py-1.5 rounded-lg bg-[#ececec]">
              <Text className="text-[#202123] font-medium">Save</Text>
            </Pressable>
          </View>
          {vs?.hotkey_error ? <Text className="text-rose-300">{vs.hotkey_error}</Text> : null}
          <View className="flex flex-row items-center gap-2">
            <Pressable onPress={() => void invokeDesktopStrict("voice_toggle").catch(() => {})} className={BTN}>
              <Text className="text-[#ececec]">Try it now</Text>
            </Pressable>
            <Text className="text-[#8e8e8e]">Starts listening; press again to finish.</Text>
          </View>
        </View>
      ) : (
        <Text className="text-[#8e8e8e]">The hotkey lives in the desktop app. Open Pacteus on your computer to set it.</Text>
      )}

      {msg ? (
        <View className={`px-3 py-2 rounded border ${msg.kind === "ok" ? "bg-emerald-950/30 border-emerald-700/30" : "bg-rose-950/30 border-rose-700/40"}`}>
          <Text className={msg.kind === "ok" ? "text-emerald-300" : "text-rose-300"}>{msg.text}</Text>
        </View>
      ) : null}
    </View>
  );
}
