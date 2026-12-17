"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import FullCalendar from "@fullcalendar/react";
import type {
  CalendarRef,
  DateSelectInfo,
  DatesSetInfo,
  EventClickInfo,
  EventDropInfo,
  EventInput,
  EventResizeDoneInfo,
} from "@fullcalendar/react";
import dayGridPlugin from "@fullcalendar/react/daygrid";
import timeGridPlugin from "@fullcalendar/react/timegrid";
import listPlugin from "@fullcalendar/react/list";
import interactionPlugin from "@fullcalendar/react/interaction";
import monarchTheme from "@fullcalendar/react/themes/monarch";
import "@fullcalendar/react/skeleton.css";
import "@fullcalendar/react/themes/monarch/theme.css";
import "@fullcalendar/react/themes/monarch/palettes/blue.css";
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
} from "lucide-react";
import { apiFetch, getCached } from "@/lib/api";
import type { ReminderItem, SubtaskItem, TaskItem } from "./types";

type CalendarViewType = "dayGridMonth" | "timeGridWeek" | "timeGridDay" | "listWeek";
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

function taskToEventInput(item: TaskItem): EventInput | null {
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
    start: startDate.toISOString(),
    end: endDate.toISOString(),
    allDay: false,
    backgroundColor: colors.bg,
    borderColor: colors.border,
    textColor: colors.text,
    classNames: item.status === "completed" ? ["fc-event-done"] : [],
    extendedProps: {
      task: item,
      isDeadlineOnly,
    },
  };
}

function reminderToEventInput(rem: ReminderItem): EventInput | null {
  const startDate = new Date(rem.remind_at);
  if (Number.isNaN(startDate.getTime())) return null;
  const endDate = new Date(startDate.getTime() + 15 * 60000);
  return {
    id: `rem:${rem.id}`,
    title: `🔔 ${rem.title}`,
    start: startDate.toISOString(),
    end: endDate.toISOString(),
    allDay: false,
    durationEditable: false,
    backgroundColor: "#6d28d9",
    borderColor: "#a78bfa",
    textColor: "#f5f3ff",
    extendedProps: {
      reminder: rem,
    },
  };
}

export function CalendarView({ refreshTick = 0, onDataChanged }: { refreshTick?: number; onDataChanged?: () => void }) {
  const calendarRef = useRef<CalendarRef | null>(null);
  const [items, setItems] = useState<TaskItem[]>(() => getCached<TaskItem[]>("/api/v1/calendar") || []);
  const [reminders, setReminders] = useState<ReminderItem[]>(
    () => getCached<ReminderItem[]>("/api/v1/reminders?status=scheduled") || []
  );
  const [openTasks, setOpenTasks] = useState<TaskItem[]>(() => getCached<TaskItem[]>("/api/v1/tasks?status=open") || []);
  const [activeView, setActiveView] = useState<CalendarViewType>("timeGridWeek");
  const [viewTitle, setViewTitle] = useState<string>("");
  const [kindFilter, setKindFilter] = useState<KindFilter>("all");
  const [rangeBounds, setRangeBounds] = useState<{ start: string; end: string } | null>(null);
  const [showUnscheduled, setShowUnscheduled] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [newSubtaskText, setNewSubtaskText] = useState("");
  const [draft, setDraft] = useState<EditorDraft | null>(null);
  const [activeReminder, setActiveReminder] = useState<ReminderItem | null>(null);

  const loadCalendarData = useCallback(async (bounds?: { start: string; end: string } | null) => {
    try {
      const b = bounds ?? rangeBounds;
      const query = b ? `?start=${encodeURIComponent(b.start)}&end=${encodeURIComponent(b.end)}` : "";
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
    const taskEvents = filteredItems.map(taskToEventInput).filter((ev): ev is EventInput => ev !== null);
    if (kindFilter !== "all" && kindFilter !== "reminder") {
      return taskEvents;
    }
    const remEvents = reminders.map(reminderToEventInput).filter((ev): ev is EventInput => ev !== null);
    return [...taskEvents, ...remEvents];
  }, [filteredItems, reminders, kindFilter]);

  function handleDatesSet(info: DatesSetInfo) {
    setViewTitle(info.view.title);
    const paddedStart = new Date(info.start.getTime() - 7 * 86400000).toISOString();
    const paddedEnd = new Date(info.end.getTime() + 7 * 86400000).toISOString();
    const nextBounds = { start: paddedStart, end: paddedEnd };
    setRangeBounds((prev) => {
      if (prev && prev.start === nextBounds.start && prev.end === nextBounds.end) return prev;
      return nextBounds;
    });
    if (info.view.type === "dayGridMonth" || info.view.type === "timeGridWeek" || info.view.type === "timeGridDay" || info.view.type === "listWeek") {
      setActiveView(info.view.type);
    }
  }

  function changeView(nextView: CalendarViewType) {
    setActiveView(nextView);
    calendarRef.current?.getApi().changeView(nextView);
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

  function handleSelect(info: DateSelectInfo) {
    calendarRef.current?.getApi().unselect();
    openNewModal(info.start, info.end, info.allDay);
  }

  function handleEventClick(info: EventClickInfo) {
    const rem = info.event.extendedProps?.reminder as ReminderItem | undefined;
    if (rem) {
      setActiveReminder(rem);
      return;
    }
    const task = info.event.extendedProps?.task as TaskItem | undefined;
    if (task) {
      openTaskModal(task);
    }
  }

  async function handleEventDrop(info: EventDropInfo) {
    const rem = info.event.extendedProps?.reminder as ReminderItem | undefined;
    if (rem) {
      const newStart = info.event.start;
      if (!newStart) {
        info.revert();
        return;
      }
      try {
        setError(null);
        await apiFetch(`/api/v1/reminders/${rem.id}`, {
          method: "PATCH",
          body: JSON.stringify({ remind_at: newStart.toISOString() }),
        });
        await loadCalendarData();
        onDataChanged?.();
      } catch (err) {
        info.revert();
        setError(err instanceof Error ? err.message : "Could not reschedule reminder");
      }
      return;
    }
    const task = info.event.extendedProps?.task as TaskItem | undefined;
    const newStart = info.event.start;
    if (!task || !newStart) {
      info.revert();
      return;
    }
    const isDeadlineOnly = Boolean(info.event.extendedProps?.isDeadlineOnly);
    const newEnd =
      info.event.end ||
      new Date(newStart.getTime() + (task.estimated_minutes || (isDeadlineOnly ? 30 : 60)) * 60000);
    const payload = isDeadlineOnly
      ? { due_at: newStart.toISOString() }
      : {
          scheduled_start: newStart.toISOString(),
          scheduled_end: newEnd.toISOString(),
          estimated_minutes: Math.max(5, Math.round((newEnd.getTime() - newStart.getTime()) / 60000)),
        };

    try {
      setError(null);
      await apiFetch(`/api/v1/tasks/${task.id}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      });
      await loadCalendarData();
      onDataChanged?.();
    } catch (err) {
      info.revert();
      setError(err instanceof Error ? err.message : "Could not reschedule item");
    }
  }

  async function handleEventResize(info: EventResizeDoneInfo) {
    const task = info.event.extendedProps?.task as TaskItem | undefined;
    const newStart = info.event.start;
    const newEnd = info.event.end;
    if (!task || !newStart || !newEnd) {
      info.revert();
      return;
    }
    const minutes = Math.max(5, Math.round((newEnd.getTime() - newStart.getTime()) / 60000));
    try {
      setError(null);
      await apiFetch(`/api/v1/tasks/${task.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          scheduled_start: newStart.toISOString(),
          scheduled_end: newEnd.toISOString(),
          estimated_minutes: minutes,
        }),
      });
      await loadCalendarData();
      onDataChanged?.();
    } catch (err) {
      info.revert();
      setError(err instanceof Error ? err.message : "Could not resize event duration");
    }
  }

  async function handleSaveDraft(e: React.FormEvent) {
    e.preventDefault();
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
    <div className="flex flex-col h-full min-h-0 gap-3">
      {/* Header Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.08] pb-3 shrink-0">
        <div className="flex flex-wrap items-center gap-3">
          <div className="flex items-center gap-2">
            <CalIcon className="w-5 h-5 text-[#ececec]" />
            <h2 className="text-base font-semibold text-[#ececec]">Calendar</h2>
          </div>

          <div className="flex items-center gap-1 bg-[#202123] border border-white/[0.08] rounded-lg p-0.5">
            <button
              type="button"
              onClick={() => calendarRef.current?.getApi().prev()}
              title="Previous"
              className="p-1.5 rounded-md text-[#b4b4b4] hover:text-white hover:bg-white/[0.06]"
            >
              <ChevronLeft className="w-4 h-4" />
            </button>
            <button
              type="button"
              onClick={() => calendarRef.current?.getApi().today()}
              className="px-2.5 py-1 rounded-md text-xs font-medium text-[#ececec] hover:bg-white/[0.06]"
            >
              Today
            </button>
            <button
              type="button"
              onClick={() => calendarRef.current?.getApi().next()}
              title="Next"
              className="p-1.5 rounded-md text-[#b4b4b4] hover:text-white hover:bg-white/[0.06]"
            >
              <ChevronRight className="w-4 h-4" />
            </button>
          </div>

          <span className="text-sm font-semibold text-[#ececec] min-w-[140px]">{viewTitle}</span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* Kind filters */}
          <div className="hidden lg:flex items-center bg-[#202123] border border-white/[0.08] rounded-lg p-0.5 text-xs">
            {KIND_FILTERS.map((kf) => (
              <button
                key={kf.id}
                type="button"
                onClick={() => setKindFilter(kf.id)}
                className={`px-2.5 py-1 rounded-md transition-colors ${
                  kindFilter === kf.id
                    ? "bg-[#303030] text-[#ececec] font-medium"
                    : "text-[#8e8e8e] hover:text-[#ececec]"
                }`}
              >
                {kf.label}
              </button>
            ))}
          </div>

          {/* View Switcher */}
          <div className="flex items-center bg-[#202123] border border-white/[0.08] rounded-lg p-0.5 text-xs">
            {VIEW_OPTIONS.map((v) => (
              <button
                key={v.id}
                type="button"
                onClick={() => changeView(v.id)}
                className={`px-2.5 py-1 rounded-md transition-colors ${
                  activeView === v.id
                    ? "bg-[#ececec] text-[#202123] font-medium"
                    : "text-[#b4b4b4] hover:text-white"
                }`}
              >
                {v.label}
              </button>
            ))}
          </div>

          <button
            type="button"
            onClick={() => setShowUnscheduled((s) => !s)}
            className={`px-2.5 py-1.5 rounded-lg border text-xs transition-colors ${
              showUnscheduled
                ? "bg-[#303030] border-white/[0.14] text-[#ececec]"
                : "bg-[#202123] border-white/[0.08] text-[#b4b4b4] hover:text-white"
            }`}
          >
            Unscheduled ({unscheduledItems.length})
          </button>

          <button
            type="button"
            onClick={() => openNewModal()}
            className="px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] text-xs font-medium flex items-center gap-1.5"
          >
            <Plus className="w-3.5 h-3.5" /> New Event
          </button>
        </div>
      </div>

      {/* Legend & Error */}
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[#8e8e8e] shrink-0">
        <div className="flex flex-wrap items-center gap-3">
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2.5 rounded-sm bg-sky-600 border border-sky-400" /> Event
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2.5 rounded-sm bg-amber-700 border border-amber-400" /> Commitment
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2.5 rounded-sm bg-rose-700 border border-rose-400" /> Important Task
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2.5 rounded-sm bg-emerald-700 border border-emerald-400" /> Task
          </span>
          <span className="hidden sm:inline text-[#6b7280]">· Drag to move · Drag bottom edge to resize · Click or drag slot to add</span>
        </div>
      </div>

      {error && (
        <div className="flex items-center justify-between gap-2 text-xs text-rose-300 bg-rose-950/40 border border-rose-500/30 rounded-lg px-3 py-2 shrink-0">
          <span className="flex items-center gap-2">
            <AlertCircle className="w-4 h-4 shrink-0" />
            <span>{error}</span>
          </span>
          <button type="button" onClick={() => setError(null)} className="text-rose-200 hover:text-white">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Main Split: FullCalendar + Optional Unscheduled Drawer */}
      <div className="flex-1 min-h-0 flex gap-3">
        <div className="pos-calendar flex-1 min-w-0 min-h-0 bg-[#202123] border border-white/[0.08] rounded-xl p-3 overflow-hidden">
          <FullCalendar
            ref={calendarRef}
            plugins={[monarchTheme, dayGridPlugin, timeGridPlugin, listPlugin, interactionPlugin]}
            colorScheme="dark"
            initialView="timeGridWeek"
            headerToolbar={false}
            height="100%"
            expandRows={true}
            editable={true}
            selectable={true}
            selectMirror={true}
            nowIndicator={true}
            dayMaxEvents={3}
            scrollTime="08:00:00"
            slotDuration="00:30:00"
            eventTimeFormat={{ hour: "2-digit", minute: "2-digit", meridiem: "short" }}
            events={calendarEvents}
            datesSet={handleDatesSet}
            select={handleSelect}
            eventClick={handleEventClick}
            eventDrop={handleEventDrop}
            eventResize={handleEventResize}
          />
        </div>

        {showUnscheduled && (
          <aside className="w-64 shrink-0 hidden lg:flex flex-col bg-[#202123] border border-white/[0.08] rounded-xl p-3 min-h-0">
            <div className="flex items-center justify-between mb-2 pb-2 border-b border-white/[0.07]">
              <span className="text-xs font-semibold uppercase tracking-wider text-[#8e8e8e]">
                Unscheduled
              </span>
              <span className="text-[11px] px-1.5 py-0.5 rounded bg-[#303030] text-[#b4b4b4]">
                {unscheduledItems.length}
              </span>
            </div>
            <div className="flex-1 overflow-y-auto space-y-2 pr-0.5">
              {unscheduledItems.length === 0 ? (
                <p className="text-xs text-[#8e8e8e] py-4 text-center">
                  All open tasks and commitments have scheduled times or due dates.
                </p>
              ) : (
                unscheduledItems.map((task) => (
                  <div
                    key={task.id}
                    className="bg-[#303030] border border-white/[0.08] rounded-lg p-2.5 space-y-1.5"
                  >
                    <div className="text-xs font-medium text-[#ececec] leading-snug">{task.title}</div>
                    <div className="flex items-center justify-between text-[10.5px] text-[#8e8e8e]">
                      <span className="uppercase">{task.kind}{task.is_important ? " · Important" : ""}</span>
                      <button
                        type="button"
                        onClick={() => {
                          const start = new Date();
                          start.setMinutes(0, 0, 0);
                          start.setHours(start.getHours() + 1);
                          const end = new Date(start.getTime() + (task.estimated_minutes || 60) * 60000);
                          openTaskModal(task, { start, end });
                        }}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[#202123] hover:bg-[#3a3a3a] border border-white/[0.1] text-[#ececec]"
                      >
                        <Clock className="w-3 h-3" /> Schedule
                      </button>
                    </div>
                  </div>
                ))
              )}
            </div>
          </aside>
        )}
      </div>

      {/* Create / Edit Modal */}
      {draft && (
        <div
          className="fixed inset-0 z-50 bg-black/70 flex items-center justify-center p-4"
          onClick={() => !saving && setDraft(null)}
        >
          <div
            className="w-full max-w-lg bg-[#202123] border border-white/[0.12] rounded-2xl p-5 shadow-2xl space-y-4 max-h-[90vh] overflow-y-auto"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold text-[#ececec]">
                {draft.id ? "Edit Calendar Item" : "Schedule New Item"}
              </h3>
              <button
                type="button"
                onClick={() => setDraft(null)}
                className="p-1 rounded-md text-[#8e8e8e] hover:text-white hover:bg-white/[0.06]"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <form onSubmit={handleSaveDraft} className="space-y-3">
              <div>
                <label className="block text-[11px] text-[#8e8e8e] mb-1">Title</label>
                <input
                  required
                  autoFocus
                  value={draft.title}
                  onChange={(e) => setDraft({ ...draft, title: e.target.value })}
                  placeholder="Event, focused block, or commitment..."
                  className="w-full bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-2 text-sm text-[#ececec] placeholder:text-[#8e8e8e]"
                />
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5">
                <div>
                  <label className="block text-[11px] text-[#8e8e8e] mb-1">Kind</label>
                  <select
                    value={draft.kind}
                    onChange={(e) =>
                      setDraft({ ...draft, kind: e.target.value as "event" | "task" | "commitment" })
                    }
                    className="w-full bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-2 text-xs text-[#ececec]"
                  >
                    <option value="event">Event</option>
                    <option value="task">Task</option>
                    <option value="commitment">Commitment</option>
                  </select>
                </div>

                {draft.id && (
                  <div>
                    <label className="block text-[11px] text-[#8e8e8e] mb-1">Status</label>
                    <select
                      value={draft.status}
                      onChange={(e) => setDraft({ ...draft, status: e.target.value })}
                      className="w-full bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-2 text-xs text-[#ececec]"
                    >
                      <option value="open">Open</option>
                      <option value="in_progress">In Progress</option>
                      <option value="completed">Completed</option>
                      <option value="renegotiated">Renegotiated</option>
                    </select>
                  </div>
                )}

                <label className="flex items-center gap-2 text-xs text-[#ececec] pt-5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={draft.is_important}
                    onChange={(e) => setDraft({ ...draft, is_important: e.target.checked })}
                    className="rounded border-white/20 bg-[#303030]"
                  />
                  Important
                </label>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <div>
                  <label className="block text-[11px] text-[#8e8e8e] mb-1">Scheduled Start</label>
                  <input
                    type="datetime-local"
                    value={draft.scheduled_start}
                    onChange={(e) => setDraft({ ...draft, scheduled_start: e.target.value })}
                    className="w-full bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-xs text-[#ececec]"
                  />
                </div>
                <div>
                  <label className="block text-[11px] text-[#8e8e8e] mb-1">Scheduled End</label>
                  <input
                    type="datetime-local"
                    value={draft.scheduled_end}
                    onChange={(e) => setDraft({ ...draft, scheduled_end: e.target.value })}
                    className="w-full bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-xs text-[#ececec]"
                  />
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <div>
                  <label className="block text-[11px] text-[#8e8e8e] mb-1">Due Deadline (optional)</label>
                  <input
                    type="datetime-local"
                    value={draft.due_at}
                    onChange={(e) => setDraft({ ...draft, due_at: e.target.value })}
                    className="w-full bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-xs text-[#ececec]"
                  />
                </div>
                <div>
                  <label className="block text-[11px] text-[#8e8e8e] mb-1">With / Counterparty</label>
                  <input
                    value={draft.counterparty}
                    onChange={(e) => setDraft({ ...draft, counterparty: e.target.value })}
                    placeholder="Person or organization..."
                    className="w-full bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-xs text-[#ececec] placeholder:text-[#8e8e8e]"
                  />
                </div>
              </div>

              <div>
                <label className="block text-[11px] text-[#8e8e8e] mb-1">Notes / Description</label>
                <textarea
                  rows={2}
                  value={draft.description}
                  onChange={(e) => setDraft({ ...draft, description: e.target.value })}
                  placeholder="Optional context or agenda..."
                  className="w-full bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-2 text-xs text-[#ececec] placeholder:text-[#8e8e8e]"
                />
              </div>

              <div className="space-y-1.5">
                <label className="block text-[11px] text-[#8e8e8e]">Subtasks / Steps</label>
                {draft.subtasks.map((st, idx) => (
                  <div key={`draft-sub-${idx}`} className="flex items-center justify-between gap-2 bg-[#2a2b2e] rounded-md px-2.5 py-1.5">
                    <label className="flex items-center gap-2 text-xs text-[#ececec] cursor-pointer flex-1 min-w-0">
                      <input
                        type="checkbox"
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
                      <span className={`truncate ${st.done ? "line-through text-[#8e8e8e]" : ""}`}>
                        {st.title}
                      </span>
                    </label>
                    <button
                      type="button"
                      onClick={() =>
                        setDraft({
                          ...draft,
                          subtasks: draft.subtasks.filter((_, i) => i !== idx),
                        })
                      }
                      className="text-[#8e8e8e] hover:text-rose-300"
                    >
                      <X className="w-3.5 h-3.5" />
                    </button>
                  </div>
                ))}
                <div className="flex gap-2">
                  <input
                    value={newSubtaskText}
                    onChange={(e) => setNewSubtaskText(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        addDraftSubtask();
                      }
                    }}
                    placeholder="Add step..."
                    className="flex-1 bg-[#303030] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-xs text-[#ececec] placeholder:text-[#8e8e8e]"
                  />
                  <button
                    type="button"
                    onClick={addDraftSubtask}
                    className="px-2.5 py-1.5 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-xs text-[#ececec]"
                  >
                    Add
                  </button>
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-white/[0.08]">
                <div className="flex items-center gap-2">
                  {draft.id && (
                    <>
                      <button
                        type="button"
                        disabled={saving}
                        onClick={() =>
                          handleQuickStatus(draft.status === "completed" ? "open" : "completed")
                        }
                        className="px-2.5 py-1.5 rounded-lg bg-emerald-600/20 hover:bg-emerald-600/30 border border-emerald-500/30 text-xs text-emerald-300 flex items-center gap-1"
                      >
                        <CheckCircle2 className="w-3.5 h-3.5" />
                        {draft.status === "completed" ? "Reopen" : "Complete"}
                      </button>
                      <button
                        type="button"
                        disabled={saving}
                        onClick={() => handleQuickStatus("cancelled")}
                        className="px-2.5 py-1.5 rounded-lg bg-rose-600/15 hover:bg-rose-600/25 border border-rose-500/30 text-xs text-rose-300 flex items-center gap-1"
                      >
                        <Trash2 className="w-3.5 h-3.5" /> Cancel Item
                      </button>
                    </>
                  )}
                </div>
                <div className="flex items-center gap-2 ml-auto">
                  <button
                    type="button"
                    disabled={saving}
                    onClick={() => setDraft(null)}
                    className="px-3 py-1.5 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] text-xs text-[#ececec]"
                  >
                    Close
                  </button>
                  <button
                    type="submit"
                    disabled={saving || !draft.title.trim()}
                    className="px-4 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] disabled:opacity-40 text-xs font-medium"
                  >
                    {saving ? "Saving..." : draft.id ? "Save Changes" : "Create"}
                  </button>
                </div>
              </div>
            </form>
          </div>
        </div>
      )}

      {activeReminder && (
        <div
          className="fixed inset-0 z-50 bg-black/65 backdrop-blur-sm flex items-center justify-center p-4"
          onClick={() => !saving && setActiveReminder(null)}
        >
          <div
            className="w-full max-w-sm rounded-2xl bg-[#242528] border border-white/[0.12] shadow-2xl overflow-hidden"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="px-5 py-3.5 border-b border-white/[0.08] flex items-center justify-between">
              <h3 className="text-sm font-semibold text-[#ececec]">Reminder Details</h3>
              <button
                type="button"
                onClick={() => !saving && setActiveReminder(null)}
                className="text-[#b4b4b4] hover:text-white p-1"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="p-5 space-y-3">
              <div className="text-sm font-medium text-[#ececec]">{activeReminder.title}</div>
              {activeReminder.message && activeReminder.message !== activeReminder.title && (
                <p className="text-xs text-[#b4b4b4]">{activeReminder.message}</p>
              )}
              <div className="text-xs text-violet-300 flex items-center gap-1.5">
                <Clock className="w-3.5 h-3.5" />
                {new Date(activeReminder.remind_at).toLocaleString()}
              </div>
              <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-white/[0.08]">
                <button
                  type="button"
                  disabled={saving}
                  onClick={async () => {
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
                </button>
                <button
                  type="button"
                  disabled={saving}
                  onClick={async () => {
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
                </button>
                <button
                  type="button"
                  disabled={saving}
                  onClick={async () => {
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
                </button>
                <button
                  type="button"
                  disabled={saving}
                  onClick={async () => {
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
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
