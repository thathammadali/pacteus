"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Bell, Check, Clock, Plus, RotateCcw, Trash2 } from "lucide-react";
import { apiFetch, getCached } from "@/lib/api";
import type { ReminderItem } from "./types";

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
  const [title, setTitle] = useState("");
  const [remindAtLocal, setRemindAtLocal] = useState(defaultLocalReminderInput);
  const [urgency, setUrgency] = useState<"low" | "medium" | "high">("medium");
  const [message, setMessage] = useState("");
  const [saving, setSaving] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadReminders = useCallback(async () => {
    try {
      const data = await apiFetch<ReminderItem[]>("/api/v1/reminders");
      setItems(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load reminders");
    }
  }, []);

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

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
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
        }),
      });
      setTitle("");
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
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold text-[#ececec] flex items-center gap-2">
            <Bell className="w-5 h-5 text-violet-400" />
            Reminders
          </h1>
          <p className="text-xs text-[#b4b4b4] mt-1">
            Time-triggered reminders fire a proactive Pacteus check-in and desktop alert when due — without cluttering your task backlog.
          </p>
        </div>
      </div>

      {error && (
        <div className="px-3 py-2 rounded-lg bg-rose-950/60 border border-rose-500/30 text-xs text-rose-200">
          {error}
        </div>
      )}

      <form
        onSubmit={handleCreate}
        className="rounded-xl bg-[#2a2a2a] border border-white/[0.08] p-4 space-y-3"
      >
        <div className="text-xs font-medium text-[#ececec] flex items-center gap-1.5">
          <Plus className="w-3.5 h-3.5 text-violet-400" /> Schedule a Reminder
        </div>
        <div className="grid grid-cols-1 md:grid-cols-12 gap-2.5">
          <input
            type="text"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="e.g., Wrap up chess and get back to focus"
            className="md:col-span-5 bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2 text-xs text-[#ececec] placeholder:text-[#8e8e8e] focus:outline-none focus:border-violet-400/60"
            required
          />
          <input
            type="datetime-local"
            value={remindAtLocal}
            onChange={(e) => setRemindAtLocal(e.target.value)}
            className="md:col-span-4 bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2 text-xs text-[#ececec] focus:outline-none focus:border-violet-400/60"
            required
          />
          <select
            value={urgency}
            onChange={(e) => setUrgency(e.target.value as "low" | "medium" | "high")}
            className="md:col-span-3 bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2 text-xs text-[#ececec] focus:outline-none focus:border-violet-400/60"
          >
            <option value="low">Low urgency</option>
            <option value="medium">Medium urgency</option>
            <option value="high">High (critical ping)</option>
          </select>
        </div>
        <div className="flex flex-col sm:flex-row gap-2.5">
          <input
            type="text"
            value={message}
            onChange={(e) => setMessage(e.target.value)}
            placeholder="Optional check-in note for Pacteus..."
            className="flex-1 bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2 text-xs text-[#ececec] placeholder:text-[#8e8e8e] focus:outline-none focus:border-violet-400/60"
          />
          <button
            type="submit"
            disabled={saving || !title.trim()}
            className="px-4 py-2 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] disabled:opacity-40 text-xs font-medium transition-colors shrink-0"
          >
            {saving ? "Scheduling..." : "Set Reminder"}
          </button>
        </div>
      </form>

      <section className="space-y-2.5">
        <div className="flex items-center justify-between">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-[#b4b4b4]">
            Scheduled ({scheduled.length})
          </h2>
        </div>
        {scheduled.length === 0 ? (
          <div className="rounded-xl bg-[#2a2a2a]/60 border border-white/[0.06] p-6 text-center text-xs text-[#8e8e8e]">
            No upcoming reminders scheduled. Ask Pacteus in chat (e.g. &ldquo;Remind me at 21:00 to stop playing chess&rdquo;) or add one above.
          </div>
        ) : (
          <div className="space-y-2">
            {scheduled.map((r) => {
              const dt = new Date(r.remind_at);
              const isBusy = busyId === r.id;
              return (
                <div
                  key={r.id}
                  className="rounded-xl bg-[#2a2a2a] border border-white/[0.08] px-4 py-3 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-sm font-medium text-[#ececec] break-words">{r.title}</span>
                      <span className={`px-2 py-0.5 rounded-full border text-[10px] font-medium ${urgencyBadgeClass(r.urgency)}`}>
                        {r.urgency}
                      </span>
                    </div>
                    {r.message && r.message !== r.title && (
                      <p className="text-xs text-[#b4b4b4] break-words">{r.message}</p>
                    )}
                    <div className="flex items-center gap-2 text-[11px] text-[#8e8e8e]">
                      <Clock className="w-3 h-3 text-violet-400" />
                      <span>
                        {Number.isNaN(dt.getTime())
                          ? r.remind_at
                          : dt.toLocaleString(undefined, {
                              weekday: "short",
                              month: "short",
                              day: "numeric",
                              hour: "2-digit",
                              minute: "2-digit",
                            })}
                      </span>
                      <span className="text-violet-300 font-medium">· {formatCountdown(r.remind_at)}</span>
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() =>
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
                    </button>
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() =>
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
                    </button>
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() =>
                        runAction(r.id, () =>
                          apiFetch(`/api/v1/reminders/${r.id}`, { method: "DELETE" })
                        )
                      }
                      className="px-2.5 py-1.5 rounded-lg bg-rose-600/15 hover:bg-rose-600/25 border border-rose-500/30 text-[11px] text-rose-300 flex items-center gap-1 disabled:opacity-40"
                    >
                      <Trash2 className="w-3 h-3" /> Cancel
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      {history.length > 0 && (
        <section className="space-y-2.5">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-[#b4b4b4]">
            Triggered &amp; Past ({history.length})
          </h2>
          <div className="space-y-2">
            {history.map((r) => {
              const dt = new Date(r.remind_at);
              const isBusy = busyId === r.id;
              return (
                <div
                  key={r.id}
                  className="rounded-xl bg-[#2a2a2a]/60 border border-white/[0.06] px-4 py-2.5 flex flex-col sm:flex-row sm:items-center justify-between gap-2.5"
                >
                  <div className="min-w-0 space-y-0.5">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-xs font-medium text-[#ececec]/85 break-words">{r.title}</span>
                      <span className={`px-2 py-0.5 rounded-full border text-[10px] ${statusBadgeClass(r.status)}`}>
                        {r.status}
                      </span>
                    </div>
                    <div className="text-[11px] text-[#8e8e8e]">
                      {Number.isNaN(dt.getTime())
                        ? r.remind_at
                        : dt.toLocaleString(undefined, {
                            month: "short",
                            day: "numeric",
                            hour: "2-digit",
                            minute: "2-digit",
                          })}
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    {r.status === "triggered" && (
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() =>
                          runAction(r.id, () =>
                            apiFetch(`/api/v1/reminders/${r.id}/dismiss`, { method: "POST" })
                          )
                        }
                        className="px-2.5 py-1 rounded-lg bg-emerald-600/20 hover:bg-emerald-600/30 border border-emerald-500/30 text-[11px] text-emerald-300 flex items-center gap-1 disabled:opacity-40"
                      >
                        <Check className="w-3 h-3" /> Dismiss
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() =>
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
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}
    </div>
  );
}
