import React, { useCallback, useEffect, useMemo, useState } from "react";
import { DateTimeInput, Pressable, Select, SelectOption, Text, TextInput, View } from "../ui";
import { Bell, Check, Clock, Plus, RotateCcw, Trash2 } from "../ui/icons";
import { apiFetch, getCached } from "@pacteus/api";
import type { GoalItem, OngoingItem, ReminderItem, TaskItem } from "@pacteus/api";

function defaultLocalReminderInput(): string {
  const d = new Date(Date.now() + 30 * 60000);
  d.setSeconds(0, 0);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function formatCountdown(iso: string): string {
  const target = new Date(iso).getTime();
  if (Number.isNaN(target)) return "";
  const diffMin = Math.round((target - Date.now()) / 60000);
  if (diffMin <= 0) return "due now";
  if (diffMin < 60) return `in ${diffMin}m`;
  const hrs = Math.floor(diffMin / 60);
  const mins = diffMin % 60;
  if (hrs < 24) return mins > 0 ? `in ${hrs}h ${mins}m` : `in ${hrs}h`;
  const days = Math.floor(hrs / 24);
  return `in ${days}d`;
}

function urgencyBadgeClass(urgency: string): string {
  if (urgency === "high") return "bg-rose-500/15 text-rose-300 border-rose-500/30";
  if (urgency === "low") return "bg-white/[0.06] text-[#b4b4b4] border-white/[0.12]";
  return "bg-violet-500/15 text-violet-300 border-violet-500/30";
}

function statusBadgeClass(status: string): string {
  if (status === "triggered") return "bg-amber-500/15 text-amber-300 border-amber-500/30";
  if (status === "dismissed") return "bg-emerald-500/15 text-emerald-300 border-emerald-500/30";
  if (status === "cancelled") return "bg-white/[0.06] text-[#8e8e8e] border-white/[0.1]";
  return "bg-violet-500/15 text-violet-300 border-violet-500/30";
}

export function RemindersView({ refreshTick = 0 }: { refreshTick?: number }) {
  const [items, setItems] = useState<ReminderItem[]>(() => getCached<ReminderItem[]>("/api/v1/reminders") || []);
  const [tasks, setTasks] = useState<TaskItem[]>(() => getCached<TaskItem[]>("/api/v1/tasks") || []);
  const [ongoing, setOngoing] = useState<OngoingItem[]>(() => getCached<OngoingItem[]>("/api/v1/ongoing") || []);
  const [goals, setGoals] = useState<GoalItem[]>(() => getCached<GoalItem[]>("/api/v1/goals") || []);
  const [title, setTitle] = useState("");
  const [linkTaskId, setLinkTaskId] = useState("");
  const [remindAtLocal, setRemindAtLocal] = useState(defaultLocalReminderInput);
  const [urgency, setUrgency] = useState<"low" | "medium" | "high">("medium");
  const [message, setMessage] = useState("");
  const [saving, setSaving] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadReminders = useCallback(async () => {
    const [rRes, tRes, oRes, gRes] = await Promise.allSettled([
      apiFetch<ReminderItem[]>("/api/v1/reminders"),
      apiFetch<TaskItem[]>("/api/v1/tasks"),
      apiFetch<OngoingItem[]>("/api/v1/ongoing"),
      apiFetch<GoalItem[]>("/api/v1/goals"),
    ]);
    if (rRes.status === "fulfilled") setItems(rRes.value);
    else setError("Failed to load reminders");
    if (tRes.status === "fulfilled") setTasks(tRes.value);
    if (oRes.status === "fulfilled") setOngoing(oRes.value);
    if (gRes.status === "fulfilled") setGoals(gRes.value);
  }, []);

  const taskById = useMemo(() => new Map(tasks.map((t) => [t.id, t])), [tasks]);
  const ongoingById = useMemo(() => new Map(ongoing.map((o) => [o.id, o])), [ongoing]);
  const goalById = useMemo(() => new Map(goals.map((g) => [g.id, g])), [goals]);
  const openTasks = useMemo(() => tasks.filter((t) => t.status === "open" || t.status === "in_progress"), [tasks]);

  useEffect(() => {
    loadReminders();
  }, [refreshTick, loadReminders]);

  const scheduled = useMemo(
    () => items.filter((r) => r.status === "scheduled"),
    [items]
  );
  const history = useMemo(
    () => items.filter((r) => r.status !== "scheduled"),
    [items]
  );

  async function handleCreate(e?: unknown) {
    if (!title.trim() || !remindAtLocal || saving) return;
    const dt = new Date(remindAtLocal);
    if (Number.isNaN(dt.getTime())) {
      setError("Please choose a valid date and time.");
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await apiFetch("/api/v1/reminders", {
        method: "POST",
        body: JSON.stringify({
          title: title.trim(),
          remind_at: dt.toISOString(),
          urgency,
          message: message.trim() || null,
          task_id: linkTaskId || null,
        }),
      });
      setTitle("");
      setLinkTaskId("");
      setMessage("");
      setRemindAtLocal(defaultLocalReminderInput());
      await loadReminders();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create reminder");
    } finally {
      setSaving(false);
    }
  }

  async function runAction(id: string, fn: () => Promise<unknown>) {
    setBusyId(id);
    setError(null);
    try {
      await fn();
      await loadReminders();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Reminder action failed");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <View className="space-y-6">
      <View className="flex items-start justify-between gap-4">
        <View>
          <Text className="text-xl font-semibold text-[#ececec] flex items-center gap-2">
            <Bell className="w-5 h-5 text-violet-400" />
            Reminders
          </Text>
          <Text className="text-xs text-[#b4b4b4] mt-1">
            Time-triggered reminders fire a proactive Pacteus check-in and desktop alert when due — without cluttering your task backlog.
          </Text>
        </View>
      </View>

      {error && (
        <View className="px-3 py-2 rounded-lg bg-rose-950/60 border border-rose-500/30 text-xs text-rose-200">
          {error}
        </View>
      )}

      <View
        className="rounded-xl bg-[#2a2a2a] border border-white/[0.08] p-4 space-y-3"
      >
        <View className="text-xs font-medium text-[#ececec] flex items-center gap-1.5">
          <Plus className="w-3.5 h-3.5 text-violet-400" /> Schedule a Reminder
        </View>
        <View className="grid grid-cols-1 md:grid-cols-12 gap-2.5">
          <TextInput
            value={title}
            onChangeText={(v: string) => setTitle(v)}
            placeholder="e.g., Wrap up chess and get back to focus"
            className="md:col-span-5 bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2 text-xs text-[#ececec] placeholder:text-[#8e8e8e] focus:outline-none focus:border-violet-400/60"
          />
          <DateTimeInput kind="datetime-local"
            value={remindAtLocal}
            onChangeValue={(v: string) => setRemindAtLocal(v)}
            className="md:col-span-4 bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2 text-xs text-[#ececec] focus:outline-none focus:border-violet-400/60"
          />
          <Select
            value={urgency}
            onValueChange={(v: string) => setUrgency(v as "low" | "medium" | "high")}
            className="md:col-span-3 bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2 text-xs text-[#ececec] focus:outline-none focus:border-violet-400/60"
          >
            <SelectOption value="low">Low urgency</SelectOption>
            <SelectOption value="medium">Medium urgency</SelectOption>
            <SelectOption value="high">High (critical ping)</SelectOption>
          </Select>
        </View>
        <View className="flex flex-col sm:flex-row gap-2.5">
          <Select
            value={linkTaskId}
            onValueChange={(v: string) => {
              setLinkTaskId(v);
              const picked = taskById.get(v);
              if (picked && !title.trim()) setTitle(picked.title);
            }}
            className="bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2 text-xs text-[#ececec]"
          >
            <SelectOption value="">Standalone (No Linked Task)</SelectOption>
            {openTasks.map((t) => (
              <SelectOption key={t.id} value={t.id}>Task: {t.title}</SelectOption>
            ))}
          </Select>
          <TextInput
            value={message}
            onChangeText={(v: string) => setMessage(v)}
            placeholder="Optional check-in note for Pacteus..."
            className="flex-1 bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2 text-xs text-[#ececec] placeholder:text-[#8e8e8e] focus:outline-none focus:border-violet-400/60"
          />
          <Pressable
             onPress={() => void handleCreate()}
            disabled={saving || !title.trim()}
            className="px-4 py-2 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] disabled:opacity-40 text-xs font-medium transition-colors shrink-0"
          >
            {saving ? "Scheduling..." : "Set Reminder"}
          </Pressable>
        </View>
      </View>

      <View className="space-y-2.5">
        <View className="flex items-center justify-between">
          <Text className="text-xs font-semibold uppercase tracking-wider text-[#b4b4b4]">
            Scheduled ({scheduled.length})
          </Text>
        </View>
        {scheduled.length === 0 ? (
          <View className="rounded-xl bg-[#2a2a2a]/60 border border-white/[0.06] p-6 text-center text-xs text-[#8e8e8e]">
            No upcoming reminders scheduled. Ask Pacteus in chat (e.g. &ldquo;Remind me at 21:00 to stop playing chess&rdquo;) or add one above.
          </View>
        ) : (
          <View className="space-y-2">
            {scheduled.map((r) => {
              const dt = new Date(r.remind_at);
              const isBusy = busyId === r.id;
              const linkedTask = r.task_id ? taskById.get(r.task_id) : undefined;
              const linkedOngoing = linkedTask?.ongoing_item_id ? ongoingById.get(linkedTask.ongoing_item_id) : undefined;
              const linkedGoal = (linkedTask?.goal_id ? goalById.get(linkedTask.goal_id) : undefined) || (linkedOngoing?.goal_id ? goalById.get(linkedOngoing.goal_id) : undefined);
              return (
                <View
                  key={r.id}
                  className="rounded-xl bg-[#2a2a2a] border border-white/[0.08] px-4 py-3 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
                >
                  <View className="min-w-0 space-y-1">
                    {linkedTask && (
                      <View className="flex-row flex-wrap items-center gap-1.5">
                        {linkedGoal && (
                          <View className="px-2 py-0.5 rounded-md bg-emerald-500/15 border border-emerald-500/30">
                            <Text className="text-xs font-medium text-emerald-300">Goal: {linkedGoal.title}</Text>
                          </View>
                        )}
                        {linkedOngoing && (
                          <View className="px-2 py-0.5 rounded-md bg-sky-500/15 border border-sky-500/30">
                            <Text className="text-xs font-medium text-sky-300">Ongoing: {linkedOngoing.name}</Text>
                          </View>
                        )}
                        <View className="px-2 py-0.5 rounded-md bg-white/[0.06] border border-white/10">
                          <Text className="text-xs text-[#ececec]">Task: {linkedTask.title}</Text>
                        </View>
                      </View>
                    )}
                    <View className="flex items-center gap-2 flex-wrap">
                      <Text className="text-sm font-medium text-[#ececec] break-words">{r.title}</Text>
                      <View className={`px-2 py-0.5 rounded-full border text-[10px] font-medium ${urgencyBadgeClass(r.urgency)}`}>
                        {r.urgency}
                      </View>
                    </View>
                    {r.message && r.message !== r.title && (
                      <Text className="text-xs text-[#b4b4b4] break-words">{r.message}</Text>
                    )}
                    <View className="flex items-center gap-2 text-[11px] text-[#8e8e8e]">
                      <Clock className="w-3 h-3 text-violet-400" />
                      <Text>
                        {Number.isNaN(dt.getTime())
                          ? r.remind_at
                          : dt.toLocaleString(undefined, {
                              weekday: "short",
                              month: "short",
                              day: "numeric",
                              hour: "2-digit",
                              minute: "2-digit",
                            })}
                      </Text>
                      <Text className="text-violet-300 font-medium">· {formatCountdown(r.remind_at)}</Text>
                    </View>
                  </View>
                  <View className="flex items-center gap-1.5 shrink-0">
                    <Pressable
                      disabled={isBusy}
                      onPress={() =>
                        runAction(r.id, () =>
                          apiFetch(`/api/v1/reminders/${r.id}/snooze`, {
                            method: "POST",
                            body: JSON.stringify({ minutes: 15 }),
                          })
                        )
                      }
                      className="px-2.5 py-1.5 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-[11px] text-[#ececec] disabled:opacity-40"
                    >
                      +15m
                    </Pressable>
                    <Pressable
                      disabled={isBusy}
                      onPress={() =>
                        runAction(r.id, () =>
                          apiFetch(`/api/v1/reminders/${r.id}/snooze`, {
                            method: "POST",
                            body: JSON.stringify({ minutes: 60 }),
                          })
                        )
                      }
                      className="px-2.5 py-1.5 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-[11px] text-[#ececec] disabled:opacity-40"
                    >
                      +1h
                    </Pressable>
                    <Pressable
                      disabled={isBusy}
                      onPress={() =>
                        runAction(r.id, () =>
                          apiFetch(`/api/v1/reminders/${r.id}`, { method: "DELETE" })
                        )
                      }
                      className="px-2.5 py-1.5 rounded-lg bg-rose-600/15 hover:bg-rose-600/25 border border-rose-500/30 text-[11px] text-rose-300 flex items-center gap-1 disabled:opacity-40"
                    >
                      <Trash2 className="w-3 h-3" /> Cancel
                    </Pressable>
                  </View>
                </View>
              );
            })}
          </View>
        )}
      </View>

      {history.length > 0 && (
        <View className="space-y-2.5">
          <Text className="text-xs font-semibold uppercase tracking-wider text-[#b4b4b4]">
            Triggered &amp; Past ({history.length})
          </Text>
          <View className="space-y-2">
            {history.map((r) => {
              const dt = new Date(r.remind_at);
              const isBusy = busyId === r.id;
              return (
                <View
                  key={r.id}
                  className="rounded-xl bg-[#2a2a2a]/60 border border-white/[0.06] px-4 py-2.5 flex flex-col sm:flex-row sm:items-center justify-between gap-2.5"
                >
                  <View className="min-w-0 space-y-0.5">
                    <View className="flex items-center gap-2 flex-wrap">
                      <Text className="text-xs font-medium text-[#ececec]/85 break-words">{r.title}</Text>
                      <View className={`px-2 py-0.5 rounded-full border text-[10px] ${statusBadgeClass(r.status)}`}>
                        {r.status}
                      </View>
                    </View>
                    <View className="text-[11px] text-[#8e8e8e]">
                      {Number.isNaN(dt.getTime())
                        ? r.remind_at
                        : dt.toLocaleString(undefined, {
                            month: "short",
                            day: "numeric",
                            hour: "2-digit",
                            minute: "2-digit",
                          })}
                    </View>
                  </View>
                  <View className="flex items-center gap-1.5 shrink-0">
                    {r.status === "triggered" && (
                      <Pressable
                        disabled={isBusy}
                        onPress={() =>
                          runAction(r.id, () =>
                            apiFetch(`/api/v1/reminders/${r.id}/dismiss`, { method: "POST" })
                          )
                        }
                        className="px-2.5 py-1 rounded-lg bg-emerald-600/20 hover:bg-emerald-600/30 border border-emerald-500/30 text-[11px] text-emerald-300 flex items-center gap-1 disabled:opacity-40"
                      >
                        <Check className="w-3 h-3" /> Dismiss
                      </Pressable>
                    )}
                    <Pressable
                      disabled={isBusy}
                      onPress={() =>
                        runAction(r.id, () =>
                          apiFetch(`/api/v1/reminders/${r.id}/snooze`, {
                            method: "POST",
                            body: JSON.stringify({ minutes: 15 }),
                          })
                        )
                      }
                      className="px-2.5 py-1 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-[11px] text-[#ececec] flex items-center gap-1 disabled:opacity-40"
                    >
                      <RotateCcw className="w-3 h-3" /> +15m
                    </Pressable>
                  </View>
                </View>
              );
            })}
          </View>
        </View>
      )}
    </View>
  );
}
