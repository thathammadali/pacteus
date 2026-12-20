import React, { useEffect, useState } from "react";
import { Checkbox, Pressable, ScrollView, Select, SelectOption, Text, TextInput, View } from "../ui";
import { Brain, Plus, ShieldAlert, ShieldCheck, Sliders, Sparkles, Trash2, UserCheck, Users, Wallet, X } from "../ui/icons";
import { apiFetch, formatMinorMoney, getCached } from "@pacteus/api";
import type { AgentPreferences, ConstitutionRule, CoreSummary, DistractionRule } from "@pacteus/api";

interface DistractionPreset {
  title: string;
  applications: string[];
  content_patterns: string[];
  trigger_mode: string;
  grace_minutes: number;
  severity: string;
  allow_close: boolean;
}

interface MemoryRecord {
  id: string;
  category: string;
  memory_type_label?: string;
  memory_scope?: "self" | "other" | string;
  statement: string;
  basis: string;
  provenance: string;
  status: string;
}

const MEMORY_TYPES: Record<string, { label: string; scope: "self" | "other"; badgeClass: string }> = {
  identity_preference: {
    label: "Identity & Preferences",
    scope: "self",
    badgeClass: "bg-purple-500/15 text-purple-300 border-purple-500/25",
  },
  project: {
    label: "Projects & Roles",
    scope: "self",
    badgeClass: "bg-blue-500/15 text-blue-300 border-blue-500/25",
  },
  behavior_note: {
    label: "Behavioral Patterns",
    scope: "self",
    badgeClass: "bg-indigo-500/15 text-indigo-300 border-indigo-500/25",
  },
  reflection: {
    label: "Reflections & Lessons",
    scope: "self",
    badgeClass: "bg-emerald-500/15 text-emerald-300 border-emerald-500/25",
  },
  person_org: {
    label: "People & Organizations",
    scope: "other",
    badgeClass: "bg-sky-500/15 text-sky-300 border-sky-500/25",
  },
  event_decision: {
    label: "Events & Decisions",
    scope: "other",
    badgeClass: "bg-amber-500/15 text-amber-300 border-amber-500/25",
  },
};

function getMemoryTypeMeta(m: MemoryRecord): { label: string; scope: "self" | "other"; badgeClass: string } {
  const known = MEMORY_TYPES[m.category];
  if (known) {
    return {
      label: m.memory_type_label || known.label,
      scope: m.memory_scope === "self" || m.memory_scope === "other" ? m.memory_scope : known.scope,
      badgeClass: known.badgeClass,
    };
  }
  return {
    label: m.memory_type_label || m.category.replace(/_/g, " "),
    scope: m.memory_scope === "self" ? "self" : "other",
    badgeClass: "bg-slate-500/15 text-slate-300 border-slate-500/25",
  };
}

export function PersonalityConstitutionView({ refreshTick = 0 }: { refreshTick?: number }) {
  const [profile, setProfile] = useState<{ name: string; occupation?: string; timezone: string; default_currency: string } | null>(
    () => getCached("/api/v1/profile") ?? null
  );
  const [notes, setNotes] = useState<{ id: string; kind: string; content: string; provenance: string }[]>(
    () => getCached("/api/v1/profile/personality") || []
  );
  const [rules, setRules] = useState<ConstitutionRule[]>(() => getCached("/api/v1/constitution/rules") || []);
  const [memories, setMemories] = useState<MemoryRecord[]>(() => getCached("/api/v1/memory") || []);
  const [memQuery, setMemQuery] = useState("");
  const [memTypeFilter, setMemTypeFilter] = useState<string>("all");
  const [people, setPeople] = useState<{
    id: string;
    name: string;
    role_or_relation?: string | null;
    notes?: string | null;
    relationships?: {
      id: string;
      organization_id?: string | null;
      organization_name?: string | null;
      relation_type: string;
      context_notes?: string | null;
    }[];
    commitments_open: number;
    commitments_completed: number;
  }[]>(() => getCached("/api/v1/relationships/people") || []);
  const [orgs, setOrgs] = useState<{
    id: string;
    name: string;
    org_type: string;
    role?: string | null;
    commitments_open: number;
  }[]>(() => getCached("/api/v1/relationships/organizations") || []);
  const [personName, setPersonName] = useState("");
  const [ruleTitle, setRuleTitle] = useState("");
  const [ruleApp, setRuleApp] = useState("");
  const [testApp, setTestApp] = useState("Spotify");
  const [evalRes, setEvalRes] = useState<{ rule_title: string; decision: string; explanation: string }[]>([]);
  const [agentPrefs, setAgentPrefs] = useState<AgentPreferences>(
    () =>
      getCached<AgentPreferences>("/api/v1/profile/preferences") || {
        response_length: "balanced",
        include_references: false,
        tone: "warm_direct",
        proactivity: "balanced",
        custom_rules: [],
      }
  );
  const [customRuleText, setCustomRuleText] = useState("");
  const [distractionRules, setDistractionRules] = useState<DistractionRule[]>(
    () => getCached<{ rules: DistractionRule[] }>("/api/v1/distractions")?.rules || []
  );
  const [distractionPresets, setDistractionPresets] = useState<DistractionPreset[]>(
    () => getCached<{ presets: DistractionPreset[] }>("/api/v1/distractions")?.presets || []
  );
  const [distTitle, setDistTitle] = useState("");
  const [distApps, setDistApps] = useState("");
  const [distPatterns, setDistPatterns] = useState("");
  const [distTrigger, setDistTrigger] = useState<"always" | "during_focus" | "when_urgent_due" | "after_minutes">("during_focus");
  const [distGrace, setDistGrace] = useState(0);
  const [distAllowClose, setDistAllowClose] = useState(false);

  async function load() {
    const [p, n, r, m, ppl, orgList, prefRes, distRes] = await Promise.allSettled([
      apiFetch<typeof profile>("/api/v1/profile"),
      apiFetch<typeof notes>("/api/v1/profile/personality"),
      apiFetch<ConstitutionRule[]>("/api/v1/constitution/rules"),
      apiFetch<typeof memories>("/api/v1/memory"),
      apiFetch<typeof people>("/api/v1/relationships/people"),
      apiFetch<typeof orgs>("/api/v1/relationships/organizations"),
      apiFetch<AgentPreferences>("/api/v1/profile/preferences"),
      apiFetch<{ rules: DistractionRule[]; presets: DistractionPreset[] }>("/api/v1/distractions"),
    ]);
    if (p.status === "fulfilled") setProfile(p.value);
    if (n.status === "fulfilled") setNotes(n.value);
    if (r.status === "fulfilled") setRules(r.value);
    if (m.status === "fulfilled") setMemories(m.value);
    if (ppl.status === "fulfilled") setPeople(ppl.value);
    if (orgList.status === "fulfilled") setOrgs(orgList.value);
    if (prefRes.status === "fulfilled") setAgentPrefs(prefRes.value);
    if (distRes.status === "fulfilled") {
      setDistractionRules(distRes.value.rules);
      setDistractionPresets(distRes.value.presets);
    }
  }

  useEffect(() => {
    load();
  }, [refreshTick]);

  async function saveProfile(e?: unknown) {
    if (!profile) return;
    await apiFetch("/api/v1/profile", { method: "PATCH", body: JSON.stringify(profile) });
    load();
  }

  async function createRule(e?: unknown) {
    if (!ruleTitle.trim()) return;
    await apiFetch("/api/v1/constitution/rules", {
      method: "POST",
      body: JSON.stringify({
        title: ruleTitle.trim(),
        description: ruleTitle.trim(),
        rule_type: "explicit_prohibition",
        scope: ruleApp.trim() ? { applications: [ruleApp.trim()] } : {},
        severity: "high",
        user_approved: true,
        actor: "user",
      }),
    });
    setRuleTitle("");
    setRuleApp("");
    load();
  }

  async function toggleRule(rule: ConstitutionRule, field: "active" | "user_approved") {
    await apiFetch(`/api/v1/constitution/rules/${rule.id}`, {
      method: "PATCH",
      body: JSON.stringify({ [field]: !rule[field], change_reason: `Toggled ${field}` }),
    });
    load();
  }

  async function testObservation() {
    const res = await apiFetch<typeof evalRes>("/api/v1/constitution/evaluate", {
      method: "POST",
      body: JSON.stringify({ app: testApp }),
    });
    setEvalRes(res);
  }

  async function searchMemories(e?: unknown) {
    if (!memQuery.trim()) {
      const catParam = memTypeFilter !== "all" ? `?category=${encodeURIComponent(memTypeFilter)}` : "";
      const res = await apiFetch<MemoryRecord[]>(`/api/v1/memory${catParam}`);
      setMemories(res);
      return;
    }
    const catParam = memTypeFilter !== "all" ? `&category=${encodeURIComponent(memTypeFilter)}` : "";
    const res = await apiFetch<MemoryRecord[]>(`/api/v1/memory/search?q=${encodeURIComponent(memQuery.trim())}${catParam}`);
    setMemories(res);
  }

  async function forgetMemory(id: string) {
    // forgotten memories are archived and taken out of search; the assistant no longer uses them
    await apiFetch(`/api/v1/agent/memory/${id}`, { method: "DELETE" });
    setMemories((cur) => cur.filter((x) => x.id !== id));
  }

  async function resolveConflict(id: string, decision: "confirm_new" | "keep_prior") {
    await apiFetch(`/api/v1/memory/${id}/resolve?decision=${decision}`, { method: "POST" });
    load();
  }

  async function addPerson(e?: unknown) {
    if (!personName.trim()) return;
    await apiFetch("/api/v1/relationships/people", {
      method: "POST",
      body: JSON.stringify({ name: personName.trim() }),
    });
    setPersonName("");
    load();
  }

  async function saveAgentPrefs(patch: Partial<AgentPreferences>) {
    const next = await apiFetch<AgentPreferences>("/api/v1/profile/preferences", {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
    setAgentPrefs(next);
  }

  async function addCustomAgentRule(e?: unknown) {
    const txt = customRuleText.trim();
    if (!txt) return;
    const nextRules = Array.from(new Set([...agentPrefs.custom_rules, txt]));
    await saveAgentPrefs({ custom_rules: nextRules });
    setCustomRuleText("");
  }

  async function addDistractionRule(e?: unknown) {
    const apps = distApps.split(",").map((s) => s.trim()).filter(Boolean);
    const pats = distPatterns.split(",").map((s) => s.trim()).filter(Boolean);
    const title = distTitle.trim() || (apps[0] ? `Guard ${apps[0]}` : pats[0] ? `Guard ${pats[0]}` : "");
    if (!title) return;
    await apiFetch("/api/v1/distractions", {
      method: "POST",
      body: JSON.stringify({
        title,
        applications: apps,
        content_patterns: pats,
        trigger_mode: distTrigger,
        grace_minutes: distGrace,
        severity: distTrigger === "always" ? "high" : "medium",
        allow_close: distAllowClose,
      }),
    });
    setDistTitle("");
    setDistApps("");
    setDistPatterns("");
    setDistGrace(0);
    await load();
  }

  async function addPresetDistraction(preset: DistractionPreset) {
    await apiFetch("/api/v1/distractions", {
      method: "POST",
      body: JSON.stringify(preset),
    });
    await load();
  }

  async function updateDistraction(id: string, patch: Record<string, unknown>) {
    await apiFetch(`/api/v1/distractions/${id}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
    await load();
  }

  async function removeDistraction(id: string) {
    await apiFetch(`/api/v1/distractions/${id}`, { method: "DELETE" });
    await load();
  }

  return (
    <View className="space-y-6">
      {profile && (
        <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-4 space-y-3">
          <View className="flex items-center gap-2 text-sm font-semibold text-[#ececec]">
            <UserCheck className="w-4 h-4 text-[#b4b4b4]" /> Identity & Profile
          </View>
          <View className="grid grid-cols-1 md:grid-cols-4 gap-3">
            <TextInput value={profile.name} onChangeText={(v: string) => setProfile({ ...profile, name: v })} placeholder="Name" className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-sm text-[#ececec]" />
            <TextInput value={profile.occupation || ""} onChangeText={(v: string) => setProfile({ ...profile, occupation: v })} placeholder="Occupation" className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-sm text-[#ececec]" />
            <TextInput value={profile.timezone} onChangeText={(v: string) => setProfile({ ...profile, timezone: v })} placeholder="Timezone" className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-sm text-[#ececec]" />
            <Pressable  onPress={() => void saveProfile()} className="px-4 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] text-xs font-medium">Save Profile</Pressable>
          </View>
          {notes.length > 0 && (
            <View className="pt-2 space-y-1">
              <View className="text-xs text-[#8e8e8e]">Personality Notes (Confirmed vs Inferred separated):</View>
              {notes.map((n) => (
                <View key={n.id} className="text-xs bg-[#303030] px-2.5 py-1.5 rounded flex justify-between text-[#ececec]">
                  <Text>{n.content}</Text>
                  <Text className="text-[#8e8e8e]">{n.kind}</Text>
                </View>
              ))}
            </View>
          )}
        </View>
      )}

      <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-4 space-y-3">
        <View className="flex flex-wrap items-center justify-between gap-2">
          <View>
            <Text className="text-sm font-semibold flex items-center gap-2 text-[#ececec]">
              <Sliders className="w-4 h-4 text-[#b4b4b4]" /> Agent Communication Preferences
            </Text>
            <Text className="text-xs text-[#8e8e8e]">Applies across all chats (can also be updated directly in chat).</Text>
          </View>
          <Pressable
            onPress={() => saveAgentPrefs({ include_references: !agentPrefs.include_references })}
            className={`px-3 py-1 rounded-lg border text-xs font-medium transition-colors ${
              agentPrefs.include_references
                ? "bg-[#ececec] text-[#202123] border-[#ececec]"
                : "bg-[#303030] text-[#b4b4b4] border-white/[0.08]"
            }`}
          >
            Proper References: {agentPrefs.include_references ? "ON" : "OFF"}
          </Pressable>
        </View>

        <View className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
          <View className="bg-[#303030] border border-white/[0.08] rounded-lg p-2.5 flex items-center justify-between gap-2">
            <Text className="text-[#ececec]">Response Length</Text>
            <Select
              value={agentPrefs.response_length}
              onValueChange={(v: string) => saveAgentPrefs({ response_length: v as AgentPreferences["response_length"] })}
              className="bg-[#202123] border border-white/[0.1] rounded px-2 py-1 text-xs text-[#ececec]"
            >
              <SelectOption value="short">Prefer Short Responses</SelectOption>
              <SelectOption value="balanced">Balanced</SelectOption>
              <SelectOption value="detailed">Detailed</SelectOption>
            </Select>
          </View>
          <View className="bg-[#303030] border border-white/[0.08] rounded-lg p-2.5 flex items-center justify-between gap-2">
            <Text className="text-[#ececec]">Check-in Proactivity</Text>
            <Select
              value={agentPrefs.proactivity}
              onValueChange={(v: string) => saveAgentPrefs({ proactivity: v })}
              className="bg-[#202123] border border-white/[0.1] rounded px-2 py-1 text-xs text-[#ececec]"
            >
              <SelectOption value="minimal">Minimal</SelectOption>
              <SelectOption value="balanced">Balanced</SelectOption>
              <SelectOption value="high">High</SelectOption>
            </Select>
          </View>
        </View>

        <View className="flex flex-wrap gap-2">
          <TextInput
            value={customRuleText}
            onChangeText={(v: string) => setCustomRuleText(v)}
            placeholder="Add custom agent rule (e.g., Ask one clarifying question at a time)..."
            className="flex-1 min-w-[220px] bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-xs text-[#ececec] placeholder:text-[#8e8e8e]"
          />
          <Pressable  onPress={() => void addCustomAgentRule()} className="px-3 py-1.5 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-xs text-[#ececec]">
            Add Preference
          </Pressable>
        </View>

        {agentPrefs.custom_rules.length > 0 && (
          <View className="flex flex-wrap gap-1.5">
            {agentPrefs.custom_rules.map((ruleTxt) => (
              <View
                key={ruleTxt}
                className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-[#303030] border border-white/[0.08] text-[11px] text-[#ececec]"
              >
                {ruleTxt}
                <Pressable
                  onPress={() => saveAgentPrefs({ custom_rules: agentPrefs.custom_rules.filter((r) => r !== ruleTxt) })}
                  className="text-[#8e8e8e] hover:text-rose-300"
                >
                  <X className="w-3 h-3" />
                </Pressable>
              </View>
            ))}
          </View>
        )}
      </View>

      <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-4 space-y-4">
        <View>
          <Text className="text-sm font-semibold flex items-center gap-2 text-[#ececec]">
            <ShieldAlert className="w-4 h-4 text-amber-400" /> Dynamic Distractions & Focus Guardrails
          </Text>
          <Text className="text-xs text-[#8e8e8e]">
            Configure contextual app, domain, or title-keyword guardrails (`always`, `during focus`, `urgent due`, or `after N minutes`).
          </Text>
        </View>

        {distractionPresets.length > 0 && (
          <View className="flex flex-wrap gap-1.5 items-center text-[11px]">
            <Text className="text-[#8e8e8e] mr-1">Quick add:</Text>
            {distractionPresets.map((pr) => (
              <Pressable
                key={pr.title}
                onPress={() => addPresetDistraction(pr)}
                className="px-2 py-1 rounded bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-[#ececec] flex items-center gap-1"
              >
                <Plus className="w-3 h-3" /> {pr.title}
              </Pressable>
            ))}
          </View>
        )}

        <View className="grid grid-cols-1 md:grid-cols-6 gap-2 text-xs">
          <TextInput
            value={distTitle}
            onChangeText={(v: string) => setDistTitle(v)}
            placeholder="Rule title (e.g. No Reddit in focus)"
            className="md:col-span-2 bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-[#ececec] placeholder:text-[#8e8e8e]"
          />
          <TextInput
            value={distApps}
            onChangeText={(v: string) => setDistApps(v)}
            placeholder="App(s): Spotify, Chrome..."
            className="bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-[#ececec] placeholder:text-[#8e8e8e]"
          />
          <TextInput
            value={distPatterns}
            onChangeText={(v: string) => setDistPatterns(v)}
            placeholder="URL/Title keywords..."
            className="bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-[#ececec] placeholder:text-[#8e8e8e]"
          />
          <Select
            value={distTrigger}
            onValueChange={(v: string) => setDistTrigger(v as typeof distTrigger)}
            className="bg-[#303030] border border-white/[0.08] rounded-lg px-2 py-1.5 text-[#ececec]"
          >
            <SelectOption value="always">Always Block</SelectOption>
            <SelectOption value="during_focus">During Focus Only</SelectOption>
            <SelectOption value="when_urgent_due">When Urgent Tasks Due</SelectOption>
            <SelectOption value="after_minutes">After Grace Limit</SelectOption>
          </Select>
          <View className="flex items-center gap-2">
            <TextInput keyboardType="numeric"
              value={String(distGrace)}
              onChangeText={(v: string) => setDistGrace(Math.max(0, Number(v) || 0))}
              className="w-16 bg-[#303030] border border-white/[0.08] rounded-lg px-2 py-1.5 text-[#ececec]"
            />
            <View className="flex items-center gap-1 text-[11px] text-[#b4b4b4] shrink-0">
              <Checkbox checked={distAllowClose} onChange={(v: boolean) => setDistAllowClose(v)} />
              Closeable
            </View>
            <Pressable  onPress={() => void addDistractionRule()} className="px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] font-medium shrink-0">
              Add
            </Pressable>
          </View>
        </View>

        <View className="space-y-2">
          {distractionRules.map((dr) => (
            <View key={dr.id} className="bg-[#303030] border border-white/[0.08] rounded-lg p-3 flex flex-wrap items-center justify-between gap-2 text-xs">
              <View className="min-w-0">
                <View className="font-medium text-[#ececec] flex flex-wrap items-center gap-2">
                  <Text>{dr.title}</Text>
                  {dr.allow_close && (
                    <View className="text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-300">Auto-close allowlisted</View>
                  )}
                </View>
                <View className="text-[11px] text-[#8e8e8e]">
                  Apps: {dr.applications.join(", ") || "any"} · Patterns: {dr.content_patterns.join(", ") || "none"} · Grace: {dr.grace_minutes}m
                </View>
              </View>
              <View className="flex items-center gap-1.5 shrink-0">
                <Select
                  value={dr.trigger_mode}
                  onValueChange={(v: string) => updateDistraction(dr.id, { trigger_mode: v })}
                  className="bg-[#202123] border border-white/[0.1] rounded px-2 py-1 text-[11px] text-[#ececec]"
                >
                  <SelectOption value="always">Always</SelectOption>
                  <SelectOption value="during_focus">During Focus</SelectOption>
                  <SelectOption value="when_urgent_due">When Urgent Due</SelectOption>
                  <SelectOption value="after_minutes">After Grace</SelectOption>
                </Select>
                <Pressable
                  onPress={() => updateDistraction(dr.id, { active: !dr.active })}
                  className={`px-2 py-1 rounded text-[11px] ${dr.active ? "bg-emerald-500/15 text-emerald-300" : "bg-[#202123] text-[#8e8e8e]"}`}
                >
                  {dr.active ? "Active" : "Paused"}
                </Pressable>
                <Pressable
                  onPress={() => removeDistraction(dr.id)}
                  className="p-1 rounded hover:bg-rose-500/20 text-[#8e8e8e] hover:text-rose-300"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </Pressable>
              </View>
            </View>
          ))}
        </View>
      </View>

      <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-4 space-y-4">
        <View>
          <Text className="text-sm font-semibold flex items-center gap-2 text-[#ececec]">
            <ShieldCheck className="w-4 h-4 text-emerald-400" /> Personal Constitution (Versioned & User-Approved)
          </Text>
          <Text className="text-xs text-[#8e8e8e]">Assistant-proposed rules remain inactive until explicitly approved.</Text>
        </View>

        <View className="flex flex-wrap gap-2">
          <TextInput value={ruleTitle} onChangeText={(v: string) => setRuleTitle(v)} placeholder="Rule title (e.g. No music)" className="flex-1 min-w-[200px] bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-sm text-[#ececec] placeholder:text-[#8e8e8e]" />
          <TextInput value={ruleApp} onChangeText={(v: string) => setRuleApp(v)} placeholder="App target (e.g. Spotify)" className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-sm text-[#ececec] placeholder:text-[#8e8e8e]" />
          <Pressable  onPress={() => void createRule()} className="px-4 py-1.5 rounded-lg bg-emerald-600/80 hover:bg-emerald-600 text-white text-xs font-medium">Add & Approve Rule</Pressable>
        </View>

        <View className="space-y-2">
          {rules.map((r) => (
            <View key={r.id} className="bg-[#303030] border border-white/[0.08] rounded-lg p-3 flex flex-wrap items-center justify-between gap-3">
              <View>
                <View className="text-sm font-medium text-[#ececec]">
                  {r.title} <Text className="text-xs text-[#8e8e8e]">v{r.version}</Text>
                </View>
                <View className="text-xs text-[#8e8e8e]">
                  {r.rule_type} · severity: {r.severity} · scope: {JSON.stringify(r.scope)}
                </View>
              </View>
              <View className="flex gap-2">
                <Pressable onPress={() => toggleRule(r, "user_approved")} className={`text-xs px-2.5 py-1 rounded ${r.user_approved ? "bg-emerald-600/20 text-emerald-300" : "bg-amber-600/20 text-amber-300"}`}>
                  {r.user_approved ? "Approved" : "Approve"}
                </Pressable>
                <Pressable onPress={() => toggleRule(r, "active")} className={`text-xs px-2.5 py-1 rounded ${r.active ? "bg-white/15 text-[#ececec]" : "bg-[#202123] text-[#8e8e8e]"}`}>
                  {r.active ? "Active" : "Suspended"}
                </Pressable>
              </View>
            </View>
          ))}
        </View>

        <View className="border-t border-white/[0.08] pt-3 flex flex-wrap items-center gap-2">
          <Text className="text-xs text-[#8e8e8e]">Deterministic evaluator check:</Text>
          <TextInput value={testApp} onChangeText={(v: string) => setTestApp(v)} className="bg-[#303030] border border-white/[0.08] rounded px-2 py-1 text-xs text-[#ececec]" />
          <Pressable onPress={testObservation} className="text-xs px-3 py-1 rounded bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-[#ececec]">
            Simulate App Open
          </Pressable>
          {evalRes.map((er, idx) => (
            <View key={idx} className="text-xs px-2 py-1 rounded bg-[#303030] border border-white/[0.08] text-[#ececec]">
              {er.rule_title}: <Text className="text-amber-300">{er.decision}</Text>
            </View>
          ))}
        </View>
      </View>

      <View className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-4 space-y-3">
          <View className="flex flex-wrap items-center justify-between gap-2">
            <Text className="text-sm font-semibold flex items-center gap-2 text-[#ececec]">
              <Brain className="w-4 h-4 text-purple-400" /> Persistent Memory Inspector
            </Text>
            <View className="flex flex-wrap items-center gap-1.5">
              <Select
                value={memTypeFilter}
                onValueChange={(v: string) => setMemTypeFilter(v)}
                className="bg-[#303030] border border-white/[0.08] rounded px-2 py-1 text-xs text-[#ececec]"
              >
                <SelectOption value="all">All Types</SelectOption>
                <optgroup label="My Memories">
                  <SelectOption value="identity_preference">Identity & Preferences</SelectOption>
                  <SelectOption value="project">Projects & Roles</SelectOption>
                  <SelectOption value="behavior_note">Behavioral Patterns</SelectOption>
                  <SelectOption value="reflection">Reflections & Lessons</SelectOption>
                </optgroup>
                <optgroup label="Other Memories">
                  <SelectOption value="person_org">People & Organizations</SelectOption>
                  <SelectOption value="event_decision">Events & Decisions</SelectOption>
                </optgroup>
              </Select>
              <View className="flex gap-1.5">
                <TextInput value={memQuery} onChangeText={(v: string) => setMemQuery(v)} placeholder="Search memory..." className="bg-[#303030] border border-white/[0.08] rounded px-2 py-1 text-xs text-[#ececec]" />
                <Pressable  onPress={() => void searchMemories()} className="px-2.5 py-1 rounded bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-xs text-[#ececec]">Search</Pressable>
              </View>
            </View>
          </View>
          {(() => {
            const visibleMemories =
              memTypeFilter === "all"
                ? memories
                : memories.filter((m) => m.category === memTypeFilter);
            const myMemories = visibleMemories.filter((m) => getMemoryTypeMeta(m).scope === "self");
            const otherMemories = visibleMemories.filter((m) => getMemoryTypeMeta(m).scope === "other");

            const renderMemoryCard = (m: MemoryRecord) => {
              const meta = getMemoryTypeMeta(m);
              async function saveAgentPrefs(patch: Partial<AgentPreferences>) {
    const next = await apiFetch<AgentPreferences>("/api/v1/profile/preferences", {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
    setAgentPrefs(next);
  }

  async function addCustomAgentRule(e?: unknown) {
    const txt = customRuleText.trim();
    if (!txt) return;
    const nextRules = Array.from(new Set([...agentPrefs.custom_rules, txt]));
    await saveAgentPrefs({ custom_rules: nextRules });
    setCustomRuleText("");
  }

  async function addDistractionRule(e?: unknown) {
    const apps = distApps.split(",").map((s) => s.trim()).filter(Boolean);
    const pats = distPatterns.split(",").map((s) => s.trim()).filter(Boolean);
    const title = distTitle.trim() || (apps[0] ? `Guard ${apps[0]}` : pats[0] ? `Guard ${pats[0]}` : "");
    if (!title) return;
    await apiFetch("/api/v1/distractions", {
      method: "POST",
      body: JSON.stringify({
        title,
        applications: apps,
        content_patterns: pats,
        trigger_mode: distTrigger,
        grace_minutes: distGrace,
        severity: distTrigger === "always" ? "high" : "medium",
        allow_close: distAllowClose,
      }),
    });
    setDistTitle("");
    setDistApps("");
    setDistPatterns("");
    setDistGrace(0);
    await load();
  }

  async function addPresetDistraction(preset: DistractionPreset) {
    await apiFetch("/api/v1/distractions", {
      method: "POST",
      body: JSON.stringify(preset),
    });
    await load();
  }

  async function updateDistraction(id: string, patch: Record<string, unknown>) {
    await apiFetch(`/api/v1/distractions/${id}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
    await load();
  }

  async function removeDistraction(id: string) {
    await apiFetch(`/api/v1/distractions/${id}`, { method: "DELETE" });
    await load();
  }

  return (
                <View key={m.id} className="bg-[#303030] border border-white/[0.08] rounded-lg p-2.5 text-xs space-y-1.5">
                  <View className="flex items-start justify-between gap-2">
                    <Text className="font-medium text-[#ececec] flex-1">{m.statement}</Text>
                    <View className="flex flex-row items-center gap-1.5 shrink-0">
                      <View className="text-[10px] px-1.5 py-0.5 rounded bg-[#202123] text-[#8e8e8e]">
                        {m.status}
                      </View>
                      <Pressable
                        onPress={() => void forgetMemory(m.id)}
                        accessibilityLabel="Delete this memory"
                        className="p-1 rounded hover:bg-rose-500/15"
                      >
                        <Trash2 className="w-3.5 h-3.5 text-rose-300" />
                      </Pressable>
                    </View>
                  </View>
                  <View className="flex flex-wrap items-center gap-1.5 text-[11px] text-[#8e8e8e]">
                    <View className={`text-[10px] px-1.5 py-0.5 rounded border ${meta.badgeClass}`}>
                      {meta.label}
                    </View>
                    <Text>· {m.basis} · {m.provenance}</Text>
                  </View>
                  {m.status === "conflict_pending" && (
                    <View className="flex gap-2 pt-1">
                      <Pressable onPress={() => resolveConflict(m.id, "confirm_new")} className="px-2 py-0.5 rounded bg-emerald-600/20 text-emerald-300">Confirm New</Pressable>
                      <Pressable onPress={() => resolveConflict(m.id, "keep_prior")} className="px-2 py-0.5 rounded bg-[#202123] text-[#b4b4b4]">Keep Prior</Pressable>
                    </View>
                  )}
                </View>
              );
            };

            async function saveAgentPrefs(patch: Partial<AgentPreferences>) {
    const next = await apiFetch<AgentPreferences>("/api/v1/profile/preferences", {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
    setAgentPrefs(next);
  }

  async function addCustomAgentRule(e?: unknown) {
    const txt = customRuleText.trim();
    if (!txt) return;
    const nextRules = Array.from(new Set([...agentPrefs.custom_rules, txt]));
    await saveAgentPrefs({ custom_rules: nextRules });
    setCustomRuleText("");
  }

  async function addDistractionRule(e?: unknown) {
    const apps = distApps.split(",").map((s) => s.trim()).filter(Boolean);
    const pats = distPatterns.split(",").map((s) => s.trim()).filter(Boolean);
    const title = distTitle.trim() || (apps[0] ? `Guard ${apps[0]}` : pats[0] ? `Guard ${pats[0]}` : "");
    if (!title) return;
    await apiFetch("/api/v1/distractions", {
      method: "POST",
      body: JSON.stringify({
        title,
        applications: apps,
        content_patterns: pats,
        trigger_mode: distTrigger,
        grace_minutes: distGrace,
        severity: distTrigger === "always" ? "high" : "medium",
        allow_close: distAllowClose,
      }),
    });
    setDistTitle("");
    setDistApps("");
    setDistPatterns("");
    setDistGrace(0);
    await load();
  }

  async function addPresetDistraction(preset: DistractionPreset) {
    await apiFetch("/api/v1/distractions", {
      method: "POST",
      body: JSON.stringify(preset),
    });
    await load();
  }

  async function updateDistraction(id: string, patch: Record<string, unknown>) {
    await apiFetch(`/api/v1/distractions/${id}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
    await load();
  }

  async function removeDistraction(id: string) {
    await apiFetch(`/api/v1/distractions/${id}`, { method: "DELETE" });
    await load();
  }

  return (
              <ScrollView className="space-y-3 max-h-80 overflow-y-auto pr-0.5">
                {visibleMemories.length === 0 && (
                  <Text className="text-xs text-[#8e8e8e]">
                    {memories.length === 0 ? "No stored memories yet." : "No memories match the selected type filter."}
                  </Text>
                )}
                {myMemories.length > 0 && (
                  <View className="space-y-1.5">
                    <View className="flex items-center justify-between text-[10px] uppercase tracking-wider text-purple-300/90">
                      <Text>My Memories</Text>
                      <Text className="text-[#8e8e8e]">{myMemories.length}</Text>
                    </View>
                    <View className="space-y-1.5">{myMemories.map(renderMemoryCard)}</View>
                  </View>
                )}
                {otherMemories.length > 0 && (
                  <View className="space-y-1.5 pt-1">
                    <View className="flex items-center justify-between text-[10px] uppercase tracking-wider text-sky-300/90">
                      <Text>Other Memories</Text>
                      <Text className="text-[#8e8e8e]">{otherMemories.length}</Text>
                    </View>
                    <View className="space-y-1.5">{otherMemories.map(renderMemoryCard)}</View>
                  </View>
                )}
              </ScrollView>
            );
          })()}
        </View>

        <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-4 space-y-3">
          <View className="flex items-center justify-between gap-2">
            <Text className="text-sm font-semibold flex items-center gap-2 text-[#ececec]">
              <Users className="w-4 h-4 text-[#b4b4b4]" /> Relationships & Commitments
            </Text>
            <View className="flex gap-1.5">
              <TextInput value={personName} onChangeText={(v: string) => setPersonName(v)} placeholder="Add person..." className="bg-[#303030] border border-white/[0.08] rounded px-2 py-1 text-xs text-[#ececec]" />
              <Pressable  onPress={() => void addPerson()} className="px-2.5 py-1 rounded bg-[#ececec] hover:bg-white text-[#202123] font-medium text-xs">Add</Pressable>
            </View>
          </View>
          <ScrollView className="space-y-2 max-h-64 overflow-y-auto">
            {orgs.length === 0 && people.length === 0 && (
              <Text className="text-xs text-[#8e8e8e]">People, societies, and organizations linked to your life and commitments will appear here.</Text>
            )}
            {orgs.length > 0 && (
              <View className="space-y-1.5">
                <View className="text-[10px] uppercase tracking-wider text-[#8e8e8e]">Organizations & Societies</View>
                {orgs.map((o) => (
                  <View key={o.id} className="bg-[#303030] border border-white/[0.08] rounded-lg p-2.5 text-xs flex items-center justify-between gap-2">
                    <View className="flex flex-wrap items-center gap-1.5">
                      <Text className="font-medium text-[#ececec]">{o.name}</Text>
                      {o.role && <View className="px-1.5 py-0.5 rounded bg-white/10 text-[#ececec] text-[10px]">{o.role}</View>}
                      <Text className="text-[10px] text-[#8e8e8e]">{o.org_type}</Text>
                    </View>
                    <View className="text-[#8e8e8e] shrink-0">{o.commitments_open} open</View>
                  </View>
                ))}
              </View>
            )}
            {people.length > 0 && (
              <View className="space-y-1.5">
                {orgs.length > 0 && <View className="text-[10px] uppercase tracking-wider text-[#8e8e8e] pt-1">People</View>}
                {people.map((p) => (
                  <View key={p.id} className="bg-[#303030] border border-white/[0.08] rounded-lg p-2.5 text-xs space-y-1">
                    <View className="flex items-center justify-between gap-2">
                      <View className="flex flex-wrap items-center gap-1.5">
                        <Text className="font-medium text-[#ececec]">{p.name}</Text>
                        {p.role_or_relation && (
                          <View className="px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-300 text-[10px]">
                            {p.role_or_relation}
                          </View>
                        )}
                      </View>
                      <View className="text-[#8e8e8e] shrink-0">
                        {p.commitments_open} open · {p.commitments_completed} completed
                      </View>
                    </View>
                    {p.relationships && p.relationships.length > 0 && (
                      <View className="flex flex-wrap gap-1.5">
                        {p.relationships.map((rel) => (
                          <View key={rel.id} className="text-[10px] px-1.5 py-0.5 rounded bg-[#202123] border border-white/[0.08] text-[#b4b4b4]">
                            {rel.organization_name ? `${rel.organization_name}: ` : ""}
                            {rel.relation_type}
                          </View>
                        ))}
                      </View>
                    )}
                    {p.notes && <Text className="text-[11px] text-[#8e8e8e]">{p.notes}</Text>}
                  </View>
                ))}
              </View>
            )}
          </ScrollView>
        </View>
      </View>
    </View>
  );
}

export function CoresView({ refreshTick = 0 }: { refreshTick?: number }) {
  const [cores, setCores] = useState<CoreSummary[]>(() => getCached<CoreSummary[]>("/api/v1/cores") || []);
  const [strictness, setStrictness] = useState<{ current_level: number; floor_level: number; ceiling_level: number } | null>(
    () => getCached("/api/v1/cores/strictness") ?? null
  );
  const [finReview, setFinReview] = useState<{ totals_by_currency: Record<string, { income_minor: number; expense_minor: number; net_minor: number }>; transaction_count: number } | null>(
    () => getCached("/api/v1/finance/weekly-review") ?? null
  );
  const [txAmount, setTxAmount] = useState("");
  const [txType, setTxType] = useState("expense");
  const [txDesc, setTxDesc] = useState("");
  const [challengingId, setChallengingId] = useState<string | null>(null);
  const [challengingSlug, setChallengingSlug] = useState<string | null>(null);
  const [challengeNote, setChallengeNote] = useState("");
  const [calibrateScore, setCalibrateScore] = useState("");

  async function load() {
    const [c, s, fin] = await Promise.allSettled([
      apiFetch<CoreSummary[]>("/api/v1/cores"),
      apiFetch<typeof strictness>("/api/v1/cores/strictness"),
      apiFetch<typeof finReview>("/api/v1/finance/weekly-review"),
    ]);
    if (c.status === "fulfilled") setCores(c.value);
    if (s.status === "fulfilled") setStrictness(s.value);
    if (fin.status === "fulfilled") setFinReview(fin.value);
  }

  useEffect(() => {
    load();
  }, [refreshTick]);

  async function submitChallenge(id: string, slug: string) {
    if (!challengeNote.trim()) return;
    const parsedScore = calibrateScore.trim() !== "" ? Number(calibrateScore) : null;
    if (parsedScore !== null && Number.isFinite(parsedScore) && parsedScore >= -100 && parsedScore <= 100) {
      await apiFetch(`/api/v1/cores/${slug}/calibrate`, {
        method: "POST",
        body: JSON.stringify({ target_score: parsedScore, reason: challengeNote.trim() }),
      });
    } else {
      await apiFetch(`/api/v1/cores/assessments/${id}/challenge?user_note=${encodeURIComponent(challengeNote.trim())}`, {
        method: "POST",
      });
    }
    setChallengingId(null);
    setChallengingSlug(null);
    setChallengeNote("");
    setCalibrateScore("");
    load();
  }

  async function addTransaction(e?: unknown) {
    const major = Number(txAmount);
    if (!Number.isFinite(major) || major <= 0) return;
    await apiFetch("/api/v1/finance/transactions", {
      method: "POST",
      body: JSON.stringify({
        tx_type: txType,
        amount_minor: Math.round(major * 100),
        currency: "PKR",
        description: txDesc.trim() || "Manual entry",
      }),
    });
    setTxAmount("");
    setTxDesc("");
    load();
  }

  return (
    <View className="space-y-5">
      <View className="flex flex-wrap items-center justify-between gap-3">
        <View>
          <Text className="text-lg font-semibold flex items-center gap-2 text-[#ececec]">
            <Sparkles className="w-5 h-5 text-[#b4b4b4]" /> Eight Personal Cores
          </Text>
          <Text className="text-xs text-[#8e8e8e]">
            Evidence-backed assessments. Only Discipline adjusts accountability strictness; Honor is moral-only.
          </Text>
        </View>
        {strictness && (
          <View className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-xs text-[#ececec]">
            Discipline Strictness: <Text>Level {strictness.current_level}</Text>{" "}
            <Text className="text-[#8e8e8e]">(bounds {strictness.floor_level}–{strictness.ceiling_level})</Text>
          </View>
        )}
      </View>

      <View className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-3">
        {cores.map((c) => {
          const la = c.latest_assessment;
          const scoreVal = typeof la?.score === "number" ? la.score : 0;
          const deltaVal = typeof la?.delta === "number" ? la.delta : 0;
          const formattedScore = `${scoreVal > 0 ? "+" : ""}${scoreVal.toFixed(2)}`;
          const formattedDelta = `${deltaVal > 0 ? "+" : ""}${deltaVal.toFixed(2)}`;
          const stateColor =
            la?.qualitative_state === "needs_attention"
              ? "text-rose-400"
              : la?.qualitative_state === "improving"
              ? "text-emerald-300"
              : "text-amber-300";
          const barLeftPct = scoreVal < 0 ? 50 - Math.min(50, Math.abs(scoreVal) / 2) : 50;
          const barWidthPct = Math.min(50, Math.abs(scoreVal) / 2);

          return (
            <View key={c.definition.slug} className="bg-[#303030] border border-white/[0.08] rounded-xl p-4 space-y-2.5 flex flex-col justify-between">
              <View className="space-y-2">
                <View className="flex items-start justify-between gap-2">
                  <View>
                    <Text className="font-semibold text-sm text-[#ececec]">{c.definition.name}</Text>
                    {c.definition.controls_strictness && (
                      <View className="inline-block mt-0.5 text-[9.5px] px-1.5 py-0.5 rounded bg-white/10 text-[#ececec]">
                        Strictness Driver
                      </View>
                    )}
                  </View>
                  <View className="text-right shrink-0">
                    <View
                      className={`text-sm font-bold tabular-nums ${
                        scoreVal > 0 ? "text-emerald-300" : scoreVal < 0 ? "text-rose-400" : "text-[#ececec]"
                      }`}
                    >
                      {formattedScore}
                      <Text className="text-[10px] font-normal text-[#8e8e8e]"> / 100</Text>
                    </View>
                    {deltaVal !== 0 && (
                      <View
                        className={`text-[10px] tabular-nums ${
                          deltaVal > 0 ? "text-emerald-300/90" : "text-rose-300/90"
                        }`}
                      >
                        {formattedDelta}
                        {la?.impact_scale ? ` · ${la.impact_scale}` : ""}
                      </View>
                    )}
                  </View>
                </View>

                {/* Centered -100 to +100 bidirectional score bar */}
                <View className="relative h-1.5 w-full rounded-full bg-[#202123] overflow-hidden">
                  <View className="absolute left-1/2 top-0 bottom-0 w-px bg-white/25 z-10" />
                  <View
                    className={`absolute top-0 bottom-0 rounded-full transition-all ${
                      scoreVal >= 0 ? "bg-emerald-400" : "bg-rose-400"
                    }`}
                    style={{ left: `${barLeftPct}%`, width: `${barWidthPct}%` }}
                  />
                </View>

                <Text className="text-xs text-[#8e8e8e]">{c.definition.meaning}</Text>
              </View>

              <View className="pt-2 border-t border-white/[0.08] text-xs space-y-1 text-[#ececec]">
                {la ? (
                  <>
                    <View>
                      <Text className={`${stateColor} font-medium`}>{la.qualitative_state}</Text> · {la.summary}
                    </View>
                    <View className="flex justify-between text-[10px] text-[#8e8e8e]">
                      <Text>rubric {la.rubric_version}</Text>
                      <Pressable
                        onPress={() => {
                          setChallengingId(la.id);
                          setChallengingSlug(c.definition.slug);
                          setChallengeNote("");
                          setCalibrateScore(scoreVal.toFixed(2));
                        }}
                        className="text-[#ececec] hover:underline"
                      >
                        Challenge / Calibrate
                      </Pressable>
                    </View>
                    {challengingId === la.id && challengingSlug === c.definition.slug && (
                      <View className="pt-1.5 flex flex-col gap-1.5">
                        <TextInput keyboardType="numeric"
                          value={calibrateScore}
                          onChangeText={(v: string) => setCalibrateScore(v)}
                          placeholder="Score (-100..100)"
                          className="bg-[#202123] border border-white/10 rounded px-2 py-1 text-[11px] text-[#ececec] tabular-nums"
                        />
                        <TextInput
                          value={challengeNote}
                          onChangeText={(v: string) => setChallengeNote(v)}
                          placeholder="Reason or context..."
                          className="bg-[#202123] border border-white/10 rounded px-2 py-1 text-[11px] text-[#ececec]"
                        />
                        <View className="flex gap-1.5">
                          <Pressable
                            onPress={() => void submitChallenge(la.id, c.definition.slug)}
                            className="px-2 py-0.5 rounded bg-[#ececec] text-[#202123] font-medium text-[10px]"
                          >
                            Apply
                          </Pressable>
                          <Pressable
                            onPress={() => {
                              setChallengingId(null);
                              setChallengingSlug(null);
                            }}
                            className="px-2 py-0.5 rounded bg-white/[0.06] text-[#8e8e8e] text-[10px]"
                          >
                            Cancel
                          </Pressable>
                        </View>
                      </View>
                    )}
                  </>
                ) : (
                  <Text className="text-[#8e8e8e]">No evidence-backed assessment recorded yet.</Text>
                )}
              </View>
            </View>
          );
        })}
      </View>

      <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-4 space-y-3">
        <View className="flex flex-wrap items-center justify-between gap-2">
          <Text className="text-sm font-semibold flex items-center gap-2 text-[#ececec]">
            <Wallet className="w-4 h-4 text-emerald-400" /> Financial Responsibility · Weekly Ledger
          </Text>
          {finReview && (
            <View className="text-xs text-[#8e8e8e] flex gap-3">
              <Text>{finReview.transaction_count} transactions (7d)</Text>
              {Object.entries(finReview.totals_by_currency).map(([curr, t]) => (
                <Text key={curr} className="text-emerald-300">
                  In: {formatMinorMoney(t.income_minor, curr)} · Out: {formatMinorMoney(t.expense_minor, curr)} · Net:{" "}
                  {formatMinorMoney(t.net_minor, curr)}
                </Text>
              ))}
            </View>
          )}
        </View>
        <View className="flex flex-wrap gap-2">
          <Select value={txType} onValueChange={(v: string) => setTxType(v)} className="bg-[#303030] border border-white/[0.08] rounded px-2 py-1 text-xs text-[#ececec]">
            <SelectOption value="expense">Expense</SelectOption>
            <SelectOption value="income">Income</SelectOption>
          </Select>
          <TextInput value={txAmount} onChangeText={(v: string) => setTxAmount(v)} placeholder="Amount (PKR)" className="bg-[#303030] border border-white/[0.08] rounded px-2.5 py-1 text-xs w-32 text-[#ececec]" />
          <TextInput value={txDesc} onChangeText={(v: string) => setTxDesc(v)} placeholder="Description..." className="flex-1 bg-[#303030] border border-white/[0.08] rounded px-2.5 py-1 text-xs text-[#ececec]" />
          <Pressable  onPress={() => void addTransaction()} className="px-3 py-1 rounded bg-emerald-600/80 hover:bg-emerald-600 text-white text-xs font-medium">Log Transaction</Pressable>
        </View>
      </View>
    </View>
  );
}
