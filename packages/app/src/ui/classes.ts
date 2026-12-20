/**
 * Tailwind class helpers that bridge web semantics to React Native.
 *
 * - `flex` without a direction is a ROW on the web but a COLUMN in React Native, so we add `flex-row`.
 * - Text styling classes on a container are inherited by the text inside it on the web; React Native
 *   only inherits from parent <Text>, so we split them out and hand them to children via context.
 * - CSS grid is emulated (see `parseGrid`).
 */

const TEXT_CLASS =
  /^(?:[a-z0-9-]+:)*(?:text-(?:xs|sm|base|lg|[2-9]xl|left|center|right|justify|white|black|transparent|current|\[[^\]]+\]|[a-z]+-\d{2,3}(?:\/\d+|\/\[[^\]]+\])?)|font-[a-z0-9]+|leading-[^\s]+|tracking-[^\s]+|uppercase|lowercase|capitalize|italic|not-italic|underline|line-through|no-underline|truncate|line-clamp-\d+|whitespace-[a-z-]+|break-[a-z-]+|select-[a-z]+|align-[a-z-]+)$/;

export function isTextClass(token: string): boolean {
  return TEXT_CLASS.test(token);
}

export function tokens(className?: string): string[] {
  return className ? className.split(/\s+/).filter(Boolean) : [];
}

export function splitTextClasses(className?: string): { text: string; rest: string } {
  const text: string[] = [];
  const rest: string[] = [];
  for (const t of tokens(className)) (isTextClass(t) ? text : rest).push(t);
  return { text: text.join(" "), rest: rest.join(" ") };
}

type TextGroup = "size" | "color" | "weight" | "family" | "leading" | "tracking" | "align" | "transform" | "decoration" | "style" | "wrap" | "select" | "lines";

function groupOf(token: string): string {
  const variants = token.match(/^((?:[a-z0-9-]+:)*)/)?.[1] ?? "";
  const base = token.slice(variants.length);
  let g: TextGroup | "other" = "other";
  if (/^text-(left|center|right|justify)$/.test(base)) g = "align";
  else if (/^text-(xs|sm|base|lg|[2-9]xl)$/.test(base)) g = "size";
  else if (/^text-\[\d+(\.\d+)?(px|rem|em)\]$/.test(base)) g = "size";
  else if (base.startsWith("text-")) g = "color";
  else if (/^font-(sans|serif|mono)$/.test(base)) g = "family";
  else if (base.startsWith("font-")) g = "weight";
  else if (base.startsWith("leading-")) g = "leading";
  else if (base.startsWith("tracking-")) g = "tracking";
  else if (/^(uppercase|lowercase|capitalize)$/.test(base)) g = "transform";
  else if (/^(underline|line-through|no-underline)$/.test(base)) g = "decoration";
  else if (/^(italic|not-italic)$/.test(base)) g = "style";
  else if (/^(truncate|line-clamp-\d+)$/.test(base)) g = "lines";
  else if (base.startsWith("whitespace-") || base.startsWith("break-")) g = "wrap";
  else if (base.startsWith("select-")) g = "select";
  return `${variants}${g}`;
}

/** Merge inherited text classes with a child's own; the child wins within each style group. */
export function mergeTextClasses(inherited: string, own: string): string {
  if (!inherited) return own;
  if (!own) return inherited;
  const ownGroups = new Set(tokens(own).map(groupOf));
  const kept = tokens(inherited).filter((t) => !ownGroups.has(groupOf(t)));
  return [...kept, own].join(" ");
}

const RESPONSIVE = ["sm", "md", "lg", "xl", "2xl"] as const;
const BREAKPOINT_PX: Record<string, number> = { sm: 640, md: 768, lg: 1024, xl: 1280, "2xl": 1536 };

/** Ensure `flex` behaves like Tailwind-on-web (row by default). */
export function normalizeFlex(className?: string): string | undefined {
  if (!className) return className;
  // `space-y-N` / `space-x-N` rely on sibling selectors NativeWind cannot express; `gap` is equivalent here.
  const toks = tokens(className).map((t) => t.replace(/(^|:)space-([xy])-/, "$1gap-$2-"));
  const out = [...toks];
  const prefixes = ["", ...RESPONSIVE.map((r) => `${r}:`)];
  for (const p of prefixes) {
    const hasFlex = toks.includes(`${p}flex`) || toks.includes(`${p}inline-flex`);
    if (!hasFlex) continue;
    const hasDir = toks.some((t) => t.startsWith(`${p}flex-row`) || t.startsWith(`${p}flex-col`));
    // A base `flex-col` also fixes the direction for responsive `md:flex` ("hidden md:flex" style) toggles.
    const baseCol = p !== "" && toks.some((t) => t === "flex-col");
    if (!hasDir && !baseCol) out.push(`${p}flex-row`);
  }
  return out.join(" ");
}

export function activeBreakpointValue(width: number, byPrefix: Record<string, number | undefined>): number | undefined {
  let value = byPrefix[""];
  for (const bp of RESPONSIVE) {
    const v = byPrefix[`${bp}:`];
    if (v !== undefined && width >= BREAKPOINT_PX[bp]) value = v;
  }
  return value;
}

export interface GridSpec {
  columns: (width: number) => number;
  gapPx: number;
  rowGapPx: number;
}

const GAP_SCALE = (n: number) => n * 4;

export function parseGrid(className?: string): GridSpec | null {
  const toks = tokens(className);
  if (!toks.includes("grid")) return null;
  const cols: Record<string, number | undefined> = {};
  let gap = 0;
  let rowGap: number | null = null;
  let colGap: number | null = null;
  for (const t of toks) {
    const m = t.match(/^((?:(?:sm|md|lg|xl|2xl):)?)grid-cols-(\d+)$/);
    if (m) cols[m[1]] = Number(m[2]);
    const g = t.match(/^gap-(\d+(?:\.\d+)?)$/);
    if (g) gap = GAP_SCALE(Number(g[1]));
    const gx = t.match(/^gap-x-(\d+(?:\.\d+)?)$/);
    if (gx) colGap = GAP_SCALE(Number(gx[1]));
    const gy = t.match(/^gap-y-(\d+(?:\.\d+)?)$/);
    if (gy) rowGap = GAP_SCALE(Number(gy[1]));
  }
  if (cols[""] === undefined) cols[""] = 1;
  return {
    columns: (width) => activeBreakpointValue(width, cols) ?? 1,
    gapPx: colGap ?? gap,
    rowGapPx: rowGap ?? gap,
  };
}

/** `col-span-N` (optionally responsive) on a grid child. */
export function colSpanFor(className: string | undefined, width: number, maxCols: number): number {
  const spans: Record<string, number | undefined> = {};
  for (const t of tokens(className)) {
    const m = t.match(/^((?:(?:sm|md|lg|xl|2xl):)?)col-span-(\d+)$/);
    if (m) spans[m[1]] = Number(m[2]);
  }
  const v = activeBreakpointValue(width, spans) ?? 1;
  return Math.max(1, Math.min(maxCols, v));
}

/** Drop grid-only tokens so NativeWind never sees unsupported utilities. */
export function stripGridClasses(className?: string): string | undefined {
  if (!className) return className;
  return tokens(className)
    .filter((t) => !/^(?:[a-z0-9-]+:)*(grid|grid-cols-\d+|gap-\d+(\.\d+)?|gap-[xy]-\d+(\.\d+)?|col-span-\d+|auto-rows-[^\s]+)$/.test(t))
    .join(" ");
}
