import React, { useCallback, useEffect, useRef, useState } from "react";
import { Modal as RNModal, useWindowDimensions } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { apiFetch, subscribeEvents } from "@pacteus/api";
import type { CompanionStateData, DomainEvent, HealthStatus, LiveChatProgress } from "@pacteus/api";
import { Pressable, ScrollView, Text, View } from "../ui";
import {
  Activity, Award, Bell, BookOpen, Calendar, Compass, Cpu, Flag, FolderKanban, LayoutGrid, Menu,
  MessageSquare, Minimize2, Scale, Server, Settings, Shield, Sparkles, Terminal, TrendingUp, User, X,
} from "../ui/icons";
import { ChatView } from "../views/ChatView";
import { LogsView } from "../views/LogsView";
import { CalendarView } from "../views/CalendarView";
import { MatrixView, OngoingView, OpportunitiesView } from "../views/MatrixAndCalendarView";
import { CoresView, PersonalityConstitutionView } from "../views/MeView";
import { GoalsAndFutureView, PastHistoryView } from "../views/PastAndFutureView";
import { RemindersView } from "../views/RemindersView";
import { SettingsExportModal } from "../views/SettingsExportModal";
import { VoiceStatusPill } from "../views/VoiceStatusPill";
import { AssistStatusPill } from "../views/AssistStatusPill";
import { ConnectScreen } from "./ConnectScreen";
import { invokeDesktop, isDesktopApp } from "../lib/native";

type NavKey =
  | "me.personality" | "me.cores"
  | "present.chat" | "present.calendar" | "present.reminders" | "present.matrix" | "present.ongoing" | "present.opportunities"
  | "past.activity" | "past.moral" | "past.decisions" | "past.hall" | "past.cores"
  | "future.trajectory" | "future.predictions" | "future.goals"
  | "system.logs";

interface NavGroup {
  section: string;
  items: { key: NavKey; label: string; icon: React.ReactNode }[];
}

const ICON = "w-4 h-4";
const NAV_GROUPS: NavGroup[] = [
  { section: "ME", items: [
    { key: "me.personality", label: "Personality & Constitution", icon: <User className={ICON} /> },
    { key: "me.cores", label: "Cores", icon: <Sparkles className={ICON} /> },
  ] },
  { section: "PRESENT", items: [
    { key: "present.chat", label: "Chat", icon: <MessageSquare className={ICON} /> },
    { key: "present.calendar", label: "Calendar", icon: <Calendar className={ICON} /> },
    { key: "present.reminders", label: "Reminders", icon: <Bell className={ICON} /> },
    { key: "present.matrix", label: "Matrix", icon: <LayoutGrid className={ICON} /> },
    { key: "present.ongoing", label: "Ongoing", icon: <FolderKanban className={ICON} /> },
    { key: "present.opportunities", label: "Opportunities", icon: <Compass className={ICON} /> },
  ] },
  { section: "PAST", items: [
    { key: "past.activity", label: "Activity History", icon: <Activity className={ICON} /> },
    { key: "past.moral", label: "Moral History", icon: <Scale className={ICON} /> },
    { key: "past.decisions", label: "Decision Journal", icon: <BookOpen className={ICON} /> },
    { key: "past.hall", label: "Hall of Fame & Shame", icon: <Award className={ICON} /> },
    { key: "past.cores", label: "Core History", icon: <Shield className={ICON} /> },
  ] },
  { section: "FUTURE", items: [
    { key: "future.trajectory", label: "Current Trajectory", icon: <TrendingUp className={ICON} /> },
    { key: "future.predictions", label: "Predictions", icon: <Cpu className={ICON} /> },
    { key: "future.goals", label: "Goals & Roadmaps", icon: <Flag className={ICON} /> },
  ] },
];

function labelFor(key: NavKey): string {
  if (key === "system.logs") return "Logs";
  for (const g of NAV_GROUPS) for (const i of g.items) if (i.key === key) return i.label;
  return "Pacteus";
}

interface SidebarProps {
  active: NavKey;
  online: boolean;
  health: HealthStatus | null;
  inDesktopApp: boolean;
  onSelect: (key: NavKey) => void;
  onSettings: () => void;
  onServer: () => void;
  onFloating: () => void;
}

function Sidebar({ active, online, health, inDesktopApp, onSelect, onSettings, onServer, onFloating }: SidebarProps) {
  const dbBad = Boolean(health && health.database !== "ok");
  return (
    <View className="h-full w-56 bg-[#202123] border-r border-white/[0.08] justify-between p-3">
      <ScrollView className="flex-1" contentClassName="gap-4">
        <View className="px-2 pt-1 pb-2 border-b border-white/[0.08] flex flex-row items-center justify-between">
          <Text className="text-sm font-semibold tracking-tight text-[#ececec]">Pacteus</Text>
          <View className={`w-2 h-2 rounded-full ${dbBad ? "bg-rose-500" : online ? "bg-emerald-400" : "bg-amber-400"}`} />
        </View>
        <View className="gap-4">
          {NAV_GROUPS.map((grp) => (
            <View key={grp.section} className="gap-0.5">
              <Text className="px-2.5 pb-1 text-[10px] font-semibold tracking-wider text-[#8e8e8e] uppercase">{grp.section}</Text>
              {grp.items.map((item) => {
                const isActive = active === item.key;
                return (
                  <Pressable
                    key={item.key}
                    onPress={() => onSelect(item.key)}
                    className={`flex flex-row items-center gap-2.5 px-2.5 py-1.5 rounded-lg border ${
                      isActive ? "bg-[#303030] border-white/[0.12]" : "border-transparent hover:bg-white/[0.05]"
                    }`}
                  >
                    {item.icon}
                    <Text className={`text-[12px] font-medium flex-1 ${isActive ? "text-[#ececec]" : "text-[#b4b4b4]"}`} numberOfLines={1}>
                      {item.label}
                    </Text>
                  </Pressable>
                );
              })}
            </View>
          ))}
        </View>
      </ScrollView>

      <View className="pt-3 mt-3 border-t border-white/[0.08] gap-1.5">
        {inDesktopApp ? (
          <Pressable onPress={onFloating} className="flex flex-row items-center justify-between px-2.5 py-2 rounded-lg bg-[#212121] border border-white/[0.08]">
            <View className="flex flex-row items-center gap-2">
              <Minimize2 className="w-3.5 h-3.5 text-[#b4b4b4]" />
              <Text className="text-xs">Floating Chat</Text>
            </View>
            <Text className="text-[10px] text-[#8e8e8e]">Mini</Text>
          </Pressable>
        ) : null}
        <Pressable onPress={onServer} className="flex flex-row items-center justify-between px-2.5 py-2 rounded-lg bg-[#212121] border border-white/[0.08]">
          <View className="flex flex-row items-center gap-2">
            <Server className="w-3.5 h-3.5 text-[#b4b4b4]" />
            <Text className="text-xs">Server</Text>
          </View>
          <Text className="text-[10px] text-[#8e8e8e]">URL · token</Text>
        </Pressable>
        <Pressable onPress={onSettings} className="flex flex-row items-center justify-between px-2.5 py-2 rounded-lg bg-[#212121] border border-white/[0.08]">
          <View className="flex flex-row items-center gap-2">
            <Settings className="w-3.5 h-3.5 text-[#b4b4b4]" />
            <Text className="text-xs">Settings</Text>
          </View>
          <Text className={`text-[10px] ${online ? "text-emerald-400" : "text-amber-300"}`}>{online ? "Ready" : "Offline"}</Text>
        </Pressable>
        <Pressable
          onPress={() => onSelect("system.logs")}
          className={`flex flex-row items-center justify-between px-2.5 py-2 rounded-lg border ${
            active === "system.logs" ? "bg-[#303030] border-white/[0.14]" : "bg-[#212121] border-white/[0.08]"
          }`}
        >
          <View className="flex flex-row items-center gap-2">
            <Terminal className="w-3.5 h-3.5 text-[#b4b4b4]" />
            <Text className={`text-xs ${active === "system.logs" ? "" : "text-[#b4b4b4]"}`}>Logs</Text>
          </View>
          <Text className="text-[10px] text-[#8e8e8e]">Raw</Text>
        </Pressable>
      </View>
    </View>
  );
}

export function Shell() {
  const { width } = useWindowDimensions();
  const insets = useSafeAreaInsets();
  const wide = width >= 768;

  const [active, setActive] = useState<NavKey>("present.chat");
  const [online, setOnline] = useState(false);
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [showDbLogs, setShowDbLogs] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [serverOpen, setServerOpen] = useState(false);
  const [refreshTick, setRefreshTick] = useState(0);
  const [chatRefreshTick, setChatRefreshTick] = useState(0);
  const [interventionNoticeTick, setInterventionNoticeTick] = useState(0);
  const [liveChatProgress, setLiveChatProgress] = useState<LiveChatProgress | null>(null);
  const [companionState, setCompanionState] = useState<CompanionStateData | null>(null);
  const companionRef = useRef<CompanionStateData | null>(null);
  const debounceGeneralRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const debounceChatRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastTrayStateRef = useRef("");
  const inDesktopApp = isDesktopApp();

  const syncTrayState = useCallback((stateStr: string | null | undefined) => {
    if (!inDesktopApp) return;
    const clean = String(stateStr || "idle").trim().toLowerCase() || "idle";
    if (lastTrayStateRef.current === clean) return;
    lastTrayStateRef.current = clean;
    void invokeDesktop("set_tray_mascot_state", { state: clean });
  }, [inDesktopApp]);

  const loadHealth = useCallback(async () => {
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
  }, []);

  useEffect(() => {
    void loadHealth();
    const scheduleRefresh = (includeChat: boolean) => {
      if (debounceGeneralRef.current === null) {
        debounceGeneralRef.current = setTimeout(() => {
          debounceGeneralRef.current = null;
          setRefreshTick((t) => t + 1);
        }, 350);
      }
      if (includeChat && debounceChatRef.current === null) {
        debounceChatRef.current = setTimeout(() => {
          debounceChatRef.current = null;
          setChatRefreshTick((t) => t + 1);
        }, 350);
      }
    };

    const sub = subscribeEvents((parsed: DomainEvent) => {
      let isChatRelevant = true;
      const evType = String(parsed.event_type || "");
      if (evType === "chat.progress") {
        const pdata = parsed.data as LiveChatProgress | undefined;
        const nextProg = pdata && pdata.status !== "done" ? pdata : null;
        setLiveChatProgress(nextProg);
        syncTrayState(nextProg ? "thinking" : companionRef.current?.mascot_state || "idle");
        return;
      }
      if (evType === "companion.state_updated") {
        const cdata = parsed.data as CompanionStateData;
        companionRef.current = cdata;
        setCompanionState(cdata);
        syncTrayState(cdata?.mascot_state || "idle");
        isChatRelevant = false;
      }
      if (evType === "intervention.delivered" || evType === "intervention.updated" || evType === "intervention.resolved") {
        setInterventionNoticeTick((n) => n + 1);
      }
      if (evType === "activity.recorded" || evType === "reminders.updated") isChatRelevant = false;
      scheduleRefresh(isChatRelevant);
    }, (connected) => {
      if (connected) void loadHealth();
    });

    const timer = setInterval(() => void loadHealth(), 30000);
    return () => {
      clearInterval(timer);
      if (debounceGeneralRef.current !== null) clearTimeout(debounceGeneralRef.current);
      if (debounceChatRef.current !== null) clearTimeout(debounceChatRef.current);
      sub.close();
    };
  }, [loadHealth, syncTrayState]);

  const bump = useCallback(() => {
    setRefreshTick((t) => t + 1);
    setChatRefreshTick((t) => t + 1);
  }, []);

  const select = (key: NavKey) => {
    setActive(key);
    setDrawerOpen(false);
  };

  const sidebar = (
    <Sidebar
      active={active}
      online={online}
      health={health}
      inDesktopApp={inDesktopApp}
      onSelect={select}
      onSettings={() => { setDrawerOpen(false); setSettingsOpen(true); }}
      onServer={() => { setDrawerOpen(false); setServerOpen(true); }}
      onFloating={() => void invokeDesktop("minimize_to_floating")}
    />
  );

  return (
    <View className="flex-1 flex-row bg-[#212121]" style={{ paddingTop: wide ? 0 : insets.top, paddingBottom: insets.bottom }}>
      {wide ? sidebar : null}

      <View className="flex-1 min-w-0 bg-[#212121]">
        <VoiceStatusPill />
        <AssistStatusPill />
        {!wide ? (
          <View className="flex flex-row items-center justify-between px-3 py-2.5 border-b border-white/[0.08] bg-[#202123]">
            <Pressable onPress={() => setDrawerOpen(true)} className="p-1.5 rounded-lg">
              <Menu className="w-5 h-5 text-[#ececec]" />
            </Pressable>
            <Text className="text-sm font-semibold">{labelFor(active)}</Text>
            <View className={`w-2.5 h-2.5 rounded-full ${health && health.database !== "ok" ? "bg-rose-500" : online ? "bg-emerald-400" : "bg-amber-400"}`} />
          </View>
        ) : null}

        {health && health.database !== "ok" ? (
          <View className="bg-rose-950/90 border-b border-rose-500/40 px-4 py-2.5">
            <View className="flex flex-row items-center justify-between gap-3">
              <View className="flex-1">
                <Text className="text-xs text-rose-100">
                  <Text className="font-semibold text-rose-200">Database not working</Text>
                  {health.database_error ? <Text className="text-rose-200/90">{`  ${health.database_error}`}</Text> : null}
                </Text>
              </View>
              {health.database_logs && health.database_logs.length > 0 ? (
                <Pressable onPress={() => setShowDbLogs((v) => !v)} className="px-2.5 py-1 rounded bg-rose-900/80 border border-rose-400/30">
                  <Text className="text-[11px] font-medium text-rose-100">
                    {showDbLogs ? "Hide Logs" : `Logs (${health.database_logs.length})`}
                  </Text>
                </Pressable>
              ) : null}
            </View>
            {showDbLogs && health.database_logs && health.database_logs.length > 0 ? (
              <ScrollView className="mt-2 max-h-40 rounded bg-black/50 p-2">
                <Text className="text-[11px] text-rose-200 font-mono">{health.database_logs.join("\n")}</Text>
              </ScrollView>
            ) : null}
          </View>
        ) : null}

        <View className={active === "present.chat" ? "flex-1 min-h-0 p-3 md:p-5" : "hidden"}>
          <ChatView
            refreshTick={chatRefreshTick}
            interventionNoticeTick={interventionNoticeTick}
            liveProgress={liveChatProgress}
            companionState={companionState}
            onDataChanged={bump}
            isVisible={active === "present.chat"}
          />
        </View>
        {active === "present.calendar" ? (
          <View className="flex-1 min-h-0 p-3 md:p-5">
            <CalendarView refreshTick={refreshTick} onDataChanged={bump} />
          </View>
        ) : null}
        {active !== "present.chat" && active !== "present.calendar" ? (
          <ScrollView className="flex-1" contentClassName="p-4 md:p-6">
            <View className="w-full max-w-6xl self-center">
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
            </View>
          </ScrollView>
        ) : null}
      </View>

      {!wide ? (
        <RNModal visible={drawerOpen} transparent animationType="fade" onRequestClose={() => setDrawerOpen(false)}>
          <View className="flex-1 flex-row">
            <View style={{ paddingTop: insets.top, paddingBottom: insets.bottom }} className="bg-[#202123]">
              {sidebar}
            </View>
            <Pressable className="flex-1 bg-black/60" onPress={() => setDrawerOpen(false)}>
              <View className="p-3 items-start">
                <X className="w-5 h-5 text-white" />
              </View>
            </Pressable>
          </View>
        </RNModal>
      ) : null}

      <SettingsExportModal open={settingsOpen} onClose={() => setSettingsOpen(false)} />
      <RNModal visible={serverOpen} animationType="slide" onRequestClose={() => setServerOpen(false)}>
        <ConnectScreen onCancel={() => setServerOpen(false)} onSaved={() => setServerOpen(false)} />
      </RNModal>
    </View>
  );
}
