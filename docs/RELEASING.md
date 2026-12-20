# Releasing

One git tag builds and publishes every installer. GitHub Releases hosts the files; the website only links to them.

| Artifact (stable name) | Built on | Tooling |
|---|---|---|
| `Pacteus-windows-x64-setup.exe` | `windows-latest` | Tauri → NSIS |
| `Pacteus-linux-amd64.deb` | `ubuntu-22.04` | Tauri → deb |
| `Pacteus-linux-x86_64.AppImage` | `ubuntu-22.04` | Tauri → AppImage |
| `Pacteus-android.apk` | `ubuntu-latest` | `expo prebuild` → Gradle `assembleRelease` → `apksigner` |
| `SHA256SUMS.txt` | publish job | `sha256sum` |

Desktop installers must be built on their own OS (Tauri does not reliably cross-compile), hence the CI matrix. The AppImage is built on
the oldest runner so it works on older distros. File names are fixed (no version in the name) so
`https://github.com/<owner>/<repo>/releases/latest/download/<name>` is a permanent link to the newest release; the version is the release tag.

## Cut a release

```bash
node tools/set-version.mjs 0.3.0          # updates all manifests (npm, Expo, Tauri, Cargo, backend) + Android versionCode
cargo update -p pacteus-desktop --manifest-path apps/desktop/src-tauri/Cargo.toml   # refresh Cargo.lock (or just build once)
git commit -am "Release 0.3.0"
git tag v0.3.0 && git push origin main v0.3.0
```

`.github/workflows/release.yml` (source copy: `infrastructure/ci/release.yml`) then: verifies the tag equals every manifest version → builds Linux, Windows, Android in parallel →
generates checksums → creates the GitHub Release with generated notes. Tags containing `-` (e.g. `v0.3.0-rc1`) are marked pre-release
and are not what `/releases/latest` returns. Run the workflow manually (Actions → Release → Run) to build everything as run artifacts without publishing.

## One-time setup

### 1. Repository visibility

`/releases/latest/download/…` is anonymous. **The repo (or a separate public `pacteus-releases` repo that the workflow publishes to)
must be public**, otherwise downloads need a GitHub login. If the source must stay private: create a public releases-only repo, add a
fine-grained token secret with `contents: write` on it, and change the `gh release create --repo` target in the publish job. Then update
the repo name in `apps/web/public/download/index.html` (`<meta name="pacteus-repo">`).

### 2. Android signing key (required for tagged releases)

Android only upgrades an app in place when it is signed by the same key every time. Create it once and **back it up** (losing it means
users must uninstall and reinstall):

```bash
keytool -genkeypair -v -keystore pacteus-release.jks -alias pacteus -keyalg RSA -keysize 4096 -validity 10000
base64 -w0 pacteus-release.jks | gh secret set ANDROID_KEYSTORE_BASE64
gh secret set ANDROID_KEYSTORE_PASSWORD
gh secret set ANDROID_KEY_ALIAS --body pacteus
gh secret set ANDROID_KEY_PASSWORD
```

Without these secrets a manual run still works (debug-signed APK, a warning is logged) but a tag push fails on purpose.

### 3. Windows signing (recommended, not required)

Unsigned installers work but show a SmartScreen warning ("Windows protected your PC → Run anyway"). To remove it, sign the NSIS
installer with an OV/EV certificate or Azure Trusted Signing (Tauri supports `bundle.windows.signCommand` / `certificateThumbprint`).
The warning also fades as downloads build reputation. Linux and Android need nothing here.

## The website and Download button

`apps/web/public/download/index.html` is a static page shipped inside the web build and served at **`/download`** by the server (or any static host).
It detects the visitor's OS, highlights the matching installer, lists the others, and links straight to the GitHub release files. The
connect screen on the web has a "Get the desktop and mobile apps" link to it. To change what a button points at, edit the `items` array in that file.

If you host the web UI on a CDN instead of the server, the page works unchanged (links are absolute).

## Why GitHub Releases

- Free, global CDN, no bandwidth bill, permanent URLs, checksums and release notes built in, one `gh`/Actions integration.
- `releases/latest/download/<name>` is not subject to API rate limits (the page only calls the API for a cosmetic version label and ignores failures).
- Limits: 2 GiB per file (our files are well under 100 MB); no download analytics beyond per-asset counts; the repo must be public (see above).
  If any of these stop being acceptable, move assets to object storage (Cloudflare R2/S3) and keep the same stable file names: only the base URL in the download page changes.

## Updates after install

- **Desktop**: manual reinstall for now. The natural next step is Tauri's updater plugin: sign update bundles with a Tauri key, publish a
  `latest.json` as a release asset, and the app updates itself from the same GitHub Release. Not implemented yet.
- **Android**: manual. Users who install via [Obtainium](https://github.com/ImranR98/Obtainium) can track the GitHub releases and get updates automatically.
- **Linux**: install the `.deb` over the old one (`sudo apt install ./Pacteus-linux-amd64.deb`); AppImage users replace the file.
- Server and clients are versioned together; keep them within one minor version of each other. `GET /api/v1/health` returns the server version.

## Optional later

- A signed apt repository (so `apt upgrade` updates the `.deb`) – host on GitHub Pages or R2.
- Play Store / App Store: needs a developer account (Play $25 once, Apple $99/yr), an AAB build (`./gradlew bundleRelease`) and, for iOS, macOS CI.
- macOS desktop build: add a `macos-latest` job running `tauri build --bundles dmg` (needs Apple signing + notarization for a smooth install).
