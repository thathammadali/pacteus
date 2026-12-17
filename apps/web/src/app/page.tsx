"use client";

import React, { useEffect, useRef, useState } from "react";
import {
  Activity,
  Award,
  Bell,
  BookOpen,
  Calendar,
  Compass,
  Cpu,
  Flag,
  FolderKanban,
  LayoutGrid,
  MessageSquare,
  Minimize2,
  Scale,
  Settings,
  Shield,
  Sparkles,
  Terminal,
  TrendingUp,
  User,
} from "lucide-react";
import { apiFetch, getApiBase } from "@/lib/api";
import { ChatView } from "@/components/ChatView";
import { LogsView } from "@/components/LogsView";
import { CalendarView } from "@/components/CalendarView";
import { MatrixView, OngoingView, OpportunitiesView } from "@/components/MatrixAndCalendarView";
import { CoresView, PersonalityConstitutionView } from "@/components/MeView";
import { GoalsAndFutureView, PastHistoryView } from "@/components/PastAndFutureView";
import { RemindersView } from "@/components/RemindersView";
import { SettingsExportModal } from "@/components/SettingsExportModal";
import type { CompanionStateData, HealthStatus, LiveChatProgress } from "@/components/types";

type NavKey =
  | "me.personality"
  | "me.cores"
  | "present.chat"
  | "present.calendar"
  | "present.reminders"
  | "present.matrix"
  | "present.ongoing"
  | "present.opportunities"
  | "past.activity"
  | "past.moral"
  | "past.decisions"
  | "past.hall"
  | "past.cores"
  | "future.trajectory"
  | "future.predictions"
  | "future.goals"
  | "system.logs";

interface NavGroup {
  section: string;
  items: { key: NavKey; label: string; icon: React.ReactNode }[];
}

const NAV_GROUPS: NavGroup[] = [
  {
    section: "ME",
    items: [
      { key: "me.personality", label: "Personality & Constitution", icon: <User className="w-4 h-4" /> },
      { key: "me.cores", label: "Cores", icon: <Sparkles className="w-4 h-4" /> },
    ],
  },
  {
    section: "PRESENT",
    items: [
      { key: "present.chat", label: "Chat", icon: <MessageSquare className="w-4 h-4" /> },
      { key: "present.calendar", label: "Calendar", icon: <Calendar className="w-4 h-4" /> },
      { key: "present.reminders", label: "Reminders", icon: <Bell className="w-4 h-4" /> },
      { key: "present.matrix", label: "Matrix", icon: <LayoutGrid className="w-4 h-4" /> },
      { key: "present.ongoing", label: "Ongoing", icon: <FolderKanban className="w-4 h-4" /> },
      { key: "present.opportunities", label: "Opportunities", icon: <Compass className="w-4 h-4" /> },
    ],
  },
  {
    section: "PAST",
    items: [
      { key: "past.activity", label: "Activity History", icon: <Activity className="w-4 h-4" /> },
      { key: "past.moral", label: "Moral History", icon: <Scale className="w-4 h-4" /> },
      { key: "past.decisions", label: "Decision Journal", icon: <BookOpen className="w-4 h-4" /> },
      { key: "past.hall", label: "Hall of Fame & Shame", icon: <Award className="w-4 h-4" /> },
      { key: "past.cores", label: "Core History", icon: <Shield className="w-4 h-4" /> },
    ],
  },
  {
    section: "FUTURE",
    items: [
      { key: "future.trajectory", label: "Current Trajectory", icon: <TrendingUp className="w-4 h-4" /> },
      { key: "future.predictions", label: "Predictions", icon: <Cpu className="w-4 h-4" /> },
      { key: "future.goals", label: "Goals & Roadmaps", icon: <Flag className="w-4 h-4" /> },
    ],
  },
];

export default function PersonalOSPage() {
  const [active, setActive] = useState<NavKey>("present.chat");
  const [online, setOnline] = useState<boolean>(false);
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [showDbLogs, setShowDbLogs] = useState<boolean>(false);
  const [inDesktopApp, setInDesktopApp] = useState<boolean>(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [refreshTick, setRefreshTick] = useState(0);
  const [chatRefreshTick, setChatRefreshTick] = useState(0);
  const [interventionNoticeTick, setInterventionNoticeTick] = useState(0);
  const [liveChatProgress, setLiveChatProgress] = useState<LiveChatProgress | null>(null);
  const [companionState, setCompanionState] = useState<CompanionStateData | null>(null);
  const debounceGeneralRef = useRef<number | null>(null);
  const debounceChatRef = useRef<number | null>(null);
  const lastTrayStateRef = useRef<string>("");

  function syncTrayState(stateStr: string | null | undefined) {
    const clean = String(stateStr || "idle").trim().toLowerCase() || "idle";
    if (lastTrayStateRef.current === clean) return;
    const tauriInvoke = (
      window as unknown as {
        __TAURI__?: { core?: { invoke?: (cmd: string, args?: Record<string, unknown>) => Promise<unknown> } };
      }
    ).__TAURI__?.core?.invoke;
    if (tauriInvoke) {
      lastTrayStateRef.current = clean;
      tauriInvoke("set_tray_mascot_state", { state: clean }).catch(() => {});
    }
  }

  async function loadHealth() {
    try {
      const h = await apiFetch<HealthStatus>("/api/v1/health");
      setHealth(h);
      setOnline(h.database === "ok");
    } catch (err) {
      setHealth({
        status: "error",
        database: "Database not working",
        database_error: err instanceof Error ? err.message : String(err),
        database_logs: [],
        cache_mode: "unknown",
        llm_available: false,
        llm_model: "",
        llm_available_models: [],
      });
      setOnline(false);
    }
  }

  async function switchToFloatingChat() {
    const tauriInvoke = (
      window as unknown as {
        __TAURI__?: { core?: { invoke?: (cmd: string) => Promise<unknown> } };
      }
    ).__TAURI__?.core?.invoke;
    if (tauriInvoke) {
      try {
        await tauriInvoke("minimize_to_floating");
      } catch {
        // ignore if invoked outside Tauri window
      }
    }
  }

  useEffect(() => {
    setInDesktopApp(
      Boolean(
        (
          window as unknown as {
            __TAURI__?: { core?: { invoke?: unknown } };
          }
        ).__TAURI__?.core?.invoke
      )
    );
    loadHealth();
    let es: EventSource | null = null;
    let cancelled = false;
    const scheduleRefresh = (includeChat: boolean) => {
      if (debounceGeneralRef.current === null) {
        debounceGeneralRef.current = window.setTimeout(() => {
          debounceGeneralRef.current = null;
          setRefreshTick((t) => t + 1);
        }, 350);
      }
      if (includeChat && debounceChatRef.current === null) {
        debounceChatRef.current = window.setTimeout(() => {
          debounceChatRef.current = null;
          setChatRefreshTick((t) => t + 1);
        }, 350);
      }
    };

    (async () => {
      try {
        const base = await getApiBase();
        if (cancelled) return;
        es = new EventSource(`${base}/api/v1/events/stream`);
        es.addEventListener("domain_event", (evt) => {
          let isChatRelevant = true;
          try {
            const parsed = JSON.parse(evt.data);
            const evType = String(parsed.event_type || "");
            if (evType === "chat.progress") {
              const pdata = parsed.data as LiveChatProgress | undefined;
              const nextProg = pdata && pdata.status !== "done" ? pdata : null;
              setLiveChatProgress(nextProg);
              if (nextProg) {
                syncTrayState("thinking");
              } else {
                syncTrayState(companionState?.mascot_state || "idle");
              }
              return;
            }
            if (evType === "companion.state_updated") {
              const cdata = parsed.data as CompanionStateData;
              setCompanionState(cdata);
              syncTrayState(cdata?.mascot_state || "idle");
              isChatRelevant = false;
            }
            if (evType === "intervention.delivered" || evType === "intervention.updated" || evType === "intervention.resolved") {
              setInterventionNoticeTick((n) => n + 1);
            }
            if (evType === "activity.recorded") {
              isChatRelevant = false;
            }
            if (evType === "reminders.updated") {
              isChatRelevant = false;
            }
          } catch {
            // ignore malformed event payload
          }
          scheduleRefresh(isChatRelevant);
        });
      } catch {
        // ignore if SSE unavailable during initial boot
      }
    })();

    const timer = window.setInterval(() => {
      if (!document.hidden) {
        loadHealth();
      }
    }, 30000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      if (debounceGeneralRef.current !== null) window.clearTimeout(debounceGeneralRef.current);
      if (debounceChatRef.current !== null) window.clearTimeout(debounceChatRef.current);
      es?.close();
    };
  }, []);

  const bump = () => {
    setRefreshTick((t) => t + 1);
    setChatRefreshTick((t) => t + 1);
  };

  return (
    <div className="h-screen w-screen overflow-hidden flex bg-[#212121] text-[#ececec]">
      <aside className="w-56 shrink-0 h-full overflow-y-auto bg-[#202123] border-r border-white/[0.08] flex flex-col justify-between p-3">
        <div className="space-y-4">
          <div className="px-2 pt-1 pb-2 border-b border-white/[0.08] flex items-center justify-between">
            <span className="text-sm font-semibold tracking-tight text-[#ececec]">Pacteus</span>
            <span
              title={health && health.database !== "ok" ? "Database not working" : online ? "Connected" : "Offline"}
              className={`w-2 h-2 rounded-full ${
                health && health.database !== "ok"
                  ? "bg-rose-500"
                  : online
                    ? "bg-emerald-400"
                    : "bg-amber-400"
              }`}
            />
          </div>

          <nav className="space-y-4">
            {NAV_GROUPS.map((grp) => (
              <div key={grp.section} className="space-y-0.5">
                <div className="px-2.5 pb-1 text-[10px] font-semibold tracking-wider text-[#8e8e8e] uppercase">
                  {grp.section}
                </div>
                {grp.items.map((item) => {
                  const isActive = active === item.key;
                  return (
                    <button
                      key={item.key}
                      onClick={() => setActive(item.key)}
                      className={`w-full flex items-center gap-2.5 px-2.5 py-1.5 rounded-lg text-[12px] font-medium transition-colors text-left ${
                        isActive
                          ? "bg-[#303030] text-[#ececec] border border-white/[0.12]"
                          : "text-[#b4b4b4] hover:bg-white/[0.05] hover:text-[#ececec] border border-transparent"
                      }`}
                    >
                      <span className="shrink-0">{item.icon}</span>
                      <span className="truncate">{item.label}</span>
                    </button>
                  );
                })}
              </div>
            ))}
          </nav>
        </div>

        <div className="pt-3 mt-3 border-t border-white/[0.08] space-y-1.5">
          {inDesktopApp && (
            <button
              onClick={switchToFloatingChat}
              className="w-full flex items-center justify-between px-2.5 py-2 rounded-lg bg-[#212121] hover:bg-[#303030] border border-white/[0.08] text-xs text-[#ececec] transition-colors"
              title="Hide Main window and open Floating Chat"
            >
              <span className="flex items-center gap-2">
                <Minimize2 className="w-3.5 h-3.5 text-[#b4b4b4]" /> Floating Chat
              </span>
              <span className="text-[10px] text-[#8e8e8e]">Mini</span>
            </button>
          )}
          <button
            onClick={() => setSettingsOpen(true)}
            className="w-full flex items-center justify-between px-2.5 py-2 rounded-lg bg-[#212121] hover:bg-[#303030] border border-white/[0.08] text-xs text-[#ececec] transition-colors"
          >
            <span className="flex items-center gap-2">
              <Settings className="w-3.5 h-3.5 text-[#b4b4b4]" /> Settings
            </span>
            <span className={`text-[10px] ${online ? "text-emerald-400" : "text-amber-300"}`}>
              {online ? "Ready" : "Offline"}
            </span>
          </button>
          <button
            onClick={() => setActive("system.logs")}
            className={`w-full flex items-center justify-between px-2.5 py-2 rounded-lg border text-xs transition-colors ${
              active === "system.logs"
                ? "bg-[#303030] border-white/[0.14] text-[#ececec]"
                : "bg-[#212121] hover:bg-[#303030] border-white/[0.08] text-[#b4b4b4] hover:text-[#ececec]"
            }`}
          >
            <span className="flex items-center gap-2">
              <Terminal className="w-3.5 h-3.5 text-[#b4b4b4]" /> Logs
            </span>
            <span className="text-[10px] text-[#8e8e8e]">Raw</span>
          </button>
        </div>
      </aside>

      <main className="flex-1 h-full min-w-0 flex flex-col overflow-hidden bg-[#212121]">
        {health && health.database !== "ok" && (
          <div className="shrink-0 bg-rose-950/90 border-b border-rose-500/40 px-4 py-2.5 text-xs text-rose-100">
            <div className="flex items-center justify-between gap-3">
              <div className="min-w-0">
                <span className="font-semibold text-rose-200">Database not working</span>
                {health.database_error ? (
                  <span className="ml-2 text-rose-200/90 break-all">{health.database_error}</span>
                ) : null}
              </div>
              {health.database_logs && health.database_logs.length > 0 && (
                <button
                  onClick={() => setShowDbLogs((v) => !v)}
                  className="shrink-0 px-2.5 py-1 rounded bg-rose-900/80 hover:bg-rose-800 border border-rose-400/30 text-[11px] font-medium"
                >
                  {showDbLogs ? "Hide Logs" : `Logs (${health.database_logs.length})`}
                </button>
              )}
            </div>
            {showDbLogs && health.database_logs && health.database_logs.length > 0 && (
              <pre className="mt-2 max-h-40 overflow-y-auto rounded bg-black/50 p-2 text-[11px] text-rose-200 whitespace-pre-wrap">
                {health.database_logs.join("\n")}
              </pre>
            )}
          </div>
        )}
        <div
          className={
            active === "present.chat"
              ? "flex-1 h-full min-h-0 flex flex-col p-4 md:p-5 overflow-hidden"
              : "hidden"
          }
          aria-hidden={active !== "present.chat"}
        >
          <ChatView
            refreshTick={chatRefreshTick}
            interventionNoticeTick={interventionNoticeTick}
            liveProgress={liveChatProgress}
            companionState={companionState}
            onDataChanged={bump}
            isVisible={active === "present.chat"}
          />
        </div>
        {active === "present.calendar" && (
          <div className="flex-1 h-full min-h-0 flex flex-col p-4 md:p-5 overflow-hidden">
            <CalendarView refreshTick={refreshTick} onDataChanged={bump} />
          </div>
        )}
        {active !== "present.chat" && active !== "present.calendar" && (
          <div className="flex-1 overflow-y-auto p-6">
            <div className="max-w-6xl mx-auto w-full">
              {active === "present.reminders" && <RemindersView refreshTick={refreshTick} />}
              {active === "present.matrix" && <MatrixView refreshTick={refreshTick} onDataChanged={bump} />}
              {active === "present.ongoing" && <OngoingView refreshTick={refreshTick} />}
              {active === "present.opportunities" && <OpportunitiesView refreshTick={refreshTick} />}
              {active === "me.personality" && <PersonalityConstitutionView refreshTick={refreshTick} />}
              {active === "me.cores" && <CoresView refreshTick={refreshTick} />}
              {active === "past.activity" && <PastHistoryView subtab="activity" refreshTick={refreshTick} />}
              {active === "past.moral" && <PastHistoryView subtab="moral" refreshTick={refreshTick} />}
              {active === "past.decisions" && <PastHistoryView subtab="decisions" refreshTick={refreshTick} />}
              {active === "past.hall" && <PastHistoryView subtab="hall" refreshTick={refreshTick} />}
              {active === "past.cores" && <PastHistoryView subtab="core_history" refreshTick={refreshTick} />}
              {active === "future.trajectory" && <GoalsAndFutureView subtab="trajectory" refreshTick={refreshTick} />}
              {active === "future.predictions" && <GoalsAndFutureView subtab="predictions" refreshTick={refreshTick} />}
              {active === "future.goals" && <GoalsAndFutureView subtab="goals" refreshTick={refreshTick} />}
              {active === "system.logs" && <LogsView refreshTick={refreshTick} />}
            </div>
          </div>
        )}
      </main>

      <SettingsExportModal open={settingsOpen} onClose={() => setSettingsOpen(false)} />
    </div>
  );
}
