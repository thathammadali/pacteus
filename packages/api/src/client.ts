import { getConnection, normalizeBaseUrl, notifyUnauthorized, toWebSocketUrl } from "./connection";

export class ApiError extends Error {
  readonly status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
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
    if (key.startsWith(prefix)) getCache.delete(key);
  }
}

const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

async function fetchWithTimeout(url: string, init: RequestInit, timeoutMs: number): Promise<Response> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...init, signal: init.signal ?? controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

async function buildRequest(path: string, init?: RequestInit): Promise<{ url: string; init: RequestInit; method: string }> {
  const method = (init?.method || "GET").toUpperCase();
  const { baseUrl, token } = await getConnection();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...((init?.headers as Record<string, string> | undefined) || {}),
  };
  if (token) headers.Authorization = `Bearer ${token}`;
  return { url: `${baseUrl}${path}`, method, init: { ...init, method, headers } };
}

async function toApiError(res: Response): Promise<ApiError> {
  if (res.status === 401) notifyUnauthorized();
  const text = await res.text().catch(() => "");
  return new ApiError(text || `Request failed (${res.status})`, res.status);
}

export async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const req = await buildRequest(path, init);

  if (req.method === "GET") {
    const key = `${path}`;
    const existing = inflightGets.get(key);
    if (existing) return existing as Promise<T>;
    const task = (async () => {
      let lastErr: unknown;
      for (let attempt = 0; attempt < 2; attempt++) {
        try {
          const res = await fetchWithTimeout(req.url, req.init, 15000);
          if (res.status >= 500 && attempt === 0) {
            await sleep(150);
            continue;
          }
          if (!res.ok) throw await toApiError(res);
          const data = (await res.json()) as T;
          getCache.set(path, { data, ts: Date.now() });
          return data;
        } catch (err) {
          lastErr = err;
          if (err instanceof ApiError && err.status < 500) throw err;
          if (attempt === 0) {
            await sleep(150);
            continue;
          }
        }
      }
      throw lastErr instanceof Error ? lastErr : new Error("Request failed");
    })();
    inflightGets.set(key, task);
    try {
      return await task;
    } finally {
      inflightGets.delete(key);
    }
  }

  const res = await fetchWithTimeout(req.url, req.init, 90000);
  if (!res.ok) throw await toApiError(res);
  const text = await res.text();
  invalidateCache();
  return (text ? JSON.parse(text) : undefined) as T;
}

/** Fetch a non-JSON resource (e.g. an export bundle) with auth applied. */
export async function apiFetchText(path: string, init?: RequestInit): Promise<string> {
  const req = await buildRequest(path, init);
  const res = await fetchWithTimeout(req.url, req.init, 90000);
  if (!res.ok) throw await toApiError(res);
  return res.text();
}

/** Fetch a binary resource (e.g. synthesized speech) with auth applied. */
export async function apiFetchBlob(path: string, init?: RequestInit): Promise<Blob | null> {
  const req = await buildRequest(path, init);
  const res = await fetchWithTimeout(req.url, req.init, 90000);
  if (res.status === 204) return null;
  if (!res.ok) throw await toApiError(res);
  return res.blob();
}

export interface ServerProbe {
  ok: boolean;
  status: "ok" | "unauthorized" | "unreachable" | "error";
  authRequired: boolean;
  message?: string;
}

/** Check a candidate connection without touching the stored one. */
export async function probeServer(baseUrl: string, token: string | null): Promise<ServerProbe> {
  const origin = normalizeBaseUrl(baseUrl);
  try {
    const res = await fetchWithTimeout(
      `${origin}/api/v1/health`,
      { headers: token ? { Authorization: `Bearer ${token}` } : {} },
      8000,
    );
    if (res.status === 401) {
      return { ok: false, status: "unauthorized", authRequired: true, message: "The server rejected this token." };
    }
    if (!res.ok) return { ok: false, status: "error", authRequired: false, message: `Server answered ${res.status}.` };
    const body = (await res.json().catch(() => ({}))) as { auth_required?: boolean; authenticated?: boolean };
    // /health is public: a server that needs a token still answers 200 but reports authenticated=false.
    if (body.auth_required && body.authenticated === false) {
      return {
        ok: false,
        status: "unauthorized",
        authRequired: true,
        message: token ? "The server rejected this token." : "This server needs an API token.",
      };
    }
    return { ok: true, status: "ok", authRequired: Boolean(body.auth_required) };
  } catch (err) {
    return {
      ok: false,
      status: "unreachable",
      authRequired: false,
      message: err instanceof Error ? err.message : "Could not reach the server.",
    };
  }
}

export interface DomainEvent {
  event_type: string;
  data?: unknown;
  [key: string]: unknown;
}

export interface EventSubscription {
  close(): void;
}

/**
 * Realtime server -> client events over WebSocket (`/api/v1/events/ws`).
 * Reconnects with exponential backoff; works identically on web, React Native and Tauri.
 */
export function subscribeEvents(
  handler: (event: DomainEvent) => void,
  onStatus?: (connected: boolean) => void,
): EventSubscription {
  let socket: WebSocket | null = null;
  let closed = false;
  let attempt = 0;
  let retryTimer: ReturnType<typeof setTimeout> | null = null;

  const connect = async () => {
    if (closed) return;
    const { baseUrl, token } = await getConnection();
    if (closed) return;
    let url: string;
    try {
      const origin =
        baseUrl || (typeof location !== "undefined" && location.origin ? location.origin : "http://127.0.0.1:18420");
      url = toWebSocketUrl(origin, "/api/v1/events/ws", token);
    } catch {
      return;
    }
    try {
      socket = new WebSocket(url);
    } catch {
      schedule();
      return;
    }
    socket.onopen = () => {
      attempt = 0;
      onStatus?.(true);
    };
    socket.onmessage = (msg: { data?: unknown }) => {
      try {
        const parsed = JSON.parse(String(msg.data)) as DomainEvent;
        if (parsed && typeof parsed === "object") handler(parsed);
      } catch {
        /* ignore malformed event payloads */
      }
    };
    socket.onclose = () => {
      onStatus?.(false);
      schedule();
    };
    socket.onerror = () => {
      try {
        socket?.close();
      } catch {
        /* already closed */
      }
    };
  };

  const schedule = () => {
    if (closed || retryTimer) return;
    const delay = Math.min(15000, 500 * 2 ** attempt++);
    retryTimer = setTimeout(() => {
      retryTimer = null;
      void connect();
    }, delay);
  };

  void connect();

  return {
    close() {
      closed = true;
      if (retryTimer) clearTimeout(retryTimer);
      try {
        socket?.close();
      } catch {
        /* noop */
      }
    },
  };
}

export function formatMinorMoney(minor: number, currency = "PKR"): string {
  const major = (minor / 100).toLocaleString("en-US", {
    minimumFractionDigits: minor % 100 === 0 ? 0 : 2,
    maximumFractionDigits: 2,
  });
  return `${currency} ${major}`;
}
