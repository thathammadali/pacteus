import React, { useCallback, useEffect, useState } from "react";
import { Platform } from "react-native";
import {
  apiFetch,
  type McpBundleInfo,
  type McpDiscovered,
  type McpImportPreview,
  type McpInfo,
  type McpMode,
  type McpRegistryResult,
  type McpServer,
} from "@pacteus/api";
import { Pressable, Select, SelectOption, Text, TextInput, View } from "../ui";

const errText = (e: unknown): string => {
  const raw = e instanceof Error ? e.message : String(e);
  try {
    const parsed = JSON.parse(raw);
    if (typeof parsed?.detail === "string") return parsed.detail;
  } catch {
    /* not JSON */
  }
  return raw;
};

const INPUT = "bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2 text-xs text-[#ececec]";
const BTN = "px-3 py-1.5 rounded-lg bg-[#303030] border border-white/[0.1] disabled:opacity-40";
const BTN_ON = "px-3 py-1.5 rounded-lg bg-[#ececec] disabled:opacity-40";
const CARD = "bg-[#202123] border border-white/[0.08] rounded-xl p-3 space-y-3";

type Msg = { kind: "ok" | "err"; text: string } | null;

const SERVER_MODES: [string, string][] = [
  ["auto", "Read-only tools run; others ask first"],
  ["ask", "Ask before every tool"],
  ["allow", "Run every tool without asking"],
  ["deny", "Block everything"],
];
const TOOL_MODES: [McpMode | "", string][] = [
  ["", "Server default"],
  ["allow", "Always allow"],
  ["ask", "Ask first"],
  ["deny", "Block"],
];

const commandLine = (s: McpServer) => (s.transport === "stdio" ? [s.command, ...s.args].join(" ") : s.url);

function ago(iso?: string): string {
  if (!iso) return "";
  const sec = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (sec < 60) return "just now";
  if (sec < 3600) return `${Math.round(sec / 60)} min ago`;
  if (sec < 86400) return `${Math.round(sec / 3600)} h ago`;
  return `${Math.round(sec / 86400)} d ago`;
}

/** Is the server really linked, and when was it last used. */
function HealthLine({ s, checking }: { s: McpServer; checking: boolean }) {
  const h = s.health;
  if (!h || h.state === "off") return null;
  const used = h.last_used ? `Last used: ${h.last_used.tool} ${ago(h.last_used.at)}${h.last_used.ok ? "" : " (failed)"}` : "Not used yet";
  if (h.state === "linked") {
    return (
      <Text className="text-emerald-300">
        {`● Linked · ${h.tools ?? (s.tools?.length || 0)} tools · ${used}`}
      </Text>
    );
  }
  if (h.state === "failed") {
    return (
      <View>
        <Text className="text-rose-300">● Not linked: it did not start or answer.</Text>
        {h.error ? <Text className="text-rose-200/80">{h.error.slice(0, 400)}</Text> : null}
      </View>
    );
  }
  return <Text className="text-[#8e8e8e]">{checking ? "○ Checking…" : "○ Not checked yet"}</Text>;
}

/** Settings → MCP: use the tool servers other assistants use (Claude Desktop, Claude Code, Cursor, VS Code), and say what they may do. */
export function McpPanel() {
  const [info, setInfo] = useState<McpInfo | null>(null);
  const [found, setFound] = useState<McpDiscovered["found"]>([]);
  const [msg, setMsg] = useState<Msg>(null);
  const [busy, setBusy] = useState(false);

  const [text, setText] = useState("");
  const [preview, setPreview] = useState<McpImportPreview | null>(null);
  const [bundlePath, setBundlePath] = useState("");
  const [bundle, setBundle] = useState<McpBundleInfo | null>(null);
  const [bundleFile, setBundleFile] = useState<File | null>(null);
  const [bundleVals, setBundleVals] = useState<Record<string, string>>({});
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<McpRegistryResult[] | null>(null);

  const [confirmOn, setConfirmOn] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [testing, setTesting] = useState<string | null>(null);
  const [newVal, setNewVal] = useState<Record<string, string>>({});

  const load = useCallback(async () => {
    try {
      setInfo(await apiFetch<McpInfo>("/api/v1/mcp"));
      setFound((await apiFetch<McpDiscovered>("/api/v1/mcp/discover")).found);
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    }
  }, []);
  const [checking, setChecking] = useState(false);
  const checkAll = useCallback(async () => {
    setChecking(true);
    try {
      await apiFetch("/api/v1/mcp/health", { method: "POST" });
      setInfo(await apiFetch<McpInfo>("/api/v1/mcp"));
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    } finally {
      setChecking(false);
    }
  }, []);
  useEffect(() => {
    void load().then(() => checkAll());
  }, [load, checkAll]);

  async function run<T>(fn: () => Promise<T>, ok?: (r: T) => string) {
    setBusy(true);
    setMsg(null);
    try {
      const r = await fn();
      if (ok) setMsg({ kind: "ok", text: ok(r) });
      await load();
      return r;
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    } finally {
      setBusy(false);
    }
    return undefined;
  }

  const put = (name: string, body: object) => apiFetch<McpServer>(`/api/v1/mcp/servers/${name}`, { method: "PUT", body: JSON.stringify(body) });

  async function previewImport(body: { text?: string; source?: string }) {
    const r = await run(() => apiFetch<McpImportPreview>("/api/v1/mcp/import/preview", { method: "POST", body: JSON.stringify(body) }));
    if (r) setPreview({ ...r, where: body.source ? `source:${body.source}` : r.where });
  }

  async function doImport() {
    if (!preview) return;
    const body = preview.where.startsWith("source:") ? { source: preview.where.slice(7) } : { text };
    await run(
      () => apiFetch<{ added: string[]; already_there: string[] }>("/api/v1/mcp/import", { method: "POST", body: JSON.stringify(body) }),
      (r) => `${r.added.length} added (switched off). ${r.already_there.length ? `${r.already_there.length} were already here.` : ""}`
    );
    setPreview(null);
    setText("");
  }

  async function inspectBundle() {
    const r = await run(() => apiFetch<McpBundleInfo>("/api/v1/mcp/bundles/inspect", { method: "POST", body: JSON.stringify({ path: bundlePath.trim() }) }));
    if (r) {
      setBundle(r);
      setBundleFile(null);
      setBundleVals({});
    }
  }

  function pickBundleFile() {
    if (Platform.OS !== "web" || typeof document === "undefined") return;
    const input = document.createElement("input");
    input.type = "file";
    input.accept = ".mcpb,.dxt";
    input.onchange = async () => {
      const f = input.files?.[0];
      if (!f) return;
      const r = await run(() =>
        apiFetch<McpBundleInfo>("/api/v1/mcp/bundles/upload/inspect", { method: "POST", body: f, headers: { "Content-Type": "application/octet-stream" } })
      );
      if (r) {
        setBundle(r);
        setBundleFile(f);
        setBundleVals({});
      }
    };
    input.click();
  }

  async function installBundle() {
    if (!bundle) return;
    const config: Record<string, unknown> = {};
    for (const c of bundle.user_config) {
      const v = (bundleVals[c.key] ?? "").trim();
      if (!v) continue;
      config[c.key] = c.type === "boolean" ? v === "true" : c.multiple ? v.split(",").map((x) => x.trim()) : v;
    }
    const r = await run(
      () =>
        bundleFile
          ? apiFetch<{ warnings: string[] }>("/api/v1/mcp/bundles/upload/install", {
              method: "POST",
              body: bundleFile,
              headers: { "Content-Type": "application/octet-stream", "X-Bundle-Config": JSON.stringify(config) },
            })
          : apiFetch<{ warnings: string[] }>("/api/v1/mcp/bundles/install", { method: "POST", body: JSON.stringify({ path: bundlePath.trim(), config }) }),
      () => `${bundle.title} installed. It is switched off until you turn it on.`
    );
    if (r) {
      setBundle(null);
      setBundlePath("");
      setBundleFile(null);
    }
  }

  async function search() {
    const r = await run(() => apiFetch<{ results: McpRegistryResult[] }>(`/api/v1/mcp/registry?q=${encodeURIComponent(query.trim())}`));
    if (r) setResults(r.results);
  }

  async function addFromRegistry(server: Record<string, unknown>) {
    await run(() => apiFetch("/api/v1/mcp/servers", { method: "POST", body: JSON.stringify(server) }), () => "Added, switched off. Fill in anything it needs, then turn it on.");
  }

  async function test(name: string) {
    setTesting(name);
    setMsg(null);
    try {
      const r = await apiFetch<{ ok: boolean; error: string }>(`/api/v1/mcp/servers/${name}/test`, { method: "POST" });
      setMsg(r.ok ? { kind: "ok", text: `${name} started and answered.` } : { kind: "err", text: r.error });
      await load();
    } catch (e) {
      setMsg({ kind: "err", text: errText(e) });
    } finally {
      setTesting(null);
    }
  }

  if (!info) return <Text className="text-xs text-[#8e8e8e]">{msg ? msg.text : "Loading…"}</Text>;
  const rt = info.runtimes;

  return (
    <View className="space-y-4 text-xs">
      <View className={CARD}>
        <Text className="text-[#ececec] font-medium">Tools from other assistants (MCP)</Text>
        <Text className="text-[#b4b4b4]">
          MCP servers are small programs that give an assistant abilities: reading your browser tabs, files, calendars… The same servers work in Claude
          Desktop, Claude Code, Cursor and VS Code, and they work here. A server is a program that runs as you, so nothing imported is switched on
          until you do it, and tools that can change things ask first.
        </Text>
        <Text className="text-[#8e8e8e]">
          Needed to run most servers: Node.js {rt.node ? "✓" : "✗ not found"} · uv {rt.uvx ? "✓" : "– not found"} · Docker {rt.docker ? "✓" : "– not found"}
        </Text>
        <View className="flex flex-row items-center gap-2">
          <Pressable onPress={() => void checkAll()} disabled={checking} className={BTN}>
            <Text className="text-[#ececec]">{checking ? "Checking every server…" : "Check connections"}</Text>
          </Pressable>
          <Text className="text-[#8e8e8e]">Starts each switched-on server and asks for its tools. Nothing is run.</Text>
        </View>
        {msg ? <Text className={msg.kind === "ok" ? "text-emerald-300" : "text-rose-300"}>{msg.text}</Text> : null}
      </View>

      {info.servers.map((s) => (
        <View key={s.name} className={CARD}>
          <View className="flex flex-row items-start gap-2">
            {confirmOn === s.name ? null : (
              <Pressable
                onPress={() => (s.enabled ? void run(() => put(s.name, { enabled: false })) : setConfirmOn(s.name))}
                disabled={busy}
                className={s.enabled ? BTN_ON : BTN}
              >
                <Text className={s.enabled ? "text-[#202123]" : "text-[#ececec]"}>{s.enabled ? "On" : "Off"}</Text>
              </Pressable>
            )}
            <View className="flex-1">
              <Text className="text-[#ececec]">
                {s.title || s.name}
                <Text className="text-[#8e8e8e]">{`  ${s.name} · ${s.source}${s.running ? " · running" : ""}`}</Text>
              </Text>
              {s.description ? <Text className="text-[#8e8e8e]">{s.description}</Text> : null}
              <Text className="text-[#8e8e8e]">{commandLine(s)}</Text>
              <HealthLine s={s} checking={checking} />
              {s.needs_input.length ? (
                <Text className="text-amber-200">Needs {s.needs_input.join(", ")} (copied from another editor). Replace it below before turning this on.</Text>
              ) : null}
            </View>
            <Pressable onPress={() => setOpen(open === s.name ? null : s.name)} className={BTN}>
              <Text className="text-[#ececec]">{open === s.name ? "Close" : "Details"}</Text>
            </Pressable>
          </View>

          {confirmOn === s.name ? (
            <View className="space-y-2 border border-amber-400/40 rounded-lg p-2">
              <Text className="text-amber-100">
                Turning this on lets Pacteus run the following on your computer, as you:
              </Text>
              <Text className="text-[#ececec]">{commandLine(s)}</Text>
              <View className="flex flex-row gap-2">
                <Pressable
                  onPress={() => {
                    setConfirmOn(null);
                    void run(() => put(s.name, { enabled: true }));
                  }}
                  className={BTN_ON}
                >
                  <Text className="text-[#202123] font-medium">I trust it, turn on</Text>
                </Pressable>
                <Pressable onPress={() => setConfirmOn(null)} className={BTN}>
                  <Text className="text-[#ececec]">Cancel</Text>
                </Pressable>
              </View>
            </View>
          ) : null}

          {open === s.name ? (
            <View className="space-y-3">
              {Object.keys({ ...s.env, ...s.headers }).length ? (
                <View className="space-y-1">
                  <Text className="text-[#b4b4b4]">Settings and secrets (values are never shown)</Text>
                  {[...Object.entries(s.env).map(([k, set]) => ({ k, set, kind: "env" as const })), ...Object.entries(s.headers).map(([k, set]) => ({ k, set, kind: "headers" as const }))].map(({ k, set, kind }) => (
                    <View key={`${kind}${k}`} className="flex flex-row items-center gap-2">
                      <Text className="w-40 text-[#ececec]">{k}</Text>
                      <Text className="w-14 text-[#8e8e8e]">{set ? "set" : "empty"}</Text>
                      <TextInput
                        value={newVal[`${s.name}:${k}`] ?? ""}
                        onChangeText={(v) => setNewVal({ ...newVal, [`${s.name}:${k}`]: v })}
                        placeholder="new value"
                        secureTextEntry={s.secret_names.includes(k)}
                        className={`${INPUT} flex-1`}
                      />
                      <Pressable
                        disabled={busy || !newVal[`${s.name}:${k}`]}
                        onPress={() => {
                          const v = newVal[`${s.name}:${k}`];
                          setNewVal({ ...newVal, [`${s.name}:${k}`]: "" });
                          void run(() => put(s.name, { [kind]: { [k]: v } }), () => `${k} saved.`);
                        }}
                        className={BTN}
                      >
                        <Text className="text-[#ececec]">Save</Text>
                      </Pressable>
                    </View>
                  ))}
                </View>
              ) : null}

              <View className="space-y-1">
                <Text className="text-[#b4b4b4]">What may run</Text>
                <Select value={s.policy.default} onValueChange={(v) => void run(() => put(s.name, { policy: { ...s.policy, default: v } }))}>
                  {SERVER_MODES.map(([v, l]) => (
                    <SelectOption key={v} value={v}>
                      {l}
                    </SelectOption>
                  ))}
                </Select>
                <Text className="text-[#8e8e8e]">
                  “Read-only” is what the server says about itself. It decides how much Pacteus asks, not what a bad server could do.
                </Text>
              </View>

              <View className="flex flex-row gap-2">
                <Pressable onPress={() => void test(s.name)} disabled={!s.enabled || testing === s.name} className={BTN}>
                  <Text className="text-[#ececec]">{testing === s.name ? "Starting…" : s.tools ? "Restart and list tools" : "Start and list tools"}</Text>
                </Pressable>
                <Pressable
                  onPress={() => void run(() => apiFetch(`/api/v1/mcp/servers/${s.name}`, { method: "DELETE" }), () => `${s.name} removed.`)}
                  disabled={busy}
                  className={BTN}
                >
                  <Text className="text-rose-300">Remove</Text>
                </Pressable>
              </View>
              {!s.enabled ? <Text className="text-[#8e8e8e]">Turn it on to start it and see its tools.</Text> : null}

              {s.tools?.map((t) => (
                <View key={t.name} className="flex flex-row items-start gap-2">
                  <View className="flex-1">
                    <Text className="text-[#ececec]">
                      {t.name}
                      <Text className="text-[#8e8e8e]">{t.read_only ? "  read-only" : t.destructive ? "  can change or delete" : ""}</Text>
                    </Text>
                    <Text className="text-[#8e8e8e]">{t.description.slice(0, 160)}</Text>
                  </View>
                  <View className="w-40">
                    <Select
                      value={s.policy.tools[t.name] ?? ""}
                      onValueChange={(v) => {
                        const tools = { ...s.policy.tools };
                        if (v) tools[t.name] = v as McpMode;
                        else delete tools[t.name];
                        void run(() => put(s.name, { policy: { ...s.policy, tools } }));
                      }}
                    >
                      {TOOL_MODES.map(([v, l]) => (
                        <SelectOption key={v} value={v}>
                          {v === "" ? `${l} (${t.decision === "allow" ? "runs" : t.decision === "ask" ? "asks" : "blocked"})` : l}
                        </SelectOption>
                      ))}
                    </Select>
                  </View>
                </View>
              ))}
            </View>
          ) : null}
        </View>
      ))}
      {info.servers.length === 0 ? <Text className="text-[#8e8e8e]">No MCP servers yet. Bring yours over below.</Text> : null}

      <View className={CARD}>
        <Text className="text-[#ececec] font-medium">Bring your servers over</Text>
        {found.length ? (
          <View className="space-y-1">
            <Text className="text-[#b4b4b4]">Found on this computer:</Text>
            {found.map((f) => (
              <View key={f.id} className="flex flex-row items-center gap-2">
                <Text className="flex-1 text-[#ececec]">
                  {f.label}
                  <Text className="text-[#8e8e8e]">{`  ${f.servers.length ? f.servers.join(", ") : f.problems[0] ?? ""}`}</Text>
                </Text>
                <Pressable onPress={() => void previewImport({ source: f.id })} disabled={busy || !f.servers.length} className={BTN}>
                  <Text className="text-[#ececec]">Review</Text>
                </Pressable>
              </View>
            ))}
          </View>
        ) : (
          <Text className="text-[#8e8e8e]">No other assistants' config files were found here. Paste one below.</Text>
        )}
        <Text className="text-[#b4b4b4]">Or paste a config (claude_desktop_config.json, .mcp.json, mcp.json…)</Text>
        <TextInput value={text} onChangeText={setText} multiline rows={5} placeholder='{"mcpServers": { … }}' className={INPUT} />
        <Pressable onPress={() => void previewImport({ text })} disabled={busy || !text.trim()} className={`${BTN} self-start`}>
          <Text className="text-[#ececec]">Review</Text>
        </Pressable>

        {preview ? (
          <View className="space-y-2 border border-white/[0.1] rounded-lg p-2">
            {preview.servers.map((s) => (
              <View key={s.name}>
                <Text className="text-[#ececec]">
                  {s.name}
                  <Text className="text-[#8e8e8e]">{s.exists ? "  already here, will be skipped" : ""}</Text>
                </Text>
                <Text className="text-[#8e8e8e]">{commandLine(s)}</Text>
                {(preview.notes[s.name] ?? []).map((n, i) => (
                  <Text key={i} className="text-amber-200/90">{`• ${n}`}</Text>
                ))}
              </View>
            ))}
            {preview.problems.map((p, i) => (
              <Text key={i} className="text-rose-300">{p}</Text>
            ))}
            <View className="flex flex-row gap-2">
              <Pressable onPress={() => void doImport()} disabled={busy || !preview.servers.length} className={BTN_ON}>
                <Text className="text-[#202123] font-medium">Add {preview.servers.length} (switched off)</Text>
              </Pressable>
              <Pressable onPress={() => setPreview(null)} className={BTN}>
                <Text className="text-[#ececec]">Cancel</Text>
              </Pressable>
            </View>
          </View>
        ) : null}
      </View>

      <View className={CARD}>
        <Text className="text-[#ececec] font-medium">Install an extension file (.mcpb)</Text>
        <Text className="text-[#8e8e8e]">The one-click extension format Claude Desktop uses. Pacteus reads it, asks for its settings, and unpacks it. It does not run until you turn it on.</Text>
        <View className="flex flex-row gap-2">
          <TextInput value={bundlePath} onChangeText={setBundlePath} placeholder="/path/to/extension.mcpb (on the computer that runs Pacteus)" className={`${INPUT} flex-1`} />
          <Pressable onPress={() => void inspectBundle()} disabled={busy || !bundlePath.trim()} className={BTN}>
            <Text className="text-[#ececec]">Open</Text>
          </Pressable>
          {Platform.OS === "web" ? (
            <Pressable onPress={pickBundleFile} disabled={busy} className={BTN}>
              <Text className="text-[#ececec]">Choose file…</Text>
            </Pressable>
          ) : null}
        </View>
        {bundle ? (
          <View className="space-y-2 border border-white/[0.1] rounded-lg p-2">
            <Text className="text-[#ececec]">
              {bundle.title} <Text className="text-[#8e8e8e]">{`v${bundle.version} · ${bundle.server_type}${bundle.author ? ` · by ${bundle.author}` : ""}`}</Text>
            </Text>
            <Text className="text-[#8e8e8e]">{bundle.description}</Text>
            {bundle.tools.length ? <Text className="text-[#8e8e8e]">{`Tools: ${bundle.tools.join(", ")}`}</Text> : null}
            {bundle.problems.map((p, i) => (
              <Text key={i} className="text-rose-300">{p}</Text>
            ))}
            {bundle.warnings.map((p, i) => (
              <Text key={i} className="text-amber-200/90">{`• ${p}`}</Text>
            ))}
            {bundle.user_config.map((c) => (
              <View key={c.key} className="space-y-1">
                <Text className="text-[#b4b4b4]">
                  {c.title}
                  {c.required ? " *" : ""}
                </Text>
                {c.description ? <Text className="text-[#8e8e8e]">{c.description}</Text> : null}
                <TextInput
                  value={bundleVals[c.key] ?? ""}
                  onChangeText={(v) => setBundleVals({ ...bundleVals, [c.key]: v })}
                  placeholder={c.default != null ? String(c.default) : c.multiple ? "comma separated" : ""}
                  secureTextEntry={c.sensitive}
                  className={INPUT}
                />
              </View>
            ))}
            <View className="flex flex-row gap-2">
              <Pressable onPress={() => void installBundle()} disabled={busy || bundle.problems.length > 0} className={BTN_ON}>
                <Text className="text-[#202123] font-medium">Install</Text>
              </Pressable>
              <Pressable onPress={() => setBundle(null)} className={BTN}>
                <Text className="text-[#ececec]">Cancel</Text>
              </Pressable>
            </View>
          </View>
        ) : null}
      </View>

      <View className={CARD}>
        <Text className="text-[#ececec] font-medium">Find servers</Text>
        <Text className="text-[#8e8e8e]">Searches the official MCP Registry (registry.modelcontextprotocol.io). Needs internet. Anything you add is switched off.</Text>
        <View className="flex flex-row gap-2">
          <TextInput value={query} onChangeText={setQuery} onSubmitEditing={() => void search()} placeholder="firefox, files, calendar…" className={`${INPUT} flex-1`} />
          <Pressable onPress={() => void search()} disabled={busy || !query.trim()} className={BTN}>
            <Text className="text-[#ececec]">Search</Text>
          </Pressable>
        </View>
        {results?.length === 0 ? <Text className="text-[#8e8e8e]">Nothing found.</Text> : null}
        {results?.map((r) => (
          <View key={r.name} className="space-y-1">
            <Text className="text-[#ececec]">
              {r.name}
              <Text className="text-[#8e8e8e]">{`  v${r.version}`}</Text>
            </Text>
            <Text className="text-[#8e8e8e]">{r.description}</Text>
            <View className="flex flex-row flex-wrap gap-2">
              {r.options.length === 0 ? <Text className="text-[#8e8e8e]">No way to run it from here (no npm, PyPI, Docker or remote entry).</Text> : null}
              {r.options.map((o, i) => (
                <Pressable key={i} onPress={() => void addFromRegistry(o.server)} disabled={busy} className={BTN}>
                  <Text className="text-[#ececec]">{o.label}</Text>
                </Pressable>
              ))}
            </View>
          </View>
        ))}
      </View>
    </View>
  );
}
