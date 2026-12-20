/**
 * Server connection model shared by web, mobile and desktop clients.
 *
 * Every client talks to the same Pacteus server (backend + database). The
 * connection (base URL + optional bearer token) is supplied by the host app via
 * `configureConnection`, so this package stays free of platform storage code.
 */
export interface Connection {
  /** Origin of the Pacteus server, e.g. `https://pacteus.example.com`. Empty string = same origin. */
  baseUrl: string;
  /** Shared API token (sent as `Authorization: Bearer <token>`). */
  token: string | null;
}

export type ConnectionResolver = () => Promise<Connection> | Connection;

let resolver: ConnectionResolver = () => ({ baseUrl: "", token: null });
let unauthorizedListeners = new Set<() => void>();

export function configureConnection(next: ConnectionResolver): void {
  resolver = next;
}

export async function getConnection(): Promise<Connection> {
  const c = await resolver();
  return { baseUrl: normalizeBaseUrl(c.baseUrl), token: c.token?.trim() ? c.token.trim() : null };
}

export function normalizeBaseUrl(raw: string): string {
  return (raw || "").trim().replace(/\/+$/, "");
}

/** Called by the client whenever the server answers 401 so the UI can ask for a token again. */
export function onUnauthorized(listener: () => void): () => void {
  unauthorizedListeners.add(listener);
  return () => {
    unauthorizedListeners.delete(listener);
  };
}

export function notifyUnauthorized(): void {
  unauthorizedListeners.forEach((l) => {
    try {
      l();
    } catch {
      /* listener errors must never break request handling */
    }
  });
}

export function toWebSocketUrl(baseUrl: string, path: string, token: string | null): string {
  const origin = normalizeBaseUrl(baseUrl);
  const wsOrigin = origin.replace(/^http/i, "ws");
  const sep = path.includes("?") ? "&" : "?";
  return `${wsOrigin}${path}${token ? `${sep}token=${encodeURIComponent(token)}` : ""}`;
}
