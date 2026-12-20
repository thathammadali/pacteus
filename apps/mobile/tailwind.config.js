/** @type {import('tailwindcss').Config} */
module.exports = {
  content: ["./index.ts", "../../packages/app/src/**/*.{ts,tsx}"],
  presets: [require("../../packages/app/tailwind.preset.js")],
};
