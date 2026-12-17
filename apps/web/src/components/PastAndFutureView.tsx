"use client";

import React, { useEffect, useState } from "react";
import { Check, Flag, History, Plus, RefreshCw, Trash2, TrendingUp } from "lucide-react";
import { apiFetch, getCached } from "@/lib/api";
import type { GoalItem } from "./types";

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
      const res = await apiFetch<{ ingested: number; paused: boolean }>("/api/v1/integrations/poll", { method: "POST" });
      setSyncNotice(res.paused ? "Monitoring is paused in Settings." : `Synced: ${res.ingested} new observation(s).`);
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

  async function handleAdd(e: React.FormEvent) {
    e.preventDefault();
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

  async function submitOutcome(e: React.FormEvent, decisionId: string) {
    e.preventDefault();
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
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold flex items-center gap-2 capitalize text-[#ececec]">
            <History className="w-5 h-5 text-[#b4b4b4]" /> {subtab.replace("_", " ")}
          </h2>
          <p className="text-xs text-[#8e8e8e]">Timestamped historical records preserving provenance and context.</p>
        </div>

        {(subtab === "moral" || subtab === "decisions" || subtab === "hall") && (
          <form onSubmit={handleAdd} className="flex flex-wrap gap-2">
            {subtab === "hall" && (
              <select value={hallKind} onChange={(e) => setHallKind(e.target.value as "fame" | "shame")} className="bg-[#303030] border border-white/[0.08] rounded-lg px-2 py-1.5 text-xs text-[#ececec]">
                <option value="fame">Hall of Fame</option>
                <option value="shame">Hall of Shame</option>
              </select>
            )}
            <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Title..." className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-xs text-[#ececec]" />
            <input value={desc} onChange={(e) => setDesc(e.target.value)} placeholder="Details / reasoning..." className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-xs text-[#ececec]" />
            <button className="px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] text-xs font-medium flex items-center gap-1">
              <Plus className="w-3.5 h-3.5" /> Record
            </button>
          </form>
        )}
      </div>

      {subtab === "activity" && (
        <div className="bg-[#303030] border border-white/[0.08] rounded-xl p-3 flex flex-wrap items-center justify-between gap-3 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            {(["activitywatch", "screenpipe"] as const).map((src) => {
              const info = (intStatus?.sources as Record<string, { status?: string; connected?: boolean; enabled?: boolean }> | undefined)?.[src];
              const connected = Boolean(info?.connected);
              const label = src === "activitywatch" ? "ActivityWatch" : "Screenpipe OCR";
              const stText = info?.status || "unknown";
              return (
                <span
                  key={src}
                  className={`px-2 py-0.5 rounded border ${
                    connected
                      ? "bg-emerald-500/15 border-emerald-500/30 text-emerald-300"
                      : "bg-[#202123] border-white/[0.08] text-[#b4b4b4]"
                  }`}
                >
                  {label}: {stText}
                </span>
              );
            })}
            {syncNotice && <span className="text-[#ececec]">{syncNotice}</span>}
          </div>
          <button
            type="button"
            onClick={syncCollectors}
            disabled={syncing}
            className="px-3 py-1.5 rounded-lg bg-[#202123] hover:bg-[#303030] border border-white/[0.08] text-xs font-medium text-[#ececec] flex items-center gap-1.5 disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${syncing ? "animate-spin" : ""}`} />
            {syncing ? "Syncing..." : "Sync Now"}
          </button>
        </div>
      )}

      <div className="bg-[#202123] border border-white/[0.08] rounded-xl divide-y divide-white/[0.06]">
        {rows.length === 0 && (
          <div className="p-6 text-sm text-[#8e8e8e]">
            {subtab === "activity"
              ? "No activity observations captured yet. Ensure ActivityWatch (:5600) or Screenpipe (:3030) is running and click Sync Now."
              : "No historical records yet in this view."}
          </div>
        )}
        {rows.map((r, idx) => (
          <div key={String(r.id || idx)} className="p-3.5 text-sm space-y-1">
            <div className="flex items-center justify-between gap-2">
              <div className="font-medium flex flex-wrap items-center gap-2 text-[#ececec]">
                <span>{String(r.title || r.application || r.core_slug || "Record")}</span>
                {subtab === "activity" && Boolean(r.window_title) && (
                  <span className="text-xs font-normal text-[#b4b4b4] truncate max-w-xl">
                    — {String(r.window_title)}
                  </span>
                )}
                {Boolean(r.kind) && (
                  <span className={`text-[10px] px-2 py-0.5 rounded uppercase ${r.kind === "fame" ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/15 text-rose-300"}`}>
                    {String(r.kind)}
                  </span>
                )}
                {subtab === "activity" && Boolean(r.content_label) && (
                  <span className="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-300">
                    {String(r.content_label)}
                  </span>
                )}
                {subtab === "core_history" && typeof r.score === "number" && (
                  <span
                    className={`text-[10px] px-1.5 py-0.5 rounded font-semibold tabular-nums ${
                      Number(r.score) >= 0 ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/15 text-rose-300"
                    }`}
                  >
                    {Number(r.score) > 0 ? `+${Number(r.score).toFixed(2)}` : Number(r.score).toFixed(2)} / 100
                  </span>
                )}
                {subtab === "core_history" && typeof r.delta === "number" && Number(r.delta) !== 0 && (
                  <span
                    className={`text-[10px] px-1.5 py-0.5 rounded tabular-nums ${
                      Number(r.delta) > 0 ? "bg-emerald-500/10 text-emerald-300" : "bg-rose-500/10 text-rose-300"
                    }`}
                  >
                    {Number(r.delta) > 0 ? `+${Number(r.delta).toFixed(2)}` : Number(r.delta).toFixed(2)}
                    {Boolean(r.impact_scale) ? ` · ${String(r.impact_scale)}` : ""}
                  </span>
                )}
                {subtab === "core_history" && Boolean(r.event_source) && (
                  <span className="text-[10px] px-1.5 py-0.5 rounded bg-white/[0.06] text-[#b4b4b4]">
                    {String(r.event_source)}
                  </span>
                )}
                {subtab === "activity" && Boolean(r.interpretation_label) && (
                  <span className="text-[10px] px-1.5 py-0.5 rounded bg-purple-500/15 text-purple-300">
                    {String(r.interpretation_label)}
                  </span>
                )}
              </div>
              {subtab === "activity" && Boolean(r.observed_at) && (
                <span className="text-[11px] text-[#8e8e8e] shrink-0">
                  {new Date(String(r.observed_at)).toLocaleString()}
                </span>
              )}
              {subtab === "decisions" && (
                <button
                  type="button"
                  onClick={() => {
                    setOutcomeDecisionId(String(r.id));
                    setOutcomeText("");
                    setLessonsText("");
                  }}
                  className="text-xs text-[#ececec] hover:underline"
                >
                  Record Outcome
                </button>
              )}
            </div>
            {subtab === "decisions" && outcomeDecisionId === String(r.id) && (
              <form onSubmit={(e) => submitOutcome(e, String(r.id))} className="pt-2 flex flex-wrap gap-2">
                <input
                  value={outcomeText}
                  onChange={(e) => setOutcomeText(e.target.value)}
                  placeholder="Actual outcome..."
                  className="bg-[#303030] border border-white/10 rounded px-2.5 py-1 text-xs text-[#ececec]"
                />
                <input
                  value={lessonsText}
                  onChange={(e) => setLessonsText(e.target.value)}
                  placeholder="Lessons learned (optional)..."
                  className="bg-[#303030] border border-white/10 rounded px-2.5 py-1 text-xs flex-1 text-[#ececec]"
                />
                <button type="submit" className="px-2.5 py-1 rounded bg-[#ececec] text-[#202123] font-medium text-xs">
                  Save
                </button>
                <button
                  type="button"
                  onClick={() => setOutcomeDecisionId(null)}
                  className="px-2.5 py-1 rounded bg-white/[0.06] text-[#8e8e8e] text-xs"
                >
                  Cancel
                </button>
              </form>
            )}
            {Boolean(r.description || r.summary || r.reasoning) && (
              <p className="text-xs text-[#b4b4b4]">{String(r.description || r.summary || r.reasoning)}</p>
            )}
            <div className="text-[11px] text-[#8e8e8e] flex flex-wrap gap-3">
              {Boolean(r.source) && <span>source: {String(r.source)}</span>}
              {subtab === "activity" && <span>duration: {formatDuration(r.duration_seconds)}</span>}
              {Boolean(r.provenance) && <span>provenance: {String(r.provenance)}</span>}
              {Boolean(r.rubric_version) && <span>rubric: {String(r.rubric_version)}</span>}
              {Boolean(r.actual_outcome) && <span className="text-emerald-300">outcome: {String(r.actual_outcome)}</span>}
            </div>
          </div>
        ))}
      </div>
    </div>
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

  async function createGoal(e: React.FormEvent) {
    e.preventDefault();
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

  async function addMilestone(e: React.FormEvent, goalId: string) {
    e.preventDefault();
    const mTitle = (newMilestoneByGoal[goalId] || "").trim();
    if (!mTitle) return;
    await apiFetch(`/api/v1/goals/${goalId}/milestones`, {
      method: "POST",
      body: JSON.stringify({ title: mTitle }),
    });
    setNewMilestoneByGoal((prev) => ({ ...prev, [goalId]: "" }));
    load();
  }

  async function addLinkedTask(e: React.FormEvent, goalId: string) {
    e.preventDefault();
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
      <div className="space-y-4">
        <h2 className="text-lg font-semibold flex items-center gap-2 text-[#ececec]">
          <TrendingUp className="w-5 h-5 text-emerald-400" /> Current Trajectory
        </h2>
        {trajectory && (
          <div className="bg-[#303030] border border-white/[0.08] rounded-xl p-4 space-y-2 text-sm text-[#ececec]">
            <div>Open Tasks/Commitments: {trajectory.open_task_count}</div>
            <div>Completed Tasks/Commitments: {trajectory.completed_task_count}</div>
            <div className="text-xs text-[#8e8e8e]">{trajectory.note}</div>
          </div>
        )}
      </div>
    );
  }

  if (subtab === "predictions") {
    return (
      <div className="space-y-4">
        <h2 className="text-lg font-semibold text-[#ececec]">Scenario-Based Projections</h2>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {scenarios.map((s, idx) => (
            <div key={idx} className="bg-[#303030] border border-white/[0.08] rounded-xl p-4 space-y-2">
              <div className="font-medium text-sm text-[#ececec]">{s.scenario}</div>
              <p className="text-xs text-[#b4b4b4]">{s.outlook}</p>
              <div className="text-[11px] text-[#8e8e8e]">
                Confidence: {s.confidence} · {s.uncertainty}
              </div>
            </div>
          ))}
        </div>
      </div>
    );
  }

  const visibleGoals = statusFilter === "all" ? goals : goals.filter((g) => g.status === statusFilter);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold flex items-center gap-2 text-[#ececec]">
            <Flag className="w-5 h-5 text-[#b4b4b4]" /> Dynamic Goals & Roadmaps
          </h2>
          <p className="text-xs text-[#8e8e8e]">Live trajectory tracking, verified vs probable milestones, and linked tasks.</p>
        </div>
        <div className="flex gap-1.5">
          {(["all", "active", "paused", "completed"] as const).map((st) => (
            <button
              key={st}
              type="button"
              onClick={() => setStatusFilter(st)}
              className={`px-2.5 py-1 rounded-lg text-xs capitalize transition-colors ${
                statusFilter === st ? "bg-[#ececec] text-[#202123] font-medium" : "bg-[#303030] text-[#b4b4b4] hover:text-[#ececec]"
              }`}
            >
              {st}
            </button>
          ))}
        </div>
      </div>

      <form onSubmit={createGoal} className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 grid grid-cols-1 md:grid-cols-5 gap-2">
        <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Goal title..." className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-xs text-[#ececec]" />
        <input value={motivation} onChange={(e) => setMotivation(e.target.value)} placeholder="Why it matters (motivation)..." className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-xs text-[#ececec]" />
        <input value={targetPhrase} onChange={(e) => setTargetPhrase(e.target.value)} placeholder="Target horizon (e.g. Q1 2027)..." className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-xs text-[#ececec]" />
        <input value={milestonesInput} onChange={(e) => setMilestonesInput(e.target.value)} placeholder="Initial milestones (comma-separated)..." className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-xs text-[#ececec]" />
        <button className="px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] text-xs font-medium flex items-center justify-center gap-1">
          <Plus className="w-3.5 h-3.5" /> Add Goal
        </button>
      </form>

      {visibleGoals.length === 0 && (
        <div className="bg-[#202123] border border-white/[0.08] rounded-xl p-6 text-xs text-[#8e8e8e]">
          No goals in this view yet. Add one above or complete the Onboarding setup chat.
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        {visibleGoals.map((g) => (
          <div key={g.id} className="bg-[#202123] border border-white/[0.08] rounded-xl p-4 space-y-3">
            <div className="flex justify-between items-start gap-2">
              <div className="min-w-0">
                <span className="font-semibold text-sm text-[#ececec] block">{g.title}</span>
                {g.motivation && <p className="text-[11px] text-[#b4b4b4] mt-0.5">{g.motivation}</p>}
                <div className="text-[11px] text-[#8e8e8e] flex flex-wrap gap-2 mt-1">
                  {g.direction && <span>trajectory: {g.direction.replace(/_/g, " ")}</span>}
                  {g.target_phrase && <span>· target: {g.target_phrase}</span>}
                  <span>· tasks: {g.tasks_open ?? 0} open / {g.tasks_completed ?? 0} done</span>
                </div>
              </div>
              <div className="flex items-center gap-1.5 shrink-0">
                <select
                  value={g.status}
                  onChange={(e) => updateGoalStatus(g.id, e.target.value)}
                  className="bg-[#303030] border border-white/[0.08] rounded px-2 py-1 text-[11px] text-[#ececec]"
                >
                  <option value="active">Active</option>
                  <option value="paused">Paused</option>
                  <option value="completed">Completed</option>
                  <option value="abandoned">Abandoned</option>
                </select>
                <button
                  type="button"
                  onClick={() => removeGoal(g.id)}
                  title="Delete goal"
                  className="p-1 rounded hover:bg-rose-500/20 text-[#8e8e8e] hover:text-rose-300"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>

            <div className="space-y-1">
              <div className="flex justify-between text-[11px]">
                <span className="text-[#8e8e8e]">Progress</span>
                <span className="text-emerald-300 font-medium">{g.progress_percent}% verified</span>
              </div>
              <div className="h-1.5 w-full rounded-full bg-[#303030] overflow-hidden">
                <div className="h-full bg-emerald-400 transition-all" style={{ width: `${Math.min(100, Math.max(0, g.progress_percent))}%` }} />
              </div>
            </div>

            <div className="space-y-1.5">
              {g.milestones.map((m) => (
                <div key={m.id} className="flex items-center justify-between text-xs bg-[#303030] px-2.5 py-1.5 rounded text-[#ececec] gap-2">
                  <span className="truncate">{m.title}</span>
                  <select
                    value={m.verification_status}
                    onChange={(e) => setMilestoneStatus(m.id, e.target.value)}
                    className="bg-[#202123] border border-white/[0.08] rounded px-1.5 py-0.5 text-[10px] text-[#ececec] shrink-0"
                  >
                    <option value="unverified">unverified</option>
                    <option value="probable_complete">probable</option>
                    <option value="verified_complete">verified</option>
                  </select>
                </div>
              ))}
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5 pt-1">
              <form onSubmit={(e) => addMilestone(e, g.id)} className="flex gap-1">
                <input
                  value={newMilestoneByGoal[g.id] || ""}
                  onChange={(e) => setNewMilestoneByGoal((prev) => ({ ...prev, [g.id]: e.target.value }))}
                  placeholder="+ Add milestone..."
                  className="flex-1 min-w-0 bg-[#303030] border border-white/[0.08] rounded px-2 py-1 text-[11px] text-[#ececec]"
                />
                <button className="px-2 py-1 rounded bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-[11px] text-[#ececec]">
                  Add
                </button>
              </form>
              <form onSubmit={(e) => addLinkedTask(e, g.id)} className="flex gap-1">
                <input
                  value={newTaskByGoal[g.id] || ""}
                  onChange={(e) => setNewTaskByGoal((prev) => ({ ...prev, [g.id]: e.target.value }))}
                  placeholder="+ Link task to Matrix..."
                  className="flex-1 min-w-0 bg-[#303030] border border-white/[0.08] rounded px-2 py-1 text-[11px] text-[#ececec]"
                />
                <button className="px-2 py-1 rounded bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-[11px] text-[#ececec]">
                  Task
                </button>
              </form>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
