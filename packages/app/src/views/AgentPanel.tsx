import React, { useCallback, useEffect, useState } from "react";
import { apiFetch, type AgentSettings, type MentorSignal } from "@pacteus/api";
import { Pressable, Select, SelectOption, Text, TextInput, View } from "../ui";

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

const INPUT = "bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2 text-xs text-[#ececec]";
const BTN = "px-3 py-1.5 rounded-lg bg-[#303030] border border-white/[0.1] disabled:opacity-40";
const CARD = "bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-3";

type Memory = { id: string; category: string; statement: string; status: string; created_at: string; memory_type_label?: string };

function Toggle({ on, label, hint, onChange }: { on: boolean; label: string; hint?: string; onChange: (v: boolean) => void }) {
  return (
    <Pressable onPress={() => onChange(!on)} className="flex flex-row items-start gap-2">
      <View className={`w-8 h-4 mt-0.5 rounded-full ${on ? "bg-emerald-500/80" : "bg-white/15"}`}>
        <View className={`w-4 h-4 rounded-full bg-white ${on ? "ml-4" : ""}`} />
      </View>
      <View className="flex-1">
        <Text className="text-[#ececec] text-xs">{label}</Text>
        {hint ? <Text className="text-[#8e8e8e] text-[11px]">{hint}</Text> : null}
      </View>
    </Pressable>
  );
}

/** Settings → Assistant: how much it does on its own, what it remembers, and the mentor. */
export function AgentPanel() {
  const [cfg, setCfg] = useState<AgentSettings | null>(null);
  const [about, setAbout] = useState("");
  const [memories, setMemories] = useState<Memory[]>([]);
  const [query, setQuery] = useState("");
  const [editing, setEditing] = useState<{ id: string; text: string } | null>(null);
  const [mentor, setMentor] = useState<{ summary: string; signals: MentorSignal[] } | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  const loadMemories = useCallback(async (q = "") => {
    const rows = q.trim()
      ? await apiFetch<Memory[]>(`/api/v1/memory/search?q=${encodeURIComponent(q.trim())}`)
      : await apiFetch<Memory[]>("/api/v1/memory?status=active");
    setMemories(rows.filter((m) => m.status === "active").slice(0, 200));
  }, []);

  const load = useCallback(async () => {
    try {
      const c = await apiFetch<AgentSettings>("/api/v1/agent/settings");
      setCfg(c);
      setAbout(c.about || "");
      await loadMemories();
      setMentor(await apiFetch<{ summary: string; signals: MentorSignal[] }>("/api/v1/agent/mentor"));
    } catch (e) {
      setMsg({ ok: false, text: errText(e) });
    }
  }, [loadMemories]);
  useEffect(() => {
    void load();
  }, [load]);

  async function save(patch: Partial<AgentSettings> | Record<string, unknown>) {
    setBusy(true);
    setMsg(null);
    try {
      const c = await apiFetch<AgentSettings>("/api/v1/agent/settings", { method: "PUT", body: JSON.stringify(patch) });
      setCfg(c);
    } catch (e) {
      setMsg({ ok: false, text: errText(e) });
    } finally {
      setBusy(false);
    }
  }

  async function forget(id: string) {
    try {
      await apiFetch(`/api/v1/agent/memory/${id}`, { method: "DELETE" });
      setMemories((m) => m.filter((x) => x.id !== id));
    } catch (e) {
      setMsg({ ok: false, text: errText(e) });
    }
  }

  async function saveEdit() {
    if (!editing) return;
    try {
      await apiFetch(`/api/v1/agent/memory/${editing.id}`, { method: "PATCH", body: JSON.stringify({ statement: editing.text }) });
      setEditing(null);
      await loadMemories(query);
    } catch (e) {
      setMsg({ ok: false, text: errText(e) });
    }
  }

  async function checkIn() {
    setBusy(true);
    try {
      const r = await apiFetch<{ sent: boolean; message: string | null }>("/api/v1/agent/mentor/check-in", { method: "POST" });
      setMsg({ ok: true, text: r.sent ? `Sent: ${r.message}` : "Nothing worth raising right now (or a follow-up is still waiting for your answer)." });
    } catch (e) {
      setMsg({ ok: false, text: errText(e) });
    } finally {
      setBusy(false);
    }
  }

  if (!cfg) return <Text className="text-xs text-[#8e8e8e]">{msg ? msg.text : "Loading…"}</Text>;
  const m = cfg.mentor;

  return (
    <View className="space-y-4 text-xs">
      {msg ? <Text className={msg.ok ? "text-emerald-300 text-xs" : "text-rose-300 text-xs"}>{msg.text}</Text> : null}

      <View className={CARD}>
        <Text className="text-[#ececec] font-medium">What it does on its own</Text>
        <Text className="text-[#b4b4b4]">
          In chat and voice, Pacteus keeps your records itself: tasks, reminders, goals, memories, core evidence, decisions, money. It looks things up
          before answering and uses your connected tools (MCP).
        </Text>
        <Select value={cfg.autonomy} onValueChange={(v) => void save({ autonomy: v })}>
          <SelectOption value="undo">Do it, and show Undo (recommended)</SelectOption>
          <SelectOption value="ask">Ask first (approval cards, as Permissions say)</SelectOption>
        </Select>
        <Text className="text-[#8e8e8e]">Constitution rules always wait for your approval, and so do tools that change things outside Pacteus.</Text>
      </View>

      <View className={CARD}>
        <Text className="text-[#ececec] font-medium">Memory</Text>
        <Toggle
          on={cfg.memory}
          label="Keep memory up to date after each message"
          hint="After it replies, a short pass saves new facts, corrects old ones and forgets wrong ones (shown in the chat with Undo). Earlier chats become searchable."
          onChange={(v) => void save({ memory: v })}
        />
        <Text className="text-[#b4b4b4]">About you (always in its mind; it rewrites this when something important changes)</Text>
        <TextInput value={about} onChangeText={setAbout} multiline rows={5} placeholder="Nothing yet. It fills in as you talk." className={INPUT} />
        <Pressable onPress={() => void save({ about })} disabled={busy || about === (cfg.about || "")} className={`${BTN} self-start`}>
          <Text className="text-[#ececec]">Save summary</Text>
        </Pressable>

        <View className="flex flex-row gap-2">
          <TextInput value={query} onChangeText={setQuery} onSubmitEditing={() => void loadMemories(query)} placeholder="Search memories…" className={`${INPUT} flex-1`} />
          <Pressable onPress={() => void loadMemories(query)} className={BTN}>
            <Text className="text-[#ececec]">Search</Text>
          </Pressable>
        </View>
        <Text className="text-[#8e8e8e]">{memories.length} saved memories{query ? " match" : ""}.</Text>
        {memories.map((mem) => (
          <View key={mem.id} className="flex flex-row items-start gap-2">
            {editing?.id === mem.id ? (
              <>
                <TextInput value={editing.text} onChangeText={(t) => setEditing({ id: mem.id, text: t })} className={`${INPUT} flex-1`} />
                <Pressable onPress={() => void saveEdit()} className={BTN}>
                  <Text className="text-[#ececec]">Save</Text>
                </Pressable>
                <Pressable onPress={() => setEditing(null)} className={BTN}>
                  <Text className="text-[#ececec]">Cancel</Text>
                </Pressable>
              </>
            ) : (
              <>
                <Text className="flex-1 text-[#ececec]">
                  {mem.statement}
                  <Text className="text-[#8e8e8e]">{`  ${mem.memory_type_label || mem.category.replace(/_/g, " ")}`}</Text>
                </Text>
                <Pressable onPress={() => setEditing({ id: mem.id, text: mem.statement })} className="px-1.5">
                  <Text className="text-[#b4b4b4] text-[11px]">Edit</Text>
                </Pressable>
                <Pressable onPress={() => void forget(mem.id)} className="px-1.5">
                  <Text className="text-rose-300 text-[11px]">Forget</Text>
                </Pressable>
              </>
            )}
          </View>
        ))}
      </View>

      <View className={CARD}>
        <Text className="text-[#ececec] font-medium">Mentor</Text>
        <Toggle
          on={m.enabled}
          label="Follow up like a mentor"
          hint="It notices patterns (an empty slate, tasks that keep slipping, a neglected core, all effort on one core, a goal gone quiet) and asks why. Unanswered, it asks again, more firmly. One question at a time, never in quiet hours."
          onChange={(v) => void save({ mentor: { enabled: v } })}
        />
        <Text className="text-[#b4b4b4]">Reach me by</Text>
        <Toggle on={m.notify} label="Desktop notification" onChange={(v) => void save({ mentor: { notify: v } })} />
        <Toggle on={m.bubble} label="The mascot's bubble" onChange={(v) => void save({ mentor: { bubble: v } })} />
        <Toggle on={m.speak} label="Spoken aloud" hint="Uses your voice output settings." onChange={(v) => void save({ mentor: { speak: v } })} />
        <Toggle on={m.phone} label="Phone app" hint="A notification while the app is running." onChange={(v) => void save({ mentor: { phone: v } })} />
        <Text className="text-[#8e8e8e]">Answers always land in Daily Chat; reply there (or by voice) and it records your reason.</Text>

        {mentor ? (
          <View className="space-y-1.5">
            <Text className="text-[#b4b4b4]">What it notices right now</Text>
            <Text className="text-[#8e8e8e]">{mentor.summary}</Text>
            {mentor.signals.slice(0, 8).map((s) => (
              <Text key={s.key} className={s.praise ? "text-emerald-300/90" : "text-[#ececec]"}>
                {`${s.praise ? "★" : "•"} ${s.facts}`}
              </Text>
            ))}
            {mentor.signals.length === 0 ? <Text className="text-[#8e8e8e]">Nothing to raise.</Text> : null}
          </View>
        ) : null}
        <Pressable onPress={() => void checkIn()} disabled={busy || !m.enabled} className={`${BTN} self-start`}>
          <Text className="text-[#ececec]">Check in now</Text>
        </Pressable>
      </View>
    </View>
  );
}
