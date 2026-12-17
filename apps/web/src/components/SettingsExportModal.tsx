"use client";

import React, { useEffect, useState } from "react";
import { Activity, AlertTriangle, Download, Eye, Lock, RefreshCw, Upload, X } from "lucide-react";
import { apiFetch, getApiBase, getCached } from "@/lib/api";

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
  const [tab, setTab] = useState<"collectors" | "permissions" | "diagnostics" | "export">("collectors");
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
  const [audits, setAudits] = useState<{ id: string; action: string; actor: string; allowed: boolean; created_at: string }[]>(
    () => getCached("/api/v1/permissions/audits?limit=25") || []
  );
  const [maxWInput, setMaxWInput] = useState<string>(() =>
    String(getCached<SettingsData>("/api/v1/settings")?.floating_max_width ?? 560)
  );
  const [maxHInput, setMaxHInput] = useState<string>(() =>
    String(getCached<SettingsData>("/api/v1/settings")?.floating_max_height ?? 760)
  );
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  async function loadAll() {
    const [st, is_, dg, gr, au] = await Promise.allSettled([
      apiFetch<SettingsData>("/api/v1/settings"),
      apiFetch<Record<string, unknown>>("/api/v1/integrations/status"),
      apiFetch<Record<string, unknown>>("/api/v1/diagnostics"),
      apiFetch<typeof grants>("/api/v1/permissions"),
      apiFetch<typeof audits>("/api/v1/permissions/audits?limit=25"),
    ]);
    if (st.status === "fulfilled") {
      setSettings(st.value);
      setMaxWInput(String(st.value.floating_max_width ?? 560));
      setMaxHInput(String(st.value.floating_max_height ?? 760));
    }
    if (is_.status === "fulfilled") setIntStatus(is_.value);
    if (dg.status === "fulfilled") setDiag(dg.value);
    if (gr.status === "fulfilled") setGrants(gr.value);
    if (au.status === "fulfilled") setAudits(au.value);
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

  async function saveFloatingMaxSize(e: React.FormEvent) {
    e.preventDefault();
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
    const res = await apiFetch<{ ingested: number; paused: boolean }>("/api/v1/integrations/poll", { method: "POST" });
    setStatusMsg(res.paused ? "Monitoring is paused." : `Polled collectors: ${res.ingested} new observation(s).`);
    await loadAll();
  }

  async function downloadBackup(format: "json" | "markdown") {
    try {
      const base = await getApiBase();
      const res = await fetch(`${base}/api/v1/export/${format}`);
      if (!res.ok) throw new Error(`Export failed (${res.status})`);
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = format === "json" ? "pacteus-backup.json" : "pacteus-backup.md";
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      setStatusMsg(`Downloaded ${link.download}`);
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : "Export failed");
    }
  }

  async function handleRestoreFile(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const parsed = JSON.parse(await file.text());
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
    <div className="fixed inset-0 z-50 bg-black/70 flex items-center justify-center p-4">
      <div className="bg-[#212121] border border-white/[0.1] rounded-2xl max-w-3xl w-full max-h-[88vh] overflow-y-auto p-5 space-y-4">
        <div className="flex items-center justify-between border-b border-white/[0.08] pb-3">
          <h3 className="text-base font-semibold flex items-center gap-2 text-[#ececec]">
            <Lock className="w-4 h-4 text-[#b4b4b4]" /> System Controls, Collectors, Permissions & Diagnostics
          </h3>
          <button onClick={onClose} className="p-1 rounded hover:bg-[#303030] text-[#b4b4b4] hover:text-white">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="flex flex-wrap gap-2 border-b border-white/[0.08] pb-2">
          {(["collectors", "permissions", "diagnostics", "export"] as const).map((t) => (
            <button
              key={t}
              onClick={() => setTab(t)}
              className={`px-3 py-1 rounded-lg text-xs capitalize transition-colors ${
                tab === t ? "bg-[#ececec] text-[#202123] font-medium" : "bg-[#303030] text-[#b4b4b4] hover:bg-[#3a3a3a]"
              }`}
            >
              {t}
            </button>
          ))}
        </div>

        {statusMsg && <div className="text-xs px-3 py-2 rounded bg-[#303030] border border-white/[0.1] text-[#ececec]">{statusMsg}</div>}

        {tab === "collectors" && settings && (
          <div className="space-y-4 text-xs">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div className="bg-[#303030] border border-white/[0.08] rounded-xl p-3 flex items-center justify-between">
                <div>
                  <div className="font-semibold text-[#ececec]">Pause All Activity Monitoring</div>
                  <div className="text-[#8e8e8e]">Stops polling ActivityWatch & Screenpipe immediately.</div>
                </div>
                <button
                  onClick={() => patchSetting({ monitoring_paused: !settings.monitoring_paused })}
                  className={`px-3 py-1 rounded font-medium ${settings.monitoring_paused ? "bg-amber-600/30 text-amber-200" : "bg-emerald-600/20 text-emerald-300"}`}
                >
                  {settings.monitoring_paused ? "Paused" : "Active"}
                </button>
              </div>

              <div className="bg-[#303030] border border-rose-500/30 rounded-xl p-3 flex items-center justify-between">
                <div>
                  <div className="font-semibold flex items-center gap-1.5 text-rose-300">
                    <AlertTriangle className="w-3.5 h-3.5" /> Emergency Override
                  </div>
                  <div className="text-[#8e8e8e]">Disables all application-control enforcement immediately.</div>
                </div>
                <button
                  onClick={() => patchSetting({ emergency_override: !settings.emergency_override })}
                  className={`px-3 py-1 rounded font-medium ${settings.emergency_override ? "bg-rose-600 text-white" : "bg-[#202123] text-[#8e8e8e]"}`}
                >
                  {settings.emergency_override ? "OVERRIDE ON" : "Off"}
                </button>
              </div>
            </div>

            {screenActive && (
              <div className="flex items-center gap-2 px-3 py-2 rounded-lg bg-amber-950/40 border border-amber-600/50 text-amber-200">
                <Eye className="w-4 h-4" /> Screen observation (Screenpipe OCR) is currently ACTIVE.
              </div>
            )}

            <div className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-2">
              <div className="flex items-center justify-between">
                <span className="font-semibold flex items-center gap-1.5 text-[#ececec]">
                  <Activity className="w-3.5 h-3.5 text-[#b4b4b4]" /> ActivityWatch ({settings.activitywatch_url})
                </span>
                <button
                  onClick={() => patchSetting({ activitywatch_enabled: !settings.activitywatch_enabled })}
                  className="px-2.5 py-1 rounded bg-[#303030] border border-white/[0.08] text-[#ececec]"
                >
                  {settings.activitywatch_enabled ? "Enabled" : "Disabled"}
                </button>
              </div>
              <div className="flex items-center justify-between">
                <span className="font-semibold text-[#ececec]">Screenpipe ({settings.screenpipe_url})</span>
                <button
                  onClick={() => patchSetting({ screenpipe_enabled: !settings.screenpipe_enabled })}
                  className="px-2.5 py-1 rounded bg-[#303030] border border-white/[0.08] text-[#ececec]"
                >
                  {settings.screenpipe_enabled ? "Enabled (requires grant)" : "Disabled"}
                </button>
              </div>
              <div className="text-[#8e8e8e]">
                Denied apps (never captured): {settings.denied_apps.join(", ")} · Retention: {settings.retention_days} days
              </div>
              <button onClick={pollNow} className="mt-1 px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] font-medium flex items-center gap-1.5">
                <RefreshCw className="w-3.5 h-3.5" /> Poll Collectors Now
              </button>
            </div>

            <div className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-2.5">
              <div>
                <div className="font-semibold text-[#ececec]">Pacteus Intervention Mode</div>
                <div className="text-[#8e8e8e] text-[11px]">
                  Controls routine progress-check cadence during focused tasks. Critical Constitution rules always notify immediately.
                </div>
              </div>
              <div className="grid grid-cols-3 gap-2">
                {(
                  [
                    { id: "rapid", label: "Rapid", hint: "Energetic & proactive (10–15m)" },
                    { id: "balanced", label: "Balanced", hint: "Supportive cadence (20–25m)" },
                    { id: "smooth", label: "Smooth", hint: "Calm & patient (35–40m)" },
                  ] as const
                ).map((m) => {
                  const selected = (settings.intervention_mode || "balanced") === m.id;
                  return (
                    <button
                      key={m.id}
                      type="button"
                      onClick={() => patchSetting({ intervention_mode: m.id })}
                      className={`p-2 rounded-lg border text-left transition-colors ${
                        selected
                          ? "bg-[#ececec] text-[#202123] border-[#ececec]"
                          : "bg-[#303030] text-[#ececec] border-white/[0.08] hover:bg-[#3a3a3a]"
                      }`}
                    >
                      <div className="font-semibold text-xs">{m.label}</div>
                      <div className={`text-[10px] ${selected ? "text-[#374151]" : "text-[#8e8e8e]"}`}>{m.hint}</div>
                    </button>
                  );
                })}
              </div>
            </div>

            <form onSubmit={saveFloatingMaxSize} className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-2.5">
              <div>
                <div className="font-semibold text-[#ececec]">Floating Companion Window Maximum Size</div>
                <div className="text-[#8e8e8e]">Caps how wide and tall the floating chat window can expand (width 340–1600 px, height 380–1400 px).</div>
              </div>
              <div className="flex flex-wrap items-end gap-3">
                <label className="space-y-1">
                  <span className="block text-[11px] text-[#b4b4b4]">Max Width (px)</span>
                  <input
                    type="number"
                    min={340}
                    max={1600}
                    value={maxWInput}
                    onChange={(e) => setMaxWInput(e.target.value)}
                    className="w-28 bg-[#303030] border border-white/[0.1] rounded-lg px-2.5 py-1.5 text-xs text-[#ececec]"
                  />
                </label>
                <label className="space-y-1">
                  <span className="block text-[11px] text-[#b4b4b4]">Max Height (px)</span>
                  <input
                    type="number"
                    min={380}
                    max={1400}
                    value={maxHInput}
                    onChange={(e) => setMaxHInput(e.target.value)}
                    className="w-28 bg-[#303030] border border-white/[0.1] rounded-lg px-2.5 py-1.5 text-xs text-[#ececec]"
                  />
                </label>
                <button
                  type="submit"
                  className="px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] font-medium"
                >
                  Apply Max Size
                </button>
              </div>
            </form>
          </div>
        )}

        {tab === "permissions" && (
          <div className="space-y-4 text-xs">
            <div className="space-y-2">
              {[
                { key: "observe_screen_context", label: "Observe Screen Context (Screenpipe OCR)", allowlist: [] },
                { key: "close_app", label: "Gracefully Close Allowlisted Apps (Spotify, Discord, VLC)", allowlist: ["Spotify", "Discord", "VLC Media Player"] },
                { key: "tasks.create", label: "Create / Update Tasks", allowlist: [] },
                { key: "finance.record_transaction", label: "Record Financial Transactions", allowlist: [] },
              ].map((perm) => {
                const granted = Boolean(grantByAction[perm.key]?.granted);
                const activeAllowlist = grantByAction[perm.key]?.allowlist || [];
                return (
                  <div key={perm.key} className="bg-[#303030] border border-white/[0.08] rounded-lg p-2.5 flex items-center justify-between gap-2">
                    <div>
                      <div className="font-medium text-[#ececec]">{perm.label}</div>
                      <div className="text-[#8e8e8e] font-mono text-[10px]">
                        {perm.key}
                        {activeAllowlist.length > 0 ? ` · allowlist: ${activeAllowlist.join(", ")}` : ""}
                      </div>
                    </div>
                    <button
                      onClick={() => togglePermission(perm.key, granted, perm.allowlist)}
                      className={`px-3 py-1 rounded shrink-0 ${granted ? "bg-emerald-600/20 text-emerald-300" : "bg-[#202123] text-[#b4b4b4]"}`}
                    >
                      {granted ? "Granted (Revoke)" : "Denied (Grant)"}
                    </button>
                  </div>
                );
              })}
            </div>

            <div className="space-y-1">
              <div className="font-semibold text-[#8e8e8e] uppercase">Recent Audit Log</div>
              <div className="max-h-44 overflow-y-auto space-y-1">
                {audits.map((a) => (
                  <div key={a.id} className="bg-[#202123] border border-white/[0.06] px-2.5 py-1.5 rounded flex justify-between text-[#ececec]">
                    <span>{a.action} ({a.actor})</span>
                    <span className={a.allowed ? "text-emerald-400" : "text-rose-400"}>{a.allowed ? "allowed" : "denied"}</span>
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}

        {tab === "diagnostics" && diag && (
          <pre className="text-[11px] bg-[#202123] border border-white/[0.08] rounded-xl p-3 text-[#b4b4b4] overflow-x-auto max-h-96">
            {JSON.stringify(diag, null, 2)}
          </pre>
        )}

        {tab === "export" && (
          <div className="space-y-4 text-xs">
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => downloadBackup("json")}
                className="px-3 py-2 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] font-medium flex items-center gap-1.5"
              >
                <Download className="w-3.5 h-3.5" /> Download Full JSON Backup
              </button>
              <button
                type="button"
                onClick={() => downloadBackup("markdown")}
                className="px-3 py-2 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-[#ececec] flex items-center gap-1.5"
              >
                <Download className="w-3.5 h-3.5" /> Download Human-Readable Markdown
              </button>
            </div>
            <div className="bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-2">
              <div className="font-semibold flex items-center gap-1.5 text-[#ececec]">
                <Upload className="w-3.5 h-3.5 text-emerald-400" /> Restore from JSON Backup
              </div>
              <input type="file" accept="application/json" onChange={handleRestoreFile} className="text-xs text-[#b4b4b4]" />
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
