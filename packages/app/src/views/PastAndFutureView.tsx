import React, { useEffect, useState } from "react";
import { Pressable, Select, SelectOption, Text, TextInput, View } from "../ui";
import { Check, Flag, History, Plus, RefreshCw, Trash2, TrendingUp } from "../ui/icons";
import { apiFetch, getCached } from "@pacteus/api";
import type { GoalItem } from "@pacteus/api";
import { isDesktopApp, syncCollectorsNow } from "../lib/native";

function formatDuration(sec: unknown): string {
  const s = Number(sec || 0);
  if (!Number.isFinite(s) || s <= 0) return "0s";
  const mins = Math.floor(s / 60);
  const rem = Math.round(s % 60);
  if (mins >= 60) {
    const hrs = Math.floor(mins / 60);
    return `${hrs}h ${mins % 60}m`;
  }
  return mins > 0 ? `${mins}m ${rem}s` : `${rem}s`;
}

const PAST_ENDPOINTS = {
  activity: "/api/v1/history/activity",
  moral: "/api/v1/history/moral",
  decisions: "/api/v1/history/decisions",
  hall: "/api/v1/history/hall",
  core_history: "/api/v1/history/cores",
} as const;

export function PastHistoryView({ subtab, refreshTick = 0 }: { subtab: "activity" | "moral" | "decisions" | "hall" | "core_history"; refreshTick?: number }) {
  const [rows, setRows] = useState<Record<string, unknown>[]>(() => getCached(PAST_ENDPOINTS[subtab]) || []);
  const [intStatus, setIntStatus] = useState<Record<string, unknown> | null>(
    () => getCached("/api/v1/integrations/status") ?? null
  );
  const [syncing, setSyncing] = useState(false);
  const [syncNotice, setSyncNotice] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const [desc, setDesc] = useState("");
  const [hallKind, setHallKind] = useState<"fame" | "shame">("fame");
  const [outcomeDecisionId, setOutcomeDecisionId] = useState<string | null>(null);
  const [outcomeText, setOutcomeText] = useState("");
  const [lessonsText, setLessonsText] = useState("");

  async function load() {
    if (subtab === "activity") {
      const [hist, st] = await Promise.allSettled([
        apiFetch<Record<string, unknown>[]>(PAST_ENDPOINTS.activity),
        apiFetch<Record<string, unknown>>("/api/v1/integrations/status"),
      ]);
      if (hist.status === "fulfilled") setRows(hist.value);
      if (st.status === "fulfilled") setIntStatus(st.value);
    } else {
      try {
        setRows(await apiFetch<Record<string, unknown>[]>(PAST_ENDPOINTS[subtab]));
      } catch {
        // keep cached rows
      }
    }
  }

  async function syncCollectors() {
    setSyncing(true);
    setSyncNotice(null);
    try {
      setSyncNotice(await syncCollectorsNow());
      await load();
    } catch {
      setSyncNotice("Collector sync failed.");
    } finally {
      setSyncing(false);
    }
  }

  useEffect(() => {
    load();
  }, [subtab, refreshTick]);

  async function handleAdd(e?: unknown) {
    if (!title.trim()) return;
    if (subtab === "moral") {
      await apiFetch("/api/v1/history/moral", {
        method: "POST",
        body: JSON.stringify({ title: title.trim(), description: desc.trim() || title.trim(), provenance: "user_report" }),
      });
    } else if (subtab === "decisions") {
      await apiFetch("/api/v1/history/decisions", {
        method: "POST",
        body: JSON.stringify({
          title: title.trim(),
          context: desc.trim() || "Recorded decision",
          alternatives: [],
          reasoning: desc.trim() || "User reasoning",
        }),
      });
    } else if (subtab === "hall") {
      await apiFetch("/api/v1/history/hall", {
        method: "POST",
        body: JSON.stringify({ kind: hallKind, title: title.trim(), description: desc.trim() || title.trim() }),
      });
    }
    setTitle("");
    setDesc("");
    load();
  }

  async function submitOutcome(decisionId: string) {
    if (!outcomeText.trim()) return;
    await apiFetch(
      `/api/v1/history/decisions/${decisionId}/outcome?actual_outcome=${encodeURIComponent(outcomeText.trim())}&lessons_learned=${encodeURIComponent(lessonsText.trim())}`,
      { method: "PATCH" }
    );
    setOutcomeDecisionId(null);
    setOutcomeText("");
    setLessonsText("");
    load();
  }

  return (
    <View className="space-y-4">
      <View className="flex flex-wrap items-center justify-between gap-3">
        <View>
          <Text className="text-lg font-semibold flex items-center gap-2 capitalize text-[#ececec]">
            <History className="w-5 h-5 text-[#b4b4b4]" /> {subtab.replace("_", " ")}
          </Text>
          <Text className="text-xs text-[#8e8e8e]">Timestamped historical records preserving provenance and context.</Text>
        </View>

        {(subtab === "moral" || subtab === "decisions" || subtab === "hall") && (
          <View className="flex flex-wrap gap-2">
            {subtab === "hall" && (
              <Select value={hallKind} onValueChange={(v: string) => setHallKind(v as "fame" | "shame")} className="bg-[#303030] border border-white/[0.08] rounded-lg px-2 py-1.5 text-xs text-[#ececec]">
                <SelectOption value="fame">Hall of Fame</SelectOption>
                <SelectOption value="shame">Hall of Shame</SelectOption>
              </Select>
            )}
            <TextInput value={title} onChangeText={(v: string) => setTitle(v)} placeholder="Title..." className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-xs text-[#ececec]" />
            <TextInput value={desc} onChangeText={(v: string) => setDesc(v)} placeholder="Details / reasoning..." className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-xs text-[#ececec]" />
            <Pressable  onPress={() => void handleAdd()} className="px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] text-xs font-medium flex items-center gap-1">
              <Plus className="w-3.5 h-3.5" /> Record
            </Pressable>
          </View>
        )}
      </View>

      {subtab === "activity" && (
        <View className="bg-[#303030] border border-white/[0.08] rounded-xl p-3 flex flex-wrap items-center justify-between gap-3 text-xs">
          <View className="flex flex-wrap items-center gap-2">
            {(["activitywatch", "screenpipe"] as const).map((src) => {
              const info = (intStatus?.sources as Record<string, { status?: string; connected?: boolean; enabled?: boolean }> | undefined)?.[src];
              const connected = Boolean(info?.connected);
              const label = src === "activitywatch" ? "ActivityWatch" : "Screenpipe OCR";
              const stText = info?.status || "unknown";
              return (
                <View
                  key={src}
                  className={`px-2 py-0.5 rounded border ${
                    connected
                      ? "bg-emerald-500/15 border-emerald-500/30 text-emerald-300"
                      : "bg-[#202123] border-white/[0.08] text-[#b4b4b4]"
                  }`}
                >
                  {label}: {stText}
                </View>
              );
            })}
            {syncNotice && <Text className="text-[#ececec]">{syncNotice}</Text>}
          </View>
          {isDesktopApp() && (
          <Pressable
            onPress={syncCollectors}
            disabled={syncing}
            className="px-3 py-1.5 rounded-lg bg-[#202123] hover:bg-[#303030] border border-white/[0.08] text-xs font-medium text-[#ececec] flex items-center gap-1.5 disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${syncing ? "animate-spin" : ""}`} />
            {syncing ? "Syncing..." : "Sync Now"}
          </Pressable>
          )}
        </View>
      )}

      <View className="bg-[#202123] border border-white/[0.08] rounded-xl divide-y divide-white/[0.06]">
        {rows.length === 0 && (
          <View className="p-6 text-sm text-[#8e8e8e]">
            {subtab === "activity"
              ? "No activity observations captured yet. Activity is streamed from the Pacteus desktop app, which needs ActivityWatch or Screenpipe running on that computer."
              : "No historical records yet in this view."}
          </View>
        )}
        {rows.map((r, idx) => (
          <View key={String(r.id || idx)} className="p-3.5 text-sm space-y-1">
            <View className="flex items-center justify-between gap-2">
              <View className="font-medium flex flex-wrap items-center gap-2 text-[#ececec]">
                <Text>{String(r.title || r.application || r.core_slug || "Record")}</Text>
                {subtab === "activity" && Boolean(r.window_title) && (
                  <Text className="text-xs font-normal text-[#b4b4b4] truncate max-w-xl">
                    — {String(r.window_title)}
                  </Text>
                )}
                {Boolean(r.kind) && (
                  <View className={`text-[10px] px-2 py-0.5 rounded uppercase ${r.kind === "fame" ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/15 text-rose-300"}`}>
                    {String(r.kind)}
                  </View>
                )}
                {subtab === "activity" && Boolean(r.content_label) && (
                  <View className="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-300">
                    {String(r.content_label)}
                  </View>
                )}
                {subtab === "core_history" && typeof r.score === "number" && (
                  <View
                    className={`text-[10px] px-1.5 py-0.5 rounded font-semibold tabular-nums ${
                      Number(r.score) >= 0 ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/15 text-rose-300"
                    }`}
                  >
                    {Number(r.score) > 0 ? `+${Number(r.score).toFixed(2)}` : Number(r.score).toFixed(2)} / 100
                  </View>
                )}
                {subtab === "core_history" && typeof r.delta === "number" && Number(r.delta) !== 0 && (
                  <View
                    className={`text-[10px] px-1.5 py-0.5 rounded tabular-nums ${
                      Number(r.delta) > 0 ? "bg-emerald-500/10 text-emerald-300" : "bg-rose-500/10 text-rose-300"
                    }`}
                  >
                    {Number(r.delta) > 0 ? `+${Number(r.delta).toFixed(2)}` : Number(r.delta).toFixed(2)}
                    {Boolean(r.impact_scale) ? ` · ${String(r.impact_scale)}` : ""}
                  </View>
                )}
                {subtab === "core_history" && Boolean(r.event_source) && (
                  <View className="text-[10px] px-1.5 py-0.5 rounded bg-white/[0.06] text-[#b4b4b4]">
                    {String(r.event_source)}
                  </View>
                )}
                {subtab === "activity" && Boolean(r.interpretation_label) && (
                  <View className="text-[10px] px-1.5 py-0.5 rounded bg-purple-500/15 text-purple-300">
                    {String(r.interpretation_label)}
                  </View>
                )}
              </View>
              {subtab === "activity" && Boolean(r.observed_at) && (
                <View className="text-[11px] text-[#8e8e8e] shrink-0">
                  {new Date(String(r.observed_at)).toLocaleString()}
                </View>
              )}
              {subtab === "decisions" && (
                <Pressable
                  onPress={() => {
                    setOutcomeDecisionId(String(r.id));
                    setOutcomeText("");
                    setLessonsText("");
                  }}
                  className="text-xs text-[#ececec] hover:underline"
                >
                  Record Outcome
                </Pressable>
              )}
            </View>
            {subtab === "decisions" && outcomeDecisionId === String(r.id) && (
              <View className="pt-2 flex flex-wrap gap-2">
                <TextInput
                  value={outcomeText}
                  onChangeText={(v: string) => setOutcomeText(v)}
                  placeholder="Actual outcome..."
                  className="bg-[#303030] border border-white/10 rounded px-2.5 py-1 text-xs text-[#ececec]"
                />
                <TextInput
                  value={lessonsText}
                  onChangeText={(v: string) => setLessonsText(v)}
                  placeholder="Lessons learned (optional)..."
                  className="bg-[#303030] border border-white/10 rounded px-2.5 py-1 text-xs flex-1 text-[#ececec]"
                />
                <Pressable
                  onPress={() => void submitOutcome(String(r.id))}
                  className="px-2.5 py-1 rounded bg-[#ececec] text-[#202123] font-medium text-xs"
                >
                  Save
                </Pressable>
                <Pressable
                  onPress={() => setOutcomeDecisionId(null)}
                  className="px-2.5 py-1 rounded bg-white/[0.06] text-[#8e8e8e] text-xs"
                >
                  Cancel
                </Pressable>
              </View>
            )}
            {Boolean(r.description || r.summary || r.reasoning) && (
              <Text className="text-xs text-[#b4b4b4]">{String(r.description || r.summary || r.reasoning)}</Text>
            )}
            <View className="text-[11px] text-[#8e8e8e] flex flex-wrap gap-3">
              {Boolean(r.source) && <Text>source: {String(r.source)}</Text>}
              {subtab === "activity" && <Text>duration: {formatDuration(r.duration_seconds)}</Text>}
              {Boolean(r.provenance) && <Text>provenance: {String(r.provenance)}</Text>}
              {Boolean(r.rubric_version) && <Text>rubric: {String(r.rubric_version)}</Text>}
              {Boolean(r.actual_outcome) && <Text className="text-emerald-300">outcome: {String(r.actual_outcome)}</Text>}
            </View>
          </View>
        ))}
      </View>
    </View>
  );
}

export function GoalsAndFutureView({ subtab, refreshTick = 0 }: { subtab: "trajectory" | "predictions" | "goals"; refreshTick?: number }) {
  const [goals, setGoals] = useState<GoalItem[]>(() => getCached<GoalItem[]>("/api/v1/goals") || []);
  const [trajectory, setTrajectory] = useState<{ open_task_count: number; completed_task_count: number; note: string } | null>(
    () => getCached("/api/v1/future/trajectory") ?? null
  );
  const [scenarios, setScenarios] = useState<{ scenario: string; outlook: string; confidence: string; uncertainty: string }[]>(
    () => getCached<{ scenarios: { scenario: string; outlook: string; confidence: string; uncertainty: string }[] }>("/api/v1/future/predictions")?.scenarios || []
  );
  const [title, setTitle] = useState("");
  const [milestonesInput, setMilestonesInput] = useState("");
  const [motivation, setMotivation] = useState("");
  const [targetPhrase, setTargetPhrase] = useState("");
  const [statusFilter, setStatusFilter] = useState<"all" | "active" | "paused" | "completed">("all");
  const [newMilestoneByGoal, setNewMilestoneByGoal] = useState<Record<string, string>>({});
  const [newTaskByGoal, setNewTaskByGoal] = useState<Record<string, string>>({});

  async function load() {
    try {
      if (subtab === "goals") {
        setGoals(await apiFetch<GoalItem[]>("/api/v1/goals"));
      } else if (subtab === "trajectory") {
        setTrajectory(await apiFetch<typeof trajectory>("/api/v1/future/trajectory"));
      } else {
        const res = await apiFetch<{ scenarios: typeof scenarios }>("/api/v1/future/predictions");
        setScenarios(res.scenarios);
      }
    } catch {
      // keep cached data
    }
  }

  useEffect(() => {
    load();
  }, [subtab, refreshTick]);

  async function createGoal(e?: unknown) {
    if (!title.trim()) return;
    const milestones = milestonesInput
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    await apiFetch("/api/v1/goals", {
      method: "POST",
      body: JSON.stringify({
        title: title.trim(),
        motivation: motivation.trim() || null,
        target_phrase: targetPhrase.trim() || null,
        milestones,
      }),
    });
    setTitle("");
    setMilestonesInput("");
    setMotivation("");
    setTargetPhrase("");
    load();
  }

  async function updateGoalStatus(goalId: string, status: string) {
    await apiFetch(`/api/v1/goals/${goalId}`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    });
    load();
  }

  async function removeGoal(goalId: string) {
    await apiFetch(`/api/v1/goals/${goalId}`, { method: "DELETE" });
    load();
  }

  async function addMilestone(goalId: string) {
    const mTitle = (newMilestoneByGoal[goalId] || "").trim();
    if (!mTitle) return;
    await apiFetch(`/api/v1/goals/${goalId}/milestones`, {
      method: "POST",
      body: JSON.stringify({ title: mTitle }),
    });
    setNewMilestoneByGoal((prev) => ({ ...prev, [goalId]: "" }));
    load();
  }

  async function addLinkedTask(goalId: string) {
    const tTitle = (newTaskByGoal[goalId] || "").trim();
    if (!tTitle) return;
    await apiFetch("/api/v1/tasks", {
      method: "POST",
      body: JSON.stringify({ title: tTitle, kind: "task", goal_id: goalId, is_important: true }),
    });
    setNewTaskByGoal((prev) => ({ ...prev, [goalId]: "" }));
    load();
  }

  async function setMilestoneStatus(id: string, verification_status: string) {
    await apiFetch(`/api/v1/goals/milestones/${id}/status`, {
      method: "POST",
      body: JSON.stringify({ verification_status, actor: "user" }),
    });
    load();
  }

  if (subtab === "trajectory") {
    return (
      <View className="space-y-4">
        <Text className="text-lg font-semibold flex items-center gap-2 text-[#ececec]">
          <TrendingUp className="w-5 h-5 text-emerald-400" /> Current Trajectory
        </Text>
        {trajectory && (
          <View className="bg-[#303030] border border-white/[0.08] rounded-xl p-4 space-y-2 text-sm text-[#ececec]">
            <View>Open Tasks/Commitments: {trajectory.open_task_count}</View>
            <View>Completed Tasks/Commitments: {trajectory.completed_task_count}</View>
            <View className="text-xs text-[#8e8e8e]">{trajectory.note}</View>
          </View>
        )}
      </View>
    );
  }

  if (subtab === "predictions") {
    return (
      <View className="space-y-4">
        <Text className="text-lg font-semibold text-[#ececec]">Scenario-Based Projections</Text>
        <View className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {scenarios.map((s, idx) => (
            <View key={idx} className="bg-[#303030] border border-white/[0.08] rounded-xl p-4 space-y-2">
              <View className="font-medium text-sm text-[#ececec]">{s.scenario}</View>
              <Text className="text-xs text-[#b4b4b4]">{s.outlook}</Text>
              <View className="text-[11px] text-[#8e8e8e]">
                Confidence: {s.confidence} · {s.uncertainty}
              </View>
            </View>
          ))}
        </View>
      </View>
    );
  }

  const visibleGoals = statusFilter === "all" ? goals : goals.filter((g) => g.status === statusFilter);

  return (
    <View className="space-y-4">
      <View className="flex flex-wrap items-center justify-between gap-3">
        <View>
          <Text className="text-lg font-semibold flex items-center gap-2 text-[#ececec]">
            <Flag className="w-5 h-5 text-[#b4b4b4]" /> Dynamic Goals & Roadmaps
          </Text>
          <Text className="text-xs text-[#8e8e8e]">Live trajectory tracking, verified vs probable milestones, and linked tasks.</Text>
        </View>
        <View className="flex gap-1.5">
          {(["all", "active", "paused", "completed"] as const).map((st) => (
            <Pressable
              key={st}
              onPress={() => setStatusFilter(st)}
              className={`px-2.5 py-1 rounded-lg text-xs capitalize transition-colors ${
                statusFilter === st ? "bg-[#ececec] text-[#202123] font-medium" : "bg-[#303030] text-[#b4b4b4] hover:text-[#ececec]"
              }`}
            >
              {st}
            </Pressable>
          ))}
        </View>
      </View>

      <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 grid grid-cols-1 md:grid-cols-5 gap-2">
        <TextInput value={title} onChangeText={(v: string) => setTitle(v)} placeholder="Goal title..." className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-xs text-[#ececec]" />
        <TextInput value={motivation} onChangeText={(v: string) => setMotivation(v)} placeholder="Why it matters (motivation)..." className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-xs text-[#ececec]" />
        <TextInput value={targetPhrase} onChangeText={(v: string) => setTargetPhrase(v)} placeholder="Target horizon (e.g. Q1 2027)..." className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-xs text-[#ececec]" />
        <TextInput value={milestonesInput} onChangeText={(v: string) => setMilestonesInput(v)} placeholder="Initial milestones (comma-separated)..." className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-xs text-[#ececec]" />
        <Pressable  onPress={() => void createGoal()} className="px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] text-xs font-medium flex items-center justify-center gap-1">
          <Plus className="w-3.5 h-3.5" /> Add Goal
        </Pressable>
      </View>

      {visibleGoals.length === 0 && (
        <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-6 text-xs text-[#8e8e8e]">
          No goals in this view yet. Add one above or complete the Onboarding setup chat.
        </View>
      )}

      <View className="grid grid-cols-1 md:grid-cols-2 gap-3">
        {visibleGoals.map((g) => (
          <View key={g.id} className="bg-[#202123] border border-white/[0.08] rounded-xl p-4 space-y-3">
            <View className="flex justify-between items-start gap-2">
              <View className="min-w-0">
                <View className="font-semibold text-sm text-[#ececec] block">{g.title}</View>
                {g.motivation && <Text className="text-[11px] text-[#b4b4b4] mt-0.5">{g.motivation}</Text>}
                <View className="text-[11px] text-[#8e8e8e] flex flex-wrap gap-2 mt-1">
                  {g.direction && <Text>trajectory: {g.direction.replace(/_/g, " ")}</Text>}
                  {g.target_phrase && <Text>· target: {g.target_phrase}</Text>}
                  <Text>· tasks: {g.tasks_open ?? 0} open / {g.tasks_completed ?? 0} done</Text>
                </View>
              </View>
              <View className="flex items-center gap-1.5 shrink-0">
                <Select
                  value={g.status}
                  onValueChange={(v: string) => updateGoalStatus(g.id, v)}
                  className="bg-[#303030] border border-white/[0.08] rounded px-2 py-1 text-[11px] text-[#ececec]"
                >
                  <SelectOption value="active">Active</SelectOption>
                  <SelectOption value="paused">Paused</SelectOption>
                  <SelectOption value="completed">Completed</SelectOption>
                  <SelectOption value="abandoned">Abandoned</SelectOption>
                </Select>
                <Pressable
                  onPress={() => removeGoal(g.id)}
                  className="p-1 rounded hover:bg-rose-500/20 text-[#8e8e8e] hover:text-rose-300"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </Pressable>
              </View>
            </View>

            <View className="space-y-1">
              <View className="flex justify-between text-[11px]">
                <Text className="text-[#8e8e8e]">Progress</Text>
                <Text className="text-emerald-300 font-medium">{g.progress_percent}% verified</Text>
              </View>
              <View className="h-1.5 w-full rounded-full bg-[#303030] overflow-hidden">
                <View className="h-full bg-emerald-400 transition-all" style={{ width: `${Math.min(100, Math.max(0, g.progress_percent))}%` }} />
              </View>
            </View>

            <View className="space-y-1.5">
              {g.milestones.map((m) => (
                <View key={m.id} className="flex items-center justify-between text-xs bg-[#303030] px-2.5 py-1.5 rounded text-[#ececec] gap-2">
                  <Text className="truncate">{m.title}</Text>
                  <Select
                    value={m.verification_status}
                    onValueChange={(v: string) => setMilestoneStatus(m.id, v)}
                    className="bg-[#202123] border border-white/[0.08] rounded px-1.5 py-0.5 text-[10px] text-[#ececec] shrink-0"
                  >
                    <SelectOption value="unverified">unverified</SelectOption>
                    <SelectOption value="probable_complete">probable</SelectOption>
                    <SelectOption value="verified_complete">verified</SelectOption>
                  </Select>
                </View>
              ))}
            </View>

            <View className="grid grid-cols-1 sm:grid-cols-2 gap-1.5 pt-1">
              <View className="flex gap-1">
                <TextInput
                  value={newMilestoneByGoal[g.id] || ""}
                  onChangeText={(v: string) => setNewMilestoneByGoal((prev) => ({ ...prev, [g.id]: v }))}
                  placeholder="+ Add milestone..."
                  className="flex-1 min-w-0 bg-[#303030] border border-white/[0.08] rounded px-2 py-1 text-[11px] text-[#ececec]"
                />
                <Pressable
                  onPress={() => void addMilestone(g.id)}
                  className="px-2 py-1 rounded bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-[11px] text-[#ececec]"
                >
                  Add
                </Pressable>
              </View>
              <View className="flex gap-1">
                <TextInput
                  value={newTaskByGoal[g.id] || ""}
                  onChangeText={(v: string) => setNewTaskByGoal((prev) => ({ ...prev, [g.id]: v }))}
                  placeholder="+ Link task to Matrix..."
                  className="flex-1 min-w-0 bg-[#303030] border border-white/[0.08] rounded px-2 py-1 text-[11px] text-[#ececec]"
                />
                <Pressable
                  onPress={() => void addLinkedTask(g.id)}
                  className="px-2 py-1 rounded bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-[11px] text-[#ececec]"
                >
                  Task
                </Pressable>
              </View>
            </View>
          </View>
        ))}
      </View>
    </View>
  );
}
