import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  apiFetch,
  type BuiltinEmbedding,
  type LLMConfig,
  type LLMConfigUpdate,
  type LLMProviderId,
  type LLMProviderInfo,
  type LLMTestResult,
} from "@pacteus/api";
import { Pressable, Select, SelectOption, Text, TextInput, View } from "../ui";
import { TextTuningCard } from "./TextTuningCard";
import { AlertTriangle, Loader2 } from "../ui/icons";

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

const EMBEDDING_CHOICES: { value: string; label: string }[] = [
  { value: "auto", label: "Built-in on this server (recommended)" },
  { value: "off", label: "Off (keyword search only, saves CPU)" },
  { value: "lmstudio", label: "LM Studio's embedding API" },
  { value: "ollama", label: "Ollama's embedding API" },
  { value: "openai", label: "OpenAI's embedding API" },
  { value: "gemini", label: "Google Gemini's embedding API" },
];
const KEEP_LOADED: [number, string][] = [
  [0, "Unload right after each use (least memory, slower)"],
  [60, "1 minute"],
  [120, "2 minutes"],
  [600, "10 minutes"],
  [1800, "30 minutes (fastest, uses memory longer)"],
];
const BTN = "px-3 py-1.5 rounded-lg bg-[#303030] border border-white/[0.1] disabled:opacity-40";

/** Can the selected vendor be reached right now? Everything else on this screen depends on it. */
type Conn =
  | { state: "checking" }
  | { state: "nokey" }
  | { state: "down"; error: string }
  | { state: "ok"; models: string[]; embeddingModels: string[]; latency?: number };

/** Settings → AI model: pick the vendor (LM Studio, Ollama, OpenAI, Claude, Gemini, Mistral, OpenRouter, Groq), model, endpoint and key. */
export function LLMSettingsPanel() {
  const [providers, setProviders] = useState<LLMProviderInfo[]>([]);
  const [cfg, setCfg] = useState<LLMConfig | null>(null);
  const [selected, setSelected] = useState<LLMProviderId>("lmstudio");
  const [model, setModel] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState(""); // only ever holds what the user just typed
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [embChoice, setEmbChoice] = useState("auto");
  const [embModel, setEmbModel] = useState("");
  const [busy, setBusy] = useState<null | "test" | "deep" | "save">(null);
  const [test, setTest] = useState<LLMTestResult | null>(null);
  const [conn, setConn] = useState<Conn>({ state: "checking" });
  const checkSeq = useRef(0);
  const poll = useRef<ReturnType<typeof setInterval> | null>(null);
  const [msg, setMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  const hydrate = useCallback((c: LLMConfig, which: LLMProviderId) => {
    const p = c.providers[which];
    setSelected(which);
    setModel(p.model);
    setBaseUrl(p.base_url);
    setApiKey("");
    setTest(null);
  }, []);

  const pickVendor = (which: LLMProviderId) => {
    if (!cfg) return;
    hydrate(cfg, which);
  };

  useEffect(() => {
    (async () => {
      try {
        const [list, c] = await Promise.all([
          apiFetch<LLMProviderInfo[]>("/api/v1/llm/providers"),
          apiFetch<LLMConfig>("/api/v1/llm/config"),
        ]);
        setProviders(list);
        setCfg(c);
        hydrate(c, c.provider);
        setEmbChoice(c.embedding_provider_choice === "builtin" ? "auto" : c.embedding_provider_choice);
        setEmbModel(c.embedding_model);
      } catch (e) {
        setMsg({ kind: "err", text: errText(e) });
      }
    })();
  }, [hydrate]);

  const info = useMemo(() => providers.find((p) => p.id === selected), [providers, selected]);
  const pcfg = cfg?.providers[selected];
  const isActive = cfg?.provider === selected;
  const keyReady = !info?.needs_key || !!apiKey.trim() || !!pcfg?.has_key;
  const online = conn.state === "ok";

  /** Ask the vendor for its model list. Runs when the vendor changes and on "Check connection". */
  const check = useCallback(async () => {
    const seq = ++checkSeq.current;
    if (!info) return;
    if (info.needs_key && !apiKey.trim() && !pcfg?.has_key) {
      setConn({ state: "nokey" });
      return;
    }
    setConn({ state: "checking" });
    try {
      const res = await apiFetch<LLMTestResult>("/api/v1/llm/test", {
        method: "POST",
        body: JSON.stringify({
          provider: selected,
          base_url: baseUrl.trim() || undefined,
          api_key: apiKey.trim() || undefined,
        }),
      });
      if (seq !== checkSeq.current) return; // the user already switched vendor
      if (!res.ok) {
        setConn({ state: "down", error: res.error ?? "Connection failed" });
        return;
      }
      setConn({ state: "ok", models: res.models, embeddingModels: res.embedding_models, latency: res.latency_ms });
      // keep the selection valid: saved/default model if the vendor offers it, else its first model
      setModel((cur) => (res.models.length === 0 || res.models.includes(cur) ? cur : res.models.includes(info.default_model) ? info.default_model : res.models[0]));
    } catch (e) {
      if (seq === checkSeq.current) setConn({ state: "down", error: errText(e) });
    }
  }, [info, selected, baseUrl, apiKey, pcfg?.has_key]);

  useEffect(() => {
    if (cfg && info) void check();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected, cfg === null, info?.id]);

  useEffect(
    () => () => {
      if (poll.current) clearInterval(poll.current);
    },
    [],
  );

  /** The memory card applies each change at once (it is independent of the chat model's Save). */
  async function applyMemory(change: LLMConfigUpdate, note?: string) {
    setMsg(null);
    try {
      const c = await apiFetch<LLMConfig>("/api/v1/llm/config", { method: "PUT", body: JSON.stringify(change) });
      setCfg(c);
      setEmbChoice(c.embedding_provider_choice === "builtin" ? "auto" : c.embedding_provider_choice);
      setEmbModel(c.embedding_model);
      if (note) setMsg({ kind: "ok", text: note });
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    }
  }

  async function downloadEmbedder() {
    setMsg(null);
    try {
      const st = await apiFetch<BuiltinEmbedding>("/api/v1/llm/embeddings/prepare", { method: "POST" });
      setCfg((c) => (c ? { ...c, builtin_embedding: { ...c.builtin_embedding, ...st } } : c));
      if (poll.current) clearInterval(poll.current);
      poll.current = setInterval(async () => {
        try {
          const s2 = await apiFetch<BuiltinEmbedding>("/api/v1/llm/embeddings/status");
          setCfg((c) => (c ? { ...c, builtin_embedding: { ...c.builtin_embedding, ...s2 } } : c));
          if (s2.state !== "downloading") {
            if (poll.current) clearInterval(poll.current);
          }
        } catch {
          /* keep polling */
        }
      }, 2000);
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    }
  }

  async function runTest(deep: boolean) {
    if (!deep) {
      setBusy("test");
      setTest(null);
      await check();
      setBusy(null);
      return;
    }
    setBusy("deep");
    setMsg(null);
    try {
      const res = await apiFetch<LLMTestResult>("/api/v1/llm/test", {
        method: "POST",
        body: JSON.stringify({
          provider: selected,
          base_url: baseUrl.trim() || undefined,
          api_key: apiKey.trim() || undefined,
          model: model.trim() || undefined,
          deep,
        }),
      });
      setTest(res);
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    } finally {
      setBusy(null);
    }
  }

  async function save() {
    setBusy("save");
    setMsg(null);
    try {
      const body: LLMConfigUpdate = {
        provider: selected,
        model: model.trim(),
        base_url: baseUrl.trim() === info?.default_base_url ? "" : baseUrl.trim(),
      };
      if (apiKey.trim()) body.api_key = apiKey.trim();
      const c = await apiFetch<LLMConfig>("/api/v1/llm/config", { method: "PUT", body: JSON.stringify(body) });
      setCfg(c);
      hydrate(c, c.provider);
      setMsg({ kind: "ok", text: `Now using ${info?.label ?? selected} · ${c.model}. Applies immediately, no restart needed.` });
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    } finally {
      setBusy(null);
    }
  }

  async function removeKey() {
    setBusy("save");
    try {
      const c = await apiFetch<LLMConfig>("/api/v1/llm/config", {
        method: "PUT",
        body: JSON.stringify({ provider: cfg?.provider === selected ? selected : undefined, api_key: "" } satisfies LLMConfigUpdate),
      });
      setCfg(c);
      setMsg({ kind: "ok", text: "Saved key removed." });
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    } finally {
      setBusy(null);
    }
  }

  if (!cfg || providers.length === 0) {
    return <Text className="text-xs text-[#8e8e8e]">{msg ? msg.text : "Loading model settings…"}</Text>;
  }

  return (
    <View className="space-y-4 text-xs">
      <View className="space-y-1">
        <Text className="text-[#ececec] font-semibold">Model provider</Text>
        <Text className="text-[#8e8e8e]">
          Currently using {providers.find((p) => p.id === cfg.provider)?.label} · {cfg.model}
        </Text>
      </View>

      <View className="flex flex-row flex-wrap gap-2">
        {providers.map((p) => (
          <Pressable
            key={p.id}
            onPress={() => pickVendor(p.id)}
            className={`px-3 py-1.5 rounded-lg border ${
              selected === p.id ? "bg-[#ececec] border-[#ececec]" : "bg-[#303030] border-white/[0.08]"
            }`}
          >
            <Text className={`text-xs ${selected === p.id ? "text-[#202123] font-medium" : "text-[#b4b4b4]"}`}>
              {p.label}
              {cfg.provider === p.id ? "  ●" : ""}
            </Text>
          </Pressable>
        ))}
      </View>

      {info ? (
        <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-3">
          <View
            className={`flex flex-row items-start gap-2 rounded-lg px-3 py-2 ${
              info.kind === "cloud" ? "bg-amber-950/40 border border-amber-600/40" : "bg-emerald-950/30 border border-emerald-700/30"
            }`}
          >
            {info.kind === "cloud" ? <AlertTriangle className="w-3.5 h-3.5 text-amber-300 mt-0.5" /> : null}
            <Text className={`flex-1 ${info.kind === "cloud" ? "text-amber-200" : "text-emerald-300"}`}>
              {info.note}
              {info.kind === "cloud" ? " Your activity and screen context can appear in those prompts." : ""}
            </Text>
          </View>

          <View
            className={`flex flex-row items-center gap-2 rounded-lg px-3 py-2 border ${
              conn.state === "ok"
                ? "bg-emerald-950/30 border-emerald-700/30"
                : conn.state === "checking"
                  ? "bg-[#2a2b2e] border-white/[0.1]"
                  : "bg-rose-950/30 border-rose-700/40"
            }`}
          >
            {conn.state === "checking" ? <Loader2 className="w-3.5 h-3.5 text-[#b4b4b4]" /> : null}
            <Text
              className={`flex-1 ${conn.state === "ok" ? "text-emerald-300" : conn.state === "checking" ? "text-[#b4b4b4]" : "text-rose-300"}`}
            >
              {conn.state === "checking"
                ? `Checking ${info.label}…`
                : conn.state === "nokey"
                  ? `Add your ${info.label} API key below, then press “Check connection”.`
                  : conn.state === "down"
                    ? `${info.label} is not reachable: ${conn.error}`
                    : `${info.label} is reachable${conn.latency != null ? ` (${conn.latency} ms)` : ""} · ${conn.models.length} model${
                        conn.models.length === 1 ? "" : "s"
                      } available`}
            </Text>
          </View>

          <View className="space-y-1">
            <Text className="text-[#b4b4b4]">Model</Text>
            <Select
              value={model}
              onValueChange={setModel}
              disabled={!online || conn.models.length === 0}
              placeholder={online ? "Choose a model" : "Connect to choose a model"}
            >
              {(online
                ? conn.models.includes(model) || !model
                  ? conn.models
                  : [model, ...conn.models]
                : model
                  ? [model]
                  : []
              ).map((m) => (
                <SelectOption key={m} value={m}>
                  {m}
                </SelectOption>
              ))}
            </Select>
            {online && conn.models.length === 0 ? (
              <Text className="text-amber-200">
                {info.label} did not list any models.{info.id === "lmstudio" ? " Download or load one in LM Studio, then check again." : ""}
              </Text>
            ) : null}
            {!online && conn.state !== "checking" ? (
              <Text className="text-[#8e8e8e]">Model and memory settings unlock once {info.label} is reachable.</Text>
            ) : null}
          </View>

          {info.needs_key ? (
            <View className="space-y-1">
              <Text className="text-[#b4b4b4]">API key</Text>
              <TextInput
                value={apiKey}
                onChangeText={setApiKey}
                secureTextEntry
                autoCapitalize="none"
                autoCorrect={false}
                placeholder={
                  pcfg?.key_source === "env"
                    ? `Provided by the server environment (${pcfg.key_hint ?? "set"})`
                    : pcfg?.has_key
                      ? `Saved (${pcfg.key_hint}). Type to replace.`
                      : "Paste your API key"
                }
                className="bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2 text-xs text-[#ececec]"
              />
              <Text className="text-[#8e8e8e]">
                Stored on the server only and never shown again. A key set in the server environment takes priority.
              </Text>
              {pcfg?.key_source === "saved" ? (
                <Pressable onPress={removeKey} className="self-start">
                  <Text className="text-rose-300 underline">Remove saved key</Text>
                </Pressable>
              ) : null}
            </View>
          ) : null}

          <Pressable onPress={() => setShowAdvanced((v) => !v)} className="self-start">
            <Text className="text-[#8e8e8e] underline">{showAdvanced ? "Hide" : "Show"} endpoint</Text>
          </Pressable>
          {showAdvanced ? (
            <View className="space-y-1">
              <Text className="text-[#b4b4b4]">Endpoint (OpenAI-compatible)</Text>
              <TextInput
                value={baseUrl}
                onChangeText={setBaseUrl}
                placeholder={info.default_base_url}
                autoCapitalize="none"
                autoCorrect={false}
                className="bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2 text-xs text-[#ececec]"
              />
              <Text className="text-[#8e8e8e]">
                Change this to reach {info.label} on another machine or through a proxy. It is called from the server, so
                “localhost” means the server.
              </Text>
            </View>
          ) : null}

          <View className="flex flex-row flex-wrap items-center gap-2">
            <Pressable
              onPress={() => runTest(false)}
              disabled={busy !== null || conn.state === "checking"}
              className="px-3 py-1.5 rounded-lg bg-[#303030] border border-white/[0.1] disabled:opacity-40"
            >
              <Text className="text-[#ececec]">{conn.state === "checking" ? "Checking…" : "Check connection"}</Text>
            </Pressable>
            <Pressable
              onPress={() => runTest(true)}
              disabled={busy !== null || !online}
              className="px-3 py-1.5 rounded-lg bg-[#303030] border border-white/[0.1] disabled:opacity-40"
            >
              <Text className="text-[#ececec]">{busy === "deep" ? "Calling model…" : "Test model (uses a few tokens)"}</Text>
            </Pressable>
            <Pressable
              onPress={save}
              disabled={busy !== null || !online}
              className="px-4 py-1.5 rounded-lg bg-[#ececec] disabled:opacity-40"
            >
              <Text className="text-[#202123] font-medium">{busy === "save" ? "Saving…" : isActive ? "Save" : "Save & use"}</Text>
            </Pressable>
            {busy ? <Loader2 className="w-3.5 h-3.5 text-[#b4b4b4]" /> : null}
          </View>

          {test?.completion_ok ? (
            <View className="rounded-lg px-3 py-2 border bg-emerald-950/30 border-emerald-700/30">
              <Text className="text-emerald-300">Model replied in {test.completion_ms} ms ({test.tokens} tokens).</Text>
            </View>
          ) : test && !test.ok && test.completion_ok === false ? (
            <View className="rounded-lg px-3 py-2 border bg-rose-950/30 border-rose-700/40">
              <Text className="text-rose-300">{test.error ?? "The model call failed"}</Text>
            </View>
          ) : null}
        </View>
      ) : null}

      <TextTuningCard
        local={providers.find((p) => p.id === cfg.provider)?.kind === "local"}
        online={online}
        adapt={cfg.adapt_text_to_model}
        onAdaptChange={(on) => void applyMemory({ adapt_text_to_model: on })}
      />

      <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-3">
        <Text className="text-[#ececec] font-semibold">Memory search (embeddings)</Text>
        <Text className="text-[#8e8e8e]">
          Memories live in the server's database and are embedded by the server itself, so LM Studio is only needed for the chat model.
          Changes here apply immediately.
        </Text>
        <Select
          value={embChoice}
          onValueChange={(v) => {
            setEmbChoice(v);
            void applyMemory({ embedding_provider: v });
          }}
          disabled={!online}
        >
          {EMBEDDING_CHOICES.map((c) => (
            <SelectOption key={c.value} value={c.value}>
              {c.label}
            </SelectOption>
          ))}
        </Select>

        {embChoice === "auto" || embChoice === "builtin" ? (
          <BuiltinEmbeddingControls
            be={cfg.builtin_embedding}
            disabled={!online}
            onModel={(m) => void applyMemory({ embedding_model: m }, "Embedding model changed. Older memories rank less accurately until they are saved again.")}
            onKeep={(n) => void applyMemory({ embedding_keep_loaded_s: n })}
            onDownload={() => void downloadEmbedder()}
          />
        ) : embChoice !== "off" ? (
          <View className="space-y-1">
            <Text className="text-[#b4b4b4]">Embedding model</Text>
            {online && embChoice === selected && conn.embeddingModels.length > 0 ? (
              <Select
                value={embModel}
                onValueChange={(m) => {
                  setEmbModel(m);
                  void applyMemory({ embedding_model: m });
                }}
              >
                {(conn.embeddingModels.includes(embModel) || !embModel ? conn.embeddingModels : [embModel, ...conn.embeddingModels]).map((m) => (
                  <SelectOption key={m} value={m}>
                    {m}
                  </SelectOption>
                ))}
              </Select>
            ) : (
              <View className="flex flex-row items-center gap-2">
                <TextInput
                  value={embModel}
                  onChangeText={setEmbModel}
                  editable={online}
                  placeholder="Embedding model"
                  autoCapitalize="none"
                  autoCorrect={false}
                  className="flex-1 bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2 text-xs text-[#ececec]"
                />
                <Pressable onPress={() => void applyMemory({ embedding_model: embModel.trim() })} disabled={!online} className={BTN}>
                  <Text className="text-[#ececec]">Apply</Text>
                </Pressable>
              </View>
            )}
            <Text className="text-[#8e8e8e]">
              Needs {cfg.embedding_dim}-dimension vectors, and the vendor must be reachable for memory to work. The built-in option has no such dependency.
            </Text>
          </View>
        ) : null}
      </View>

      {msg ? (
        <View
          className={`px-3 py-2 rounded border ${
            msg.kind === "ok" ? "bg-emerald-950/30 border-emerald-700/30" : "bg-rose-950/30 border-rose-700/40"
          }`}
        >
          <Text className={msg.kind === "ok" ? "text-emerald-300" : "text-rose-300"}>{msg.text}</Text>
        </View>
      ) : null}
    </View>
  );
}


function BuiltinEmbeddingControls(props: {
  be: BuiltinEmbedding;
  disabled: boolean;
  onModel: (m: string) => void;
  onKeep: (n: number) => void;
  onDownload: () => void;
}) {
  const { be, disabled } = props;
  const meta = be.models.find((m) => m.id === be.model);
  const downloading = be.state === "downloading";
  const keep: [number, string][] = KEEP_LOADED.some(([v]) => v === be.keep_loaded_s) ? KEEP_LOADED : [[be.keep_loaded_s, `${be.keep_loaded_s} s`], ...KEEP_LOADED];
  return (
    <View className="space-y-3">
      <View className="space-y-1">
        <Text className="text-[#b4b4b4]">Built-in embedding model</Text>
        <Select value={be.model} onValueChange={props.onModel} disabled={disabled}>
          {be.models.map((m) => (
            <SelectOption key={m.id} value={m.id}>
              {`${m.label} · ${m.size_mb} MB`}
            </SelectOption>
          ))}
        </Select>
        {meta ? <Text className="text-[#8e8e8e]">{meta.note}</Text> : null}
      </View>

      {!be.installed ? (
        <Text className="text-rose-300">
          Built-in memory search is not installed on the server. Run <Text className="font-mono">backend/.venv/bin/pip install fastembed</Text> and
          restart the backend.
        </Text>
      ) : (
        <View className="flex flex-row flex-wrap items-center gap-2">
          <Text className={be.downloaded ? "text-emerald-300" : "text-amber-200"}>
            {downloading ? be.message : be.downloaded ? "Model downloaded." : "Model not downloaded yet (memory search is keyword-only until it is)."}
          </Text>
          {!be.downloaded && !downloading ? (
            <Pressable onPress={props.onDownload} disabled={disabled} className={BTN}>
              <Text className="text-[#ececec]">Download model</Text>
            </Pressable>
          ) : null}
          {be.state === "error" ? <Text className="text-rose-300">{be.message}</Text> : null}
        </View>
      )}

      <View className="space-y-1">
        <Text className="text-[#b4b4b4]">Keep the model in memory</Text>
        <Select value={String(be.keep_loaded_s)} onValueChange={(v) => props.onKeep(Number(v))} disabled={disabled}>
          {keep.map(([v, l]) => (
            <SelectOption key={v} value={String(v)}>
              {l}
            </SelectOption>
          ))}
        </Select>
        <Text className="text-[#8e8e8e]">It is loaded only while memories are being searched or saved, then freed.</Text>
      </View>
    </View>
  );
}
