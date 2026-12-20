/** Shared Tailwind preset for every Pacteus client (web, mobile, desktop). */
const breakpoints = ["sm", "md", "lg", "xl", "2xl"];
const gaps = ["0", "0.5", "1", "1.5", "2", "2.5", "3", "3.5", "4", "5", "6", "7", "8", "10", "12", "16"];

module.exports = {
  presets: [require("nativewind/preset")],
  theme: { extend: {} },
  // The shim primitives synthesise some classes at runtime (`flex` defaults to row like CSS,
  // `space-y-N` becomes `gap-y-N`). Tailwind can't see those in source, so keep them in the CSS.
  safelist: [
    { pattern: /^flex-row$/, variants: breakpoints },
    ...["x", "y"].flatMap((axis) => gaps.map((g) => ({ pattern: new RegExp(`^gap-${axis}-${g.replace(".", "\\.")}$`), variants: breakpoints }))),
  ],
};
