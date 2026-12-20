import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { Platform } from "react-native";
import AsyncStorage from "@react-native-async-storage/async-storage";
import { THEMES, THEME_LIST, type PacteusTheme, type ThemeId } from "./themes";

const STORAGE_KEY = "pacteus.theme.v2";

const LEGACY_MAP: Record<string, ThemeId> = {
  jarvis: "obsidian_cyan",
  emerald: "graphite_emerald",
  daylight: "porcelain_blue",
  nebula: "indigo_violet",
};

interface ThemeContextValue {
  theme: PacteusTheme;
  themeId: ThemeId;
  themes: PacteusTheme[];
  setThemeId: (id: ThemeId) => void;
  cycleTheme: () => void;
}

const ThemeContext = createContext<ThemeContextValue>({
  theme: THEMES.obsidian_cyan,
  themeId: "obsidian_cyan",
  themes: THEME_LIST,
  setThemeId: () => {},
  cycleTheme: () => {},
});

function syncWebDocumentTheme(theme: PacteusTheme) {
  if (Platform.OS !== "web" || typeof document === "undefined") return;
  const root = document.documentElement;
  root.setAttribute("data-pacteus-theme", theme.id);
  root.setAttribute("data-pacteus-mode", theme.isDark ? "dark" : "light");
  root.style.colorScheme = theme.isDark ? "dark" : "light";
  root.style.setProperty("--p-bg", theme.bg);
  root.style.setProperty("--p-sidebar", theme.sidebar);
  root.style.setProperty("--p-header", theme.header);
  root.style.setProperty("--p-surface", theme.surface);
  root.style.setProperty("--p-surface-elevated", theme.surfaceElevated);
  root.style.setProperty("--p-input", theme.input);
  root.style.setProperty("--p-border", theme.border);
  root.style.setProperty("--p-border-strong", theme.borderStrong);
  root.style.setProperty("--p-text", theme.text);
  root.style.setProperty("--p-text-secondary", theme.textSecondary);
  root.style.setProperty("--p-text-muted", theme.textMuted);
  root.style.setProperty("--p-accent", theme.accent);
  root.style.setProperty("--p-accent-soft", theme.accentSoft);
  root.style.setProperty("--p-accent-text", theme.accentText);
  root.style.setProperty("--p-success", theme.success);
  root.style.setProperty("--p-danger", theme.danger);
  root.style.setProperty("--p-info", theme.info);
  if (document.body) {
    document.body.style.backgroundColor = theme.bg;
    document.body.style.color = theme.text;
  }
}

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  const [themeId, setThemeIdState] = useState<ThemeId>("obsidian_cyan");

  useEffect(() => {
    let active = true;
    AsyncStorage.getItem(STORAGE_KEY)
      .then((saved) => {
        if (!active || !saved) return;
        const resolved = (saved in THEMES ? saved : LEGACY_MAP[saved]) as ThemeId | undefined;
        if (resolved && resolved in THEMES) {
          setThemeIdState(resolved);
        }
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  const theme = THEMES[themeId] || THEMES.obsidian_cyan;

  useEffect(() => {
    syncWebDocumentTheme(theme);
  }, [theme]);

  const setThemeId = useCallback((id: ThemeId) => {
    if (!(id in THEMES)) return;
    setThemeIdState(id);
    AsyncStorage.setItem(STORAGE_KEY, id).catch(() => {});
  }, []);

  const cycleTheme = useCallback(() => {
    setThemeIdState((curr) => {
      const idx = THEME_LIST.findIndex((t) => t.id === curr);
      const next = THEME_LIST[(idx + 1) % THEME_LIST.length].id;
      AsyncStorage.setItem(STORAGE_KEY, next).catch(() => {});
      return next;
    });
  }, []);

  const value = useMemo<ThemeContextValue>(
    () => ({
      theme,
      themeId,
      themes: THEME_LIST,
      setThemeId,
      cycleTheme,
    }),
    [theme, themeId, setThemeId, cycleTheme]
  );

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme(): ThemeContextValue {
  return useContext(ThemeContext);
}
