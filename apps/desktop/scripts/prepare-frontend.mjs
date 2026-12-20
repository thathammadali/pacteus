import { execSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const desktopDir = path.resolve(__dirname, "..");
const repoRoot = path.resolve(desktopDir, "..", "..");
const webDir = path.join(repoRoot, "apps", "web");
const webOutDir = path.join(webDir, "dist"); // `expo export --platform web --output-dir dist`
const distDir = path.join(desktopDir, "dist");
const companionFrontendDir = path.join(desktopDir, "frontend");

if (process.env.PACTEUS_SKIP_WEB_BUILD === "1" && fs.existsSync(path.join(webOutDir, "index.html"))) {
  console.log("[prepare-frontend] PACTEUS_SKIP_WEB_BUILD=1: reusing existing apps/web/dist");
} else {
  console.log("[prepare-frontend] Exporting the shared React Native UI for web (Expo)...");
  execSync("npm run build", { cwd: webDir, stdio: "inherit", env: { ...process.env, EXPO_NO_TELEMETRY: "1" } });
}

if (!fs.existsSync(path.join(webOutDir, "index.html"))) {
  throw new Error(`Expected the web export at ${webOutDir}/index.html`);
}

fs.rmSync(distDir, { recursive: true, force: true });
fs.mkdirSync(distDir, { recursive: true });
fs.cpSync(webOutDir, distDir, { recursive: true });

for (const file of ["companion.html", "companion.js", "mascot.js"]) {
  const src = path.join(companionFrontendDir, file);
  if (!fs.existsSync(src)) {
    throw new Error(`Missing companion asset: ${src}`);
  }
  fs.copyFileSync(src, path.join(distDir, file));
}

console.log(`[prepare-frontend] Staged frontend assets into ${distDir}`);
