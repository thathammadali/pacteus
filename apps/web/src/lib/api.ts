export const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:18420";

let cachedRuntimeApiBase: string | null = null;

export async function getApiBase(): Promise<string> {
  if (cachedRuntimeApiBase) return cachedRuntimeApiBase;
  if (typeof window !== "undefined") {
    const tauriInvoke = (
      window as unknown as { __TAURI__?: { core?: { invoke?: (cmd: string) => Promise<{ api_base?: string }> } } }
    ).__TAURI__?.core?.invoke;
    if (tauriInvoke) {
      try {
        const cfg = await tauriInvoke("get_config");
        if (cfg?.api_base) {
          cachedRuntimeApiBase = cfg.api_base;
          return cachedRuntimeApiBase;
        }
      } catch {
        // Fallback to default local backend port
      }
    }
  }
  return API_BASE;
}

const getCache = new Map<string, { data: unknown; ts: number }>();
const inflightGets = new Map<string, Promise<unknown>>();

export function getCached<T>(path: string): T | undefined {
  const entry = getCache.get(path);
  return entry ? (entry.data as T) : undefined;
}

export function invalidateCache(prefix?: string): void {
  if (!prefix) {
    getCache.clear();
    return;
  }
  for (const key of getCache.keys()) {
    if (key.startsWith(prefix)) {
      getCache.delete(key);
    }
  }
}

async function fetchWithTimeout(url: string, init: RequestInit, timeoutMs: number): Promise<Response> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, {
      ...init,
      signal: init.signal ?? controller.signal,
      cache: "no-store",
    });
  } finally {
    window.clearTimeout(timer);
  }
}

export async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const method = (init?.method || "GET").toUpperCase();
  const base = await getApiBase();
  const url = `${base}${path}`;
  const reqInit: RequestInit = {
    ...init,
    method,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
  };

  if (method === "GET") {
    const existing = inflightGets.get(path);
    if (existing) {
      return existing as Promise<T>;
    }
    const task = (async () => {
      let lastErr: unknown;
      for (let attempt = 0; attempt < 2; attempt++) {
        try {
          const res = await fetchWithTimeout(url, reqInit, 15000);
          if (res.status >= 500 && attempt === 0) {
            await new Promise((r) => window.setTimeout(r, 150));
            continue;
          }
          if (!res.ok) {
            const text = await res.text();
            throw new Error(text || `Request failed (${res.status})`);
          }
          const data = (await res.json()) as T;
          getCache.set(path, { data, ts: Date.now() });
          return data;
        } catch (err) {
          lastErr = err;
          if (attempt === 0) {
            await new Promise((r) => window.setTimeout(r, 150));
            continue;
          }
        }
      }
      throw lastErr instanceof Error ? lastErr : new Error("Request failed");
    })();

    inflightGets.set(path, task);
    try {
      return await task;
    } finally {
      inflightGets.delete(path);
    }
  }

  const res = await fetchWithTimeout(url, reqInit, 90000);
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || `Request failed (${res.status})`);
  }
  const data = (await res.json()) as T;
  invalidateCache();
  return data;
}

export function formatMinorMoney(minor: number, currency = "PKR"): string {
  const major = (minor / 100).toLocaleString("en-US", {
    minimumFractionDigits: minor % 100 === 0 ? 0 : 2,
    maximumFractionDigits: 2,
  });
  return `${currency} ${major}`;
}
