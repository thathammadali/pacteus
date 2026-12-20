import React, { useCallback, useEffect, useRef, useState } from "react";
import { apiFetch, type LLMTuneStatus } from "@pacteus/api";
import { Pressable, Text, View } from "../ui";

const BTN = "px-3 py-1.5 rounded-lg bg-[#303030] border border-white/[0.1] disabled:opacity-40";

const errText = (e: unknown): string => (e instanceof Error ? e.message : String(e));

/** Settings → AI model: measure the chat model on a slice of Pacteus's own benchmark and adapt to it (local models only). */
export function TextTuningCard(props: { local: boolean; online: boolean; adapt: boolean; onAdaptChange: (on: boolean) => void }) {
  const { local, online, adapt, onAdaptChange } = props;
  const [st, setSt] = useState<LLMTuneStatus | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const autoTried = useRef("");

  const refresh = useCallback(async () => {
    try {
      const s = await apiFetch<LLMTuneStatus>("/api/v1/llm/tune");
      setSt(s);
      return s;
    } catch {
      return null;
    }
  }, []);

  const start = useCallback(async () => {
    setErr(null);
    try {
      setSt(await apiFetch<LLMTuneStatus>("/api/v1/llm/tune", { method: "POST" }));
    } catch (e) {
      setErr(errText(e));
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (st?.state !== "running") return;
    const id = setInterval(() => void refresh(), 1500);
    return () => clearInterval(id);
  }, [st?.state, refresh]);

  // A local model is measured once, automatically (it costs nothing and nothing leaves this machine).
  useEffect(() => {
    if (!st || !local || !online || !adapt || st.profile || st.state === "running") return;
    const id = `${st.provider}|${st.model}`;
    if (autoTried.current === id) return;
    autoTried.current = id;
    void start();
  }, [st, local, online, adapt, start]);

  if (!local) return null;
  const p = st?.profile ?? null;
  const running = st?.state === "running";
  return (
    <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-3">
      <Text className="text-[#ececec] font-semibold">Tune for this model</Text>
      <Text className="text-[#8e8e8e]">
        Models differ in how they produce structured answers, whether they think out loud, and which sampling makes them write well. Pacteus runs a slice of its
        own benchmark on the model (about 40 calls, a minute or two), keeps the settings that scored best, and then adapts on its own. Nothing to configure by hand.
      </Text>
      {running && st ? (
        <View className="space-y-2">
          <Text className="text-[#ececec]">
            {st.phase || "Starting"}… call {Math.min(st.done + 1, st.total)} of about {st.total}
          </Text>
          <View className="h-1.5 rounded-full bg-[#303030] overflow-hidden">
            <View className="h-1.5 rounded-full bg-emerald-400" style={{ width: `${Math.round((st.done / Math.max(st.total, 1)) * 100)}%` }} />
          </View>
          <Pressable onPress={() => void apiFetch("/api/v1/llm/tune/cancel", { method: "POST" }).then(refresh)} className={BTN}>
            <Text className="text-[#ececec]">Stop</Text>
          </Pressable>
        </View>
      ) : (
        <View className="flex flex-row flex-wrap items-center gap-2">
          <Pressable onPress={() => void start()} disabled={!online} className={BTN}>
            <Text className="text-[#ececec]">{p ? "Tune again" : "Tune now"}</Text>
          </Pressable>
          {p ? (
            <Pressable onPress={() => void apiFetch("/api/v1/llm/tune", { method: "DELETE" }).then(refresh)} className={BTN}>
              <Text className="text-[#ececec]">Forget</Text>
            </Pressable>
          ) : null}
          <Pressable onPress={() => onAdaptChange(!adapt)} className={BTN}>
            <Text className="text-[#ececec]">Adapt automatically: {adapt ? "On" : "Off"}</Text>
          </Pressable>
        </View>
      )}
      {err ? <Text className="text-amber-200">{err}</Text> : null}
      {st?.state === "error" ? <Text className="text-amber-200">{st.error}</Text> : null}
      {st?.state === "cancelled" ? <Text className="text-[#8e8e8e]">Stopped. Nothing was saved.</Text> : null}
      {p ? (
        <View className="rounded-lg px-3 py-2 bg-emerald-950/30 border border-emerald-600/30 space-y-1">
          <Text className="text-emerald-300">
            Tuned for {st?.model}
            {p.score ? ` · ${p.score} benchmark cases right` : ""}
          </Text>
          <Text className="text-[#b4b4b4]">
            Structured output {p.structured === "native" ? "enforced by the server" : "checked by Pacteus"} · {p.no_think ? "told not to think out loud" : "answers directly"} ·
            sampling: {p.sampling ?? "default"}
          </Text>
          {p.notes.map((n) => (
            <Text key={n} className="text-[#8e8e8e]">• {n}</Text>
          ))}
        </View>
      ) : !running ? (
        <Text className="text-[#8e8e8e]">Not tuned yet: the defaults are used.</Text>
      ) : null}
      {st && st.lines.length > 0 && st.state !== "idle" ? <Text className="font-mono text-[#8e8e8e]">{st.lines.join("\n")}</Text> : null}
    </View>
  );
}
