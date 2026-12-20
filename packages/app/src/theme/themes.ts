/**
 * Pacteus 8-Theme Color Design System (100% Pure React Native + Web CSS Token Bridge).
 * All themes are named strictly after their colors — WCAG-AA contrast across dark & light modes.
 */
export type ThemeId =
  | "obsidian_cyan"
  | "graphite_emerald"
  | "porcelain_blue"
  | "indigo_violet"
  | "arctic_slate"
  | "charcoal_crimson"
  | "ivory_teal"
  | "pure_carbon";

export interface PacteusTheme {
  id: ThemeId;
  name: string;
  tagline: string;
  isDark: boolean;
  swatch: string;
  swatchSecondary: string;
  bg: string;
  sidebar: string;
  header: string;
  surface: string;
  surfaceElevated: string;
  input: string;
  border: string;
  borderStrong: string;
  text: string;
  textSecondary: string;
  textMuted: string;
  accent: string;
  accentSoft: string;
  accentText: string;
  success: string;
  danger: string;
  info: string;
}

export const THEMES: Record<ThemeId, PacteusTheme> = {
  obsidian_cyan: {
    id: "obsidian_cyan",
    name: "Obsidian Cyan",
    tagline: "Deep Navy-Black & Electric Cyan",
    isDark: true,
    swatch: "#00e5ff",
    swatchSecondary: "#0e172a",
    bg: "#060b14",
    sidebar: "#09101d",
    header: "#0a1324",
    surface: "#0e172a",
    surfaceElevated: "#14213b",
    input: "#0a1222",
    border: "rgba(56, 189, 248, 0.16)",
    borderStrong: "rgba(0, 229, 255, 0.38)",
    text: "#f0f7ff",
    textSecondary: "#b6cde6",
    textMuted: "#7994b5",
    accent: "#00e5ff",
    accentSoft: "rgba(0, 229, 255, 0.14)",
    accentText: "#03101a",
    success: "#10b981",
    danger: "#f43f5e",
    info: "#38bdf8",
  },
  graphite_emerald: {
    id: "graphite_emerald",
    name: "Graphite Emerald",
    tagline: "Dark Graphite & Vivid Emerald",
    isDark: true,
    swatch: "#10b981",
    swatchSecondary: "#151b22",
    bg: "#0b0e11",
    sidebar: "#0f1318",
    header: "#11161c",
    surface: "#151b22",
    surfaceElevated: "#1c242e",
    input: "#10151b",
    border: "rgba(255, 255, 255, 0.10)",
    borderStrong: "rgba(16, 185, 129, 0.40)",
    text: "#f1f5f9",
    textSecondary: "#bcc7d4",
    textMuted: "#8494a7",
    accent: "#10b981",
    accentSoft: "rgba(16, 185, 129, 0.16)",
    accentText: "#041510",
    success: "#10b981",
    danger: "#f43f5e",
    info: "#38bdf8",
  },
  porcelain_blue: {
    id: "porcelain_blue",
    name: "Porcelain Blue",
    tagline: "Crisp White Light & Cobalt Blue",
    isDark: false,
    swatch: "#2563eb",
    swatchSecondary: "#eef2f8",
    bg: "#f4f6fa",
    sidebar: "#ffffff",
    header: "#ffffff",
    surface: "#ffffff",
    surfaceElevated: "#eef2f8",
    input: "#f8fafc",
    border: "rgba(15, 23, 42, 0.11)",
    borderStrong: "rgba(37, 99, 235, 0.36)",
    text: "#0f172a",
    textSecondary: "#334155",
    textMuted: "#64748b",
    accent: "#2563eb",
    accentSoft: "rgba(37, 99, 235, 0.12)",
    accentText: "#ffffff",
    success: "#059669",
    danger: "#e11d48",
    info: "#0284c7",
  },
  indigo_violet: {
    id: "indigo_violet",
    name: "Indigo Violet",
    tagline: "Deep Indigo & Luminous Violet",
    isDark: true,
    swatch: "#a78bfa",
    swatchSecondary: "#17132c",
    bg: "#0a0814",
    sidebar: "#100d1f",
    header: "#120f24",
    surface: "#17132c",
    surfaceElevated: "#211b3e",
    input: "#110e21",
    border: "rgba(167, 139, 250, 0.17)",
    borderStrong: "rgba(167, 139, 250, 0.42)",
    text: "#f5f3ff",
    textSecondary: "#ccc0fc",
    textMuted: "#8f82b5",
    accent: "#a78bfa",
    accentSoft: "rgba(167, 139, 250, 0.18)",
    accentText: "#0e081f",
    success: "#2dd4bf",
    danger: "#fb7185",
    info: "#22d3ee",
  },
  arctic_slate: {
    id: "arctic_slate",
    name: "Arctic Slate",
    tagline: "Cool Slate & Ice Sky Blue",
    isDark: true,
    swatch: "#38bdf8",
    swatchSecondary: "#1e293b",
    bg: "#0f172a",
    sidebar: "#141f36",
    header: "#16223b",
    surface: "#1e293b",
    surfaceElevated: "#27354c",
    input: "#131e33",
    border: "rgba(148, 163, 184, 0.18)",
    borderStrong: "rgba(56, 189, 248, 0.42)",
    text: "#f8fafc",
    textSecondary: "#cbd5e1",
    textMuted: "#94a3b8",
    accent: "#38bdf8",
    accentSoft: "rgba(56, 189, 248, 0.16)",
    accentText: "#082f49",
    success: "#34d399",
    danger: "#fb7185",
    info: "#38bdf8",
  },
  charcoal_crimson: {
    id: "charcoal_crimson",
    name: "Charcoal Crimson",
    tagline: "Obsidian Charcoal & Ruby Red",
    isDark: true,
    swatch: "#f43f5e",
    swatchSecondary: "#1d1418",
    bg: "#100c0e",
    sidebar: "#161013",
    header: "#191215",
    surface: "#1e161a",
    surfaceElevated: "#291e23",
    input: "#151012",
    border: "rgba(244, 63, 94, 0.16)",
    borderStrong: "rgba(244, 63, 94, 0.42)",
    text: "#fff1f2",
    textSecondary: "#d6bcc0",
    textMuted: "#9b7e84",
    accent: "#f43f5e",
    accentSoft: "rgba(244, 63, 94, 0.16)",
    accentText: "#ffffff",
    success: "#10b981",
    danger: "#fb7185",
    info: "#38bdf8",
  },
  ivory_teal: {
    id: "ivory_teal",
    name: "Ivory Teal",
    tagline: "Soft Warm Ivory & Deep Teal",
    isDark: false,
    swatch: "#0d9488",
    swatchSecondary: "#edf4f2",
    bg: "#f5f7f5",
    sidebar: "#ffffff",
    header: "#ffffff",
    surface: "#ffffff",
    surfaceElevated: "#ebf2f0",
    input: "#f8faf9",
    border: "rgba(15, 42, 38, 0.11)",
    borderStrong: "rgba(13, 148, 136, 0.36)",
    text: "#0f2421",
    textSecondary: "#334d49",
    textMuted: "#607d78",
    accent: "#0d9488",
    accentSoft: "rgba(13, 148, 136, 0.12)",
    accentText: "#ffffff",
    success: "#059669",
    danger: "#e11d48",
    info: "#0284c7",
  },
  pure_carbon: {
    id: "pure_carbon",
    name: "Pure Carbon",
    tagline: "True OLED Black & Frost White",
    isDark: true,
    swatch: "#e2e8f0",
    swatchSecondary: "#141416",
    bg: "#000000",
    sidebar: "#09090b",
    header: "#0a0a0c",
    surface: "#121215",
    surfaceElevated: "#1b1b20",
    input: "#0d0d10",
    border: "rgba(255, 255, 255, 0.12)",
    borderStrong: "rgba(226, 232, 240, 0.40)",
    text: "#fafafa",
    textSecondary: "#c4c4cc",
    textMuted: "#868692",
    accent: "#e2e8f0",
    accentSoft: "rgba(226, 232, 240, 0.14)",
    accentText: "#09090b",
    success: "#10b981",
    danger: "#f43f5e",
    info: "#38bdf8",
  },
};

export const THEME_LIST: PacteusTheme[] = [
  THEMES.obsidian_cyan,
  THEMES.graphite_emerald,
  THEMES.porcelain_blue,
  THEMES.indigo_violet,
  THEMES.arctic_slate,
  THEMES.charcoal_crimson,
  THEMES.ivory_teal,
  THEMES.pure_carbon,
];
