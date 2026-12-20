import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { Platform } from "react-native";
import AsyncStorage from "@react-native-async-storage/async-storage";
import * as SecureStore from "expo-secure-store";
import { invalidateCache, onUnauthorized } from "@pacteus/api";
import { useConnection } from "./connection-store";

const JWT_KEY = "pacteus.auth.jwt";

export interface AuthUser {
  id: string;
  email: string;
  name: string;
  last_login_at?: string | null;
  created_at?: string | null;
}

export type AuthStatus = "loading" | "unauthenticated" | "authenticated";
export type AuthMode = "login" | "signup";

export interface PasswordCheck {
  minLength: boolean;
  hasUpper: boolean;
  hasLower: boolean;
  hasDigit: boolean;
  hasSymbol: boolean;
  noEmailPrefix: boolean;
  score: number; // 0..5
  label: "Weak" | "Fair" | "Good" | "Strong" | "Fortress";
  allPassed: boolean;
}

export function evaluatePasswordStrength(password: string, email?: string): PasswordCheck {
  const pw = password || "";
  const minLength = pw.length >= 12;
  const hasUpper = /[A-Z]/.test(pw);
  const hasLower = /[a-z]/.test(pw);
  const hasDigit = /[0-9]/.test(pw);
  const hasSymbol = /[^A-Za-z0-9]/.test(pw);

  let noEmailPrefix = true;
  if (email && email.includes("@")) {
    const local = email.split("@")[0].trim().toLowerCase();
    if (local.length >= 4 && pw.toLowerCase().includes(local)) {
      noEmailPrefix = false;
    }
  }

  const passedCount = [minLength, hasUpper, hasLower, hasDigit, hasSymbol].filter(Boolean).length;
  const allPassed = passedCount === 5 && noEmailPrefix;
  let label: PasswordCheck["label"] = "Weak";
  if (allPassed && pw.length >= 16) label = "Fortress";
  else if (allPassed) label = "Strong";
  else if (passedCount >= 4) label = "Good";
  else if (passedCount >= 2) label = "Fair";

  return {
    minLength,
    hasUpper,
    hasLower,
    hasDigit,
    hasSymbol,
    noEmailPrefix,
    score: passedCount,
    label,
    allPassed,
  };
}

async function readJwt(): Promise<string | null> {
  try {
    if (Platform.OS === "web") return await AsyncStorage.getItem(JWT_KEY);
    return await SecureStore.getItemAsync(JWT_KEY);
  } catch {
    return null;
  }
}

async function writeJwt(token: string | null): Promise<void> {
  try {
    if (Platform.OS === "web") {
      if (token) await AsyncStorage.setItem(JWT_KEY, token);
      else await AsyncStorage.removeItem(JWT_KEY);
      return;
    }
    if (token) await SecureStore.setItemAsync(JWT_KEY, token);
    else await SecureStore.deleteItemAsync(JWT_KEY);
  } catch {
    /* secure storage unavailable */
  }
}

function getWebPath(): string {
  if (Platform.OS !== "web" || typeof window === "undefined") return "/";
  return (window.location.pathname || "/").toLowerCase();
}

function setWebPath(path: string, replace = true): void {
  if (Platform.OS !== "web" || typeof window === "undefined") return;
  try {
    if (window.location.pathname !== path) {
      if (replace) window.history.replaceState(null, "", path);
      else window.history.pushState(null, "", path);
    }
  } catch {
    /* ignore history restrictions */
  }
}

async function parseErrorMessage(res: Response, fallback: string): Promise<string> {
  try {
    const data = await res.json();
    if (data && typeof data.detail === "string") return data.detail;
    if (data && Array.isArray(data.detail) && data.detail[0]?.msg) return String(data.detail[0].msg);
  } catch {
    /* fall through */
  }
  return fallback;
}

interface AuthContextValue {
  status: AuthStatus;
  authRequired: boolean;
  hasUsers: boolean;
  user: AuthUser | null;
  mode: AuthMode;
  notice: string | null;
  setMode: (mode: AuthMode) => void;
  clearNotice: () => void;
  login: (email: string, password: string) => Promise<void>;
  signup: (name: string, email: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  changePassword: (currentPassword: string, newPassword: string) => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const { status: connStatus, connection, setSessionToken } = useConnection();
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [authRequired, setAuthRequired] = useState<boolean>(true);
  const [hasUsers, setHasUsers] = useState<boolean>(true);
  const [user, setUser] = useState<AuthUser | null>(null);
  const [mode, setModeState] = useState<AuthMode>("login");
  const [notice, setNotice] = useState<string | null>(null);

  const tokenRef = useRef<string | null>(null);
  const statusRef = useRef<AuthStatus>(status);
  statusRef.current = status;
  const hasUsersRef = useRef<boolean>(hasUsers);
  hasUsersRef.current = hasUsers;

  const baseUrl = connection.baseUrl;

  const setMode = useCallback((next: AuthMode) => {
    setModeState(next);
    setNotice(null);
    setWebPath(next === "signup" ? "/signup" : "/login", false);
  }, []);

  const clearNotice = useCallback(() => setNotice(null), []);

  // Bootstrap auth status & verify stored JWT whenever server connection is ready
  useEffect(() => {
    if (connStatus !== "ready") return;
    let cancelled = false;

    (async () => {
      setStatus("loading");
      try {
        const statusRes = await fetch(`${baseUrl}/api/v1/auth/status`, {
          headers: { "Content-Type": "application/json" },
        });
        if (!statusRes.ok) {
          throw new Error("Could not reach auth status");
        }
        const st = (await statusRes.json()) as {
          auth_required?: boolean;
          has_users?: boolean;
        };
        if (cancelled) return;

        const reqAuth = st.auth_required !== false;
        const usersExist = Boolean(st.has_users);
        setAuthRequired(reqAuth);
        setHasUsers(usersExist);

        if (!reqAuth) {
          setStatus("authenticated");
          return;
        }

        const storedJwt = await readJwt();
        if (storedJwt) {
          const meRes = await fetch(`${baseUrl}/api/v1/auth/me`, {
            headers: {
              "Content-Type": "application/json",
              Authorization: `Bearer ${storedJwt}`,
            },
          });
          if (!cancelled && meRes.ok) {
            const data = (await meRes.json()) as { user: AuthUser };
            tokenRef.current = storedJwt;
            setSessionToken(storedJwt);
            setUser(data.user);
            setStatus("authenticated");
            const path = getWebPath();
            if (path === "/login" || path === "/signup") {
              setWebPath("/", true);
            }
            return;
          }
          // Stored token invalid or revoked -> wipe it
          await writeJwt(null);
          tokenRef.current = null;
          setSessionToken(null);
        }

        if (cancelled) return;
        const path = getWebPath();
        const initialMode: AuthMode =
          path === "/signup" ? "signup" : path === "/login" ? "login" : usersExist ? "login" : "signup";
        setModeState(initialMode);
        setWebPath(initialMode === "signup" ? "/signup" : "/login", true);
        setStatus("unauthenticated");
      } catch {
        if (cancelled) return;
        // Fail-closed: never unlock the app if auth status cannot be verified
        setStatus("unauthenticated");
        setNotice("Unable to verify session with server. Sign in when the server is reachable.");
        setWebPath("/login", true);
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [connStatus, baseUrl, setSessionToken]);

  // Strict Web URL Route Guard: blocks direct URL manipulation while unauthenticated
  // and redirects /login or /signup back to / once authenticated.
  useEffect(() => {
    if (Platform.OS !== "web" || typeof window === "undefined") return;

    const enforceRoute = () => {
      const path = getWebPath();
      if (statusRef.current === "unauthenticated") {
        if (path === "/signup") {
          setModeState("signup");
        } else if (path === "/login") {
          setModeState("login");
        } else {
          const target: AuthMode = hasUsersRef.current ? "login" : "signup";
          setModeState(target);
          setWebPath(target === "signup" ? "/signup" : "/login", true);
        }
      } else if (statusRef.current === "authenticated") {
        if (path === "/login" || path === "/signup") {
          setWebPath("/", true);
        }
      }
    };

    enforceRoute();
    window.addEventListener("popstate", enforceRoute);
    window.addEventListener("hashchange", enforceRoute);
    return () => {
      window.removeEventListener("popstate", enforceRoute);
      window.removeEventListener("hashchange", enforceRoute);
    };
  }, [status, hasUsers]);

  // Global 401 listener: immediately revoke local session and redirect to /login
  useEffect(() => {
    return onUnauthorized(() => {
      if (statusRef.current === "unauthenticated") return;
      void writeJwt(null);
      tokenRef.current = null;
      setSessionToken(null);
      invalidateCache();
      setUser(null);
      setNotice("Your session expired or was revoked. Please sign in again.");
      setModeState("login");
      setStatus("unauthenticated");
      setWebPath("/login", true);
    });
  }, [setSessionToken]);

  const login = useCallback(
    async (email: string, password: string) => {
      const res = await fetch(`${baseUrl}/api/v1/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: email.trim(), password }),
      });
      if (!res.ok) {
        throw new Error(await parseErrorMessage(res, "Sign in failed. Please check your credentials."));
      }
      const data = (await res.json()) as { token: string; user: AuthUser };
      await writeJwt(data.token);
      tokenRef.current = data.token;
      setSessionToken(data.token);
      invalidateCache();
      setUser(data.user);
      setHasUsers(true);
      setNotice(null);
      setStatus("authenticated");
      setWebPath("/", true);
    },
    [baseUrl, setSessionToken],
  );

  const signup = useCallback(
    async (name: string, email: string, password: string) => {
      const res = await fetch(`${baseUrl}/api/v1/auth/signup`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name.trim(), email: email.trim(), password }),
      });
      if (!res.ok) {
        throw new Error(await parseErrorMessage(res, "Could not create account."));
      }
      const data = (await res.json()) as { token: string; user: AuthUser };
      await writeJwt(data.token);
      tokenRef.current = data.token;
      setSessionToken(data.token);
      invalidateCache();
      setUser(data.user);
      setHasUsers(true);
      setNotice(null);
      setStatus("authenticated");
      setWebPath("/", true);
    },
    [baseUrl, setSessionToken],
  );

  const logout = useCallback(async () => {
    const jwt = tokenRef.current;
    if (jwt) {
      try {
        await fetch(`${baseUrl}/api/v1/auth/logout`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${jwt}`,
          },
        });
      } catch {
        /* always clear local state even if network fails */
      }
    }
    await writeJwt(null);
    tokenRef.current = null;
    setSessionToken(null);
    invalidateCache();
    setUser(null);
    setModeState("login");
    setNotice("Signed out securely. All previous session tokens have been revoked.");
    setStatus("unauthenticated");
    setWebPath("/login", true);
  }, [baseUrl, setSessionToken]);

  const changePassword = useCallback(
    async (currentPassword: string, newPassword: string) => {
      const jwt = tokenRef.current;
      if (!jwt) throw new Error("You must be signed in to change your password.");
      const res = await fetch(`${baseUrl}/api/v1/auth/change-password`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${jwt}`,
        },
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword,
        }),
      });
      if (!res.ok) {
        throw new Error(await parseErrorMessage(res, "Could not update password."));
      }
      const data = (await res.json()) as { token: string; user: AuthUser };
      await writeJwt(data.token);
      tokenRef.current = data.token;
      setSessionToken(data.token);
      setUser(data.user);
    },
    [baseUrl, setSessionToken],
  );

  const value = useMemo<AuthContextValue>(
    () => ({
      status,
      authRequired,
      hasUsers,
      user,
      mode,
      notice,
      setMode,
      clearNotice,
      login,
      signup,
      logout,
      changePassword,
    }),
    [status, authRequired, hasUsers, user, mode, notice, setMode, clearNotice, login, signup, logout, changePassword],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside <AuthProvider>");
  return ctx;
}
