import React, { useEffect, useState } from "react";
import { Modal, Pressable, ScrollView, Text, TextInput, View } from "../ui";
import { Activity, AlertTriangle, Download, Eye, Lock, RefreshCw, Upload, X } from "../ui/icons";
import { Platform } from "react-native";
import { apiFetch, apiFetchText, getCached } from "@pacteus/api";
import { pickTextFile, saveTextFile } from "../lib/files";
import { isDesktopApp, syncCollectorsNow } from "../lib/native";
import { LLMSettingsPanel } from "./LLMSettingsPanel";
import { ScreenAssistantPanel } from "./ScreenAssistantPanel";
import { McpPanel } from "./McpPanel";
import { AgentPanel } from "./AgentPanel";
import { DiagnosticsPanel } from "./DiagnosticsPanel";
import { VoiceSettingsPanel } from "./VoiceSettingsPanel";
import { useTheme } from "../theme/ThemeProvider";
import { evaluatePasswordStrength, useAuth } from "../lib/auth-store";
import { ConnectScreen } from "../screens/ConnectScreen";

interface SettingsData {
  monitoring_paused: boolean;
  emergency_override: boolean;
  activitywatch_enabled: boolean;
  activitywatch_url: string;
  screenpipe_enabled: boolean;
  screenpipe_url: string;
  denied_apps: string[];
  retention_days: number;
  floating_max_width: number;
  floating_max_height: number;
  intervention_mode?: "rapid" | "balanced" | "smooth";
}

export function SettingsExportModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { theme, themeId, themes, setThemeId } = useTheme();
  const { user: authUser, authRequired, changePassword, logout } = useAuth();
  const [tab, setTab] = useState<"themes" | "account" | "server" | "ai" | "assistant" | "voice" | "screen" | "mcp" | "collectors" | "permissions" | "diagnostics" | "export">("themes");
  const [currentPw, setCurrentPw] = useState("");
  const [newPw, setNewPw] = useState("");
  const [confirmNewPw, setConfirmNewPw] = useState("");
  const [pwSaving, setPwSaving] = useState(false);
  const [pwError, setPwError] = useState<string | null>(null);
  const [pwSuccess, setPwSuccess] = useState<string | null>(null);
  const [settings, setSettings] = useState<SettingsData | null>(() => getCached<SettingsData>("/api/v1/settings") ?? null);
  const [intStatus, setIntStatus] = useState<Record<string, unknown> | null>(
    () => getCached<Record<string, unknown>>("/api/v1/integrations/status") ?? null
  );
  const [diag, setDiag] = useState<Record<string, unknown> | null>(
    () => getCached<Record<string, unknown>>("/api/v1/diagnostics") ?? null
  );
  const [grants, setGrants] = useState<{ id: string; action_type: string; granted: boolean; auto_execute: boolean; allowlist: string[] }[]>(
    () => getCached("/api/v1/permissions") || []
  );
  const [maxWInput, setMaxWInput] = useState<string>(() =>
    String(getCached<SettingsData>("/api/v1/settings")?.floating_max_width ?? 560)
  );
  const [maxHInput, setMaxHInput] = useState<string>(() =>
    String(getCached<SettingsData>("/api/v1/settings")?.floating_max_height ?? 760)
  );
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  async function loadAll() {
    const [st, is_, dg, gr] = await Promise.allSettled([
      apiFetch<SettingsData>("/api/v1/settings"),
      apiFetch<Record<string, unknown>>("/api/v1/integrations/status"),
      apiFetch<Record<string, unknown>>("/api/v1/diagnostics"),
      apiFetch<typeof grants>("/api/v1/permissions"),
    ]);
    if (st.status === "fulfilled") {
      setSettings(st.value);
      setMaxWInput(String(st.value.floating_max_width ?? 560));
      setMaxHInput(String(st.value.floating_max_height ?? 760));
    }
    if (is_.status === "fulfilled") setIntStatus(is_.value);
    if (dg.status === "fulfilled") setDiag(dg.value);
    if (gr.status === "fulfilled") setGrants(gr.value);
  }

  useEffect(() => {
    if (open) {
      setStatusMsg(null);
      loadAll();
    }
  }, [open]);

  if (!open) return null;

  async function patchSetting(patch: Partial<SettingsData>) {
    await apiFetch("/api/v1/settings", { method: "PATCH", body: JSON.stringify(patch) });
    await loadAll();
  }

  async function saveFloatingMaxSize(e?: unknown) {
    const w = Math.max(340, Math.min(1600, Math.round(Number(maxWInput) || 560)));
    const h = Math.max(380, Math.min(1400, Math.round(Number(maxHInput) || 760)));
    setMaxWInput(String(w));
    setMaxHInput(String(h));
    await patchSetting({ floating_max_width: w, floating_max_height: h });
    const tauriInvoke = (window as unknown as { __TAURI__?: { core?: { invoke?: (cmd: string, args: Record<string, unknown>) => Promise<unknown> } } })
      .__TAURI__?.core?.invoke;
    if (tauriInvoke) {
      await tauriInvoke("set_companion_max_size", { maxWidth: w, maxHeight: h }).catch(() => {});
    }
    setStatusMsg(`Saved floating window max size (${w} × ${h} px).`);
  }

  async function togglePermission(actionType: string, currentGranted: boolean, defaultAllowlist: string[] = []) {
    const existing = grantByAction[actionType]?.allowlist;
    const allowlist = existing && existing.length > 0 ? existing : defaultAllowlist;
    await apiFetch("/api/v1/permissions", {
      method: "POST",
      body: JSON.stringify({
        action_type: actionType,
        granted: !currentGranted,
        auto_execute: false,
        allowlist,
      }),
    });
    await loadAll();
  }

  async function pollNow() {
    try {
      setStatusMsg(await syncCollectorsNow());
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : "Sync failed");
    }
    await loadAll();
  }

  async function downloadBackup(format: "json" | "markdown") {
    try {
      const text = await apiFetchText(`/api/v1/export/${format}`);
      const name = format === "json" ? "pacteus-backup.json" : "pacteus-backup.md";
      await saveTextFile(name, text, format === "json" ? "application/json" : "text/markdown");
      setStatusMsg(Platform.OS === "web" ? `Downloaded ${name}` : `Prepared ${name}`);
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : "Export failed");
    }
  }

  async function handleRestoreFile() {
    try {
      const text = await pickTextFile();
      if (text === null) return;
      const parsed = JSON.parse(text);
      await apiFetch("/api/v1/export/restore", { method: "POST", body: JSON.stringify(parsed) });
      setStatusMsg("Backup restored cleanly.");
      await loadAll();
    } catch (err) {
      setStatusMsg(`Restore failed: ${err instanceof Error ? err.message : "Invalid JSON"}`);
    }
  }

  const grantByAction = Object.fromEntries(grants.map((g) => [g.action_type, g]));
  const screenActive = Boolean(intStatus?.screen_observation_active);

  return (
    <Modal visible transparent animationType="fade" onRequestClose={onClose}>
    <View className="flex-1 bg-black/70 items-center justify-center p-4">
      <ScrollView className="bg-[#212121] border border-white/[0.1] rounded-2xl w-full max-w-3xl max-h-[88%]" contentClassName="p-5 gap-4">
        <View className="flex items-center justify-between border-b border-white/[0.08] pb-3">
          <Text className="text-base font-semibold flex items-center gap-2 text-[#ececec]">
            <Lock className="w-4 h-4 text-[#b4b4b4]" /> System Controls, Collectors, Permissions & Diagnostics
          </Text>
          <Pressable onPress={onClose} className="p-1 rounded hover:bg-[#303030] text-[#b4b4b4] hover:text-white">
            <X className="w-4 h-4" />
          </Pressable>
        </View>

        <View className="flex flex-wrap gap-2 border-b border-white/[0.08] pb-2">
          {(["themes", "account", "server", "ai", "assistant", "voice", "screen", "mcp", "collectors", "permissions", "diagnostics", "export"] as const).map((t) => (
            <Pressable
              key={t}
              onPress={() => setTab(t)}
              className="px-3.5 py-1.5 rounded-lg border"
              style={{
                backgroundColor: tab === t ? theme.accentSoft : theme.surfaceElevated,
                borderColor: tab === t ? theme.borderStrong : theme.border,
              }}
            >
              <Text
                className="text-sm capitalize font-medium"
                style={{ color: tab === t ? theme.accent : theme.textSecondary }}
              >
                {t === "ai" ? "AI Model" : t === "screen" ? "Screen Assistant" : t === "mcp" ? "MCP Tools" : t === "assistant" ? "Assistant & Memory" : t === "themes" ? "Themes" : t === "account" ? "Account & Security" : t === "server" ? "Server" : t}
              </Text>
            </Pressable>
          ))}
        </View>

        {statusMsg && <View className="text-sm px-3 py-2 rounded bg-[#303030] border border-white/[0.1] text-[#ececec]">{statusMsg}</View>}

        {tab === "account" && (() => {
          const pwCheck = evaluatePasswordStrength(newPw, authUser?.email);
          const canChangePw = !pwSaving && currentPw.length > 0 && pwCheck.allPassed && newPw === confirmNewPw;
          const strengthColor = pwCheck.allPassed ? theme.success : pwCheck.score >= 3 ? theme.accent : theme.danger;
          return (
            <View className="gap-4">
              <View className="rounded-xl p-4 border gap-2" style={{ backgroundColor: theme.surfaceElevated, borderColor: theme.border }}>
                <Text className="text-base font-semibold" style={{ color: theme.text }}>Signed-In Account</Text>
                {authUser ? (
                  <>
                    <Text className="text-sm" style={{ color: theme.textSecondary }}>
                      Name: <Text className="font-semibold" style={{ color: theme.text }}>{authUser.name}</Text>
                    </Text>
                    <Text className="text-sm" style={{ color: theme.textSecondary }}>
                      Email: <Text className="font-semibold" style={{ color: theme.text }}>{authUser.email}</Text>
                    </Text>
                  </>
                ) : (
                  <Text className="text-sm" style={{ color: theme.textMuted }}>
                    {authRequired ? "Not signed in." : "User authentication is disabled on this server."}
                  </Text>
                )}
                {authUser ? (
                  <View className="pt-2">
                    <Pressable
                      onPress={async () => {
                        onClose();
                        await logout();
                      }}
                      className="self-start px-4 py-2 rounded-lg border"
                      style={{ borderColor: theme.danger, backgroundColor: theme.isDark ? "rgba(239,68,68,0.14)" : "rgba(220,38,38,0.10)" }}
                    >
                      <Text className="text-sm font-semibold" style={{ color: theme.danger }}>
                        Sign Out & Revoke All Sessions
                      </Text>
                    </Pressable>
                  </View>
                ) : null}
              </View>

              {authUser ? (
                <View className="rounded-xl p-4 border gap-3" style={{ backgroundColor: theme.surfaceElevated, borderColor: theme.border }}>
                  <Text className="text-base font-semibold" style={{ color: theme.text }}>Change Strong Password</Text>
                  {pwError ? (
                    <Text className="text-sm font-medium" style={{ color: theme.danger }}>{pwError}</Text>
                  ) : null}
                  {pwSuccess ? (
                    <Text className="text-sm font-medium" style={{ color: theme.success }}>{pwSuccess}</Text>
                  ) : null}
                  <TextInput
                    value={currentPw}
                    onChangeText={setCurrentPw}
                    placeholder="Current password"
                    placeholderTextColor={theme.textMuted}
                    secureTextEntry
                    className="rounded-lg border px-3 py-2 text-sm"
                    style={{ backgroundColor: theme.input, borderColor: theme.borderStrong, color: theme.text }}
                  />
                  <TextInput
                    value={newPw}
                    onChangeText={setNewPw}
                    placeholder="New strong password (min 12 chars, A-Z, a-z, 0-9, symbol)"
                    placeholderTextColor={theme.textMuted}
                    secureTextEntry
                    className="rounded-lg border px-3 py-2 text-sm"
                    style={{ backgroundColor: theme.input, borderColor: theme.borderStrong, color: theme.text }}
                  />
                  <View className="gap-1.5">
                    <View className="flex-row justify-between">
                      <Text className="text-xs" style={{ color: theme.textMuted }}>Strength</Text>
                      <Text className="text-xs font-semibold" style={{ color: newPw ? strengthColor : theme.textMuted }}>
                        {newPw ? pwCheck.label : "Required"}
                      </Text>
                    </View>
                    <View className="flex-row gap-1.5">
                      {[1, 2, 3, 4, 5].map((i) => (
                        <View
                          key={i}
                          className="flex-1 h-1.5 rounded-full"
                          style={{ backgroundColor: pwCheck.score >= i ? strengthColor : theme.border }}
                        />
                      ))}
                    </View>
                  </View>
                  <TextInput
                    value={confirmNewPw}
                    onChangeText={setConfirmNewPw}
                    placeholder="Confirm new password"
                    placeholderTextColor={theme.textMuted}
                    secureTextEntry
                    className="rounded-lg border px-3 py-2 text-sm"
                    style={{ backgroundColor: theme.input, borderColor: theme.borderStrong, color: theme.text }}
                  />
                  {confirmNewPw.length > 0 && newPw !== confirmNewPw ? (
                    <Text className="text-xs" style={{ color: theme.danger }}>Passwords do not match.</Text>
                  ) : null}
                  <Pressable
                    disabled={!canChangePw}
                    onPress={async () => {
                      setPwError(null);
                      setPwSuccess(null);
                      setPwSaving(true);
                      try {
                        await changePassword(currentPw, newPw);
                        setCurrentPw("");
                        setNewPw("");
                        setConfirmNewPw("");
                        setPwSuccess("Password updated securely. All older sessions were revoked.");
                      } catch (err) {
                        setPwError(err instanceof Error ? err.message : "Failed to update password.");
                      } finally {
                        setPwSaving(false);
                      }
                    }}
                    className="self-start px-4 py-2 rounded-lg"
                    style={{
                      backgroundColor: canChangePw ? theme.accent : theme.borderStrong,
                      opacity: canChangePw ? 1 : 0.6,
                    }}
                  >
                    <Text className="text-sm font-semibold" style={{ color: canChangePw ? theme.accentText : theme.textMuted }}>
                      {pwSaving ? "Updating…" : "Update Password"}
                    </Text>
                  </Pressable>
                </View>
              ) : null}
            </View>
          );
        })()}

        {tab === "themes" && (
          <View className="space-y-4">
            <View>
              <Text className="text-base font-semibold" style={{ color: theme.text }}>Themes ({themes.length})</Text>
              <Text className="text-sm" style={{ color: theme.textMuted }}>
                Choose a color theme for Pacteus. Your selection is saved automatically.
              </Text>
            </View>
            <View className="flex-row flex-wrap gap-3">
              {themes.map((t) => {
                const selected = t.id === themeId;
                return (
                  <Pressable
                    key={t.id}
                    onPress={() => setThemeId(t.id)}
                    className="flex-1 min-w-[210px] rounded-2xl p-4 border space-y-2.5"
                    style={{
                      backgroundColor: t.surface,
                      borderColor: selected ? t.accent : t.border,
                      borderWidth: selected ? 2 : 1,
                    }}
                  >
                    <View className="flex-row items-center justify-between gap-2">
                      <View className="flex-row items-center gap-2">
                        <View className="w-4 h-4 rounded-full" style={{ backgroundColor: t.accent }} />
                        <Text className="text-sm font-bold" style={{ color: t.text }}>{t.name}</Text>
                      </View>
                      <View
                        className="px-2 py-0.5 rounded-full"
                        style={{ backgroundColor: selected ? t.accentSoft : t.surfaceElevated }}
                      >
                        <Text className="text-xs font-semibold" style={{ color: selected ? t.accent : t.textMuted }}>
                          {selected ? "Active" : t.isDark ? "Dark" : "Light"}
                        </Text>
                      </View>
                    </View>
                    <Text className="text-xs" style={{ color: t.textSecondary }}>{t.tagline}</Text>
                    <View className="flex-row items-center gap-1.5 pt-1">
                      <View className="h-3.5 flex-1 rounded" style={{ backgroundColor: t.bg, borderWidth: 1, borderColor: t.border }} />
                      <View className="h-3.5 flex-1 rounded" style={{ backgroundColor: t.surfaceElevated }} />
                      <View className="h-3.5 flex-1 rounded" style={{ backgroundColor: t.accent }} />
                      <View className="h-3.5 flex-1 rounded" style={{ backgroundColor: t.success }} />
                    </View>
                  </Pressable>
                );
              })}
            </View>
          </View>
        )}

        {tab === "ai" && <LLMSettingsPanel />}
        {tab === "voice" && <VoiceSettingsPanel />}
        {tab === "screen" && <ScreenAssistantPanel />}
        {tab === "mcp" && <McpPanel />}
        {tab === "assistant" && <AgentPanel />}

        {tab === "collectors" && settings && (
          <View className="space-y-4 text-xs">
            <View className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <View className="bg-[#303030] border border-white/[0.08] rounded-xl p-3 flex items-center justify-between">
                <View className="flex-1 pr-3">
                  <View className="font-semibold text-[#ececec]">Pause All Activity Monitoring</View>
                  <View className="text-[#8e8e8e]">Stops processing desktop activity (ActivityWatch & Screenpipe) immediately.</View>
                </View>
                <Pressable
                  onPress={() => patchSetting({ monitoring_paused: !settings.monitoring_paused })}
                  className={`px-3 py-1 rounded font-medium ${settings.monitoring_paused ? "bg-amber-600/30 text-amber-200" : "bg-emerald-600/20 text-emerald-300"}`}
                >
                  {settings.monitoring_paused ? "Paused" : "Active"}
                </Pressable>
              </View>

              <View className="bg-[#303030] border border-rose-500/30 rounded-xl p-3 flex items-center justify-between">
                <View className="flex-1 pr-3">
                  <View className="font-semibold flex items-center gap-1.5 text-rose-300">
                    <AlertTriangle className="w-3.5 h-3.5" /> Emergency Override
                  </View>
                  <View className="text-[#8e8e8e]">Disables all application-control enforcement immediately.</View>
                </View>
                <Pressable
                  onPress={() => patchSetting({ emergency_override: !settings.emergency_override })}
                  className={`px-3 py-1 rounded font-medium ${settings.emergency_override ? "bg-rose-600 text-white" : "bg-[#202123] text-[#8e8e8e]"}`}
                >
                  {settings.emergency_override ? "OVERRIDE ON" : "Off"}
                </Pressable>
              </View>
            </View>

            {screenActive && (
              <View className="flex items-center gap-2 px-3 py-2 rounded-lg bg-amber-950/40 border border-amber-600/50 text-amber-200">
                <Eye className="w-4 h-4" /> Screen observation (Screenpipe OCR) is currently ACTIVE.
              </View>
            )}

            <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-2">
              <View className="flex items-center justify-between">
                <View className="font-semibold flex items-center gap-1.5 text-[#ececec]">
                  <Activity className="w-3.5 h-3.5 text-[#b4b4b4]" /> ActivityWatch
                </View>
                <Pressable
                  onPress={() => patchSetting({ activitywatch_enabled: !settings.activitywatch_enabled })}
                  className="px-2.5 py-1 rounded bg-[#303030] border border-white/[0.08] text-[#ececec]"
                >
                  {settings.activitywatch_enabled ? "Enabled" : "Disabled"}
                </Pressable>
              </View>
              <View className="flex items-center justify-between">
                <Text className="font-semibold text-[#ececec]">Screenpipe</Text>
                <Pressable
                  onPress={() => patchSetting({ screenpipe_enabled: !settings.screenpipe_enabled })}
                  className="px-2.5 py-1 rounded bg-[#303030] border border-white/[0.08] text-[#ececec]"
                >
                  {settings.screenpipe_enabled ? "Enabled (requires grant)" : "Disabled"}
                </Pressable>
              </View>
              <View className="text-[#8e8e8e]">
                Denied apps (never captured): {settings.denied_apps.join(", ")} · Retention: {settings.retention_days} days
              </View>
              <View className="text-[#8e8e8e]">
                ActivityWatch and Screenpipe run on your desktop; the Pacteus desktop app streams their data to this server.
              </View>
              {isDesktopApp() && (
                <Pressable onPress={pollNow} className="mt-1 px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] font-medium flex items-center gap-1.5">
                  <RefreshCw className="w-3.5 h-3.5" /> Sync desktop activity now
                </Pressable>
              )}
            </View>

            <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-2.5">
              <View>
                <View className="font-semibold text-[#ececec]">Pacteus Intervention Mode</View>
                <View className="text-[#8e8e8e] text-[11px]">
                  Controls routine progress-check cadence during focused tasks. Critical Constitution rules always notify immediately.
                </View>
              </View>
              <View className="grid grid-cols-3 gap-2">
                {(
                  [
                    { id: "rapid", label: "Rapid", hint: "Energetic & proactive (10–15m)" },
                    { id: "balanced", label: "Balanced", hint: "Supportive cadence (20–25m)" },
                    { id: "smooth", label: "Smooth", hint: "Calm & patient (35–40m)" },
                  ] as const
                ).map((m) => {
                  const selected = (settings.intervention_mode || "balanced") === m.id;
                  return (
                    <Pressable
                      key={m.id}
                      onPress={() => patchSetting({ intervention_mode: m.id })}
                      className={`p-2 rounded-lg border text-left transition-colors ${
                        selected
                          ? "bg-[#ececec] text-[#202123] border-[#ececec]"
                          : "bg-[#303030] text-[#ececec] border-white/[0.08] hover:bg-[#3a3a3a]"
                      }`}
                    >
                      <View className="font-semibold text-xs">{m.label}</View>
                      <View className={`text-[10px] ${selected ? "text-[#374151]" : "text-[#8e8e8e]"}`}>{m.hint}</View>
                    </Pressable>
                  );
                })}
              </View>
            </View>

            <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-2.5">
              <View>
                <View className="font-semibold text-[#ececec]">Floating Companion Window Maximum Size</View>
                <View className="text-[#8e8e8e]">Caps how wide and tall the floating chat window can expand (width 340–1600 px, height 380–1400 px).</View>
              </View>
              <View className="flex flex-wrap items-end gap-3">
                <View className="space-y-1">
                  <View className="block text-[11px] text-[#b4b4b4]">Max Width (px)</View>
                  <TextInput keyboardType="numeric"
                    value={maxWInput}
                    onChangeText={(v: string) => setMaxWInput(v)}
                    className="w-28 bg-[#303030] border border-white/[0.1] rounded-lg px-2.5 py-1.5 text-xs text-[#ececec]"
                  />
                </View>
                <View className="space-y-1">
                  <View className="block text-[11px] text-[#b4b4b4]">Max Height (px)</View>
                  <TextInput keyboardType="numeric"
                    value={maxHInput}
                    onChangeText={(v: string) => setMaxHInput(v)}
                    className="w-28 bg-[#303030] border border-white/[0.1] rounded-lg px-2.5 py-1.5 text-xs text-[#ececec]"
                  />
                </View>
                <Pressable
                   onPress={() => void saveFloatingMaxSize()}
                  className="px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] font-medium"
                >
                  Apply Max Size
                </Pressable>
              </View>
            </View>
          </View>
        )}

        {tab === "permissions" && (
          <View className="space-y-4 text-xs">
            <Text className="text-[#8e8e8e]">
              What Pacteus may do by itself. Everything is off until you allow it, and you can take it back at any time.
            </Text>
            <View className="space-y-2">
              {[
                {
                  key: "observe_screen_context",
                  label: "Read what is on my screen",
                  note: "Lets Pacteus use text from the screen recorder (Screenpipe) to understand what you are doing.",
                  allowlist: [],
                },
                {
                  key: "close_app",
                  label: "Close distracting apps",
                  note: "Politely closes only the apps on this list: Spotify, Discord, VLC.",
                  allowlist: ["Spotify", "Discord", "VLC Media Player"],
                },
                { key: "tasks.create", label: "Create and update tasks", note: "Adds and edits tasks when you ask in chat or by voice.", allowlist: [] },
                {
                  key: "finance.record_transaction",
                  label: "Record transactions",
                  note: "Writes income and expenses you mention to your finance log.",
                  allowlist: [],
                },
              ].map((perm) => {
                const granted = Boolean(grantByAction[perm.key]?.granted);
                const activeAllowlist = grantByAction[perm.key]?.allowlist || [];
                return (
                  <View key={perm.key} className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 flex flex-row items-center justify-between gap-3">
                    <View className="flex-1 space-y-0.5">
                      <View className="flex flex-row items-center gap-2">
                        <Text className="text-[#ececec] font-medium">{perm.label}</Text>
                        <Text className={`px-1.5 py-0.5 rounded text-[10px] ${granted ? "bg-emerald-600/20 text-emerald-300" : "bg-[#303030] text-[#8e8e8e]"}`}>
                          {granted ? "Allowed" : "Not allowed"}
                        </Text>
                      </View>
                      <Text className="text-[#8e8e8e]">{perm.note}</Text>
                      {activeAllowlist.length > 0 ? <Text className="text-[#8e8e8e]">Apps: {activeAllowlist.join(", ")}</Text> : null}
                    </View>
                    <Pressable
                      onPress={() => togglePermission(perm.key, granted, perm.allowlist)}
                      className={`px-3 py-1.5 rounded-lg shrink-0 border ${granted ? "bg-[#303030] border-white/[0.08]" : "bg-[#ececec] border-[#ececec]"}`}
                    >
                      <Text className={granted ? "text-[#ececec]" : "text-[#202123] font-medium"}>{granted ? "Revoke" : "Allow"}</Text>
                    </Pressable>
                  </View>
                );
              })}
            </View>

            <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-2">
              <Text className="text-[#ececec] font-medium">Control of your computer</Text>
              <Text className="text-[#8e8e8e]">
                Whether the screen assistant may click and type for you (Off, Ask each time, Automatic) has its own setting. It never types into password
                fields or presses payment buttons.
              </Text>
              <Pressable onPress={() => setTab("screen")} className="self-start px-3 py-1.5 rounded-lg bg-[#303030] border border-white/[0.08]">
                <Text className="text-[#ececec]">Open Screen assistant settings</Text>
              </Pressable>
            </View>

            <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-1">
              <Text className="text-[#ececec] font-medium">Private apps</Text>
              <Text className="text-[#8e8e8e]">
                {settings && settings.denied_apps.length > 0
                  ? `Pacteus never reads or screenshots these: ${settings.denied_apps.join(", ")}.`
                  : "No private apps are set."}
              </Text>
            </View>
          </View>
        )}

        {tab === "server" && (
          <View className="items-center">
            <ConnectScreen embedded onSaved={() => setStatusMsg("Connected to the server.")} />
          </View>
        )}
        {tab === "diagnostics" && <DiagnosticsPanel serverJson={diag} />}

        {tab === "export" && (
          <View className="space-y-4 text-xs">
            <View className="flex flex-wrap gap-2">
              <Pressable
                onPress={() => downloadBackup("json")}
                className="px-3 py-2 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] font-medium flex items-center gap-1.5"
              >
                <Download className="w-3.5 h-3.5" /> Download Full JSON Backup
              </Pressable>
              <Pressable
                onPress={() => downloadBackup("markdown")}
                className="px-3 py-2 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-[#ececec] flex items-center gap-1.5"
              >
                <Download className="w-3.5 h-3.5" /> Download Human-Readable Markdown
              </Pressable>
            </View>
            <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-2">
              <View className="font-semibold flex items-center gap-1.5 text-[#ececec]">
                <Upload className="w-3.5 h-3.5 text-emerald-400" /> Restore from JSON Backup
              </View>
              <Pressable onPress={() => void handleRestoreFile()} className="self-start px-3 py-2 rounded-lg bg-[#303030] border border-white/[0.08]">
                <Text className="text-xs text-[#ececec]">Choose backup file…</Text>
              </Pressable>
            </View>
          </View>
        )}
      </ScrollView>
    </View>
    </Modal>
  );
}
