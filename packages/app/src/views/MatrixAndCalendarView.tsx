import React, { useEffect, useMemo, useState } from "react";
import { Platform, ScrollView } from "react-native";
import { Checkbox, Pressable, Select, SelectOption, Text, TextInput, View } from "../ui";
import { Bell, CheckCircle2, Compass, Flag, FolderKanban, LayoutGrid, Pencil, Plus, X } from "../ui/icons";
import { apiFetch, getCached } from "@pacteus/api";
import type { GoalItem, MatrixData, OngoingItem, OpportunityItem, TaskItem } from "@pacteus/api";
import { useTheme } from "../theme/ThemeProvider";

const WEB = Platform.OS === "web";

/** Web (desktop app and browser): a task card you can drag. On phones the card is plain and "Move to" chips are used. */
function DragCard({ taskId, children, onDragState }: { taskId: string; children: React.ReactNode; onDragState: (id: string | null) => void }) {
  if (!WEB) return <>{children}</>;
  return React.createElement(
    "div",
    {
      draggable: true,
      onDragStart: (e: { dataTransfer: DataTransfer }) => {
        e.dataTransfer.setData("text/plain", taskId);
        e.dataTransfer.effectAllowed = "move";
        onDragState(taskId);
      },
      onDragEnd: () => onDragState(null),
      style: { cursor: "grab" },
      title: "Drag to another quadrant",
    },
    children
  );
}

/** A quadrant that accepts dropped task cards. */
function DropZone({ onDropTask, children, highlight }: { onDropTask: (id: string) => void; children: React.ReactNode; highlight: string }) {
  const [over, setOver] = useState(false);
  if (!WEB) return <>{children}</>;
  return React.createElement(
    "div",
    {
      onDragOver: (e: { preventDefault: () => void; dataTransfer: DataTransfer }) => {
        e.preventDefault();
        e.dataTransfer.dropEffect = "move";
        if (!over) setOver(true);
      },
      onDragLeave: () => setOver(false),
      onDrop: (e: { preventDefault: () => void; dataTransfer: DataTransfer }) => {
        e.preventDefault();
        setOver(false);
        const id = e.dataTransfer.getData("text/plain");
        if (id) onDropTask(id);
      },
      style: { borderRadius: 16, outline: over ? `2px dashed ${highlight}` : "2px dashed transparent", outlineOffset: 2, transition: "outline-color 120ms" },
    },
    children
  );
}

type SubDraft = { title: string; done: boolean };

/** Correct a task by hand: title, notes, due date, importance, the project (Ongoing) and goal it belongs to, and its steps. */
function TaskEditor({
  task,
  goals,
  ongoing,
  onClose,
  onSaved,
}: {
  task: TaskItem & { goal_id?: string | null };
  goals: GoalItem[];
  ongoing: OngoingItem[];
  onClose: () => void;
  onSaved: () => void;
}) {
  const { theme } = useTheme();
  const toLocalInput = (iso?: string | null) => {
    if (!iso) return "";
    const d = new Date(iso);
    const pad = (n: number) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  };
  const [title, setTitle] = useState(task.title);
  const [notes, setNotes] = useState(task.description || "");
  const [due, setDue] = useState(toLocalInput(task.due_at));
  const [important, setImportant] = useState(Boolean(task.is_important));
  const [ongoingId, setOngoingId] = useState(task.ongoing_item_id || "");
  const [goalId, setGoalId] = useState(task.goal_id || "");
  const [subs, setSubs] = useState<SubDraft[]>(
    (Array.isArray(task.subtasks) ? task.subtasks : []).map((s) => ({ title: s.title, done: Boolean(s.done) }))
  );
  const [newSub, setNewSub] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const INPUT = "border rounded-lg px-2.5 py-1.5 text-xs";
  const inputStyle = { backgroundColor: theme.surface, borderColor: theme.border, color: theme.text };

  async function save() {
    if (!title.trim()) return;
    setBusy(true);
    setErr(null);
    let dueIso: string | null = null;
    if (due.trim()) {
      const d = new Date(due.trim());
      if (Number.isNaN(d.getTime())) {
        setErr("The due date is not a date (use 2026-12-24T17:00).");
        setBusy(false);
        return;
      }
      dueIso = d.toISOString();
    }
    const steps = [...subs, ...(newSub.trim() ? [{ title: newSub.trim(), done: false }] : [])].filter((s) => s.title.trim());
    try {
      await apiFetch(`/api/v1/tasks/${task.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          title: title.trim(),
          description: notes.trim() || null,
          due_at: dueIso,
          is_important: important,
          ongoing_item_id: ongoingId || null,
          goal_id: goalId || null,
          subtasks: steps.map((s) => ({ title: s.title.trim(), done: s.done })),
        }),
      });
      onSaved();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <View className="space-y-2 pt-2 border-t" style={{ borderTopColor: theme.border }}>
      <TextInput value={title} onChangeText={setTitle} placeholder="Title" className={INPUT} style={inputStyle} />
      <TextInput value={notes} onChangeText={setNotes} placeholder="Notes" multiline rows={2} className={INPUT} style={inputStyle} />
      <View className="flex-row flex-wrap items-center gap-2">
        <Text className="text-xs" style={{ color: theme.textMuted }}>Due</Text>
        {WEB ? (
          React.createElement("input", {
            type: "datetime-local",
            value: due,
            onChange: (e: { target: { value: string } }) => setDue(e.target.value),
            style: { background: theme.surface, color: theme.text, border: `1px solid ${theme.border}`, borderRadius: 8, padding: "4px 8px", fontSize: 12 },
          })
        ) : (
          <TextInput value={due} onChangeText={setDue} placeholder="2026-12-24T17:00" className={INPUT} style={inputStyle} />
        )}
        {due ? (
          <Pressable onPress={() => setDue("")}>
            <Text className="text-xs underline" style={{ color: theme.textMuted }}>no date</Text>
          </Pressable>
        ) : null}
        <Pressable onPress={() => setImportant(!important)} className="flex-row items-center gap-1.5">
          <Checkbox checked={important} onChange={() => setImportant(!important)} />
          <Text className="text-xs" style={{ color: theme.text }}>Important</Text>
        </Pressable>
      </View>
      <View className="flex-row flex-wrap gap-2">
        <Select value={ongoingId} onValueChange={(v: string) => setOngoingId(v)} className="bg-[#202123] border border-white/[0.1] rounded-lg px-2 py-1 text-xs text-[#ececec]">
          <SelectOption value="">No project (Ongoing)</SelectOption>
          {ongoing.map((o) => (
            <SelectOption key={o.id} value={o.id}>{`Project: ${o.name}`}</SelectOption>
          ))}
        </Select>
        <Select value={goalId} onValueChange={(v: string) => setGoalId(v)} className="bg-[#202123] border border-white/[0.1] rounded-lg px-2 py-1 text-xs text-[#ececec]">
          <SelectOption value="">No goal</SelectOption>
          {goals.map((g) => (
            <SelectOption key={g.id} value={g.id}>{`Goal: ${g.title}`}</SelectOption>
          ))}
        </Select>
      </View>
      <Text className="text-xs font-semibold" style={{ color: theme.textSecondary }}>Steps</Text>
      {subs.map((st, i) => (
        <View key={`sub-${i}`} className="flex-row items-center gap-2">
          <Checkbox checked={st.done} onChange={() => setSubs(subs.map((x, j) => (j === i ? { ...x, done: !x.done } : x)))} />
          <TextInput
            value={st.title}
            onChangeText={(v) => setSubs(subs.map((x, j) => (j === i ? { ...x, title: v } : x)))}
            className={`${INPUT} flex-1`}
            style={inputStyle}
          />
          <Pressable onPress={() => setSubs(subs.filter((_, j) => j !== i))} className="p-1">
            <X className="w-3.5 h-3.5" color={theme.textMuted} />
          </Pressable>
        </View>
      ))}
      <View className="flex-row items-center gap-2">
        <TextInput
          value={newSub}
          onChangeText={setNewSub}
          onSubmitEditing={() => {
            if (newSub.trim()) {
              setSubs([...subs, { title: newSub.trim(), done: false }]);
              setNewSub("");
            }
          }}
          placeholder="Add a step (Enter)"
          className={`${INPUT} flex-1`}
          style={inputStyle}
        />
      </View>
      {err ? <Text className="text-xs text-rose-300">{err}</Text> : null}
      <View className="flex-row gap-2">
        <Pressable onPress={() => void save()} disabled={busy || !title.trim()} className="px-3 py-1.5 rounded-lg" style={{ backgroundColor: theme.accent }}>
          <Text className="text-xs font-semibold" style={{ color: theme.bg }}>{busy ? "Saving…" : "Save"}</Text>
        </Pressable>
        <Pressable onPress={onClose} className="px-3 py-1.5 rounded-lg border" style={{ borderColor: theme.border }}>
          <Text className="text-xs" style={{ color: theme.textSecondary }}>Cancel</Text>
        </Pressable>
      </View>
    </View>
  );
}

export function MatrixView({ refreshTick = 0, onDataChanged }: { refreshTick?: number; onDataChanged: () => void }) {
  const { theme } = useTheme();
  const [matrix, setMatrix] = useState<MatrixData>(
    () => getCached<MatrixData>("/api/v1/matrix") || { do_now: [], schedule: [], delegate: [], eliminate: [] }
  );
  const [goals, setGoals] = useState<GoalItem[]>(() => getCached<GoalItem[]>("/api/v1/goals") || []);
  const [ongoing, setOngoing] = useState<OngoingItem[]>(() => getCached<OngoingItem[]>("/api/v1/ongoing") || []);

  // Add Task Composer
  const [title, setTitle] = useState("");
  const [kind, setKind] = useState<"task" | "commitment">("task");
  const [important, setImportant] = useState(true);
  const [linkOngoingId, setLinkOngoingId] = useState("");
  const [linkGoalId, setLinkGoalId] = useState("");

  // Hierarchy Filter
  const [scopeFilter, setScopeFilter] = useState<"all" | "linked" | "standalone">("all");
  const [filterGoalId, setFilterGoalId] = useState<string>("");

  // Drag and drop between quadrants, and editing a task by hand
  const [dragId, setDragId] = useState<string | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);

  // Inline 1-Click Reminder on Task
  const [remindTaskId, setRemindTaskId] = useState<string | null>(null);
  const [remindNotice, setRemindNotice] = useState<string | null>(null);

  async function load() {
    const [mRes, gRes, oRes] = await Promise.allSettled([
      apiFetch<MatrixData>("/api/v1/matrix"),
      apiFetch<GoalItem[]>("/api/v1/goals"),
      apiFetch<OngoingItem[]>("/api/v1/ongoing"),
    ]);
    if (mRes.status === "fulfilled") setMatrix(mRes.value);
    if (gRes.status === "fulfilled") setGoals(gRes.value);
    if (oRes.status === "fulfilled") setOngoing(oRes.value);
  }

  useEffect(() => {
    void load();
  }, [refreshTick]);

  const goalById = useMemo(() => new Map(goals.map((g) => [g.id, g])), [goals]);
  const ongoingById = useMemo(() => new Map(ongoing.map((o) => [o.id, o])), [ongoing]);

  async function addTask() {
    if (!title.trim()) return;
    const pickedOngoing = linkOngoingId ? ongoingById.get(linkOngoingId) : undefined;
    const resolvedGoalId = linkGoalId || pickedOngoing?.goal_id || null;
    await apiFetch("/api/v1/tasks", {
      method: "POST",
      body: JSON.stringify({
        title: title.trim(),
        kind,
        is_important: important,
        ongoing_item_id: linkOngoingId || null,
        goal_id: resolvedGoalId,
      }),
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

  async function createQuickReminder(task: TaskItem, offsetMinutes: number, label: string) {
    const remindAt = new Date(Date.now() + offsetMinutes * 60000).toISOString();
    await apiFetch("/api/v1/reminders", {
      method: "POST",
      body: JSON.stringify({
        title: task.title,
        remind_at: remindAt,
        urgency: task.is_important ? "high" : "medium",
        task_id: task.id,
      }),
    });
    setRemindTaskId(null);
    setRemindNotice(`Reminder scheduled (${label}) for "${task.title}"`);
    onDataChanged();
  }

  function filterTasks(list: TaskItem[]): TaskItem[] {
    return list.filter((t) => {
      const parentOngoing = t.ongoing_item_id ? ongoingById.get(t.ongoing_item_id) : undefined;
      const effGoalId = t.goal_id || parentOngoing?.goal_id || null;
      if (filterGoalId && effGoalId !== filterGoalId) return false;
      if (scopeFilter === "linked") return Boolean(effGoalId || t.ongoing_item_id);
      if (scopeFilter === "standalone") return !effGoalId && !t.ongoing_item_id;
      return true;
    });
  }

  const quads: { key: keyof MatrixData; label: string; hint: string; accent: string }[] = [
    { key: "do_now", label: "Q1 · Do Now", hint: "Urgent & Important", accent: "#f43f5e" },
    { key: "schedule", label: "Q2 · Schedule", hint: "Not Urgent & Important", accent: theme.accent },
    { key: "delegate", label: "Q3 · Quick / Delegate", hint: "Urgent & Less Important", accent: "#38bdf8" },
    { key: "eliminate", label: "Q4 · Defer / Drop", hint: "Not Urgent & Less Important", accent: theme.textMuted },
  ];

  const activeOngoing = useMemo(() => ongoing.filter((o) => o.status === "active"), [ongoing]);
  const activeGoals = useMemo(() => goals.filter((g) => g.status === "active"), [goals]);

  return (
    <View className="space-y-5">
      {/* Header */}
      <View className="flex-row flex-wrap items-center justify-between gap-3">
        <View className="flex-row items-center gap-2.5">
          <View
            className="w-9 h-9 rounded-xl border items-center justify-center"
            style={{ backgroundColor: theme.accentSoft, borderColor: theme.borderStrong }}
          >
            <LayoutGrid className="w-5 h-5" color={theme.accent} />
          </View>
          <View>
            <Text className="text-lg font-semibold" style={{ color: theme.text }}>
              Tasks & Eisenhower Matrix
            </Text>
            <Text className="text-xs" style={{ color: theme.textMuted }}>
              Tier 3 Actions · Linked to Ongoing projects & Goals, with 1-click Reminders
            </Text>
          </View>
        </View>
      </View>

      {remindNotice && (
        <View
          className="flex-row items-center justify-between px-3.5 py-2.5 rounded-xl border"
          style={{ backgroundColor: theme.accentSoft, borderColor: theme.borderStrong }}
        >
          <View className="flex-row items-center gap-2 flex-1">
            <Bell className="w-4 h-4" color={theme.accent} />
            <Text className="text-xs font-medium" style={{ color: theme.text }}>{remindNotice}</Text>
          </View>
          <Pressable onPress={() => setRemindNotice(null)}>
            <X className="w-4 h-4" color={theme.textMuted} />
          </Pressable>
        </View>
      )}

      {/* Unified Task Composer (Link to Ongoing + Goal) */}
      <View
        className="rounded-2xl p-4 border space-y-3"
        style={{ backgroundColor: theme.surface, borderColor: theme.border }}
      >
        <View className="flex-row flex-wrap items-center gap-2">
          <TextInput
            value={title}
            onChangeText={(v: string) => setTitle(v)}
            placeholder="Add a small action, task, or commitment..."
            placeholderTextColor={theme.textMuted}
            className="flex-1 min-w-[220px] rounded-xl px-3.5 py-2 text-sm border"
            style={{ backgroundColor: theme.input, borderColor: theme.border, color: theme.text }}
          />
          <Select
            value={kind}
            onValueChange={(v: string) => setKind(v as "task" | "commitment")}
            className="bg-[#303030] border border-white/[0.08] rounded-xl px-3 py-2 text-xs text-[#ececec]"
          >
            <SelectOption value="task">Task</SelectOption>
            <SelectOption value="commitment">Commitment</SelectOption>
          </Select>
          <View className="flex-row items-center gap-1.5 px-2">
            <Checkbox checked={important} onChange={(v: boolean) => setImportant(v)} />
            <Text className="text-xs" style={{ color: theme.textSecondary }}>Important</Text>
          </View>
          <Pressable
            onPress={() => void addTask()}
            className="px-4 py-2 rounded-xl flex-row items-center gap-1.5"
            style={{ backgroundColor: theme.accent }}
          >
            <Plus className="w-4 h-4" color={theme.accentText} />
            <Text className="text-xs font-semibold" style={{ color: theme.accentText }}>Add Task</Text>
          </Pressable>
        </View>

        <View className="flex-row flex-wrap items-center gap-2">
          <Text className="text-xs" style={{ color: theme.textMuted }}>Link to:</Text>
          <Select
            value={linkOngoingId}
            onValueChange={(v: string) => {
              setLinkOngoingId(v);
              const og = ongoingById.get(v);
              if (og?.goal_id) setLinkGoalId(og.goal_id);
            }}
            className="bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-xs text-[#ececec]"
          >
            <SelectOption value="">No Ongoing Project</SelectOption>
            {activeOngoing.map((o) => (
              <SelectOption key={o.id} value={o.id}>Ongoing: {o.name}</SelectOption>
            ))}
          </Select>
          <Select
            value={linkGoalId}
            onValueChange={(v: string) => setLinkGoalId(v)}
            className="bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-xs text-[#ececec]"
          >
            <SelectOption value="">No Goal (Standalone)</SelectOption>
            {activeGoals.map((g) => (
              <SelectOption key={g.id} value={g.id}>Goal: {g.title}</SelectOption>
            ))}
          </Select>
        </View>
      </View>

      {/* Hierarchy Filter Bar */}
      <ScrollView horizontal showsHorizontalScrollIndicator={false}>
        <View className="flex-row items-center gap-2">
          {(
            [
              { key: "all", label: "All Tasks" },
              { key: "linked", label: "Linked to Goal / Ongoing" },
              { key: "standalone", label: "Standalone" },
            ] as const
          ).map((f) => {
            const active = scopeFilter === f.key && !filterGoalId;
            return (
              <Pressable
                key={f.key}
                onPress={() => {
                  setScopeFilter(f.key);
                  setFilterGoalId("");
                }}
                className="px-3 py-1.5 rounded-full border"
                style={{
                  backgroundColor: active ? theme.accentSoft : theme.surface,
                  borderColor: active ? theme.borderStrong : theme.border,
                }}
              >
                <Text className="text-xs font-medium" style={{ color: active ? theme.accent : theme.textSecondary }}>
                  {f.label}
                </Text>
              </Pressable>
            );
          })}
          {activeGoals.map((g) => {
            const active = filterGoalId === g.id;
            return (
              <Pressable
                key={g.id}
                onPress={() => setFilterGoalId(active ? "" : g.id)}
                className="px-3 py-1.5 rounded-full border flex-row items-center gap-1.5"
                style={{
                  backgroundColor: active ? theme.accentSoft : theme.surface,
                  borderColor: active ? theme.borderStrong : theme.border,
                }}
              >
                <Flag className="w-3 h-3" color={active ? theme.accent : theme.textMuted} />
                <Text className="text-xs font-medium" style={{ color: active ? theme.accent : theme.textSecondary }}>
                  {g.title}
                </Text>
              </Pressable>
            );
          })}
        </View>
      </ScrollView>

      {/* 4 Quadrants */}
      <View className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {quads.map((q) => {
          const quadTasks = filterTasks(matrix[q.key]);
          return (
            <DropZone
              key={q.key}
              highlight={q.accent}
              onDropTask={(id) => {
                setDragId(null);
                if (!quadTasks.some((x) => x.id === id)) void moveQuadrant(id, q.key);
              }}
            >
            <View
              className="rounded-2xl p-4 border space-y-3"
              style={{ backgroundColor: theme.surface, borderColor: dragId ? q.accent : theme.border }}
            >
              <View className="flex-row items-center justify-between pb-2 border-b" style={{ borderBottomColor: theme.border }}>
                <View className="flex-row items-center gap-2">
                  <View className="w-2.5 h-2.5 rounded-full" style={{ backgroundColor: q.accent }} />
                  <View>
                    <Text className="text-sm font-semibold" style={{ color: theme.text }}>{q.label}</Text>
                    <Text className="text-xs" style={{ color: theme.textMuted }}>{q.hint}</Text>
                  </View>
                </View>
                <View className="px-2.5 py-0.5 rounded-full" style={{ backgroundColor: theme.surfaceElevated }}>
                  <Text className="text-xs font-semibold" style={{ color: theme.textSecondary }}>{quadTasks.length}</Text>
                </View>
              </View>

              <View className="space-y-2.5">
                {quadTasks.map((t) => {
                  const parentOngoing = t.ongoing_item_id ? ongoingById.get(t.ongoing_item_id) : undefined;
                  const parentGoal = (t.goal_id ? goalById.get(t.goal_id) : undefined) || (parentOngoing?.goal_id ? goalById.get(parentOngoing.goal_id) : undefined);
                  const isReminding = remindTaskId === t.id;

                  const isEditing = editingId === t.id;
                  return (
                    <DragCard key={t.id} taskId={t.id} onDragState={setDragId}>
                    <View
                      className="rounded-xl p-3 border space-y-2"
                      style={{ backgroundColor: theme.surfaceElevated, borderColor: theme.border, opacity: dragId === t.id ? 0.5 : 1 }}
                    >
                      {/* Parent Hierarchy Breadcrumb */}
                      {(parentGoal || parentOngoing) && (
                        <View className="flex-row flex-wrap items-center gap-1.5">
                          {parentGoal && (
                            <View className="flex-row items-center gap-1 px-2 py-0.5 rounded-md" style={{ backgroundColor: theme.accentSoft }}>
                              <Flag className="w-3 h-3" color={theme.accent} />
                              <Text className="text-xs font-medium" style={{ color: theme.accent }}>{parentGoal.title}</Text>
                            </View>
                          )}
                          {parentOngoing && (
                            <View className="flex-row items-center gap-1 px-2 py-0.5 rounded-md border" style={{ backgroundColor: theme.surface, borderColor: theme.border }}>
                              <FolderKanban className="w-3 h-3" color={theme.info} />
                              <Text className="text-xs font-medium" style={{ color: theme.textSecondary }}>{parentOngoing.name}</Text>
                            </View>
                          )}
                        </View>
                      )}

                      <View className="flex-row items-start justify-between gap-2">
                        <View className="flex-1 min-w-0">
                          <Text className="text-sm font-semibold" style={{ color: theme.text }}>{t.title}</Text>
                          {t.description && (
                            <Text className="text-xs mt-0.5" style={{ color: theme.textSecondary }}>{t.description}</Text>
                          )}
                          <View className="flex-row flex-wrap gap-2 mt-1">
                            <Text className="text-xs uppercase" style={{ color: theme.textMuted }}>{t.kind}</Text>
                            {t.counterparty && <Text className="text-xs" style={{ color: theme.textMuted }}>· To: {t.counterparty}</Text>}
                            {t.due_at && <Text className="text-xs" style={{ color: theme.textMuted }}>· Due: {new Date(t.due_at).toLocaleString()}</Text>}
                          </View>

                          {Array.isArray(t.subtasks) && t.subtasks.length > 0 && (
                            <View className="mt-2 space-y-1">
                              {t.subtasks.map((st, idx) => (
                                <View key={`${t.id}-sub-${idx}`} className="flex-row items-center gap-2">
                                  <Checkbox checked={Boolean(st.done)} onChange={() => toggleSubtask(t, idx)} />
                                  <Text
                                    className={`text-xs ${st.done ? "line-through" : ""}`}
                                    style={{ color: st.done ? theme.textMuted : theme.text }}
                                  >
                                    {st.title}
                                  </Text>
                                </View>
                              ))}
                            </View>
                          )}
                        </View>

                        <View className="flex-row items-center gap-1.5 shrink-0">
                          <Pressable
                            onPress={() => setRemindTaskId(isReminding ? null : t.id)}
                            className="p-1.5 rounded-lg border"
                            style={{
                              backgroundColor: isReminding ? theme.accentSoft : theme.surface,
                              borderColor: isReminding ? theme.borderStrong : theme.border,
                            }}
                          >
                            <Bell className="w-3.5 h-3.5" color={isReminding ? theme.accent : theme.textSecondary} />
                          </Pressable>
                          <Pressable
                            accessibilityLabel="Edit task"
                            onPress={() => setEditingId(isEditing ? null : t.id)}
                            className="p-1.5 rounded-lg border"
                            style={{ backgroundColor: isEditing ? theme.accentSoft : theme.surface, borderColor: isEditing ? theme.borderStrong : theme.border }}
                          >
                            <Pencil className="w-3.5 h-3.5" color={isEditing ? theme.accent : theme.textSecondary} />
                          </Pressable>
                          {!WEB && (
                            <Select
                              value={q.key}
                              onValueChange={(v: string) => moveQuadrant(t.id, v)}
                              className="bg-[#202123] border border-white/[0.1] rounded-lg px-2 py-1 text-xs text-[#ececec]"
                            >
                              <SelectOption value="do_now">Do Now</SelectOption>
                              <SelectOption value="schedule">Schedule</SelectOption>
                              <SelectOption value="delegate">Delegate</SelectOption>
                              <SelectOption value="eliminate">Eliminate</SelectOption>
                            </Select>
                          )}
                          <Pressable
                            onPress={() => void completeTask(t.id)}
                            className="p-1.5 rounded-lg bg-emerald-500/15 border border-emerald-500/30"
                          >
                            <CheckCircle2 className="w-4 h-4 text-emerald-400" />
                          </Pressable>
                        </View>
                      </View>

                      {/* 1-Click Quick Reminder Popover */}
                      {isReminding && (
                        <View
                          className="flex-row flex-wrap items-center gap-2 pt-2 border-t"
                          style={{ borderTopColor: theme.border }}
                        >
                          <Text className="text-xs font-medium" style={{ color: theme.textSecondary }}>Remind me:</Text>
                          <Pressable
                            onPress={() => void createQuickReminder(t, 30, "in 30m")}
                            className="px-2.5 py-1 rounded-lg border"
                            style={{ backgroundColor: theme.surface, borderColor: theme.border }}
                          >
                            <Text className="text-xs font-medium" style={{ color: theme.text }}>+30 min</Text>
                          </Pressable>
                          <Pressable
                            onPress={() => void createQuickReminder(t, 120, "in 2h")}
                            className="px-2.5 py-1 rounded-lg border"
                            style={{ backgroundColor: theme.surface, borderColor: theme.border }}
                          >
                            <Text className="text-xs font-medium" style={{ color: theme.text }}>+2 hours</Text>
                          </Pressable>
                          <Pressable
                            onPress={() => void createQuickReminder(t, 60 * 18, "tomorrow")}
                            className="px-2.5 py-1 rounded-lg border"
                            style={{ backgroundColor: theme.surface, borderColor: theme.border }}
                          >
                            <Text className="text-xs font-medium" style={{ color: theme.text }}>Tomorrow</Text>
                          </Pressable>
                        </View>
                      )}
                      {isEditing && (
                        <TaskEditor
                          task={t}
                          goals={goals}
                          ongoing={ongoing}
                          onClose={() => setEditingId(null)}
                          onSaved={() => {
                            setEditingId(null);
                            void load();
                            onDataChanged();
                          }}
                        />
                      )}
                    </View>
                    </DragCard>
                  );
                })}
                {quadTasks.length === 0 && (
                  <Text className="text-xs py-2" style={{ color: theme.textMuted }}>
                    {dragId ? "Drop here" : "No items in this quadrant."}
                  </Text>
                )}
              </View>
            </View>
            </DropZone>
          );
        })}
      </View>
    </View>
  );
}

export function OngoingView({ refreshTick = 0 }: { refreshTick?: number }) {
  const { theme } = useTheme();
  const [items, setItems] = useState<OngoingItem[]>(() => getCached<OngoingItem[]>("/api/v1/ongoing") || []);
  const [tasks, setTasks] = useState<TaskItem[]>(() => getCached<TaskItem[]>("/api/v1/tasks") || []);
  const [goals, setGoals] = useState<GoalItem[]>(() => getCached<GoalItem[]>("/api/v1/goals") || []);

  // Create Ongoing Form
  const [name, setName] = useState("");
  const [category, setCategory] = useState("project");
  const [linkGoalId, setLinkGoalId] = useState("");
  const [linkMilestoneId, setLinkMilestoneId] = useState("");

  // Filter + Inline Add Task inside Ongoing
  const [filter, setFilter] = useState<"all" | "active" | "linked" | "standalone" | "concluded">("all");
  const [newTaskByOngoing, setNewTaskByOngoing] = useState<Record<string, string>>({});

  async function load() {
    const [ongoingRes, taskRes, goalRes] = await Promise.allSettled([
      apiFetch<OngoingItem[]>("/api/v1/ongoing"),
      apiFetch<TaskItem[]>("/api/v1/tasks"),
      apiFetch<GoalItem[]>("/api/v1/goals"),
    ]);
    if (ongoingRes.status === "fulfilled") setItems(ongoingRes.value);
    if (taskRes.status === "fulfilled") setTasks(taskRes.value);
    if (goalRes.status === "fulfilled") setGoals(goalRes.value);
  }

  useEffect(() => {
    void load();
  }, [refreshTick]);

  const goalById = useMemo(() => new Map(goals.map((g) => [g.id, g])), [goals]);
  const selectedGoalObj = linkGoalId ? goalById.get(linkGoalId) : undefined;

  async function createItem() {
    if (!name.trim()) return;
    await apiFetch("/api/v1/ongoing", {
      method: "POST",
      body: JSON.stringify({
        name: name.trim(),
        category,
        goal_id: linkGoalId || null,
        milestone_id: linkMilestoneId || null,
      }),
    });
    setName("");
    setLinkMilestoneId("");
    await load();
  }

  async function conclude(id: string, outcome: "completed" | "abandoned" | "cancelled") {
    await apiFetch(`/api/v1/ongoing/${id}/conclude`, {
      method: "POST",
      body: JSON.stringify({ outcome, record_to_hall: outcome === "completed" || outcome === "abandoned" }),
    });
    await load();
  }

  async function addInlineTask(item: OngoingItem) {
    const tTitle = (newTaskByOngoing[item.id] || "").trim();
    if (!tTitle) return;
    await apiFetch("/api/v1/tasks", {
      method: "POST",
      body: JSON.stringify({
        title: tTitle,
        kind: "task",
        is_important: Boolean(item.goal_id),
        ongoing_item_id: item.id,
        goal_id: item.goal_id || null,
      }),
    });
    setNewTaskByOngoing((prev) => ({ ...prev, [item.id]: "" }));
    await load();
  }

  async function toggleTaskComplete(task: TaskItem) {
    const nextStatus = task.status === "completed" ? "open" : "completed";
    await apiFetch(`/api/v1/tasks/${task.id}`, {
      method: "PATCH",
      body: JSON.stringify({ status: nextStatus }),
    });
    await load();
  }

  const filteredItems = useMemo(() => {
    return items.filter((it) => {
      if (filter === "active") return it.status === "active";
      if (filter === "concluded") return it.status !== "active";
      if (filter === "linked") return Boolean(it.goal_id);
      if (filter === "standalone") return !it.goal_id;
      return true;
    });
  }, [items, filter]);

  return (
    <View className="space-y-5">
      {/* Header */}
      <View className="flex-row items-center gap-2.5">
        <View
          className="w-9 h-9 rounded-xl border items-center justify-center"
          style={{ backgroundColor: theme.accentSoft, borderColor: theme.borderStrong }}
        >
          <FolderKanban className="w-5 h-5" color={theme.accent} />
        </View>
        <View>
          <Text className="text-lg font-semibold" style={{ color: theme.text }}>
            Ongoing Projects, Events & Campaigns
          </Text>
          <Text className="text-xs" style={{ color: theme.textMuted }}>
            Tier 2 Initiatives · Link to a Goal & Milestone or keep Standalone; add Tasks directly inside
          </Text>
        </View>
      </View>

      {/* Unified Ongoing Composer */}
      <View
        className="rounded-2xl p-4 border space-y-3"
        style={{ backgroundColor: theme.surface, borderColor: theme.border }}
      >
        <View className="flex-row flex-wrap items-center gap-2">
          <TextInput
            value={name}
            onChangeText={(v: string) => setName(v)}
            placeholder="Project, event, campaign, course, or initiative..."
            placeholderTextColor={theme.textMuted}
            className="flex-1 min-w-[220px] rounded-xl px-3.5 py-2 text-sm border"
            style={{ backgroundColor: theme.input, borderColor: theme.border, color: theme.text }}
          />
          <Select
            value={category}
            onValueChange={(v: string) => setCategory(v)}
            className="bg-[#303030] border border-white/[0.08] rounded-xl px-3 py-2 text-xs text-[#ececec]"
          >
            <SelectOption value="project">Project</SelectOption>
            <SelectOption value="event">Event</SelectOption>
            <SelectOption value="campaign">Campaign</SelectOption>
            <SelectOption value="academic">Course / Academic</SelectOption>
            <SelectOption value="organization">Organization</SelectOption>
            <SelectOption value="leadership">Leadership</SelectOption>
          </Select>
          <Pressable
            onPress={() => void createItem()}
            className="px-4 py-2 rounded-xl flex-row items-center gap-1.5"
            style={{ backgroundColor: theme.accent }}
          >
            <Plus className="w-4 h-4" color={theme.accentText} />
            <Text className="text-xs font-semibold" style={{ color: theme.accentText }}>Add Ongoing</Text>
          </Pressable>
        </View>

        <View className="flex-row flex-wrap items-center gap-2">
          <Text className="text-xs" style={{ color: theme.textMuted }}>Parent Goal:</Text>
          <Select
            value={linkGoalId}
            onValueChange={(v: string) => {
              setLinkGoalId(v);
              setLinkMilestoneId("");
            }}
            className="bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-xs text-[#ececec]"
          >
            <SelectOption value="">Standalone (No Goal)</SelectOption>
            {goals.filter((g) => g.status === "active").map((g) => (
              <SelectOption key={g.id} value={g.id}>Goal: {g.title}</SelectOption>
            ))}
          </Select>

          {selectedGoalObj && selectedGoalObj.milestones && selectedGoalObj.milestones.length > 0 && (
            <Select
              value={linkMilestoneId}
              onValueChange={(v: string) => setLinkMilestoneId(v)}
              className="bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-xs text-[#ececec]"
            >
              <SelectOption value="">Any Milestone</SelectOption>
              {selectedGoalObj.milestones.map((m) => (
                <SelectOption key={m.id} value={m.id}>Milestone: {m.title}</SelectOption>
              ))}
            </Select>
          )}
        </View>
      </View>

      {/* Filter Pills */}
      <ScrollView horizontal showsHorizontalScrollIndicator={false}>
        <View className="flex-row items-center gap-2">
          {(
            [
              { key: "all", label: `All (${items.length})` },
              { key: "active", label: `Active (${items.filter((i) => i.status === "active").length})` },
              { key: "linked", label: `Linked to Goal (${items.filter((i) => i.goal_id).length})` },
              { key: "standalone", label: `Standalone (${items.filter((i) => !i.goal_id).length})` },
              { key: "concluded", label: `Concluded (${items.filter((i) => i.status !== "active").length})` },
            ] as const
          ).map((f) => {
            const active = filter === f.key;
            return (
              <Pressable
                key={f.key}
                onPress={() => setFilter(f.key)}
                className="px-3 py-1.5 rounded-full border"
                style={{
                  backgroundColor: active ? theme.accentSoft : theme.surface,
                  borderColor: active ? theme.borderStrong : theme.border,
                }}
              >
                <Text className="text-xs font-medium" style={{ color: active ? theme.accent : theme.textSecondary }}>
                  {f.label}
                </Text>
              </Pressable>
            );
          })}
        </View>
      </ScrollView>

      {/* Ongoing Cards */}
      <View className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {filteredItems.map((item) => {
          const linkedTasks = tasks.filter((t) => t.ongoing_item_id === item.id && t.status !== "cancelled");
          const doneCount = linkedTasks.filter((t) => t.status === "completed").length;
          const parentGoal = item.goal_id ? goalById.get(item.goal_id) : undefined;
          const parentMilestone =
            parentGoal && item.milestone_id
              ? (parentGoal.milestones || []).find((m) => m.id === item.milestone_id)
              : undefined;

          return (
            <View
              key={item.id}
              className="rounded-2xl p-4 border space-y-3"
              style={{ backgroundColor: theme.surface, borderColor: theme.border }}
            >
              {/* Parent Goal / Standalone Badge Row */}
              <View className="flex-row flex-wrap items-center justify-between gap-2">
                <View className="flex-row flex-wrap items-center gap-1.5">
                  {parentGoal ? (
                    <View className="flex-row items-center gap-1 px-2.5 py-0.5 rounded-full" style={{ backgroundColor: theme.accentSoft }}>
                      <Flag className="w-3 h-3" color={theme.accent} />
                      <Text className="text-xs font-medium" style={{ color: theme.accent }}>
                        {parentGoal.title}{parentMilestone ? ` › ${parentMilestone.title}` : ""}
                      </Text>
                    </View>
                  ) : (
                    <View className="px-2.5 py-0.5 rounded-full border" style={{ backgroundColor: theme.surfaceElevated, borderColor: theme.border }}>
                      <Text className="text-xs" style={{ color: theme.textMuted }}>Standalone</Text>
                    </View>
                  )}
                  <View className="px-2 py-0.5 rounded-md" style={{ backgroundColor: theme.surfaceElevated }}>
                    <Text className="text-xs capitalize" style={{ color: theme.textSecondary }}>{item.category}</Text>
                  </View>
                </View>

                <View className="px-2 py-0.5 rounded-md" style={{ backgroundColor: theme.surfaceElevated }}>
                  <Text className="text-xs uppercase font-medium" style={{ color: theme.textSecondary }}>{item.status}</Text>
                </View>
              </View>

              <View>
                <Text className="text-base font-semibold" style={{ color: theme.text }}>{item.name}</Text>
                {item.description && (
                  <Text className="text-xs mt-0.5" style={{ color: theme.textSecondary }}>{item.description}</Text>
                )}
              </View>

              {/* Linked Tasks (Tier 3) inside Ongoing Card */}
              <View className="pt-2.5 border-t space-y-2" style={{ borderTopColor: theme.border }}>
                <View className="flex-row items-center justify-between">
                  <Text className="text-xs font-semibold uppercase tracking-wider" style={{ color: theme.textMuted }}>
                    Tasks ({doneCount}/{linkedTasks.length} done)
                  </Text>
                </View>
                {linkedTasks.map((lt) => (
                  <View
                    key={lt.id}
                    className="flex-row items-center justify-between gap-2 px-2.5 py-1.5 rounded-lg"
                    style={{ backgroundColor: theme.surfaceElevated }}
                  >
                    <View className="flex-row items-center gap-2 flex-1 min-w-0">
                      <Checkbox checked={lt.status === "completed"} onChange={() => void toggleTaskComplete(lt)} />
                      <Text
                        className={`text-xs flex-1 ${lt.status === "completed" ? "line-through" : ""}`}
                        style={{ color: lt.status === "completed" ? theme.textMuted : theme.text }}
                        numberOfLines={1}
                      >
                        {lt.title}
                      </Text>
                    </View>
                    <Text className="text-xs" style={{ color: theme.textMuted }}>{lt.status}</Text>
                  </View>
                ))}

                {item.status === "active" && (
                  <View className="flex-row items-center gap-2 pt-1">
                    <TextInput
                      value={newTaskByOngoing[item.id] || ""}
                      onChangeText={(v: string) => setNewTaskByOngoing((prev) => ({ ...prev, [item.id]: v }))}
                      placeholder="Add task to this ongoing item (syncs to Matrix)..."
                      placeholderTextColor={theme.textMuted}
                      className="flex-1 rounded-lg px-3 py-1.5 text-xs border"
                      style={{ backgroundColor: theme.input, borderColor: theme.border, color: theme.text }}
                    />
                    <Pressable
                      onPress={() => void addInlineTask(item)}
                      className="px-3 py-1.5 rounded-lg border"
                      style={{ backgroundColor: theme.surfaceElevated, borderColor: theme.border }}
                    >
                      <Text className="text-xs font-medium" style={{ color: theme.text }}>+ Task</Text>
                    </Pressable>
                  </View>
                )}
              </View>

              {item.status === "active" && (
                <View className="flex-row gap-2 pt-1">
                  <Pressable onPress={() => void conclude(item.id, "completed")} className="px-3 py-1.5 rounded-lg bg-emerald-500/15 border border-emerald-500/35">
                    <Text className="text-xs font-medium text-emerald-400">Complete</Text>
                  </Pressable>
                  <Pressable
                    onPress={() => void conclude(item.id, "cancelled")}
                    className="px-3 py-1.5 rounded-lg border"
                    style={{ backgroundColor: theme.surfaceElevated, borderColor: theme.border }}
                  >
                    <Text className="text-xs" style={{ color: theme.textSecondary }}>Cancel</Text>
                  </Pressable>
                  <Pressable onPress={() => void conclude(item.id, "abandoned")} className="px-3 py-1.5 rounded-lg bg-rose-500/15 border border-rose-500/35">
                    <Text className="text-xs font-medium text-rose-400">Abandon</Text>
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
  const { theme } = useTheme();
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
    void load();
  }, [refreshTick]);

  async function addOpp() {
    if (!title.trim()) return;
    await apiFetch("/api/v1/opportunities", {
      method: "POST",
      body: JSON.stringify({ title: title.trim() }),
    });
    setTitle("");
    await load();
  }

  async function decide(id: string, decision: string) {
    await apiFetch(`/api/v1/opportunities/${id}/decide?decision=${decision}`, { method: "POST" });
    await load();
  }

  return (
    <View className="space-y-4">
      <View className="flex-row flex-wrap items-center justify-between gap-3">
        <View>
          <Text className="text-lg font-semibold flex items-center gap-2" style={{ color: theme.text }}>
            <Compass className="w-5 h-5" color={theme.accent} /> Opportunities
          </Text>
          <Text className="text-xs" style={{ color: theme.textMuted }}>
            Evaluated against goals and availability; never auto-committed.
          </Text>
        </View>
        <View className="flex-row gap-2">
          <TextInput
            value={title}
            onChangeText={(v: string) => setTitle(v)}
            placeholder="Add opportunity..."
            placeholderTextColor={theme.textMuted}
            className="rounded-xl px-3 py-2 text-sm border"
            style={{ backgroundColor: theme.input, borderColor: theme.border, color: theme.text }}
          />
          <Pressable
            onPress={() => void addOpp()}
            className="px-4 py-2 rounded-xl"
            style={{ backgroundColor: theme.accent }}
          >
            <Text className="text-xs font-semibold" style={{ color: theme.accentText }}>Add</Text>
          </Pressable>
        </View>
      </View>
      <View className="grid grid-cols-1 md:grid-cols-2 gap-3">
        {opps.map((o) => (
          <View
            key={o.id}
            className="rounded-2xl p-4 border space-y-2"
            style={{ backgroundColor: theme.surface, borderColor: theme.border }}
          >
            <View className="flex-row justify-between gap-2">
              <Text className="font-semibold text-sm flex-1" style={{ color: theme.text }}>{o.title}</Text>
              <Text className="text-xs font-medium" style={{ color: theme.accent }}>fit: {o.fit_assessment}</Text>
            </View>
            <Text className="text-xs" style={{ color: theme.textMuted }}>Decision: {o.user_decision}</Text>
            <View className="flex-row gap-2 pt-1">
              <Pressable onPress={() => void decide(o.id, "pursue")} className="px-3 py-1.5 rounded-lg bg-emerald-500/15 border border-emerald-500/35">
                <Text className="text-xs font-medium text-emerald-400">Pursue</Text>
              </Pressable>
              <Pressable
                onPress={() => void decide(o.id, "dismiss")}
                className="px-3 py-1.5 rounded-lg border"
                style={{ backgroundColor: theme.surfaceElevated, borderColor: theme.border }}
              >
                <Text className="text-xs" style={{ color: theme.textSecondary }}>Dismiss</Text>
              </Pressable>
            </View>
          </View>
        ))}
      </View>
    </View>
  );
}
