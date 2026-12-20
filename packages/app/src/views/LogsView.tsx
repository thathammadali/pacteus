import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Pressable, ScrollView, Text, TextInput, View } from "../ui";
import { Activity, Check, Copy, Database, Eye, RefreshCw, Terminal } from "../ui/icons";
import { copyText } from "../lib/clipboard";
import { apiFetch, getCached } from "@pacteus/api";

interface AWBucketSummary {
  id: string;
  type?: string;
  client?: string;
  hostname?: string;
}

interface AWRawEvent {
  bucket_id: string;
  id?: string | number | null;
  timestamp?: string | null;
  duration?: number | null;
  data: Record<string, unknown>;
}

interface ScreenpipeRawItem {
  type: string;
  timestamp?: string | null;
  app_name?: string | null;
  window_name?: string | null;
  browser_url?: string | null;
  text: string;
  is_empty_ocr: boolean;
  raw: Record<string, unknown>;
}

interface CollectorLogsResponse {
  fetched_at: string;
  activitywatch: {
    endpoint: string;
    enabled: boolean;
    connected: boolean;
    error: string | null;
    buckets: AWBucketSummary[];
    raw_events: AWRawEvent[];
    service_logs: string[];
  };
  screenpipe: {
    endpoint: string;
    enabled: boolean;
    connected: boolean;
    error: string | null;
    health: Record<string, unknown> | null;
    raw_items: ScreenpipeRawItem[];
    log_file: string | null;
    service_logs: string[];
  };
  ingested: {
    cursors: {
      source: string;
      bucket_id: string;
      last_status: string;
      last_event_timestamp: string | null;
      last_poll_at: string | null;
      events_ingested: number;
      last_error: string | null;
    }[];
    observations: {
      id: string;
      source: string;
      application: string;
      window_title: string | null;
      content_label: string | null;
      duration_seconds: number;
      interpretation_label: string | null;
      observed_at: string | null;
    }[];
    poll_telemetry: {
      component: string;
      ok: boolean;
      detail_code: string | null;
      created_at: string | null;
    }[];
  };
}

const LOGS_PATH = "/api/v1/integrations/logs?limit=50";

function fmtTime(ts?: string | null): string {
  if (!ts) return "-";
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return ts;
  return d.toLocaleTimeString();
}

export function LogsView({ refreshTick = 0 }: { refreshTick?: number }) {
  const [data, setData] = useState<CollectorLogsResponse | null>(() => getCached<CollectorLogsResponse>(LOGS_PATH) ?? null);
  const [subtab, setSubtab] = useState<"activitywatch" | "screenpipe" | "ingested">("activitywatch");
  const [query, setQuery] = useState("");
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [loading, setLoading] = useState(false);
  const [polling, setPolling] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const loadLogs = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const res = await apiFetch<CollectorLogsResponse>(LOGS_PATH);
      setData(res);
      setNotice(null);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Failed to fetch raw collector logs");
    } finally {
      if (!silent) setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadLogs(Boolean(data));
  }, [refreshTick, loadLogs]);

  useEffect(() => {
    if (!autoRefresh) return;
    const id = window.setInterval(() => {
      loadLogs(true);
    }, 5000);
    return () => window.clearInterval(id);
  }, [autoRefresh, loadLogs]);

  async function pollNow() {
    setPolling(true);
    try {
      const res = await apiFetch<{ ingested: number; paused: boolean }>("/api/v1/integrations/poll", { method: "POST" });
      setNotice(res.paused ? "Monitoring is paused in Settings." : `Polled collectors: ${res.ingested} observation(s) ingested.`);
      await loadLogs(true);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Poll failed");
    } finally {
      setPolling(false);
    }
  }

  async function copyJson() {
    if (!data) return;
    try {
      await copyText(JSON.stringify(data, null, 2));
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // ignore clipboard errors
    }
  }

  const q = query.trim().toLowerCase();
  const filteredAwEvents = useMemo(() => {
    const events = data?.activitywatch.raw_events || [];
    if (!q) return events;
    return events.filter((ev) => JSON.stringify(ev).toLowerCase().includes(q));
  }, [data, q]);

  const filteredSpItems = useMemo(() => {
    const items = data?.screenpipe.raw_items || [];
    if (!q) return items;
    return items.filter((it) =>
      `${it.type} ${it.app_name || ""} ${it.window_name || ""} ${it.text || ""}`.toLowerCase().includes(q)
    );
  }, [data, q]);

  const filteredObs = useMemo(() => {
    const obs = data?.ingested.observations || [];
    if (!q) return obs;
    return obs.filter((o) =>
      `${o.source} ${o.application} ${o.window_title || ""} ${o.content_label || ""}`.toLowerCase().includes(q)
    );
  }, [data, q]);

  return (
    <View className="space-y-4">
      <View className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.08] pb-3">
        <View>
          <Text className="text-lg font-semibold text-[#ececec] flex items-center gap-2">
            <Terminal className="w-5 h-5 text-[#b4b4b4]" /> Collector & System Logs
          </Text>
          <Text className="text-xs text-[#8e8e8e]">
            Live inspection of raw ActivityWatch events, raw Screenpipe OCR/audio records, service logs, and Pacteus ingestion state.
          </Text>
        </View>

        <View className="flex flex-wrap items-center gap-2">
          <Pressable
            onPress={() => setAutoRefresh((v) => !v)}
            className={`px-2.5 py-1.5 rounded-lg border text-xs transition-colors ${
              autoRefresh
                ? "bg-[#303030] border-emerald-500/35 text-emerald-300"
                : "bg-[#303030] border-white/[0.08] text-[#b4b4b4]"
            }`}
          >
            Auto-refresh: {autoRefresh ? "5s ON" : "OFF"}
          </Pressable>
          <Pressable
            onPress={pollNow}
            disabled={polling}
            className="px-2.5 py-1.5 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-xs text-[#ececec] flex items-center gap-1.5 disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${polling ? "animate-spin" : ""}`} />
            {polling ? "Polling..." : "Poll Now"}
          </Pressable>
          <Pressable
            onPress={() => loadLogs(false)}
            disabled={loading}
            className="px-2.5 py-1.5 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-xs text-[#ececec]"
          >
            Refresh
          </Pressable>
          <Pressable
            onPress={copyJson}
            disabled={!data}
            className="px-2.5 py-1.5 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-xs text-[#b4b4b4] hover:text-[#ececec] flex items-center gap-1"
          >
            {copied ? <Check className="w-3.5 h-3.5 text-emerald-400" /> : <Copy className="w-3.5 h-3.5" />}
            {copied ? "Copied" : "Copy JSON"}
          </Pressable>
        </View>
      </View>

      {data && (
        <View className="grid grid-cols-1 md:grid-cols-3 gap-2.5 text-xs">
          <View className="bg-[#303030] border border-white/[0.08] rounded-xl p-3 flex items-center justify-between">
            <View>
              <View className="font-medium text-[#ececec] flex items-center gap-1.5">
                <Activity className="w-3.5 h-3.5 text-[#b4b4b4]" /> ActivityWatch
              </View>
              <View className="text-[11px] text-[#8e8e8e]">
                {data.activitywatch.buckets.length} bucket(s) · {data.activitywatch.raw_events.length} raw event(s)
              </View>
            </View>
            <View
              className={`px-2 py-0.5 rounded text-[10px] font-medium ${
                data.activitywatch.connected
                  ? "bg-emerald-500/15 text-emerald-300"
                  : "bg-rose-500/15 text-rose-300"
              }`}
            >
              {data.activitywatch.connected ? "Connected" : "Offline"}
            </View>
          </View>

          <View className="bg-[#303030] border border-white/[0.08] rounded-xl p-3 flex items-center justify-between">
            <View>
              <View className="font-medium text-[#ececec] flex items-center gap-1.5">
                <Eye className="w-3.5 h-3.5 text-[#b4b4b4]" /> Screenpipe
              </View>
              <View className="text-[11px] text-[#8e8e8e]">
                {data.screenpipe.raw_items.length} raw item(s) ·{" "}
                {data.screenpipe.health?.frame_status ? String(data.screenpipe.health.frame_status) : data.screenpipe.error || "-"}
              </View>
            </View>
            <View
              className={`px-2 py-0.5 rounded text-[10px] font-medium ${
                data.screenpipe.connected
                  ? "bg-emerald-500/15 text-emerald-300"
                  : "bg-rose-500/15 text-rose-300"
              }`}
            >
              {data.screenpipe.connected ? "Connected" : "Offline"}
            </View>
          </View>

          <View className="bg-[#303030] border border-white/[0.08] rounded-xl p-3 flex items-center justify-between">
            <View>
              <View className="font-medium text-[#ececec] flex items-center gap-1.5">
                <Database className="w-3.5 h-3.5 text-[#b4b4b4]" /> Ingested Observations
              </View>
              <View className="text-[11px] text-[#8e8e8e]">
                {data.ingested.observations.length} recent · {data.ingested.cursors.length} cursor(s)
              </View>
            </View>
            <Text className="text-[11px] text-[#8e8e8e]">Updated {fmtTime(data.fetched_at)}</Text>
          </View>
        </View>
      )}

      {notice && (
        <View className="bg-[#303030] border border-white/[0.1] rounded-lg px-3 py-2 text-xs text-[#ececec]">
          {notice}
        </View>
      )}

      <View className="flex flex-wrap items-center justify-between gap-2">
        <View className="flex gap-1.5">
          {(
            [
              { key: "activitywatch", label: "ActivityWatch Raw" },
              { key: "screenpipe", label: "Screenpipe Raw" },
              { key: "ingested", label: "Ingested DB & Cursors" },
            ] as const
          ).map((tab) => (
            <Pressable
              key={tab.key}
              onPress={() => setSubtab(tab.key)}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                subtab === tab.key
                  ? "bg-[#ececec] text-[#202123]"
                  : "bg-[#303030] text-[#b4b4b4] hover:bg-[#3a3a3a] hover:text-[#ececec]"
              }`}
            >
              {tab.label}
            </Pressable>
          ))}
        </View>

        <TextInput
          value={query}
          onChangeText={(v: string) => setQuery(v)}
          placeholder="Filter by app, window, OCR text, bucket..."
          className="w-full sm:w-72 bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-xs text-[#ececec] placeholder:text-[#8e8e8e] focus:outline-none focus:border-white/25"
        />
      </View>

      {subtab === "activitywatch" && data && (
        <View className="space-y-3">
          {data.activitywatch.error && (
            <View className="bg-rose-950/30 border border-rose-500/30 rounded-lg px-3 py-2 text-xs text-rose-200">
              ActivityWatch error: {data.activitywatch.error}
            </View>
          )}

          <View className="flex flex-wrap gap-1.5">
            {data.activitywatch.buckets.map((b) => (
              <View
                key={b.id}
                className="text-[11px] px-2 py-1 rounded bg-[#303030] border border-white/[0.08] text-[#b4b4b4] font-mono"
              >
                {b.id} {b.type ? `(${b.type})` : ""}
              </View>
            ))}
          </View>

          <ScrollView className="bg-[#202123] border border-white/[0.08] rounded-xl divide-y divide-white/[0.06] max-h-[420px] overflow-y-auto">
            {filteredAwEvents.length === 0 ? (
              <View className="p-4 text-xs text-[#8e8e8e]">No raw ActivityWatch events matched.</View>
            ) : (
              filteredAwEvents.map((ev, idx) => {
                const app = String(ev.data?.app || ev.data?.status || "-");
                const title = String(ev.data?.title || ev.data?.url || "");
                return (
                  <View key={`${ev.bucket_id}-${ev.id ?? idx}-${ev.timestamp}`} className="p-3 text-xs space-y-1">
                    <View className="flex items-center justify-between gap-2">
                      <View className="flex items-center gap-2 min-w-0">
                        <View className="font-mono text-[10px] px-1.5 py-0.5 rounded bg-[#303030] text-[#b4b4b4] shrink-0">
                          {ev.bucket_id}
                        </View>
                        <Text className="font-medium text-[#ececec] truncate">{app}</Text>
                      </View>
                      <View className="text-[11px] text-[#8e8e8e] font-mono shrink-0">
                        {fmtTime(ev.timestamp)} · {Math.round(Number(ev.duration || 0))}s
                      </View>
                    </View>
                    {title && <View className="text-[11px] text-[#b4b4b4] break-all">{title}</View>}
                    <View className="text-[10px] text-[#8e8e8e]">
                      <View className="cursor-pointer hover:text-[#ececec]">Raw payload</View>
                      <Text className="mt-1 p-2 rounded bg-[#303030] overflow-x-auto text-[#b4b4b4]">
                        {JSON.stringify(ev, null, 2)}
                      </Text>
                    </View>
                  </View>
                );
              })
            )}
          </ScrollView>

          <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-3">
            <View className="cursor-pointer text-xs font-medium text-[#ececec]">
              ActivityWatch & Watcher Service Logs ({data.activitywatch.service_logs.length} lines)
            </View>
            <Text className="mt-2 max-h-60 overflow-y-auto bg-[#303030] border border-white/[0.06] rounded-lg p-2.5 text-[11px] text-[#b4b4b4] font-mono whitespace-pre-wrap">
              {data.activitywatch.service_logs.length > 0
                ? data.activitywatch.service_logs.join("\n")
                : "No systemd journal lines available."}
            </Text>
          </View>
        </View>
      )}

      {subtab === "screenpipe" && data && (
        <View className="space-y-3">
          {data.screenpipe.error && (
            <View className="bg-rose-950/30 border border-rose-500/30 rounded-lg px-3 py-2 text-xs text-rose-200">
              Screenpipe error: {data.screenpipe.error}
            </View>
          )}

          {data.screenpipe.health && (
            <Text className="text-[11px] bg-[#202123] border border-white/[0.08] rounded-xl p-3 text-[#b4b4b4] overflow-x-auto">
              {JSON.stringify(data.screenpipe.health, null, 2)}
            </Text>
          )}

          <ScrollView className="bg-[#202123] border border-white/[0.08] rounded-xl divide-y divide-white/[0.06] max-h-[420px] overflow-y-auto">
            {filteredSpItems.length === 0 ? (
              <View className="p-4 text-xs text-[#8e8e8e]">No raw Screenpipe items matched.</View>
            ) : (
              filteredSpItems.map((it, idx) => (
                <View key={`${it.timestamp}-${idx}`} className="p-3 text-xs space-y-1">
                  <View className="flex items-center justify-between gap-2">
                    <View className="flex items-center gap-2 min-w-0">
                      <View className="text-[10px] px-1.5 py-0.5 rounded bg-[#303030] text-[#ececec] font-mono uppercase shrink-0">
                        {it.type}
                      </View>
                      <Text className="font-medium text-[#ececec] truncate">{it.app_name || "unknown"}</Text>
                      {it.window_name && <Text className="text-[#8e8e8e] truncate">— {it.window_name}</Text>}
                    </View>
                    <View className="text-[11px] text-[#8e8e8e] font-mono shrink-0">{fmtTime(it.timestamp)}</View>
                  </View>
                  {it.text ? (
                    <View className="text-[11px] text-[#b4b4b4] whitespace-pre-wrap line-clamp-3">{it.text}</View>
                  ) : (
                    <View className="text-[11px] text-amber-300/80 italic">(empty OCR frame captured)</View>
                  )}
                  <View className="text-[10px] text-[#8e8e8e]">
                    <View className="cursor-pointer hover:text-[#ececec]">Raw Screenpipe JSON</View>
                    <Text className="mt-1 p-2 rounded bg-[#303030] overflow-x-auto text-[#b4b4b4]">
                      {JSON.stringify(it.raw, null, 2)}
                    </Text>
                  </View>
                </View>
              ))
            )}
          </ScrollView>

          <View className="bg-[#202123] border border-white/[0.08] rounded-xl p-3">
            <View className="cursor-pointer text-xs font-medium text-[#ececec]">
              Screenpipe Daemon Log {data.screenpipe.log_file ? `(${data.screenpipe.log_file})` : ""} (
              {data.screenpipe.service_logs.length} lines)
            </View>
            <Text className="mt-2 max-h-60 overflow-y-auto bg-[#303030] border border-white/[0.06] rounded-lg p-2.5 text-[11px] text-[#b4b4b4] font-mono whitespace-pre-wrap">
              {data.screenpipe.service_logs.length > 0
                ? data.screenpipe.service_logs.join("\n")
                : "No Screenpipe log lines available."}
            </Text>
          </View>
        </View>
      )}

      {subtab === "ingested" && data && (
        <View className="space-y-4">
          <View className="bg-[#202123] border border-white/[0.08] rounded-xl overflow-hidden">
            <View className="px-3.5 py-2 border-b border-white/[0.06] text-xs font-semibold text-[#ececec]">
              Collector Cursors
            </View>
            <View className="divide-y divide-white/[0.06] text-xs">
              {data.ingested.cursors.map((c) => (
                <View key={`${c.source}:${c.bucket_id}`} className="px-3.5 py-2 flex flex-wrap items-center justify-between gap-2">
                  <View>
                    <Text className="font-medium text-[#ececec]">{c.source}</Text>{" "}
                    <Text className="font-mono text-[11px] text-[#8e8e8e]">({c.bucket_id})</Text>
                    {c.last_error && <View className="text-[11px] text-rose-300">{c.last_error}</View>}
                  </View>
                  <View className="text-[11px] text-[#b4b4b4] font-mono">
                    {c.last_status} · {c.events_ingested} events · last poll {fmtTime(c.last_poll_at)}
                  </View>
                </View>
              ))}
            </View>
          </View>

          <View className="bg-[#202123] border border-white/[0.08] rounded-xl overflow-hidden">
            <View className="px-3.5 py-2 border-b border-white/[0.06] text-xs font-semibold text-[#ececec]">
              Pacteus Activity Observations ({filteredObs.length})
            </View>
            <ScrollView className="divide-y divide-white/[0.06] max-h-80 overflow-y-auto text-xs">
              {filteredObs.map((o) => (
                <View key={o.id} className="px-3.5 py-2 flex items-center justify-between gap-3">
                  <View className="min-w-0">
                    <View className="font-medium text-[#ececec] truncate">
                      [{o.source}] {o.application} {o.content_label ? `· ${o.content_label}` : ""}
                    </View>
                    {o.window_title && <View className="text-[11px] text-[#8e8e8e] truncate">{o.window_title}</View>}
                  </View>
                  <View className="text-[11px] text-[#8e8e8e] font-mono shrink-0">
                    {o.duration_seconds}s · {fmtTime(o.observed_at)}
                  </View>
                </View>
              ))}
            </ScrollView>
          </View>
        </View>
      )}
    </View>
  );
}
