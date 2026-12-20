import React, { useEffect, useState } from "react";
import { Checkbox, Pressable, Select, SelectOption, Text, TextInput, View } from "../ui";
import { CheckCircle2, Plus, Compass } from "../ui/icons";
import { apiFetch, getCached } from "@pacteus/api";
import type { MatrixData, OngoingItem, OpportunityItem, TaskItem } from "@pacteus/api";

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

  async function addTask(e?: unknown) {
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
    <View className="space-y-4">
      <View className="flex flex-wrap items-center justify-between gap-3">
        <View>
          <Text className="text-lg font-semibold text-[#ececec]">Eisenhower Matrix</Text>
          <Text className="text-xs text-[#8e8e8e]">Shared view over canonical task & commitment records.</Text>
        </View>
        <View className="flex flex-wrap items-center gap-2">
          <TextInput
            value={title}
            onChangeText={(v: string) => setTitle(v)}
            placeholder="New task or commitment..."
            className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-sm text-[#ececec] placeholder:text-[#8e8e8e]"
          />
          <Select
            value={kind}
            onValueChange={(v: string) => setKind(v as "task" | "commitment")}
            className="bg-[#303030] border border-white/[0.08] rounded-lg px-2 py-1.5 text-xs text-[#ececec]"
          >
            <SelectOption value="task">Task</SelectOption>
            <SelectOption value="commitment">Commitment</SelectOption>
          </Select>
          <View className="flex items-center gap-1.5 text-xs text-[#8e8e8e]">
            <Checkbox checked={important} onChange={(v: boolean) => setImportant(v)} />
            Important
          </View>
          <Pressable  onPress={() => void addTask()} className="px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] text-xs font-medium flex items-center gap-1">
            <Plus className="w-3.5 h-3.5" /> Add
          </Pressable>
        </View>
      </View>

      <View className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {quads.map((q) => (
          <View key={q.key} className={`bg-[#202123] border ${q.color} rounded-xl p-4 space-y-3`}>
            <View className="flex items-center justify-between">
              <View>
                <Text className="text-sm font-semibold text-[#ececec]">{q.label}</Text>
                <Text className="text-[11px] text-[#8e8e8e]">{q.hint}</Text>
              </View>
              <Text className="text-xs text-[#8e8e8e]">{matrix[q.key].length}</Text>
            </View>
            <View className="space-y-2">
              {matrix[q.key].map((t) => (
                <View key={t.id} className="bg-[#303030] border border-white/[0.08] rounded-lg p-2.5 flex items-start justify-between gap-2">
                  <View>
                    <View className="text-sm font-medium text-[#ececec]">{t.title}</View>
                    {t.description && <Text className="text-xs text-[#b4b4b4] mt-0.5">{t.description}</Text>}
                    <View className="text-[11px] text-[#8e8e8e] flex flex-wrap gap-2 mt-0.5">
                      <Text className="uppercase">{t.kind}</Text>
                      {t.counterparty && <Text>· To: {t.counterparty}</Text>}
                      {t.due_at && <Text>· Due: {new Date(t.due_at).toLocaleString()}</Text>}
                      {Array.isArray(t.subtasks) && t.subtasks.length > 0 && (
                        <Text>
                          · {t.subtasks.filter((s) => s.done).length}/{t.subtasks.length} steps
                        </Text>
                      )}
                    </View>
                    {Array.isArray(t.subtasks) && t.subtasks.length > 0 && (
                      <View className="mt-1.5 space-y-1">
                        {t.subtasks.map((st, idx) => (
                          <View key={`${t.id}-sub-${idx}`} className="flex items-center gap-1.5 text-xs text-[#b4b4b4] cursor-pointer">
                            <Checkbox
                              checked={Boolean(st.done)}
                              onChange={() => toggleSubtask(t, idx)}
                              className="rounded border-white/20 bg-[#202123]"
                            />
                            <Text className={st.done ? "line-through text-[#8e8e8e]" : "text-[#ececec]"}>{st.title}</Text>
                          </View>
                        ))}
                      </View>
                    )}
                  </View>
                  <View className="flex items-center gap-1.5 shrink-0">
                    <Select
                      value={q.key}
                      onValueChange={(v: string) => moveQuadrant(t.id, v)}
                      className="bg-[#202123] border border-white/[0.1] rounded px-1.5 py-1 text-[11px] text-[#ececec]"
                    >
                      <SelectOption value="do_now">Do Now</SelectOption>
                      <SelectOption value="schedule">Schedule</SelectOption>
                      <SelectOption value="delegate">Delegate</SelectOption>
                      <SelectOption value="eliminate">Eliminate</SelectOption>
                    </Select>
                    <Pressable
                      onPress={() => completeTask(t.id)}
                      className="p-1 rounded hover:bg-emerald-500/20 text-emerald-400"
                    >
                      <CheckCircle2 className="w-4 h-4" />
                    </Pressable>
                  </View>
                </View>
              ))}
              {matrix[q.key].length === 0 && <Text className="text-xs text-[#8e8e8e]">No items in this quadrant.</Text>}
            </View>
          </View>
        ))}
      </View>
    </View>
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

  async function createItem(e?: unknown) {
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
    <View className="space-y-4">
      <View className="flex flex-wrap items-center justify-between gap-3">
        <View>
          <Text className="text-lg font-semibold text-[#ececec]">Ongoing Responsibilities & Initiatives</Text>
          <Text className="text-xs text-[#8e8e8e]">Concluding an item preserves its outcome in Past without losing history.</Text>
        </View>
        <View className="flex gap-2">
          <TextInput
            value={name}
            onChangeText={(v: string) => setName(v)}
            placeholder="Project, society role, course..."
            className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-sm text-[#ececec] placeholder:text-[#8e8e8e]"
          />
          <Select value={category} onValueChange={(v: string) => setCategory(v)} className="bg-[#303030] border border-white/[0.08] rounded-lg px-2 py-1.5 text-xs text-[#ececec]">
            <SelectOption value="project">Project</SelectOption>
            <SelectOption value="academic">Academic</SelectOption>
            <SelectOption value="organization">Organization</SelectOption>
            <SelectOption value="leadership">Leadership</SelectOption>
          </Select>
          <Pressable  onPress={() => void createItem()} className="px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] text-xs font-medium">Add</Pressable>
        </View>
      </View>

      <View className="grid grid-cols-1 md:grid-cols-2 gap-3">
        {items.map((item) => {
          const linkedTasks = tasks.filter(
            (t) => t.ongoing_item_id === item.id && t.status !== "cancelled"
          );
          return (
            <View key={item.id} className="bg-[#202123] border border-white/[0.08] rounded-xl p-4 space-y-2">
              <View className="flex items-center justify-between">
                <Text className="font-medium text-sm text-[#ececec]">{item.name}</Text>
                <View className="text-[11px] px-2 py-0.5 rounded bg-[#303030] text-[#b4b4b4] uppercase">{item.status}</View>
              </View>
              <View className="text-xs text-[#8e8e8e]">Category: {item.category}</View>
              {item.description && <Text className="text-xs text-[#b4b4b4]">{item.description}</Text>}
              {((item.associated_orgs && item.associated_orgs.length > 0) ||
                (item.associated_people && item.associated_people.length > 0)) && (
                <View className="flex flex-wrap gap-1.5 pt-0.5">
                  {(item.associated_orgs || []).map((org) => (
                    <View key={`org-${org}`} className="text-[10px] px-1.5 py-0.5 rounded bg-[#303030] text-[#ececec]">
                      {org}
                    </View>
                  ))}
                  {(item.associated_people || []).map((person) => (
                    <View key={`ppl-${person}`} className="text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-300">
                      {person}
                    </View>
                  ))}
                </View>
              )}
              {linkedTasks.length > 0 && (
                <View className="pt-1 space-y-1 border-t border-white/[0.06]">
                  <View className="text-[10px] uppercase tracking-wider text-[#8e8e8e]">
                    Linked Tasks ({linkedTasks.length})
                  </View>
                  {linkedTasks.map((lt) => (
                    <View key={lt.id} className="text-xs text-[#ececec] flex items-center justify-between gap-2">
                      <Text className="truncate">• {lt.title}</Text>
                      <View className="text-[10px] text-[#8e8e8e] shrink-0">{lt.status}</View>
                    </View>
                  ))}
                </View>
              )}
              {item.status === "active" && (
                <View className="flex gap-2 pt-2">
                  <Pressable onPress={() => conclude(item.id, "completed")} className="text-xs px-2.5 py-1 rounded bg-emerald-600/20 text-emerald-300 border border-emerald-500/30">
                    Complete
                  </Pressable>
                  <Pressable onPress={() => conclude(item.id, "cancelled")} className="text-xs px-2.5 py-1 rounded bg-[#303030] text-[#b4b4b4]">
                    Cancel
                  </Pressable>
                  <Pressable onPress={() => conclude(item.id, "abandoned")} className="text-xs px-2.5 py-1 rounded bg-rose-600/20 text-rose-300">
                    Abandon
                  </Pressable>
                </View>
              )}
            </View>
          );
        })}
      </View>
    </View>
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

  async function addOpp(e?: unknown) {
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
    <View className="space-y-4">
      <View className="flex items-center justify-between">
        <View>
          <Text className="text-lg font-semibold flex items-center gap-2 text-[#ececec]">
            <Compass className="w-5 h-5 text-amber-400" /> Opportunities
          </Text>
          <Text className="text-xs text-[#8e8e8e]">Evaluated against goals and availability; never auto-committed.</Text>
        </View>
        <View className="flex gap-2">
          <TextInput value={title} onChangeText={(v: string) => setTitle(v)} placeholder="Add opportunity..." className="bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-sm text-[#ececec] placeholder:text-[#8e8e8e]" />
          <Pressable  onPress={() => void addOpp()} className="px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] text-xs font-medium">Add</Pressable>
        </View>
      </View>
      <View className="grid grid-cols-1 md:grid-cols-2 gap-3">
        {opps.map((o) => (
          <View key={o.id} className="bg-[#202123] border border-white/[0.08] rounded-xl p-4 space-y-2">
            <View className="flex justify-between">
              <Text className="font-medium text-sm text-[#ececec]">{o.title}</Text>
              <Text className="text-xs text-amber-300">fit: {o.fit_assessment}</Text>
            </View>
            <View className="text-xs text-[#8e8e8e]">Decision: {o.user_decision}</View>
            <View className="flex gap-2">
              <Pressable onPress={() => decide(o.id, "pursue")} className="text-xs px-2.5 py-1 rounded bg-emerald-600/20 text-emerald-300">Pursue</Pressable>
              <Pressable onPress={() => decide(o.id, "dismiss")} className="text-xs px-2.5 py-1 rounded bg-[#303030] text-[#b4b4b4]">Dismiss</Pressable>
            </View>
          </View>
        ))}
      </View>
    </View>
  );
}
