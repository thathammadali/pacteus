import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  apiFetch,
  type LLMProviderId,
  type LLMProviderInfo,
  type ScreenAssistantConfig,
  type ScreenAssistantUpdate,
  type ScreenControl,
  type ScreenIntegrationsInfo,
  type ScreenModelsResult,
  type ScreenTuneStatus,
} from "@pacteus/api";
import { invokeDesktopStrict, isDesktopApp, type AssistSettings, type AssistStatus } from "../lib/native";
import { Pressable, Select, SelectOption, Text, TextInput, View } from "../ui";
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

const RETRIES: [number, string][] = [
  [3, "3 failed tries"],
  [5, "5 failed tries"],
  [10, "10 failed tries"],
  [20, "20 failed tries"],
  [30, "30 failed tries"],
];
const INPUTS: [AssistSettings["input"], string][] = [
  ["auto", "Automatic (recommended)"],
  ["portal", "Desktop portal (GNOME / KDE Wayland)"],
  ["xdotool", "xdotool (X11 sessions)"],
  ["ydotool", "ydotool (needs ydotoold)"],
];

const INPUT = "bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2 text-xs text-[#ececec]";
const BTN = "px-3 py-1.5 rounded-lg bg-[#303030] border border-white/[0.1] disabled:opacity-40";
const CARD = "bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-3";

type Msg = { kind: "ok" | "err"; text: string } | null;

/** Settings → Screen assistant: who may click, which model sees the screen, and (desktop app) the hotkey and approvals. */
export function ScreenAssistantPanel() {
  const desktop = isDesktopApp();
  const [cfg, setCfg] = useState<ScreenAssistantConfig | null>(null);
  const [providers, setProviders] = useState<LLMProviderInfo[]>([]);
  const [models, setModels] = useState<ScreenModelsResult | null>(null);
  const [loadingModels, setLoadingModels] = useState(false);
  const [msg, setMsg] = useState<Msg>(null);
  const [busy, setBusy] = useState(false);

  const [as, setAs] = useState<AssistSettings | null>(null);
  const [hotkey, setHotkey] = useState("");
  const [hkEnabled, setHkEnabled] = useState(true);
  const [status, setStatus] = useState<AssistStatus | null>(null);
  const [checking, setChecking] = useState(false);
  const [granting, setGranting] = useState(false);
  const seq = useRef(0);
  const [tune, setTune] = useState<ScreenTuneStatus | null>(null);
  const [integ, setInteg] = useState<ScreenIntegrationsInfo | null>(null);
  const autoTried = useRef<string>("");

  const loadModels = useCallback(async (provider: LLMProviderId) => {
    const mine = ++seq.current;
    setLoadingModels(true);
    setModels(null);
    try {
      const r = await apiFetch<ScreenModelsResult>("/api/v1/screen/models", { method: "POST", body: JSON.stringify({ provider }) });
      if (mine === seq.current) setModels(r);
    } catch (e) {
      if (mine === seq.current) setModels({ ok: false, provider, models: [], error: errText(e) });
    } finally {
      if (mine === seq.current) setLoadingModels(false);
    }
  }, []);

  const load = useCallback(async () => {
    try {
      const c = await apiFetch<ScreenAssistantConfig>("/api/v1/screen/config");
      setCfg(c);
      void loadModels(c.vision.provider);
      apiFetch<ScreenIntegrationsInfo>("/api/v1/screen/integrations").then(setInteg).catch(() => {});
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    }
  }, [loadModels]);

  const refreshTune = useCallback(async () => {
    try {
      const t = await apiFetch<ScreenTuneStatus>("/api/v1/screen/tune");
      setTune(t);
      return t;
    } catch {
      return null;
    }
  }, []);

  async function startTune() {
    setMsg(null);
    try {
      setTune(await apiFetch<ScreenTuneStatus>("/api/v1/screen/tune", { method: "POST" }));
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    }
  }

  async function stopTune() {
    try {
      setTune(await apiFetch<ScreenTuneStatus>("/api/v1/screen/tune/cancel", { method: "POST" }));
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    }
  }

  async function forgetTune() {
    try {
      await apiFetch("/api/v1/screen/tune", { method: "DELETE" });
      await load();
      await refreshTune();
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    }
  }

  // Follow a running measurement.
  useEffect(() => {
    void refreshTune();
  }, [refreshTune, cfg?.vision.model, cfg?.vision.provider]);
  useEffect(() => {
    if (tune?.state !== "running") return;
    const id = setInterval(() => {
      void refreshTune().then((t) => {
        if (t && t.state !== "running") void load();
      });
    }, 1500);
    return () => clearInterval(id);
  }, [tune?.state, refreshTune, load]);

  // A local model is measured once, automatically (no cost, nothing leaves this machine). Cloud models wait for a click.
  useEffect(() => {
    if (!cfg || !tune || cfg.tuning || tune.state === "running" || !cfg.adapt_to_model) return;
    const v = cfg.vision;
    const id = `${v.provider}|${v.model}`;
    if (v.kind !== "local" || !v.ready || autoTried.current === id) return;
    autoTried.current = id;
    void startTune();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cfg, tune]);

  useEffect(() => {
    void load();
    apiFetch<LLMProviderInfo[]>("/api/v1/llm/providers").then(setProviders).catch(() => {});
    if (desktop) {
      invokeDesktopStrict<AssistSettings>("get_assist_settings")
        .then((v) => {
          setAs(v);
          setHotkey(v.hotkey);
          setHkEnabled(v.enabled);
        })
        .catch(() => {});
    }
  }, [load, desktop]);

  async function update(change: ScreenAssistantUpdate, refreshModels = false) {
    setBusy(true);
    setMsg(null);
    try {
      const c = await apiFetch<ScreenAssistantConfig>("/api/v1/screen/config", { method: "PUT", body: JSON.stringify(change) });
      setCfg(c);
      if (refreshModels) void loadModels(c.vision.provider);
      if (change.integrations !== undefined || change.disabled_integrations || change.integration_commands !== undefined) {
        apiFetch<ScreenIntegrationsInfo>("/api/v1/screen/integrations").then(setInteg).catch(() => {});
      }
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    } finally {
      setBusy(false);
    }
  }

  async function saveDesktop(next: Partial<{ enabled: boolean; hotkey: string; input: AssistSettings["input"] }>) {
    if (!as) return;
    setMsg(null);
    try {
      const v = await invokeDesktopStrict<AssistSettings>("set_assist_settings", {
        enabled: next.enabled ?? hkEnabled,
        hotkey: (next.hotkey ?? hotkey).trim(),
        input: next.input ?? as.input,
      });
      setAs(v);
      setHotkey(v.hotkey);
      setHkEnabled(v.enabled);
      setMsg({ kind: "ok", text: "Saved." });
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    }
  }

  async function check() {
    setChecking(true);
    setMsg(null);
    try {
      setStatus(await invokeDesktopStrict<AssistStatus>("assist_status"));
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    } finally {
      setChecking(false);
    }
  }

  async function grant() {
    setGranting(true);
    setMsg(null);
    try {
      const text = await invokeDesktopStrict<string>("assist_grant_control");
      setMsg({ kind: "ok", text });
      void check();
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    } finally {
      setGranting(false);
    }
  }

  if (!cfg) return msg ? <Text className="text-xs text-rose-300">{msg.text}</Text> : null;

  const level = cfg.levels.find((l) => l.id === cfg.control);
  const v = cfg.vision;
  const modelList = models?.ok ? models.models : [];
  const current = cfg.vision_model;
  const choices = current && !modelList.some((m) => m.id === current) ? [{ id: current, vision: true }, ...modelList] : modelList;
  const label = (id: string) => providers.find((p) => p.id === id)?.label ?? id;

  return (
    <View className="space-y-3 text-xs">
      <View className="space-y-1">
        <Text className="text-[#ececec] font-semibold">Screen assistant</Text>
        <Text className="text-[#8e8e8e]">
          Press the hotkey, then type or say what you need. Pacteus looks at your screen through Screenpipe and either shows you where to click with a
          virtual cursor, or does it for you. It looks again after every step. Assistant mode stays on after each task (the mascot glows red) until you press the hotkey again or Exit.
        </Text>
      </View>

      <View className={CARD}>
        <Text className="text-[#b4b4b4]">Desktop control</Text>
        <View className="flex flex-row flex-wrap gap-2">
          {cfg.levels.map((l) => (
            <Pressable
              key={l.id}
              onPress={() => void update({ control: l.id as ScreenControl })}
              disabled={busy}
              className={`px-3 py-1.5 rounded-lg border ${cfg.control === l.id ? "bg-[#ececec] border-[#ececec]" : "bg-[#303030] border-white/[0.08]"}`}
            >
              <Text className={`text-xs ${cfg.control === l.id ? "text-[#202123] font-medium" : "text-[#b4b4b4]"}`}>{l.label}</Text>
            </Pressable>
          ))}
        </View>
        <Text className="text-[#8e8e8e]">{level?.note}</Text>
        <Text className="text-[#8e8e8e]">
          Whatever you choose, “teach me how…”, “show me where…” and “how do I…” are always answered by pointing, never by clicking. Pacteus never types
          into password fields, never presses payment buttons, and never types or clicks inside a terminal.
        </Text>
        <View className="flex flex-row items-center gap-2">
          <Pressable onPress={() => void update({ confirm_sensitive: !cfg.confirm_sensitive })} disabled={busy} className={BTN}>
            <Text className="text-[#ececec]">{cfg.confirm_sensitive ? "On" : "Off"}</Text>
          </Pressable>
          <Text className="flex-1 text-[#b4b4b4]">Even in Automatic, ask first before things that are hard to undo (delete, send, install, close…).</Text>
        </View>
        <View className="flex flex-row items-center gap-2">
          <Pressable onPress={() => void update({ refine_pointing: !cfg.refine_pointing })} disabled={busy} className={BTN}>
            <Text className="text-[#ececec]">{cfg.refine_pointing ? "On" : "Off"}</Text>
          </Pressable>
          <Text className="flex-1 text-[#b4b4b4]">
            Double-check where Pacteus points: it asks the model which part of the screen holds the target and zooms in when its first guess disagrees.
            More accurate with small vision models; costs one or two extra looks per step.
          </Text>
        </View>
        <View className="space-y-1">
          <Text className="text-[#b4b4b4]">Give up after</Text>
          <Text className="text-[#8e8e8e]">
            A task can take as many steps as it needs. Only failures count: you will see “Retrying (1/{cfg.max_retries})” when something did not work.
          </Text>
          <Select value={String(cfg.max_retries)} onValueChange={(n) => void update({ max_retries: Number(n) })}>
            {(RETRIES.some(([n]) => n === cfg.max_retries) ? RETRIES : ([[cfg.max_retries, `${cfg.max_retries} failed tries`], ...RETRIES] as [number, string][])).map(([n, l]) => (
              <SelectOption key={n} value={String(n)}>
                {l}
              </SelectOption>
            ))}
          </Select>
        </View>
      </View>

      <View className={CARD}>
        <View className="flex flex-row items-center gap-2">
          <Pressable onPress={() => void update({ integrations: !cfg.integrations })} disabled={busy} className={BTN}>
            <Text className="text-[#ececec]">{cfg.integrations ? "On" : "Off"}</Text>
          </Pressable>
          <Text className="flex-1 text-[#b4b4b4]">
            App integrations: for apps that have one, Pacteus uses the app's own shortcuts and commands, which is faster and more exact. It looks at the
            screen for every other app, and for the parts of a task that need eyes (such as finding a picture).
          </Text>
        </View>
        {integ?.items.map((i) => (
          <View key={i.id} className="flex flex-row items-start gap-2">
            <Pressable
              onPress={() =>
                void update({
                  disabled_integrations: i.enabled ? [...cfg.disabled_integrations, i.id] : cfg.disabled_integrations.filter((x) => x !== i.id),
                })
              }
              disabled={busy || !cfg.integrations}
              className={BTN}
            >
              <Text className="text-[#ececec]">{i.enabled ? "On" : "Off"}</Text>
            </Pressable>
            <View className="flex-1">
              <Text className="text-[#ececec]">
                {i.name}
                <Text className="text-[#8e8e8e]">{`  v${i.version} · ${i.trusted ? "built in" : "yours"} · ${i.actions.length} actions`}</Text>
              </Text>
              <Text className="text-[#8e8e8e]">
                {i.description}
                {i.runs_programs ? " Can start programs." : ""}
              </Text>
            </View>
          </View>
        ))}
        {integ?.problems?.length ? (
          <View className="space-y-1">
            <Text className="text-amber-200">Some integration files were skipped:</Text>
            {integ.problems.map((p, n) => (
              <Text key={n} className="text-amber-200/80">
                {p}
              </Text>
            ))}
          </View>
        ) : null}
        <View className="flex flex-row items-center gap-2">
          <Pressable onPress={() => void update({ integration_commands: !cfg.integration_commands })} disabled={busy} className={BTN}>
            <Text className="text-[#ececec]">{cfg.integration_commands ? "On" : "Off"}</Text>
          </Pressable>
          <Text className="flex-1 text-[#b4b4b4]">
            Let integrations I added myself start programs. Off by default: files you add can press shortcuts, but cannot run commands until you allow it.
          </Text>
        </View>
        {integ ? (
          <Text className="text-[#8e8e8e]">
            Your own integrations go in {integ.folder}. The format is written for people and for AI assistants in docs/INTEGRATIONS.md.
          </Text>
        ) : null}
      </View>

      <View className={CARD}>
        <Text className="text-[#b4b4b4]">Model that sees the screen</Text>
        <View className="flex flex-row flex-wrap gap-2">
          {(["auto", ...providers.map((p) => p.id)] as (LLMProviderId | "auto")[]).map((id) => (
            <Pressable
              key={id}
              onPress={() => void update({ vision_provider: id }, true)}
              disabled={busy}
              className={`px-3 py-1.5 rounded-lg border ${cfg.vision_provider === id ? "bg-[#ececec] border-[#ececec]" : "bg-[#303030] border-white/[0.08]"}`}
            >
              <Text className={`text-xs ${cfg.vision_provider === id ? "text-[#202123] font-medium" : "text-[#b4b4b4]"}`}>
                {id === "auto" ? "Same as chat" : label(id)}
              </Text>
            </Pressable>
          ))}
        </View>

        <View className="space-y-1">
          <Text className="text-[#b4b4b4]">Model</Text>
          <Select value={cfg.vision_model} onValueChange={(m) => void update({ vision_model: m })} disabled={busy || loadingModels || !models?.ok}>
            <SelectOption value="">{`Default for ${v.provider_label} (${v.uses_chat_model ? v.model : v.model})`}</SelectOption>
            {choices.map((m) => (
              <SelectOption key={m.id} value={m.id}>
                {m.vision ? `${m.id}  ·  reads images` : m.id}
              </SelectOption>
            ))}
          </Select>
          {loadingModels ? <Text className="text-[#8e8e8e]">Checking {v.provider_label}…</Text> : null}
          {models && !models.ok ? <Text className="text-amber-200">{models.error}</Text> : null}
        </View>

        {v.looks_capable ? (
          <Text className="text-emerald-300">{v.model} looks able to read images.</Text>
        ) : (
          <View className="flex flex-row items-start gap-2 rounded-lg px-3 py-2 bg-amber-950/40 border border-amber-600/40">
            <AlertTriangle className="w-3.5 h-3.5 text-amber-300 mt-0.5" />
            <Text className="flex-1 text-amber-200">
              {v.model} may not be able to read images. Choose a vision model (for example a Qwen-VL or Gemma 3 in LM Studio, or a GPT, Claude or Gemini
              model). If it cannot, the assistant tells you so.
            </Text>
          </View>
        )}
        {v.sends_to_cloud ? (
          <View className="flex flex-row items-start gap-2 rounded-lg px-3 py-2 bg-amber-950/40 border border-amber-600/40">
            <AlertTriangle className="w-3.5 h-3.5 text-amber-300 mt-0.5" />
            <Text className="flex-1 text-amber-200">
              Screenshots are sent to {v.provider_label} while the assistant is working. Windows of apps on your private-apps list are never sent. Choose a
              local vision model to keep everything on this machine.
            </Text>
          </View>
        ) : (
          <Text className="text-emerald-300">Runs on your machine. Screenshots never leave it.</Text>
        )}
        {!v.ready ? <Text className="text-amber-200">Add your {v.provider_label} API key in the “AI model” tab first. It is reused here.</Text> : null}
      </View>

      <View className={CARD}>
        <Text className="text-[#b4b4b4]">Tune for this model</Text>
        <Text className="text-[#8e8e8e]">
          Every vision model is different: how big a screenshot it can read, how it writes a position, whether structured output slows it down, how precisely it
          points. Pacteus measures this once on generated test screens (about 20–30 looks, a few minutes on a local model) and then adapts on its own. Nothing to
          configure by hand.
        </Text>
        {tune?.state === "running" ? (
          <View className="space-y-2">
            <Text className="text-[#ececec]">
              {tune.phase || "Starting"}… look {Math.min(tune.done + 1, tune.total)} of about {tune.total}
            </Text>
            <View className="h-1.5 rounded-full bg-[#303030] overflow-hidden">
              <View className="h-1.5 rounded-full bg-emerald-400" style={{ width: `${Math.round((tune.done / Math.max(tune.total, 1)) * 100)}%` }} />
            </View>
            <Pressable onPress={() => void stopTune()} className={BTN}>
              <Text className="text-[#ececec]">Stop</Text>
            </Pressable>
          </View>
        ) : (
          <View className="flex flex-row flex-wrap items-center gap-2">
            <Pressable onPress={() => void startTune()} disabled={!v.ready} className={BTN}>
              <Text className="text-[#ececec]">{cfg.tuning ? "Tune again" : "Tune now"}</Text>
            </Pressable>
            {cfg.tuning ? (
              <Pressable onPress={() => void forgetTune()} className={BTN}>
                <Text className="text-[#ececec]">Forget</Text>
              </Pressable>
            ) : null}
            <Pressable onPress={() => void update({ adapt_to_model: !cfg.adapt_to_model })} disabled={busy} className={BTN}>
              <Text className="text-[#ececec]">Adapt automatically: {cfg.adapt_to_model ? "On" : "Off"}</Text>
            </Pressable>
          </View>
        )}
        {tune?.state === "error" ? <Text className="text-amber-200">{tune.error}</Text> : null}
        {tune?.state === "cancelled" ? <Text className="text-[#8e8e8e]">Stopped. Nothing was saved.</Text> : null}
        {cfg.tuning ? (
          <View className="rounded-lg px-3 py-2 bg-emerald-950/30 border border-emerald-600/30 space-y-1">
            <Text className="text-emerald-300">Tuned for {v.model}{cfg.tuning.step_s ? ` · about ${cfg.tuning.step_s}s per step` : ""}</Text>
            <Text className="text-[#b4b4b4]">
              Picture {cfg.tuning.max_side}px · output {cfg.tuning.format === "schema" ? "structured" : cfg.tuning.format === "object" ? "JSON mode" : "plain"} ·
              positions {cfg.tuning.coords} · pointing {cfg.tuning.pointing === "direct" ? "its own" : cfg.tuning.pointing === "verify" ? "checked on a grid" : "grid + zoom"}
            </Text>
            {cfg.tuning.notes.map((n) => (
              <Text key={n} className="text-[#8e8e8e]">• {n}</Text>
            ))}
          </View>
        ) : tune?.state !== "running" ? (
          <Text className="text-[#8e8e8e]">Not tuned yet: the defaults are used.</Text>
        ) : null}
        {tune && tune.lines.length > 0 && tune.state !== "idle" ? (
          <Text className="font-mono text-[#8e8e8e]">{tune.lines.join("\n")}</Text>
        ) : null}
      </View>

      {desktop ? (
        <View className={CARD}>
          <Text className="text-[#ececec] font-semibold">This computer</Text>
          {as && !as.global_hotkey_supported ? (
            <View className="rounded-lg px-3 py-2 bg-amber-950/40 border border-amber-600/40 space-y-1">
              <Text className="text-amber-200">
                This desktop session does not allow a global hotkey (typical on Wayland). Bind a key in your desktop's keyboard settings to this command:
              </Text>
              <Text className="font-mono text-[#ececec]">{as.trigger_command}</Text>
              <Text className="text-amber-200">On GNOME, run <Text className="font-mono">bash tools/bind-assist-hotkey.sh</Text> to do it for you.</Text>
            </View>
          ) : null}
          <View className="flex flex-row items-center gap-2">
            <TextInput
              value={hotkey}
              onChangeText={setHotkey}
              placeholder={as?.default_hotkey ?? "Ctrl+Alt+A"}
              autoCapitalize="none"
              autoCorrect={false}
              className={`flex-1 ${INPUT}`}
            />
            <Pressable onPress={() => setHkEnabled((x) => !x)} className={BTN}>
              <Text className="text-[#ececec]">{hkEnabled ? "Enabled" : "Disabled"}</Text>
            </Pressable>
            <Pressable onPress={() => void saveDesktop({})} className="px-4 py-1.5 rounded-lg bg-[#ececec]">
              <Text className="text-[#202123] font-medium">Save</Text>
            </Pressable>
          </View>
          {as?.hotkey_error ? <Text className="text-rose-300">{as.hotkey_error}</Text> : null}

          <View className="space-y-1">
            <Text className="text-[#b4b4b4]">How Pacteus moves the mouse and types</Text>
            <Select value={as?.input ?? "auto"} onValueChange={(i) => void saveDesktop({ input: i as AssistSettings["input"] })}>
              {INPUTS.map(([i, l]) => (
                <SelectOption key={i} value={i}>
                  {l}
                </SelectOption>
              ))}
            </Select>
            <Text className="text-[#8e8e8e]">
              The desktop portal asks for your approval once and remembers it. xdotool (X11) and ydotool never ask.
            </Text>
          </View>

          <View className="flex flex-row flex-wrap items-center gap-2">
            <Pressable onPress={() => void check()} disabled={checking} className={BTN}>
              <Text className="text-[#ececec]">{checking ? "Checking…" : "Check setup"}</Text>
            </Pressable>
            <Pressable onPress={() => void grant()} disabled={granting} className={BTN}>
              <Text className="text-[#ececec]">{granting ? "Waiting for approval…" : "Approve desktop control"}</Text>
            </Pressable>
            <Pressable onPress={() => void invokeDesktopStrict("assist_forget_approval").then(() => check()).catch(() => {})} className={BTN}>
              <Text className="text-[#ececec]">Forget saved approval</Text>
            </Pressable>
            <Pressable onPress={() => void invokeDesktopStrict("assist_toggle").catch(() => {})} className={BTN}>
              <Text className="text-[#ececec]">Try it now</Text>
            </Pressable>
          </View>

          {status ? (
            <View className="space-y-1">
              <Text className={status.screenpipe_ok ? "text-emerald-300" : "text-rose-300"}>{status.screenpipe_message}</Text>
              <Text className={status.overlay_ok ? "text-emerald-300" : "text-amber-200"}>{status.overlay_message}</Text>
              <Text className={status.backends.length ? "text-emerald-300" : "text-rose-300"}>
                {status.backends.length
                  ? `Input: ${status.backends.join(" → ")} (${status.session} session).${status.has_saved_approval ? " Approval saved." : ""}`
                  : "No way to control the mouse found. Install xdotool (X11) or ydotool."}
              </Text>
            </View>
          ) : null}
        </View>
      ) : (
        <Text className="text-[#8e8e8e]">The hotkey, cursor and approvals live in the desktop app. Open Pacteus on your computer to set them up.</Text>
      )}

      {msg ? (
        <View className={`px-3 py-2 rounded border ${msg.kind === "ok" ? "bg-emerald-950/30 border-emerald-700/30" : "bg-rose-950/30 border-rose-700/40"}`}>
          <Text className={msg.kind === "ok" ? "text-emerald-300" : "text-rose-300"}>{msg.text}</Text>
        </View>
      ) : null}
    </View>
  );
}
