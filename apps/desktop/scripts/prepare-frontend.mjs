import { execSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const desktopDir = path.resolve(__dirname, "..");
const repoRoot = path.resolve(desktopDir, "..", "..");
const webDir = path.join(repoRoot, "apps", "web");
const webOutDir = path.join(webDir, "out");
const distDir = path.join(desktopDir, "dist");
const companionFrontendDir = path.join(desktopDir, "frontend");

console.log("[prepare-frontend] Building static Next.js desktop UI...");
execSync("npm run build", { cwd: webDir, stdio: "inherit" });

if (!fs.existsSync(path.join(webOutDir, "index.html"))) {
  throw new Error(`Expected static export at ${webOutDir}/index.html`);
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

console.log(`[prepare-frontend] Staged native frontend assets into ${distDir}`);
