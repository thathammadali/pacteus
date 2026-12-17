"use client";

import React, { useEffect, useState } from "react";
import { CheckCircle2, Plus, Compass } from "lucide-react";
import { apiFetch, getCached } from "@/lib/api";
import type { MatrixData, OngoingItem, OpportunityItem, TaskItem } from "./types";

export function MatrixView({ refreshTick = 0, onDataChanged }: { refreshTick?: number; onDataChanged: () => void }) {
  const [matrix, setMatrix] = useState<MatrixData>(
    () => getCached<MatrixData>("/api/v1/matrix") || { do_now: [], schedule: [], delegate: [], eliminate: [] }
  );
  const [title, setTitle] = useState("");
  const [kind, setKind] = useState<"task" | "commitment">("task");
  const [important, setImportant] = useState(true);

  async function load() {
    try {
      const data = await apiFetch<MatrixData>("/api/v1/matrix");
      setMatrix(data);
    } catch {
      // keep cached data visible
    }
  }

  useEffect(() => {
    load();
  }, [refreshTick]);

  async function addTask(e: React.FormEvent) {
    e.preventDefault();
    if (!title.trim()) return;
    await apiFetch("/api/v1/tasks", {
      method: "POST",
      body: JSON.stringify({ title: title.trim(), kind, is_important: important }),
    });
    setTitle("");
    await load();
    onDataChanged();
  }

  async function moveQuadrant(taskId: string, quadrant: string) {
    await apiFetch(`/api/v1/matrix/${taskId}/move`, {
      method: "POST",
      body: JSON.stringify({ quadrant }),
    });
    await load();
    onDataChanged();
  }

  async function completeTask(taskId: string) {
    await apiFetch(`/api/v1/tasks/${taskId}`, {
      method: "PATCH",
      body: JSON.stringify({ status: "completed" }),
    });
    await load();
    onDataChanged();
  }

  async function toggleSubtask(task: TaskItem, idx: number) {
    const cur = Array.isArray(task.subtasks) ? task.subtasks : [];
    const next = cur.map((s, i) => (i === idx ? { ...s, done: !s.done } : s));
    await apiFetch(`/api/v1/tasks/${task.id}`, {
      method: "PATCH",
      body: JSON.stringify({ subtasks: next }),
    });
    await load();
    onDataChanged();
  }

  const quads: { key: keyof MatrixData; label: string; hint: string; color: string }[] = [
    { key: "do_now", label: "Q1 · Do Now", hint: "Urgent & Important", color: "border-rose-500/35" },
    { key: "schedule", label: "Q2 · Schedule", hint: "Not Urgent & Important", color: "border-white/[0.14]" },
    { key: "delegate", label: "Q3 · Delegate / Quick", hint: "Urgent & Less Important", color: "border-amber-500/35" },
    { key: "eliminate", label: "Q4 · Eliminate / Defer", hint: "Not Urgent & Less Important", color: "border-white/[0.08]" },
  ];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-[#ececec]">Eisenhower Matrix</h2>
          <p className="text-xs text-[#8e8e8e]">Shared view over canonical task & commitment records.</p>
        </div>
        <form onSubmit={addTask} className="flex flex-wrap items-center gap-2">
          <input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="New task or commitment..."
            className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-sm text-[#ececec] placeholder:text-[#8e8e8e]"
          />
          <select
            value={kind}
            onChange={(e) => setKind(e.target.value as "task" | "commitment")}
            className="bg-[#303030] border border-white/[0.08] rounded-lg px-2 py-1.5 text-xs text-[#ececec]"
          >
            <option value="task">Task</option>
            <option value="commitment">Commitment</option>
          </select>
          <label className="flex items-center gap-1.5 text-xs text-[#8e8e8e]">
            <input type="checkbox" checked={important} onChange={(e) => setImportant(e.target.checked)} />
            Important
          </label>
          <button className="px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] text-xs font-medium flex items-center gap-1">
            <Plus className="w-3.5 h-3.5" /> Add
          </button>
        </form>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {quads.map((q) => (
          <div key={q.key} className={`bg-[#202123] border ${q.color} rounded-xl p-4 space-y-3`}>
            <div className="flex items-center justify-between">
              <div>
                <h3 className="text-sm font-semibold text-[#ececec]">{q.label}</h3>
                <p className="text-[11px] text-[#8e8e8e]">{q.hint}</p>
              </div>
              <span className="text-xs text-[#8e8e8e]">{matrix[q.key].length}</span>
            </div>
            <div className="space-y-2">
              {matrix[q.key].map((t) => (
                <div key={t.id} className="bg-[#303030] border border-white/[0.08] rounded-lg p-2.5 flex items-start justify-between gap-2">
                  <div>
                    <div className="text-sm font-medium text-[#ececec]">{t.title}</div>
                    {t.description && <p className="text-xs text-[#b4b4b4] mt-0.5">{t.description}</p>}
                    <div className="text-[11px] text-[#8e8e8e] flex flex-wrap gap-2 mt-0.5">
                      <span className="uppercase">{t.kind}</span>
                      {t.counterparty && <span>· To: {t.counterparty}</span>}
                      {t.due_at && <span>· Due: {new Date(t.due_at).toLocaleString()}</span>}
                      {Array.isArray(t.subtasks) && t.subtasks.length > 0 && (
                        <span>
                          · {t.subtasks.filter((s) => s.done).length}/{t.subtasks.length} steps
                        </span>
                      )}
                    </div>
                    {Array.isArray(t.subtasks) && t.subtasks.length > 0 && (
                      <div className="mt-1.5 space-y-1">
                        {t.subtasks.map((st, idx) => (
                          <label key={`${t.id}-sub-${idx}`} className="flex items-center gap-1.5 text-xs text-[#b4b4b4] cursor-pointer">
                            <input
                              type="checkbox"
                              checked={Boolean(st.done)}
                              onChange={() => toggleSubtask(t, idx)}
                              className="rounded border-white/20 bg-[#202123]"
                            />
                            <span className={st.done ? "line-through text-[#8e8e8e]" : "text-[#ececec]"}>{st.title}</span>
                          </label>
                        ))}
                      </div>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    <select
                      value={q.key}
                      onChange={(e) => moveQuadrant(t.id, e.target.value)}
                      className="bg-[#202123] border border-white/[0.1] rounded px-1.5 py-1 text-[11px] text-[#ececec]"
                    >
                      <option value="do_now">Do Now</option>
                      <option value="schedule">Schedule</option>
                      <option value="delegate">Delegate</option>
                      <option value="eliminate">Eliminate</option>
                    </select>
                    <button
                      onClick={() => completeTask(t.id)}
                      title="Mark completed"
                      className="p-1 rounded hover:bg-emerald-500/20 text-emerald-400"
                    >
                      <CheckCircle2 className="w-4 h-4" />
                    </button>
                  </div>
                </div>
              ))}
              {matrix[q.key].length === 0 && <p className="text-xs text-[#8e8e8e]">No items in this quadrant.</p>}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export function OngoingView({ refreshTick = 0 }: { refreshTick?: number }) {
  const [items, setItems] = useState<OngoingItem[]>(() => getCached<OngoingItem[]>("/api/v1/ongoing") || []);
  const [tasks, setTasks] = useState<TaskItem[]>(() => getCached<TaskItem[]>("/api/v1/tasks") || []);
  const [name, setName] = useState("");
  const [category, setCategory] = useState("project");

  async function load() {
    const [ongoingRes, taskRes] = await Promise.allSettled([
      apiFetch<OngoingItem[]>("/api/v1/ongoing"),
      apiFetch<TaskItem[]>("/api/v1/tasks"),
    ]);
    if (ongoingRes.status === "fulfilled") setItems(ongoingRes.value);
    if (taskRes.status === "fulfilled") setTasks(taskRes.value);
  }
  useEffect(() => {
    load();
  }, [refreshTick]);

  async function createItem(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) return;
    await apiFetch("/api/v1/ongoing", {
      method: "POST",
      body: JSON.stringify({ name: name.trim(), category }),
    });
    setName("");
    load();
  }

  async function conclude(id: string, outcome: "completed" | "abandoned" | "cancelled") {
    await apiFetch(`/api/v1/ongoing/${id}/conclude`, {
      method: "POST",
      body: JSON.stringify({ outcome, record_to_hall: outcome === "completed" || outcome === "abandoned" }),
    });
    load();
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-[#ececec]">Ongoing Responsibilities & Initiatives</h2>
          <p className="text-xs text-[#8e8e8e]">Concluding an item preserves its outcome in Past without losing history.</p>
        </div>
        <form onSubmit={createItem} className="flex gap-2">
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Project, society role, course..."
            className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-sm text-[#ececec] placeholder:text-[#8e8e8e]"
          />
          <select value={category} onChange={(e) => setCategory(e.target.value)} className="bg-[#303030] border border-white/[0.08] rounded-lg px-2 py-1.5 text-xs text-[#ececec]">
            <option value="project">Project</option>
            <option value="academic">Academic</option>
            <option value="organization">Organization</option>
            <option value="leadership">Leadership</option>
          </select>
          <button className="px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] text-xs font-medium">Add</button>
        </form>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        {items.map((item) => {
          const linkedTasks = tasks.filter(
            (t) => t.ongoing_item_id === item.id && t.status !== "cancelled"
          );
          return (
            <div key={item.id} className="bg-[#202123] border border-white/[0.08] rounded-xl p-4 space-y-2">
              <div className="flex items-center justify-between">
                <span className="font-medium text-sm text-[#ececec]">{item.name}</span>
                <span className="text-[11px] px-2 py-0.5 rounded bg-[#303030] text-[#b4b4b4] uppercase">{item.status}</span>
              </div>
              <div className="text-xs text-[#8e8e8e]">Category: {item.category}</div>
              {item.description && <p className="text-xs text-[#b4b4b4]">{item.description}</p>}
              {((item.associated_orgs && item.associated_orgs.length > 0) ||
                (item.associated_people && item.associated_people.length > 0)) && (
                <div className="flex flex-wrap gap-1.5 pt-0.5">
                  {(item.associated_orgs || []).map((org) => (
                    <span key={`org-${org}`} className="text-[10px] px-1.5 py-0.5 rounded bg-[#303030] text-[#ececec]">
                      {org}
                    </span>
                  ))}
                  {(item.associated_people || []).map((person) => (
                    <span key={`ppl-${person}`} className="text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-300">
                      {person}
                    </span>
                  ))}
                </div>
              )}
              {linkedTasks.length > 0 && (
                <div className="pt-1 space-y-1 border-t border-white/[0.06]">
                  <div className="text-[10px] uppercase tracking-wider text-[#8e8e8e]">
                    Linked Tasks ({linkedTasks.length})
                  </div>
                  {linkedTasks.map((lt) => (
                    <div key={lt.id} className="text-xs text-[#ececec] flex items-center justify-between gap-2">
                      <span className="truncate">• {lt.title}</span>
                      <span className="text-[10px] text-[#8e8e8e] shrink-0">{lt.status}</span>
                    </div>
                  ))}
                </div>
              )}
              {item.status === "active" && (
                <div className="flex gap-2 pt-2">
                  <button onClick={() => conclude(item.id, "completed")} className="text-xs px-2.5 py-1 rounded bg-emerald-600/20 text-emerald-300 border border-emerald-500/30">
                    Complete
                  </button>
                  <button onClick={() => conclude(item.id, "cancelled")} className="text-xs px-2.5 py-1 rounded bg-[#303030] text-[#b4b4b4]">
                    Cancel
                  </button>
                  <button onClick={() => conclude(item.id, "abandoned")} className="text-xs px-2.5 py-1 rounded bg-rose-600/20 text-rose-300">
                    Abandon
                  </button>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function OpportunitiesView({ refreshTick = 0 }: { refreshTick?: number }) {
  const [opps, setOpps] = useState<OpportunityItem[]>(() => getCached<OpportunityItem[]>("/api/v1/opportunities") || []);
  const [title, setTitle] = useState("");
  async function load() {
    try {
      setOpps(await apiFetch<OpportunityItem[]>("/api/v1/opportunities"));
    } catch {
      // keep cached data
    }
  }
  useEffect(() => {
    load();
  }, [refreshTick]);

  async function addOpp(e: React.FormEvent) {
    e.preventDefault();
    if (!title.trim()) return;
    await apiFetch("/api/v1/opportunities", {
      method: "POST",
      body: JSON.stringify({ title: title.trim() }),
    });
    setTitle("");
    load();
  }

  async function decide(id: string, decision: string) {
    await apiFetch(`/api/v1/opportunities/${id}/decide?decision=${decision}`, { method: "POST" });
    load();
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-lg font-semibold flex items-center gap-2 text-[#ececec]">
            <Compass className="w-5 h-5 text-amber-400" /> Opportunities
          </h2>
          <p className="text-xs text-[#8e8e8e]">Evaluated against goals and availability; never auto-committed.</p>
        </div>
        <form onSubmit={addOpp} className="flex gap-2">
          <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Add opportunity..." className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-sm text-[#ececec] placeholder:text-[#8e8e8e]" />
          <button className="px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] text-xs font-medium">Add</button>
        </form>
      </div>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        {opps.map((o) => (
          <div key={o.id} className="bg-[#202123] border border-white/[0.08] rounded-xl p-4 space-y-2">
            <div className="flex justify-between">
              <span className="font-medium text-sm text-[#ececec]">{o.title}</span>
              <span className="text-xs text-amber-300">fit: {o.fit_assessment}</span>
            </div>
            <div className="text-xs text-[#8e8e8e]">Decision: {o.user_decision}</div>
            <div className="flex gap-2">
              <button onClick={() => decide(o.id, "pursue")} className="text-xs px-2.5 py-1 rounded bg-emerald-600/20 text-emerald-300">Pursue</button>
              <button onClick={() => decide(o.id, "dismiss")} className="text-xs px-2.5 py-1 rounded bg-[#303030] text-[#b4b4b4]">Dismiss</button>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
