import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Checkbox, DateTimeInput, Modal, Pressable, ScrollView, Select, SelectOption, Text, TextInput, View } from "../ui";
import { CalendarSurface, type CalEvent } from "./calendar/CalendarSurface";
import { addDays, rangeFor, startOfDay, stepCursor, titleFor, type CalendarViewType } from "./calendar/dates";
import {
  AlertCircle,
  Calendar as CalIcon,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Clock,
  Plus,
  Trash2,
  X,
} from "../ui/icons";
import { apiFetch, getCached } from "@pacteus/api";
import type { ReminderItem, SubtaskItem, TaskItem } from "@pacteus/api";

type KindFilter = "all" | "event" | "task" | "commitment" | "reminder";

const VIEW_OPTIONS: { id: CalendarViewType; label: string }[] = [
  { id: "dayGridMonth", label: "Month" },
  { id: "timeGridWeek", label: "Week" },
  { id: "timeGridDay", label: "Day" },
  { id: "listWeek", label: "Agenda" },
];

const KIND_FILTERS: { id: KindFilter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "event", label: "Events" },
  { id: "task", label: "Tasks" },
  { id: "commitment", label: "Commitments" },
  { id: "reminder", label: "Reminders" },
];

interface EditorDraft {
  id: string | null;
  title: string;
  kind: "event" | "task" | "commitment";
  status: string;
  is_important: boolean;
  scheduled_start: string;
  scheduled_end: string;
  due_at: string;
  counterparty: string;
  description: string;
  subtasks: SubtaskItem[];
}

function toLocalDateTimeInput(isoOrDate?: string | Date | null): string {
  if (!isoOrDate) return "";
  const d = isoOrDate instanceof Date ? isoOrDate : new Date(isoOrDate);
  if (Number.isNaN(d.getTime())) return "";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function localInputToIso(val: string): string | null {
  if (!val.trim()) return null;
  const d = new Date(val);
  if (Number.isNaN(d.getTime())) return null;
  return d.toISOString();
}

function getEventPalette(item: TaskItem): { bg: string; border: string; text: string } {
  if (item.kind === "event") {
    return { bg: "#0284c7", border: "#38bdf8", text: "#f0f9ff" };
  }
  if (item.kind === "commitment") {
    return { bg: "#b45309", border: "#fbbf24", text: "#fffbeb" };
  }
  if (item.is_important) {
    return { bg: "#be123c", border: "#fb7185", text: "#fff1f2" };
  }
  return { bg: "#047857", border: "#34d399", text: "#ecfdf5" };
}

type EventPayload = { task?: TaskItem; reminder?: ReminderItem; isDeadlineOnly?: boolean };

function taskToEvent(item: TaskItem): CalEvent<EventPayload> | null {
  const anchor = item.scheduled_start || item.due_at;
  if (!anchor) return null;

  const isDeadlineOnly = !item.scheduled_start && Boolean(item.due_at);
  const startDate = new Date(anchor);
  if (Number.isNaN(startDate.getTime())) return null;

  let endDate: Date;
  if (item.scheduled_start && item.scheduled_end) {
    endDate = new Date(item.scheduled_end);
    if (Number.isNaN(endDate.getTime()) || endDate <= startDate) {
      endDate = new Date(startDate.getTime() + (item.estimated_minutes || 60) * 60000);
    }
  } else {
    const mins = item.estimated_minutes || (isDeadlineOnly ? 30 : 60);
    endDate = new Date(startDate.getTime() + mins * 60000);
  }

  const colors = getEventPalette(item);
  const subtasks = Array.isArray(item.subtasks) ? item.subtasks : [];
  const stepBadge = subtasks.length > 0 ? ` (${subtasks.filter((s) => s.done).length}/${subtasks.length})` : "";
  const prefix = isDeadlineOnly ? "Due: " : "";

  return {
    id: item.id,
    title: `${prefix}${item.title}${stepBadge}`,
    start: startDate,
    end: endDate,
    bg: colors.bg,
    border: colors.border,
    text: colors.text,
    done: item.status === "completed",
    payload: { task: item, isDeadlineOnly },
  };
}

function reminderToEvent(rem: ReminderItem): CalEvent<EventPayload> | null {
  const startDate = new Date(rem.remind_at);
  if (Number.isNaN(startDate.getTime())) return null;
  return {
    id: `rem:${rem.id}`,
    title: `🔔 ${rem.title}`,
    start: startDate,
    end: new Date(startDate.getTime() + 15 * 60000),
    bg: "#6d28d9",
    border: "#a78bfa",
    text: "#f5f3ff",
    payload: { reminder: rem },
  };
}

export function CalendarView({ refreshTick = 0, onDataChanged }: { refreshTick?: number; onDataChanged?: () => void }) {
  const [items, setItems] = useState<TaskItem[]>(() => getCached<TaskItem[]>("/api/v1/calendar") || []);
  const [reminders, setReminders] = useState<ReminderItem[]>(
    () => getCached<ReminderItem[]>("/api/v1/reminders?status=scheduled") || []
  );
  const [openTasks, setOpenTasks] = useState<TaskItem[]>(() => getCached<TaskItem[]>("/api/v1/tasks?status=open") || []);
  const [activeView, setActiveView] = useState<CalendarViewType>("timeGridWeek");
  const [cursor, setCursor] = useState<Date>(() => new Date());
  const viewTitle = useMemo(() => titleFor(activeView, cursor), [activeView, cursor]);
  const [kindFilter, setKindFilter] = useState<KindFilter>("all");
  const [showUnscheduled, setShowUnscheduled] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [newSubtaskText, setNewSubtaskText] = useState("");
  const [draft, setDraft] = useState<EditorDraft | null>(null);
  const [activeReminder, setActiveReminder] = useState<ReminderItem | null>(null);

  const rangeBounds = useMemo(() => {
    const r = rangeFor(activeView, cursor);
    return {
      start: new Date(r.start.getTime() - 7 * 86400000).toISOString(),
      end: new Date(r.end.getTime() + 7 * 86400000).toISOString(),
    };
  }, [activeView, cursor]);

  const loadCalendarData = useCallback(async () => {
    try {
      const b = rangeBounds;
      const query = `?start=${encodeURIComponent(b.start)}&end=${encodeURIComponent(b.end)}`;
      const [calRes, openRes, remRes] = await Promise.all([
        apiFetch<TaskItem[]>(`/api/v1/calendar${query}`),
        apiFetch<TaskItem[]>("/api/v1/tasks?status=open"),
        apiFetch<ReminderItem[]>("/api/v1/reminders?status=scheduled"),
      ]);
      setItems(calRes);
      setOpenTasks(openRes);
      setReminders(remRes);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load calendar items");
    }
  }, [rangeBounds]);

  useEffect(() => {
    loadCalendarData();
  }, [refreshTick, loadCalendarData]);

  const unscheduledItems = useMemo(
    () => openTasks.filter((t) => !t.scheduled_start && !t.due_at),
    [openTasks]
  );

  const filteredItems = useMemo(() => {
    if (kindFilter === "reminder") return [];
    if (kindFilter === "all") return items;
    return items.filter((item) => item.kind === kindFilter);
  }, [items, kindFilter]);

  const calendarEvents = useMemo(() => {
    const taskEvents = filteredItems.map(taskToEvent).filter((ev): ev is CalEvent<EventPayload> => ev !== null);
    if (kindFilter !== "all" && kindFilter !== "reminder") return taskEvents;
    const remEvents = reminders.map(reminderToEvent).filter((ev): ev is CalEvent<EventPayload> => ev !== null);
    return [...taskEvents, ...remEvents];
  }, [filteredItems, reminders, kindFilter]);

  function changeView(nextView: CalendarViewType) {
    setActiveView(nextView);
  }

  function openNewModal(startDate?: Date, endDate?: Date, allDay?: boolean) {
    const baseStart = startDate ? new Date(startDate) : new Date();
    if (!startDate) {
      baseStart.setMinutes(0, 0, 0);
      baseStart.setHours(baseStart.getHours() + 1);
    } else if (allDay) {
      baseStart.setHours(9, 0, 0, 0);
    }
    let baseEnd: Date;
    if (endDate && !allDay && endDate > baseStart) {
      baseEnd = new Date(endDate);
    } else if (endDate && allDay) {
      const inclusiveEnd = new Date(endDate.getTime() - 86400000);
      if (inclusiveEnd.toDateString() !== baseStart.toDateString() && inclusiveEnd > baseStart) {
        baseEnd = new Date(inclusiveEnd);
        baseEnd.setHours(17, 0, 0, 0);
      } else {
        baseEnd = new Date(baseStart.getTime() + 60 * 60000);
      }
    } else {
      baseEnd = new Date(baseStart.getTime() + 60 * 60000);
    }

    setError(null);
    setNewSubtaskText("");
    setDraft({
      id: null,
      title: "",
      kind: "event",
      status: "open",
      is_important: false,
      scheduled_start: toLocalDateTimeInput(baseStart),
      scheduled_end: toLocalDateTimeInput(baseEnd),
      due_at: "",
      counterparty: "",
      description: "",
      subtasks: [],
    });
  }

  function openTaskModal(task: TaskItem, presetSchedule?: { start: Date; end: Date }) {
    const startVal = presetSchedule
      ? toLocalDateTimeInput(presetSchedule.start)
      : toLocalDateTimeInput(task.scheduled_start);
    const endVal = presetSchedule
      ? toLocalDateTimeInput(presetSchedule.end)
      : toLocalDateTimeInput(
          task.scheduled_end ||
            (task.scheduled_start
              ? new Date(new Date(task.scheduled_start).getTime() + (task.estimated_minutes || 60) * 60000)
              : null)
        );
    setError(null);
    setNewSubtaskText("");
    setDraft({
      id: task.id,
      title: task.title,
      kind: task.kind,
      status: task.status,
      is_important: Boolean(task.is_important),
      scheduled_start: startVal,
      scheduled_end: endVal,
      due_at: toLocalDateTimeInput(task.due_at),
      counterparty: task.counterparty || "",
      description: task.description || "",
      subtasks: Array.isArray(task.subtasks) ? task.subtasks.map((s) => ({ ...s })) : [],
    });
  }

  function handleEventPress(ev: CalEvent<EventPayload>) {
    if (ev.payload.reminder) {
      setActiveReminder(ev.payload.reminder);
      return;
    }
    if (ev.payload.task) openTaskModal(ev.payload.task);
  }

  async function handleSaveDraft(e?: unknown) {
    if (!draft || !draft.title.trim() || saving) return;

    const schedStartIso = localInputToIso(draft.scheduled_start);
    let schedEndIso = localInputToIso(draft.scheduled_end);
    const dueIso = localInputToIso(draft.due_at);

    if (schedStartIso && schedEndIso && new Date(schedEndIso) <= new Date(schedStartIso)) {
      schedEndIso = new Date(new Date(schedStartIso).getTime() + 30 * 60000).toISOString();
    } else if (schedStartIso && !schedEndIso) {
      schedEndIso = new Date(new Date(schedStartIso).getTime() + 60 * 60000).toISOString();
    }

    const estimatedMinutes =
      schedStartIso && schedEndIso
        ? Math.max(5, Math.round((new Date(schedEndIso).getTime() - new Date(schedStartIso).getTime()) / 60000))
        : null;

    setSaving(true);
    setError(null);
    try {
      if (draft.id) {
        await apiFetch(`/api/v1/tasks/${draft.id}`, {
          method: "PATCH",
          body: JSON.stringify({
            title: draft.title.trim(),
            kind: draft.kind,
            status: draft.status,
            is_important: draft.is_important,
            scheduled_start: schedStartIso,
            scheduled_end: schedEndIso,
            due_at: dueIso,
            estimated_minutes: estimatedMinutes,
            counterparty: draft.counterparty.trim() || null,
            description: draft.description.trim() || null,
            subtasks: draft.subtasks,
          }),
        });
      } else {
        await apiFetch("/api/v1/tasks", {
          method: "POST",
          body: JSON.stringify({
            title: draft.title.trim(),
            kind: draft.kind,
            is_important: draft.is_important,
            scheduled_start: schedStartIso,
            scheduled_end: schedEndIso,
            due_at: dueIso,
            estimated_minutes: estimatedMinutes,
            counterparty: draft.counterparty.trim() || null,
            description: draft.description.trim() || null,
            subtasks: draft.subtasks,
          }),
        });
      }
      setDraft(null);
      await loadCalendarData();
      onDataChanged?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save calendar item");
    } finally {
      setSaving(false);
    }
  }

  async function handleQuickStatus(nextStatus: "completed" | "open" | "cancelled") {
    if (!draft?.id || saving) return;
    setSaving(true);
    setError(null);
    try {
      await apiFetch(`/api/v1/tasks/${draft.id}`, {
        method: "PATCH",
        body: JSON.stringify({ status: nextStatus }),
      });
      setDraft(null);
      await loadCalendarData();
      onDataChanged?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update status");
    } finally {
      setSaving(false);
    }
  }

  function addDraftSubtask() {
    if (!draft || !newSubtaskText.trim()) return;
    setDraft({
      ...draft,
      subtasks: [...draft.subtasks, { title: newSubtaskText.trim(), done: false }],
    });
    setNewSubtaskText("");
  }

  return (
    <View className="flex flex-col h-full min-h-0 gap-3">
      {/* Header Toolbar */}
      <View className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.08] pb-3 shrink-0">
        <View className="flex flex-wrap items-center gap-3">
          <View className="flex items-center gap-2">
            <CalIcon className="w-5 h-5 text-[#ececec]" />
            <Text className="text-base font-semibold text-[#ececec]">Calendar</Text>
          </View>

          <View className="flex items-center gap-1 bg-[#202123] border border-white/[0.08] rounded-lg p-0.5">
            <Pressable
              onPress={() => setCursor((c) => stepCursor(activeView, c, -1))}
              className="p-1.5 rounded-md text-[#b4b4b4] hover:text-white hover:bg-white/[0.06]"
            >
              <ChevronLeft className="w-4 h-4" />
            </Pressable>
            <Pressable
              onPress={() => setCursor(new Date())}
              className="px-2.5 py-1 rounded-md text-xs font-medium text-[#ececec] hover:bg-white/[0.06]"
            >
              Today
            </Pressable>
            <Pressable
              onPress={() => setCursor((c) => stepCursor(activeView, c, 1))}
              className="p-1.5 rounded-md text-[#b4b4b4] hover:text-white hover:bg-white/[0.06]"
            >
              <ChevronRight className="w-4 h-4" />
            </Pressable>
          </View>

          <Text className="text-sm font-semibold text-[#ececec] min-w-[140px]">{viewTitle}</Text>
        </View>

        <View className="flex flex-wrap items-center gap-2">
          {/* Kind filters */}
          <View className="hidden lg:flex items-center bg-[#202123] border border-white/[0.08] rounded-lg p-0.5 text-xs">
            {KIND_FILTERS.map((kf) => (
              <Pressable
                key={kf.id}
                onPress={() => setKindFilter(kf.id)}
                className={`px-2.5 py-1 rounded-md transition-colors ${
                  kindFilter === kf.id
                    ? "bg-[#303030] text-[#ececec] font-medium"
                    : "text-[#8e8e8e] hover:text-[#ececec]"
                }`}
              >
                {kf.label}
              </Pressable>
            ))}
          </View>

          {/* View Switcher */}
          <View className="flex items-center bg-[#202123] border border-white/[0.08] rounded-lg p-0.5 text-xs">
            {VIEW_OPTIONS.map((v) => (
              <Pressable
                key={v.id}
                onPress={() => changeView(v.id)}
                className={`px-2.5 py-1 rounded-md transition-colors ${
                  activeView === v.id
                    ? "bg-[#ececec] text-[#202123] font-medium"
                    : "text-[#b4b4b4] hover:text-white"
                }`}
              >
                {v.label}
              </Pressable>
            ))}
          </View>

          <Pressable
            onPress={() => setShowUnscheduled((s) => !s)}
            className={`px-2.5 py-1.5 rounded-lg border text-xs transition-colors ${
              showUnscheduled
                ? "bg-[#303030] border-white/[0.14] text-[#ececec]"
                : "bg-[#202123] border-white/[0.08] text-[#b4b4b4] hover:text-white"
            }`}
          >
            Unscheduled ({unscheduledItems.length})
          </Pressable>

          <Pressable
            onPress={() => openNewModal()}
            className="px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] text-xs font-medium flex items-center gap-1.5"
          >
            <Plus className="w-3.5 h-3.5" /> New Event
          </Pressable>
        </View>
      </View>

      {/* Legend & Error */}
      <View className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[#8e8e8e] shrink-0">
        <View className="flex flex-wrap items-center gap-3">
          <View className="inline-flex items-center gap-1.5">
            <View className="w-2.5 h-2.5 rounded-sm bg-sky-600 border border-sky-400" /> Event
          </View>
          <View className="inline-flex items-center gap-1.5">
            <View className="w-2.5 h-2.5 rounded-sm bg-amber-700 border border-amber-400" /> Commitment
          </View>
          <View className="inline-flex items-center gap-1.5">
            <View className="w-2.5 h-2.5 rounded-sm bg-rose-700 border border-rose-400" /> Important Task
          </View>
          <View className="inline-flex items-center gap-1.5">
            <View className="w-2.5 h-2.5 rounded-sm bg-emerald-700 border border-emerald-400" /> Task
          </View>
          <Text className="hidden sm:flex text-[#6b7280]">· Tap an item to edit · Tap an empty slot to add</Text>
        </View>
      </View>

      {error && (
        <View className="flex items-center justify-between gap-2 text-xs text-rose-300 bg-rose-950/40 border border-rose-500/30 rounded-lg px-3 py-2 shrink-0">
          <View className="flex items-center gap-2">
            <AlertCircle className="w-4 h-4 shrink-0" />
            <Text>{error}</Text>
          </View>
          <Pressable onPress={() => setError(null)} className="text-rose-200 hover:text-white">
            <X className="w-3.5 h-3.5" />
          </Pressable>
        </View>
      )}

      {/* Main Split: FullCalendar + Optional Unscheduled Drawer */}
      <View className="flex-1 min-h-0 flex gap-3">
        <View className="flex-1 min-w-0 min-h-0 bg-[#202123] border border-white/[0.08] rounded-xl p-3 overflow-hidden">
          <CalendarSurface
            view={activeView}
            cursor={cursor}
            events={calendarEvents}
            onEventPress={handleEventPress}
            onSlotPress={(start, end) => openNewModal(start, end, false)}
            onPickDay={(day) => {
              setCursor(day);
              setActiveView("timeGridDay");
            }}
          />
        </View>

        {showUnscheduled && (
          <View className="w-64 shrink-0 hidden lg:flex flex-col bg-[#202123] border border-white/[0.08] rounded-xl p-3 min-h-0">
            <View className="flex items-center justify-between mb-2 pb-2 border-b border-white/[0.07]">
              <Text className="text-xs font-semibold uppercase tracking-wider text-[#8e8e8e]">
                Unscheduled
              </Text>
              <View className="text-[11px] px-1.5 py-0.5 rounded bg-[#303030] text-[#b4b4b4]">
                {unscheduledItems.length}
              </View>
            </View>
            <ScrollView className="flex-1 overflow-y-auto space-y-2 pr-0.5">
              {unscheduledItems.length === 0 ? (
                <Text className="text-xs text-[#8e8e8e] py-4 text-center">
                  All open tasks and commitments have scheduled times or due dates.
                </Text>
              ) : (
                unscheduledItems.map((task) => (
                  <View
                    key={task.id}
                    className="bg-[#303030] border border-white/[0.08] rounded-lg p-2.5 space-y-1.5"
                  >
                    <View className="text-xs font-medium text-[#ececec] leading-snug">{task.title}</View>
                    <View className="flex items-center justify-between text-[10.5px] text-[#8e8e8e]">
                      <Text className="uppercase">{task.kind}{task.is_important ? " · Important" : ""}</Text>
                      <Pressable
                        onPress={() => {
                          const start = new Date();
                          start.setMinutes(0, 0, 0);
                          start.setHours(start.getHours() + 1);
                          const end = new Date(start.getTime() + (task.estimated_minutes || 60) * 60000);
                          openTaskModal(task, { start, end });
                        }}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[#202123] hover:bg-[#3a3a3a] border border-white/[0.1] text-[#ececec]"
                      >
                        <Clock className="w-3 h-3" /> Schedule
                      </Pressable>
                    </View>
                  </View>
                ))
              )}
            </ScrollView>
          </View>
        )}
      </View>

      {/* Create / Edit Modal */}
      {draft && (
        <Modal visible transparent animationType="fade" onRequestClose={() => { if (!saving) setDraft(null); }}>
        <Pressable
          className="flex-1 bg-black/70 items-center justify-center p-4"
          onPress={() => { if (!saving) setDraft(null); }}
        >
          <Pressable
            className="w-full max-w-lg max-h-[90%] bg-[#202123] border border-white/[0.12] rounded-2xl shadow-2xl overflow-hidden"
          >
           <ScrollView className="flex-1" contentClassName="p-5 gap-4">
            <View className="flex items-center justify-between">
              <Text className="text-sm font-semibold text-[#ececec]">
                {draft.id ? "Edit Calendar Item" : "Schedule New Item"}
              </Text>
              <Pressable
                onPress={() => setDraft(null)}
                className="p-1 rounded-md text-[#8e8e8e] hover:text-white hover:bg-white/[0.06]"
              >
                <X className="w-4 h-4" />
              </Pressable>
            </View>

            <View className="space-y-3">
              <View>
                <View className="block text-[11px] text-[#8e8e8e] mb-1">Title</View>
                <TextInput
                  autoFocus
                  value={draft.title}
                  onChangeText={(v: string) => setDraft({ ...draft, title: v })}
                  placeholder="Event, focused block, or commitment..."
                  className="w-full bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-2 text-sm text-[#ececec] placeholder:text-[#8e8e8e]"
                />
              </View>

              <View className="grid grid-cols-2 sm:grid-cols-3 gap-2.5">
                <View>
                  <View className="block text-[11px] text-[#8e8e8e] mb-1">Kind</View>
                  <Select
                    value={draft.kind}
                    onValueChange={(v: string) => setDraft({ ...draft, kind: v as "event" | "task" | "commitment" })
                    }
                    className="w-full bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-2 text-xs text-[#ececec]"
                  >
                    <SelectOption value="event">Event</SelectOption>
                    <SelectOption value="task">Task</SelectOption>
                    <SelectOption value="commitment">Commitment</SelectOption>
                  </Select>
                </View>

                {draft.id && (
                  <View>
                    <View className="block text-[11px] text-[#8e8e8e] mb-1">Status</View>
                    <Select
                      value={draft.status}
                      onValueChange={(v: string) => setDraft({ ...draft, status: v })}
                      className="w-full bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-2 text-xs text-[#ececec]"
                    >
                      <SelectOption value="open">Open</SelectOption>
                      <SelectOption value="in_progress">In Progress</SelectOption>
                      <SelectOption value="completed">Completed</SelectOption>
                      <SelectOption value="renegotiated">Renegotiated</SelectOption>
                    </Select>
                  </View>
                )}

                <View className="flex items-center gap-2 text-xs text-[#ececec] pt-5 cursor-pointer">
                  <Checkbox
                    checked={draft.is_important}
                    onChange={(v: boolean) => setDraft({ ...draft, is_important: v })}
                    className="rounded border-white/20 bg-[#303030]"
                  />
                  Important
                </View>
              </View>

              <View className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <View>
                  <View className="block text-[11px] text-[#8e8e8e] mb-1">Scheduled Start</View>
                  <DateTimeInput kind="datetime-local"
                    value={draft.scheduled_start}
                    onChangeValue={(v: string) => setDraft({ ...draft, scheduled_start: v })}
                    className="w-full bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-xs text-[#ececec]"
                  />
                </View>
                <View>
                  <View className="block text-[11px] text-[#8e8e8e] mb-1">Scheduled End</View>
                  <DateTimeInput kind="datetime-local"
                    value={draft.scheduled_end}
                    onChangeValue={(v: string) => setDraft({ ...draft, scheduled_end: v })}
                    className="w-full bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-xs text-[#ececec]"
                  />
                </View>
              </View>

              <View className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <View>
                  <View className="block text-[11px] text-[#8e8e8e] mb-1">Due Deadline (optional)</View>
                  <DateTimeInput kind="datetime-local"
                    value={draft.due_at}
                    onChangeValue={(v: string) => setDraft({ ...draft, due_at: v })}
                    className="w-full bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-xs text-[#ececec]"
                  />
                </View>
                <View>
                  <View className="block text-[11px] text-[#8e8e8e] mb-1">With / Counterparty</View>
                  <TextInput
                    value={draft.counterparty}
                    onChangeText={(v: string) => setDraft({ ...draft, counterparty: v })}
                    placeholder="Person or organization..."
                    className="w-full bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-xs text-[#ececec] placeholder:text-[#8e8e8e]"
                  />
                </View>
              </View>

              <View>
                <View className="block text-[11px] text-[#8e8e8e] mb-1">Notes / Description</View>
                <TextInput multiline
                  rows={2}
                  value={draft.description}
                  onChangeText={(v: string) => setDraft({ ...draft, description: v })}
                  placeholder="Optional context or agenda..."
                  className="w-full bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-2 text-xs text-[#ececec] placeholder:text-[#8e8e8e]"
                />
              </View>

              <View className="space-y-1.5">
                <View className="block text-[11px] text-[#8e8e8e]">Subtasks / Steps</View>
                {draft.subtasks.map((st, idx) => (
                  <View key={`draft-sub-${idx}`} className="flex items-center justify-between gap-2 bg-[#2a2b2e] rounded-md px-2.5 py-1.5">
                    <View className="flex items-center gap-2 text-xs text-[#ececec] cursor-pointer flex-1 min-w-0">
                      <Checkbox
                        checked={st.done}
                        onChange={() =>
                          setDraft({
                            ...draft,
                            subtasks: draft.subtasks.map((item, i) =>
                              i === idx ? { ...item, done: !item.done } : item
                            ),
                          })
                        }
                        className="rounded border-white/20 bg-[#202123]"
                      />
                      <Text className={`truncate ${st.done ? "line-through text-[#8e8e8e]" : ""}`}>
                        {st.title}
                      </Text>
                    </View>
                    <Pressable
                      onPress={() =>
                        setDraft({
                          ...draft,
                          subtasks: draft.subtasks.filter((_, i) => i !== idx),
                        })
                      }
                      className="text-[#8e8e8e] hover:text-rose-300"
                    >
                      <X className="w-3.5 h-3.5" />
                    </Pressable>
                  </View>
                ))}
                <View className="flex gap-2">
                  <TextInput
                    value={newSubtaskText}
                    onChangeText={(v: string) => setNewSubtaskText(v)}
                    onSubmitEditing={addDraftSubtask}
                    placeholder="Add step..."
                    className="flex-1 bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-xs text-[#ececec] placeholder:text-[#8e8e8e]"
                  />
                  <Pressable
                    onPress={addDraftSubtask}
                    className="px-2.5 py-1.5 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-xs text-[#ececec]"
                  >
                    Add
                  </Pressable>
                </View>
              </View>

              <View className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-white/[0.08]">
                <View className="flex items-center gap-2">
                  {draft.id && (
                    <>
                      <Pressable
                        disabled={saving}
                        onPress={() =>
                          handleQuickStatus(draft.status === "completed" ? "open" : "completed")
                        }
                        className="px-2.5 py-1.5 rounded-lg bg-emerald-600/20 hover:bg-emerald-600/30 border border-emerald-500/30 text-xs text-emerald-300 flex items-center gap-1"
                      >
                        <CheckCircle2 className="w-3.5 h-3.5" />
                        {draft.status === "completed" ? "Reopen" : "Complete"}
                      </Pressable>
                      <Pressable
                        disabled={saving}
                        onPress={() => handleQuickStatus("cancelled")}
                        className="px-2.5 py-1.5 rounded-lg bg-rose-600/15 hover:bg-rose-600/25 border border-rose-500/30 text-xs text-rose-300 flex items-center gap-1"
                      >
                        <Trash2 className="w-3.5 h-3.5" /> Cancel Item
                      </Pressable>
                    </>
                  )}
                </View>
                <View className="flex items-center gap-2 ml-auto">
                  <Pressable
                    disabled={saving}
                    onPress={() => setDraft(null)}
                    className="px-3 py-1.5 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] text-xs text-[#ececec]"
                  >
                    Close
                  </Pressable>
                  <Pressable
                     onPress={() => void handleSaveDraft()}
                    disabled={saving || !draft.title.trim()}
                    className="px-4 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] disabled:opacity-40 text-xs font-medium"
                  >
                    {saving ? "Saving..." : draft.id ? "Save Changes" : "Create"}
                  </Pressable>
                </View>
              </View>
            </View>
           </ScrollView>
          </Pressable>
        </Pressable>
        </Modal>
      )}

      {activeReminder && (
        <Modal visible transparent animationType="fade" onRequestClose={() => { if (!saving) setActiveReminder(null); }}>
        <Pressable
          className="flex-1 bg-black/65 items-center justify-center p-4"
          onPress={() => { if (!saving) setActiveReminder(null); }}
        >
          <Pressable
            className="w-full max-w-sm rounded-2xl bg-[#242528] border border-white/[0.12] shadow-2xl overflow-hidden"
          >
            <View className="px-5 py-3.5 border-b border-white/[0.08] flex items-center justify-between">
              <Text className="text-sm font-semibold text-[#ececec]">Reminder Details</Text>
              <Pressable
                onPress={() => { if (!saving) setActiveReminder(null); }}
                className="text-[#b4b4b4] hover:text-white p-1"
              >
                <X className="w-4 h-4" />
              </Pressable>
            </View>
            <View className="p-5 space-y-3">
              <View className="text-sm font-medium text-[#ececec]">{activeReminder.title}</View>
              {activeReminder.message && activeReminder.message !== activeReminder.title && (
                <Text className="text-xs text-[#b4b4b4]">{activeReminder.message}</Text>
              )}
              <View className="text-xs text-violet-300 flex items-center gap-1.5">
                <Clock className="w-3.5 h-3.5" />
                {new Date(activeReminder.remind_at).toLocaleString()}
              </View>
              <View className="flex flex-wrap items-center gap-2 pt-2 border-t border-white/[0.08]">
                <Pressable
                  disabled={saving}
                  onPress={async () => {
                    setSaving(true);
                    try {
                      await apiFetch(`/api/v1/reminders/${activeReminder.id}/snooze`, {
                        method: "POST",
                        body: JSON.stringify({ minutes: 15 }),
                      });
                      setActiveReminder(null);
                      await loadCalendarData();
                      onDataChanged?.();
                    } finally {
                      setSaving(false);
                    }
                  }}
                  className="px-3 py-1.5 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-xs text-[#ececec]"
                >
                  Snooze +15m
                </Pressable>
                <Pressable
                  disabled={saving}
                  onPress={async () => {
                    setSaving(true);
                    try {
                      await apiFetch(`/api/v1/reminders/${activeReminder.id}/snooze`, {
                        method: "POST",
                        body: JSON.stringify({ minutes: 60 }),
                      });
                      setActiveReminder(null);
                      await loadCalendarData();
                      onDataChanged?.();
                    } finally {
                      setSaving(false);
                    }
                  }}
                  className="px-3 py-1.5 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-xs text-[#ececec]"
                >
                  Snooze +1h
                </Pressable>
                <Pressable
                  disabled={saving}
                  onPress={async () => {
                    setSaving(true);
                    try {
                      await apiFetch(`/api/v1/reminders/${activeReminder.id}/dismiss`, {
                        method: "POST",
                      });
                      setActiveReminder(null);
                      await loadCalendarData();
                      onDataChanged?.();
                    } finally {
                      setSaving(false);
                    }
                  }}
                  className="px-3 py-1.5 rounded-lg bg-emerald-600/20 hover:bg-emerald-600/30 border border-emerald-500/30 text-xs text-emerald-300"
                >
                  Dismiss
                </Pressable>
                <Pressable
                  disabled={saving}
                  onPress={async () => {
                    setSaving(true);
                    try {
                      await apiFetch(`/api/v1/reminders/${activeReminder.id}`, {
                        method: "DELETE",
                      });
                      setActiveReminder(null);
                      await loadCalendarData();
                      onDataChanged?.();
                    } finally {
                      setSaving(false);
                    }
                  }}
                  className="px-3 py-1.5 rounded-lg bg-rose-600/15 hover:bg-rose-600/25 border border-rose-500/30 text-xs text-rose-300 ml-auto"
                >
                  Cancel
                </Pressable>
              </View>
            </View>
          </Pressable>
        </Pressable>
        </Modal>
      )}
    </View>
  );
}
