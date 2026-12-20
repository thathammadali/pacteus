import React, { useState } from "react";
import { apiFetch } from "@pacteus/api";
import { Pressable, ScrollView, Text, View } from "../ui";
import { RefreshCw } from "../ui/icons";

interface ScriptResult {
  id: string;
  title: string;
  exit_code: number | null;
  ok: boolean;
  output: string;
  truncated: boolean;
  took_ms: number;
}

const CHECKS = [
  {
    id: "doctor",
    title: "doctor.sh",
    about: "Is everything installed and running? Checks the toolchain, services, database, voice and the screen assistant. Changes nothing.",
    run: "Run doctor",
  },
  {
    id: "diagnose",
    title: "diagnose.sh",
    about: "A redacted report for debugging: service state, versions, model and voice settings, recent errors. Tokens and keys are removed.",
    run: "Run diagnose",
  },
] as const;

const BTN = "px-3 py-1.5 rounded-lg bg-[#303030] border border-white/[0.08]";

/** Settings → Diagnostics: runs tools/doctor.sh and tools/diagnose.sh on the machine the server runs on and shows their output. */
export function DiagnosticsPanel({ serverJson }: { serverJson: Record<string, unknown> | null }) {
  const [results, setResults] = useState<Record<string, ScriptResult | undefined>>({});
  const [running, setRunning] = useState<string | null>(null);
  const [errors, setErrors] = useState<Record<string, string | undefined>>({});
  const [copied, setCopied] = useState<string | null>(null);
  const [showJson, setShowJson] = useState(false);

  async function run(id: string) {
    setRunning(id);
    setErrors((e) => ({ ...e, [id]: undefined }));
    try {
      const r = await apiFetch<ScriptResult>(`/api/v1/diagnostics/scripts/${id}`, { method: "POST" });
      setResults((s) => ({ ...s, [id]: r }));
    } catch (e) {
      setErrors((s) => ({ ...s, [id]: e instanceof Error ? e.message : "The check could not be run." }));
    } finally {
      setRunning(null);
    }
  }

  async function copy(id: string, text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(id);
      setTimeout(() => setCopied((c) => (c === id ? null : c)), 1500);
    } catch {
      /* clipboard not available: the text can still be selected */
    }
  }

  return (
    <View className="space-y-4 text-xs">
      <Text className="text-[#8e8e8e]">
        These run the health scripts from the Pacteus folder on the computer where the server runs. Run one, read the result, and send the diagnose output
        if something needs fixing.
      </Text>
      {CHECKS.map((c) => {
        const r = results[c.id];
        const err = errors[c.id];
        const busy = running === c.id;
        return (
          <View key={c.id} className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-2">
            <View className="flex flex-row items-start justify-between gap-3">
              <View className="flex-1 space-y-0.5">
                <Text className="text-[#ececec] font-semibold font-mono">{c.title}</Text>
                <Text className="text-[#8e8e8e]">{c.about}</Text>
              </View>
              <Pressable onPress={() => void run(c.id)} disabled={running !== null} className="px-3 py-1.5 rounded-lg bg-[#ececec] flex flex-row items-center gap-1.5">
                <RefreshCw className="w-3.5 h-3.5 text-[#202123]" />
                <Text className="text-[#202123] font-medium">{busy ? "Running…" : c.run}</Text>
              </Pressable>
            </View>
            {err ? <Text className="text-rose-300">{err}</Text> : null}
            {r ? (
              <View className="space-y-1.5">
                <View className="flex flex-row items-center justify-between">
                  <Text className={r.ok ? "text-emerald-300" : "text-amber-200"}>
                    {r.ok ? "Finished without problems" : r.exit_code === null ? "Stopped" : `Finished with problems (exit ${r.exit_code})`} · {(r.took_ms / 1000).toFixed(1)} s
                  </Text>
                  <Pressable onPress={() => void copy(c.id, r.output)} className={BTN}>
                    <Text className="text-[#ececec]">{copied === c.id ? "Copied" : "Copy"}</Text>
                  </Pressable>
                </View>
                <ScrollView className="max-h-80 overflow-auto bg-[#171717] border border-white/[0.06] rounded-lg p-2.5">
                  <Text className="font-mono text-[11px] text-[#d4d4d4] whitespace-pre">{r.output || "(no output)"}</Text>
                </ScrollView>
                {r.truncated ? <Text className="text-[#8e8e8e]">Only the last part is shown.</Text> : null}
              </View>
            ) : null}
          </View>
        );
      })}

      {serverJson ? (
        <View className="space-y-1.5">
          <Pressable onPress={() => setShowJson((v) => !v)} className={`self-start ${BTN}`}>
            <Text className="text-[#ececec]">{showJson ? "Hide" : "Show"} server status (JSON)</Text>
          </Pressable>
          {showJson ? (
            <Text className="text-[11px] bg-[#202123] border border-white/[0.08] rounded-xl p-3 text-[#b4b4b4] overflow-x-auto max-h-96 font-mono whitespace-pre">
              {JSON.stringify(serverJson, null, 2)}
            </Text>
          ) : null}
        </View>
      ) : null}
    </View>
  );
}
