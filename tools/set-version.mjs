#!/usr/bin/env node
// Single source of truth for the release version.
//   node tools/set-version.mjs 0.3.0      -> rewrites every manifest
//   node tools/set-version.mjs --check    -> exits 1 if manifests disagree
//   node tools/set-version.mjs --check v0.3.0   -> also requires the git tag to match
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const p = (...s) => path.join(root, ...s);

const jsonFiles = [
  "package.json",
  "apps/web/package.json",
  "apps/mobile/package.json",
  "apps/desktop/package.json",
  "packages/app/package.json",
  "packages/api/package.json",
];

const readJson = (f) => JSON.parse(fs.readFileSync(p(f), "utf8"));
const writeJson = (f, o) => fs.writeFileSync(p(f), JSON.stringify(o, null, 2) + "\n");
const cargoRe = /^(version\s*=\s*)"[^"]+"/m;
const pyRe = /^(version\s*=\s*)"[^"]+"/m;
const settingRe = /^(\s*app_version:\s*str\s*=\s*)"[^"]+"/m;

function current() {
  return {
    "package.json": readJson("package.json").version,
    ...Object.fromEntries(jsonFiles.slice(1).map((f) => [f, readJson(f).version])),
    "apps/mobile/app.json": readJson("apps/mobile/app.json").expo.version,
    "apps/web/app.json": readJson("apps/web/app.json").expo.version,
    "apps/desktop/src-tauri/tauri.conf.json": readJson("apps/desktop/src-tauri/tauri.conf.json").version,
    "apps/desktop/src-tauri/Cargo.toml": fs.readFileSync(p("apps/desktop/src-tauri/Cargo.toml"), "utf8").match(cargoRe)[0].split('"')[1],
    "backend/pyproject.toml": fs.readFileSync(p("backend/pyproject.toml"), "utf8").match(pyRe)[0].split('"')[1],
    "backend/app/config.py": fs.readFileSync(p("backend/app/config.py"), "utf8").match(settingRe)[0].split('"')[1],
  };
}

const arg = process.argv[2];
if (arg === "--check") {
  const want = (process.argv[3] || "").replace(/^v/, "");
  const cur = current();
  const set = new Set(Object.values(cur));
  if (set.size !== 1 || (want && !set.has(want))) {
    console.error("Version mismatch:", cur, want ? `(tag wants ${want})` : "");
    process.exit(1);
  }
  console.log(`All manifests at ${[...set][0]}`);
  process.exit(0);
}

const v = (arg || "").replace(/^v/, "");
if (!/^\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?$/.test(v)) {
  console.error("usage: set-version.mjs <x.y.z> | --check [vX.Y.Z]");
  process.exit(2);
}
const [maj, min, pat] = v.split("-")[0].split(".").map(Number);
const versionCode = maj * 1_000_000 + min * 1_000 + pat; // monotonically increasing Android versionCode

for (const f of jsonFiles) {
  const o = readJson(f);
  o.version = v;
  writeJson(f, o);
}
for (const f of ["apps/mobile/app.json", "apps/web/app.json"]) {
  const o = readJson(f);
  o.expo.version = v;
  if (f.includes("mobile")) {
    o.expo.android = { ...(o.expo.android || {}), versionCode };
    o.expo.ios = { ...(o.expo.ios || {}), buildNumber: String(versionCode) };
  }
  writeJson(f, o);
}
{
  const f = "apps/desktop/src-tauri/tauri.conf.json";
  const o = readJson(f);
  o.version = v;
  writeJson(f, o);
}
for (const [f, re] of [["apps/desktop/src-tauri/Cargo.toml", cargoRe], ["backend/pyproject.toml", pyRe], ["backend/app/config.py", settingRe]]) {
  fs.writeFileSync(p(f), fs.readFileSync(p(f), "utf8").replace(re, `$1"${v}"`));
}
console.log(`Set version ${v} (android versionCode ${versionCode}). Cargo.lock updates on the next cargo build.`);
