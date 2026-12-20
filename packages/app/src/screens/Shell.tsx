import React, { useCallback, useEffect, useRef, useState } from "react";
import { Modal as RNModal, ScrollView as RNScrollView, useWindowDimensions } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { apiFetch, subscribeEvents } from "@pacteus/api";
import type { CompanionStateData, DomainEvent, HealthStatus, LiveChatProgress } from "@pacteus/api";
import { useTheme } from "../theme/ThemeProvider";
import { Pressable, ScrollView, Text, View } from "../ui";
import { PacteusMascot } from "../views/PacteusMascot";
import {
  Activity,
  Award,
  Bell,
  BookOpen,
  Calendar,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Compass,
  Cpu,
  Flag,
  FolderKanban,
  LayoutGrid,
  MessageSquare,
  Minimize2,
  Scale,
  Server,
  Settings,
  Shield,
  Sparkles,
  Terminal,
  TrendingUp,
  User,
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

type PillarKey = "me" | "present" | "past" | "future";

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

interface NavItem {
  key: NavKey;
  label: string;
  shortLabel: string;
  icon: (color: string) => React.ReactNode;
}

interface PillarDef {
  id: PillarKey;
  title: string;
  subtitle: string;
  defaultNav: NavKey;
  icon: (color: string) => React.ReactNode;
  items: NavItem[];
}

const PILLARS: PillarDef[] = [
  {
    id: "me",
    title: "ME",
    subtitle: "Identity & 8 Cores",
    defaultNav: "me.cores",
    icon: (c) => <User className="w-4 h-4" color={c} />,
    items: [
      { key: "me.personality", label: "Personality & Constitution", shortLabel: "Constitution", icon: (c) => <User className="w-4 h-4" color={c} /> },
      { key: "me.cores", label: "Personal Cores", shortLabel: "Cores", icon: (c) => <Sparkles className="w-4 h-4" color={c} /> },
    ],
  },
  {
    id: "present",
    title: "PRESENT",
    subtitle: "Chat, Focus & Execution",
    defaultNav: "present.chat",
    icon: (c) => <MessageSquare className="w-4 h-4" color={c} />,
    items: [
      { key: "present.chat", label: "Daily Chat", shortLabel: "Chat", icon: (c) => <MessageSquare className="w-4 h-4" color={c} /> },
      { key: "present.calendar", label: "Calendar", shortLabel: "Calendar", icon: (c) => <Calendar className="w-4 h-4" color={c} /> },
      { key: "present.reminders", label: "Reminders", shortLabel: "Reminders", icon: (c) => <Bell className="w-4 h-4" color={c} /> },
      { key: "present.matrix", label: "Eisenhower Matrix", shortLabel: "Matrix", icon: (c) => <LayoutGrid className="w-4 h-4" color={c} /> },
      { key: "present.ongoing", label: "Ongoing", shortLabel: "Ongoing", icon: (c) => <FolderKanban className="w-4 h-4" color={c} /> },
      { key: "present.opportunities", label: "Opportunities", shortLabel: "Opportunities", icon: (c) => <Compass className="w-4 h-4" color={c} /> },
    ],
  },
  {
    id: "past",
    title: "PAST",
    subtitle: "Decisions, Wisdom & Logs",
    defaultNav: "past.decisions",
    icon: (c) => <BookOpen className="w-4 h-4" color={c} />,
    items: [
      { key: "past.activity", label: "Activity History", shortLabel: "Activity", icon: (c) => <Activity className="w-4 h-4" color={c} /> },
      { key: "past.decisions", label: "Decision Journal", shortLabel: "Decisions", icon: (c) => <BookOpen className="w-4 h-4" color={c} /> },
      { key: "past.moral", label: "Moral History", shortLabel: "Moral", icon: (c) => <Scale className="w-4 h-4" color={c} /> },
      { key: "past.hall", label: "Hall of Fame & Shame", shortLabel: "Hall", icon: (c) => <Award className="w-4 h-4" color={c} /> },
      { key: "past.cores", label: "Core History", shortLabel: "Core History", icon: (c) => <Shield className="w-4 h-4" color={c} /> },
    ],
  },
  {
    id: "future",
    title: "FUTURE",
    subtitle: "Trajectory, Goals & Nodes",
    defaultNav: "future.trajectory",
    icon: (c) => <TrendingUp className="w-4 h-4" color={c} />,
    items: [
      { key: "future.trajectory", label: "Current Trajectory", shortLabel: "Trajectory", icon: (c) => <TrendingUp className="w-4 h-4" color={c} /> },
      { key: "future.goals", label: "Goals & Roadmaps", shortLabel: "Goals", icon: (c) => <Flag className="w-4 h-4" color={c} /> },
      { key: "future.predictions", label: "Predictions", shortLabel: "Predictions", icon: (c) => <Cpu className="w-4 h-4" color={c} /> },
    ],
  },
];

function pillarFor(key: NavKey): PillarDef | null {
  if (key === "system.logs") return null;
  const prefix = key.split(".")[0] as PillarKey;
  return PILLARS.find((p) => p.id === prefix) ?? PILLARS[1];
}

function labelFor(key: NavKey): string {
  if (key === "system.logs") return "System Logs";
  for (const p of PILLARS) {
    for (const i of p.items) if (i.key === key) return i.label;
  }
  return "Pacteus";
}

export function Shell() {
  const { width } = useWindowDimensions();
  const insets = useSafeAreaInsets();
  const wide = width >= 860;
  const { theme } = useTheme();

  const [active, setActive] = useState<NavKey>("present.chat");
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  // User controls independently which pillar sub-navs are hidden or expanded
  const [expandedPillars, setExpandedPillars] = useState<Record<PillarKey, boolean>>({
    me: false,
    present: true,
    past: false,
    future: true,
  });

  const [online, setOnline] = useState(false);
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [showDbLogs, setShowDbLogs] = useState(false);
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

  const togglePillar = useCallback((id: PillarKey) => {
    setExpandedPillars((prev) => ({ ...prev, [id]: !prev[id] }));
  }, []);

  const syncTrayState = useCallback(
    (stateStr: string | null | undefined) => {
      if (!inDesktopApp) return;
      const clean = String(stateStr || "idle").trim().toLowerCase() || "idle";
      if (lastTrayStateRef.current === clean) return;
      lastTrayStateRef.current = clean;
      void invokeDesktop("set_tray_mascot_state", { state: clean });
    },
    [inDesktopApp]
  );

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

    const sub = subscribeEvents(
      (parsed: DomainEvent) => {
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
      },
      (connected) => {
        if (connected) void loadHealth();
      }
    );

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

  const currentPillar = pillarFor(active);
  const dbBad = Boolean(health && health.database !== "ok");

  return (
    <View
      className="flex-1"
      style={{
        backgroundColor: theme.bg,
        paddingTop: wide ? 0 : insets.top,
        paddingBottom: wide ? 0 : insets.bottom,
      }}
    >
      {/* Mobile-Only Compact Header (Desktop has no extra top bar — Logo + Name live in the Sidebar above ME) */}
      {!wide && (
        <View
          className="flex-row items-center justify-between px-4 py-2.5 border-b gap-3"
          style={{ backgroundColor: theme.header, borderBottomColor: theme.border }}
        >
          <View className="flex-row items-center gap-2.5 min-w-0">
            <PacteusMascot state={companionState?.mascot_state || "idle"} size="xs" />
            <View>
              <Text className="text-base font-bold tracking-tight" style={{ color: theme.text }}>
                PACTEUS
              </Text>
              <Text className="text-xs" style={{ color: theme.textMuted }}>
                {currentPillar ? `${currentPillar.title} · ${labelFor(active)}` : "SYSTEM · Logs"}
              </Text>
            </View>
          </View>

          <View className="flex-row items-center gap-2">
            <View
              className="w-2.5 h-2.5 rounded-full"
              style={{ backgroundColor: dbBad ? theme.danger : online ? theme.success : theme.textMuted }}
            />
            <Pressable
              onPress={() => setSettingsOpen(true)}
              className="flex-row items-center gap-1.5 px-3 py-1.5 rounded-xl border"
              style={{ backgroundColor: theme.surface, borderColor: theme.border }}
            >
              <Settings className="w-4 h-4" color={theme.textSecondary} />
              <Text className="text-xs font-medium" style={{ color: theme.text }}>Settings</Text>
            </Pressable>
          </View>
        </View>
      )}

      {/* Main Body: Pillar Sidebar (Desktop) + Workspace */}
      <View className="flex-1 flex-row min-h-0">
        {wide && (
          <View
            className={`${sidebarCollapsed ? "w-[70px] px-2 py-3" : "w-64 p-3.5"} border-r justify-between`}
            style={{ backgroundColor: theme.sidebar, borderRightColor: theme.border }}
          >
            {sidebarCollapsed ? (
              <>
                <View className="items-center pb-3 mb-2 border-b gap-2" style={{ borderBottomColor: theme.border }}>
                  <Pressable onPress={() => setSidebarCollapsed(false)} className="items-center justify-center">
                    <PacteusMascot state={companionState?.mascot_state || "idle"} size="sm" />
                  </Pressable>
                  <Pressable
                    onPress={() => setSidebarCollapsed(false)}
                    className="w-9 h-7 rounded-lg border items-center justify-center"
                    style={{ backgroundColor: theme.surface, borderColor: theme.border }}
                  >
                    <ChevronRight className="w-3.5 h-3.5" color={theme.textSecondary} />
                  </Pressable>
                </View>
                <ScrollView className="flex-1" contentClassName="gap-2 items-center">
                  {PILLARS.map((pillar) => {
                    const isPillarActive = currentPillar?.id === pillar.id;
                    return (
                      <Pressable
                        key={pillar.id}
                        onPress={() => {
                          setActive(pillar.defaultNav);
                          setExpandedPillars((prev) => ({ ...prev, [pillar.id]: true }));
                        }}
                        className="w-11 h-11 rounded-xl border items-center justify-center"
                        style={{
                          backgroundColor: isPillarActive ? theme.accentSoft : theme.surface,
                          borderColor: isPillarActive ? theme.borderStrong : theme.border,
                        }}
                      >
                        {pillar.icon(isPillarActive ? theme.accent : theme.textSecondary)}
                      </Pressable>
                    );
                  })}
                </ScrollView>
                <View className="pt-3 mt-3 border-t gap-2 items-center" style={{ borderTopColor: theme.border }}>
                  <Pressable
                    onPress={() => setServerOpen(true)}
                    className="w-11 h-11 rounded-xl border items-center justify-center"
                    style={{ backgroundColor: theme.surface, borderColor: theme.border }}
                  >
                    <Server className="w-4 h-4" color={theme.textSecondary} />
                  </Pressable>
                  <Pressable
                    onPress={() => setSettingsOpen(true)}
                    className="w-11 h-11 rounded-xl border items-center justify-center"
                    style={{ backgroundColor: theme.surface, borderColor: theme.border }}
                  >
                    <Settings className="w-4 h-4" color={theme.textSecondary} />
                  </Pressable>
                  <Pressable
                    onPress={() => setActive("system.logs")}
                    className="w-11 h-11 rounded-xl border items-center justify-center"
                    style={{
                      backgroundColor: active === "system.logs" ? theme.accentSoft : theme.surface,
                      borderColor: active === "system.logs" ? theme.borderStrong : theme.border,
                    }}
                  >
                    <Terminal className="w-4 h-4" color={active === "system.logs" ? theme.accent : theme.textSecondary} />
                  </Pressable>
                </View>
              </>
            ) : (
            <>
            {/* Pacteus Robot Brand Header inside Sidebar (above ME / PRESENT / PAST / FUTURE) */}
            <View
              className="flex-row items-center justify-between pb-3 mb-3 border-b gap-2"
              style={{ borderBottomColor: theme.border }}
            >
              <View className="flex-row items-center gap-2.5 min-w-0 flex-1">
                <PacteusMascot state={companionState?.mascot_state || "idle"} size="sm" />
                <View className="min-w-0 flex-1">
                  <View className="flex-row items-center gap-1.5">
                    <Text className="text-base font-bold tracking-tight" style={{ color: theme.text }}>
                      PACTEUS
                    </Text>
                    <View
                      className="w-2 h-2 rounded-full"
                      style={{ backgroundColor: dbBad ? theme.danger : online ? theme.success : theme.textMuted }}
                    />
                  </View>
                  <Text className="text-xs" style={{ color: theme.textMuted }} numberOfLines={1}>
                    {labelFor(active)}
                  </Text>
                </View>
              </View>
              <Pressable
                onPress={() => setSidebarCollapsed(true)}
                className="p-1.5 rounded-lg border"
                style={{ backgroundColor: theme.surface, borderColor: theme.border }}
              >
                <ChevronLeft className="w-4 h-4" color={theme.textSecondary} />
              </Pressable>
            </View>

            <ScrollView className="flex-1" contentClassName="gap-2">
              {PILLARS.map((pillar) => {
                const isPillarActive = currentPillar?.id === pillar.id;
                const isExpanded = Boolean(expandedPillars[pillar.id]);
                return (
                  <View key={pillar.id} className="gap-1">
                    {/* Pillar Row: User manually hides/unhides sub-navs via toggle */}
                    <Pressable
                      onPress={() => togglePillar(pillar.id)}
                      className="flex-row items-center gap-3 px-3 py-2.5 rounded-xl border"
                      style={{
                        backgroundColor: isPillarActive ? theme.accentSoft : "transparent",
                        borderColor: isPillarActive ? theme.borderStrong : "transparent",
                      }}
                    >
                      <View
                        className="w-8 h-8 rounded-lg items-center justify-center"
                        style={{
                          backgroundColor: isPillarActive ? theme.surface : theme.surfaceElevated,
                        }}
                      >
                        {pillar.icon(isPillarActive ? theme.accent : theme.textSecondary)}
                      </View>
                      <View className="flex-1 min-w-0">
                        <Text
                          className="text-sm font-bold tracking-wide"
                          style={{ color: isPillarActive ? theme.accent : theme.text }}
                        >
                          {pillar.title}
                        </Text>
                        <Text className="text-xs" style={{ color: theme.textMuted }} numberOfLines={1}>
                          {pillar.subtitle}
                        </Text>
                      </View>
                      {isExpanded ? (
                        <ChevronDown className="w-4 h-4" color={isPillarActive ? theme.accent : theme.textMuted} />
                      ) : (
                        <ChevronRight className="w-4 h-4" color={theme.textMuted} />
                      )}
                    </Pressable>

                    {/* Sub-Nav Items (Shown/Hidden purely by user toggle) */}
                    {isExpanded && (
                      <View className="pl-3 ml-4 border-l gap-1 py-1" style={{ borderLeftColor: theme.border }}>
                        {pillar.items.map((item) => {
                          const isItemActive = active === item.key;
                          return (
                            <Pressable
                              key={item.key}
                              onPress={() => setActive(item.key)}
                              className="flex-row items-center gap-2.5 px-3 py-2 rounded-lg"
                              style={{
                                backgroundColor: isItemActive ? theme.surfaceElevated : "transparent",
                              }}
                            >
                              {item.icon(isItemActive ? theme.accent : theme.textMuted)}
                              <Text
                                className="text-sm font-medium flex-1"
                                style={{ color: isItemActive ? theme.text : theme.textSecondary }}
                                numberOfLines={1}
                              >
                                {item.label}
                              </Text>
                            </Pressable>
                          );
                        })}
                      </View>
                    )}
                  </View>
                );
              })}
            </ScrollView>

            {/* Bottom Sidebar Dock: Labeled Server, Settings, Logs (+ Floating Chat on Desktop) */}
            <View className="pt-3 mt-3 border-t gap-2" style={{ borderTopColor: theme.border }}>
              {inDesktopApp && (
                <Pressable
                  onPress={() => void invokeDesktop("minimize_to_floating")}
                  className="flex-row items-center justify-between px-3 py-2 rounded-xl border"
                  style={{ backgroundColor: theme.surface, borderColor: theme.border }}
                >
                  <View className="flex-row items-center gap-2.5">
                    <Minimize2 className="w-4 h-4" color={theme.textSecondary} />
                    <Text className="text-sm font-medium" style={{ color: theme.text }}>Floating Chat</Text>
                  </View>
                  <Text className="text-xs" style={{ color: theme.textMuted }}>Mini</Text>
                </Pressable>
              )}
              <Pressable
                onPress={() => setServerOpen(true)}
                className="flex-row items-center justify-between px-3 py-2 rounded-xl border"
                style={{ backgroundColor: theme.surface, borderColor: theme.border }}
              >
                <View className="flex-row items-center gap-2.5">
                  <Server className="w-4 h-4" color={theme.textSecondary} />
                  <Text className="text-sm font-medium" style={{ color: theme.text }}>Server</Text>
                </View>
                <Text className="text-xs" style={{ color: theme.textMuted }}>URL</Text>
              </Pressable>
              <Pressable
                onPress={() => setSettingsOpen(true)}
                className="flex-row items-center justify-between px-3 py-2 rounded-xl border"
                style={{ backgroundColor: theme.surface, borderColor: theme.border }}
              >
                <View className="flex-row items-center gap-2.5">
                  <Settings className="w-4 h-4" color={theme.textSecondary} />
                  <Text className="text-sm font-medium" style={{ color: theme.text }}>Settings</Text>
                </View>
                <Text className="text-xs font-medium" style={{ color: online ? theme.success : theme.textMuted }}>
                  {online ? "Ready" : "Offline"}
                </Text>
              </Pressable>
              <Pressable
                onPress={() => setActive("system.logs")}
                className="flex-row items-center justify-between px-3 py-2 rounded-xl border"
                style={{
                  backgroundColor: active === "system.logs" ? theme.accentSoft : theme.surface,
                  borderColor: active === "system.logs" ? theme.borderStrong : theme.border,
                }}
              >
                <View className="flex-row items-center gap-2.5">
                  <Terminal className="w-4 h-4" color={active === "system.logs" ? theme.accent : theme.textSecondary} />
                  <Text className="text-sm font-medium" style={{ color: active === "system.logs" ? theme.accent : theme.text }}>
                    Logs
                  </Text>
                </View>
                <Text className="text-xs" style={{ color: theme.textMuted }}>Raw</Text>
              </Pressable>
            </View>
            </>
            )}
          </View>
        )}

        {/* Active Workspace Column */}
        <View className="flex-1 min-w-0" style={{ backgroundColor: theme.bg }}>
          <VoiceStatusPill />
          <AssistStatusPill />

          {/* Mobile-Only Sub-Navigation Pill Strip (Desktop uses clean Sidebar toggles) */}
          {!wide && currentPillar && currentPillar.items.length > 1 && (
            <View
              className="border-b px-4 py-2"
              style={{ backgroundColor: theme.sidebar, borderBottomColor: theme.border }}
            >
              <RNScrollView horizontal showsHorizontalScrollIndicator={false}>
                <View className="flex-row items-center gap-2">
                  {currentPillar.items.map((item) => {
                    const isItemActive = active === item.key;
                    return (
                      <Pressable
                        key={item.key}
                        onPress={() => setActive(item.key)}
                        className="flex-row items-center gap-1.5 px-3 py-1.5 rounded-full border"
                        style={{
                          backgroundColor: isItemActive ? theme.accentSoft : theme.surface,
                          borderColor: isItemActive ? theme.borderStrong : theme.border,
                        }}
                      >
                        {item.icon(isItemActive ? theme.accent : theme.textMuted)}
                        <Text
                          className="text-sm font-medium"
                          style={{ color: isItemActive ? theme.accent : theme.textSecondary }}
                        >
                          {item.shortLabel}
                        </Text>
                      </Pressable>
                    );
                  })}
                </View>
              </RNScrollView>
            </View>
          )}

          {/* Database Health Warning Banner */}
          {health && health.database !== "ok" ? (
            <View className="bg-rose-950/90 border-b border-rose-500/40 px-4 py-2.5">
              <View className="flex-row items-center justify-between gap-3">
                <View className="flex-1">
                  <Text className="text-sm text-rose-100">
                    <Text className="font-semibold text-rose-200">Database not working</Text>
                    {health.database_error ? <Text className="text-rose-200/90">{`  ${health.database_error}`}</Text> : null}
                  </Text>
                </View>
                {health.database_logs && health.database_logs.length > 0 ? (
                  <Pressable onPress={() => setShowDbLogs((v) => !v)} className="px-3 py-1 rounded bg-rose-900/80 border border-rose-400/30">
                    <Text className="text-xs font-medium text-rose-100">
                      {showDbLogs ? "Hide Logs" : `Logs (${health.database_logs.length})`}
                    </Text>
                  </Pressable>
                ) : null}
              </View>
              {showDbLogs && health.database_logs && health.database_logs.length > 0 ? (
                <ScrollView className="mt-2 max-h-40 rounded bg-black/50 p-2">
                  <Text className="text-xs text-rose-200 font-mono">{health.database_logs.join("\n")}</Text>
                </ScrollView>
              ) : null}
            </View>
          ) : null}

          {/* Main Content Views */}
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
      </View>

      {/* Responsive Mobile Bottom Tab Bar (< 860px) */}
      {!wide && (
        <View
          className="flex-row items-center justify-around border-t py-2 px-2"
          style={{ backgroundColor: theme.header, borderTopColor: theme.border }}
        >
          {PILLARS.map((pillar) => {
            const isPillarActive = currentPillar?.id === pillar.id;
            return (
              <Pressable
                key={pillar.id}
                onPress={() => setActive(pillar.defaultNav)}
                className="items-center justify-center px-3 py-1.5 rounded-xl gap-0.5"
                style={{ backgroundColor: isPillarActive ? theme.accentSoft : "transparent" }}
              >
                {pillar.icon(isPillarActive ? theme.accent : theme.textMuted)}
                <Text
                  className="text-xs font-bold tracking-wider"
                  style={{ color: isPillarActive ? theme.accent : theme.textMuted }}
                >
                  {pillar.title}
                </Text>
              </Pressable>
            );
          })}
        </View>
      )}

      <SettingsExportModal open={settingsOpen} onClose={() => setSettingsOpen(false)} />
      <RNModal visible={serverOpen} animationType="slide" onRequestClose={() => setServerOpen(false)}>
        <ConnectScreen onCancel={() => setServerOpen(false)} onSaved={() => setServerOpen(false)} />
      </RNModal>
    </View>
  );
}
