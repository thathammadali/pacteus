import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { Platform } from "react-native";
import AsyncStorage from "@react-native-async-storage/async-storage";
import * as SecureStore from "expo-secure-store";
import {
  configureConnection,
  normalizeBaseUrl,
  onUnauthorized,
  probeServer,
  type Connection,
  type ServerProbe,
} from "@pacteus/api";
import { invokeDesktop, isDesktopApp, type DesktopConfig } from "./native";

const BASE_KEY = "pacteus.server.baseUrl";
const TOKEN_KEY = "pacteus.server.token";

async function readToken(): Promise<string | null> {
  try {
    if (Platform.OS === "web") return await AsyncStorage.getItem(TOKEN_KEY);
    return await SecureStore.getItemAsync(TOKEN_KEY);
  } catch {
    return null;
  }
}

async function writeToken(token: string | null): Promise<void> {
  try {
    if (Platform.OS === "web") {
      if (token) await AsyncStorage.setItem(TOKEN_KEY, token);
      else await AsyncStorage.removeItem(TOKEN_KEY);
      return;
    }
    if (token) await SecureStore.setItemAsync(TOKEN_KEY, token);
    else await SecureStore.deleteItemAsync(TOKEN_KEY);
  } catch {
    /* secure storage unavailable (e.g. simulator without keychain) */
  }
}

/** The environment default: same origin when served by the server, otherwise EXPO_PUBLIC_API_URL. */
function environmentBase(): string {
  const fromEnv = process.env.EXPO_PUBLIC_API_URL;
  if (fromEnv) return normalizeBaseUrl(fromEnv);
  if (Platform.OS === "web" && typeof location !== "undefined" && /^https?:$/.test(location.protocol)) {
    // Served by the Pacteus server itself (static web build) -> same origin.
    return "";
  }
  return "";
}

async function loadConnection(): Promise<{ conn: Connection; configured: boolean }> {
  if (isDesktopApp()) {
    const cfg = await invokeDesktop<DesktopConfig>("get_config");
    const base = normalizeBaseUrl(cfg?.api_base ?? "");
    return { conn: { baseUrl: base, token: cfg?.token ?? null }, configured: Boolean(base) };
  }
  const [storedBase, token] = await Promise.all([AsyncStorage.getItem(BASE_KEY), readToken()]);
  const env = environmentBase();
  const base = normalizeBaseUrl(storedBase ?? env);
  const sameOriginWeb = Platform.OS === "web" && !base && environmentBase() === "" && typeof location !== "undefined";
  return { conn: { baseUrl: base, token }, configured: Boolean(base) || sameOriginWeb };
}

export type ConnectionStatus = "loading" | "needs-setup" | "ready";

interface ConnectionContextValue {
  status: ConnectionStatus;
  connection: Connection;
  /** Why setup is being requested (e.g. the server rejected the token). */
  reason: string | null;
  save: (baseUrl: string, token: string | null) => Promise<ServerProbe>;
  requestSetup: (reason?: string) => void;
  dismissSetup: () => void;
}

const ConnectionContext = createContext<ConnectionContextValue | null>(null);

export function ConnectionProvider({ children }: { children: React.ReactNode }) {
  const [status, setStatus] = useState<ConnectionStatus>("loading");
  const [connection, setConnection] = useState<Connection>({ baseUrl: "", token: null });
  const [reason, setReason] = useState<string | null>(null);
  const connRef = useRef(connection);
  connRef.current = connection;

  useEffect(() => {
    configureConnection(() => connRef.current);
    const off = onUnauthorized(() => {
      setReason(
        connRef.current.token
          ? "The server rejected the saved token. Enter a valid API token to continue."
          : "This server needs an API token. Enter it to continue.",
      );
      setStatus("needs-setup");
    });
    (async () => {
      const { conn, configured } = await loadConnection();
      connRef.current = conn;
      setConnection(conn);
      if (!configured) {
        setStatus("needs-setup");
        return;
      }
      // Check the token before mounting the app so we never fire a burst of 401s / failed sockets.
      const probe = await probeServer(conn.baseUrl, conn.token);
      if (probe.status === "unauthorized") {
        setReason(
          conn.token
            ? "The server rejected the saved token. Enter a valid API token to continue."
            : "This server needs an API token. Enter it to continue.",
        );
        setStatus("needs-setup");
        return;
      }
      setStatus("ready");
    })();
    return off;
  }, []);

  const save = useCallback(async (baseUrl: string, token: string | null) => {
    const base = normalizeBaseUrl(baseUrl);
    const probe = await probeServer(base, token);
    if (!probe.ok) return probe;
    const next: Connection = { baseUrl: base, token: token?.trim() || null };
    if (isDesktopApp()) {
      await invokeDesktop("set_server_config", { apiBase: next.baseUrl, token: next.token });
    } else {
      await AsyncStorage.setItem(BASE_KEY, next.baseUrl);
      await writeToken(next.token);
    }
    connRef.current = next;
    setConnection(next);
    setReason(null);
    setStatus("ready");
    return probe;
  }, []);

  const value = useMemo<ConnectionContextValue>(
    () => ({
      status,
      connection,
      reason,
      save,
      requestSetup: (r) => {
        setReason(r ?? null);
        setStatus("needs-setup");
      },
      dismissSetup: () => setStatus("ready"),
    }),
    [status, connection, reason, save],
  );
  return <ConnectionContext.Provider value={value}>{children}</ConnectionContext.Provider>;
}

export function useConnection(): ConnectionContextValue {
  const ctx = useContext(ConnectionContext);
  if (!ctx) throw new Error("useConnection must be used inside <ConnectionProvider>");
  return ctx;
}
