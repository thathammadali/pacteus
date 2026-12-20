# ==============================================================================
# Pacteus Idempotent Installer (Windows PowerShell, Per-User / Least Privilege)
# Reconciles backend venv & migrations, Next.js + Tauri 2 deps, Rust toolchain,
# Tauri 2 companion binary, ActivityWatch, Screenpipe, and Startup entries.
# ==============================================================================
param(
    [string]$RepoRoot = (Resolve-Path "$PSScriptRoot\..").Path,
    [switch]$DryRun,
    [switch]$SkipCollectors,
    [switch]$SkipRust,
    [switch]$SkipTauriBuild
)

$ErrorActionPreference = "Stop"

function Write-IfChanged {
    param([string]$Path, [string]$Content)
    if ((Test-Path $Path) -and ((Get-Content -Raw $Path) -eq $Content)) {
        Write-Host "[OK]      Unchanged: $Path"
        return
    }
    if ($DryRun) {
        Write-Host "[DRY-RUN] Would write/update: $Path"
        return
    }
    New-Item -ItemType Directory -Force -Path (Split-Path $Path) | Out-Null
    Set-Content -Encoding ASCII -NoNewline -Path $Path -Value $Content
    Write-Host "[APPLY]   Updated: $Path"
}

Write-Host "=== Pacteus Idempotent Installer (Windows) ==="

# 1. Backend venv + migrations
$VenvPy = Join-Path $RepoRoot "backend\.venv\Scripts\python.exe"
$StampFile = Join-Path $RepoRoot "backend\.venv\.pacteus_deps.sha256"
$WantHash = (Get-FileHash (Join-Path $RepoRoot "backend\pyproject.toml") -Algorithm SHA256).Hash

if (-not (Test-Path $VenvPy)) {
    if ($DryRun) { Write-Host "[DRY-RUN] Would create Python venv" }
    else { python -m venv (Join-Path $RepoRoot "backend\.venv") }
} else {
    Write-Host "[OK]      Backend venv exists"
}

$CurHash = if (Test-Path $StampFile) { (Get-Content -Raw $StampFile).Trim() } else { "" }
if ($CurHash -ne $WantHash) {
    if ($DryRun) { Write-Host "[DRY-RUN] Would install backend[dev,dspy]" }
    else {
        & (Join-Path $RepoRoot "backend\.venv\Scripts\pip.exe") install -q -e "$RepoRoot\backend[dev,dspy]"
        Set-Content -NoNewline $StampFile $WantHash
    }
} else {
    Write-Host "[OK]      Backend dependencies up to date"
}

if (-not $DryRun) {
    Push-Location (Join-Path $RepoRoot "backend")
    & .\.venv\Scripts\alembic.exe upgrade head
    Pop-Location
}

# 2. JS workspace (Expo web + mobile, Tauri 2 desktop) -- one npm install at the repo root
foreach ($App in @(".")) {
    $AppDir = Join-Path $RepoRoot $App
    $PkgHash = (Get-FileHash (Join-Path $AppDir "package.json") -Algorithm SHA256).Hash
    $AppStamp = Join-Path $AppDir "node_modules\.pacteus_pkg.sha256"
    $Existing = if (Test-Path $AppStamp) { (Get-Content -Raw $AppStamp).Trim() } else { "" }
    if ($Existing -eq $PkgHash) {
        Write-Host "[OK]      $App npm dependencies up to date"
    } elseif ($DryRun) {
        Write-Host "[DRY-RUN] Would run npm install in $AppDir"
    } else {
        Push-Location $AppDir
        npm install --no-audit --no-fund
        Pop-Location
        New-Item -ItemType Directory -Force -Path (Split-Path $AppStamp) | Out-Null
        Set-Content -NoNewline $AppStamp $PkgHash
    }
}

# 3. Rust/Cargo toolchain + Tauri 2 release build
$CargoBinDir = Join-Path $env:USERPROFILE ".cargo\bin"
if (Test-Path $CargoBinDir) {
    $env:Path = "$CargoBinDir;$env:Path"
}
$CargoVer = $null
if (Get-Command cargo -ErrorAction SilentlyContinue) {
    $CargoVer = (& cargo --version 2>$null)
    if ($LASTEXITCODE -ne 0) { $CargoVer = $null }
}
if ($CargoVer) {
    Write-Host "[OK]      Rust/Cargo present: $CargoVer"
} elseif ($SkipRust) {
    Write-Host "[OK]      Skipping Rust installation (-SkipRust)"
} elseif ($DryRun) {
    Write-Host "[DRY-RUN] Would install Rust toolchain via winget (Rustlang.Rustup)"
} elseif (Get-Command rustup -ErrorAction SilentlyContinue) {
    rustup toolchain install stable
    rustup default stable
} elseif (Get-Command winget -ErrorAction SilentlyContinue) {
    winget install --id Rustlang.Rustup --exact --accept-source-agreements --accept-package-agreements
    if (Test-Path $CargoBinDir) { $env:Path = "$CargoBinDir;$env:Path" }
} else {
    Write-Host "[WARN]    winget unavailable; install Rust from https://rustup.rs"
}

$DesktopDir = Join-Path $RepoRoot "apps\desktop"
$TauriExe = Join-Path $DesktopDir "src-tauri\target\release\pacteus-desktop.exe"
$TauriStamp = Join-Path $DesktopDir "src-tauri\target\release\.pacteus_tauri.sha256"
$TauriFiles = Get-ChildItem -Recurse -File -Path @(
    (Join-Path $DesktopDir "src-tauri\Cargo.toml"),
    (Join-Path $DesktopDir "src-tauri\tauri.conf.json"),
    (Join-Path $DesktopDir "src-tauri\build.rs"),
    (Join-Path $DesktopDir "src-tauri\capabilities"),
    (Join-Path $DesktopDir "src-tauri\src"),
    (Join-Path $DesktopDir "src-tauri\crates"),
    (Join-Path $DesktopDir "frontend")
) | Sort-Object FullName
$TauriHashInput = ($TauriFiles | ForEach-Object { (Get-FileHash $_.FullName -Algorithm SHA256).Hash }) -join "`n"
$Sha256 = [System.Security.Cryptography.SHA256]::Create()
$TauriWantHash = ([BitConverter]::ToString($Sha256.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($TauriHashInput))) -replace "-", "").ToLowerInvariant()
$TauriCurHash = if (Test-Path $TauriStamp) { (Get-Content -Raw $TauriStamp).Trim() } else { "" }

if ($SkipTauriBuild) {
    Write-Host "[OK]      Skipping Tauri 2 binary build (-SkipTauriBuild)"
} elseif ((Test-Path $TauriExe) -and ($TauriCurHash -eq $TauriWantHash)) {
    Write-Host "[OK]      Tauri 2 Desktop Companion binary up to date"
} elseif ($DryRun) {
    Write-Host "[DRY-RUN] Would build Tauri 2 Desktop Companion binary (npx tauri build --no-bundle)"
} else {
    Push-Location $DesktopDir
    npx tauri build --no-bundle
    Pop-Location
    if (Test-Path $TauriExe) {
        Set-Content -NoNewline $TauriStamp $TauriWantHash
        Write-Host "[OK]      Tauri 2 Desktop Companion built at $TauriExe"
    }
}

# 4. ActivityWatch & Screenpipe (idempotent)
$LocalInstallRoot = Join-Path $env:LOCALAPPDATA "pacteus"
$ScreenpipeDir = Join-Path $LocalInstallRoot "screenpipe"
$ScreenpipeExe = Join-Path $ScreenpipeDir "screenpipe.exe"

if (-not $SkipCollectors) {
    if (Get-Command aw-qt -ErrorAction SilentlyContinue) {
        Write-Host "[OK]      ActivityWatch already installed"
    } elseif ($DryRun) {
        Write-Host "[DRY-RUN] Would install ActivityWatch via winget (ActivityWatch.ActivityWatch)"
    } elseif (Get-Command winget -ErrorAction SilentlyContinue) {
        winget install --id ActivityWatch.ActivityWatch --exact --accept-source-agreements --accept-package-agreements
    } else {
        Write-Host "[WARN]    winget unavailable; install ActivityWatch from https://activitywatch.net"
    }

    if ((Get-Command screenpipe -ErrorAction SilentlyContinue) -or (Test-Path $ScreenpipeExe)) {
        Write-Host "[OK]      Screenpipe already installed"
    } elseif ($DryRun) {
        Write-Host "[DRY-RUN] Would install Screenpipe CLI into $ScreenpipeDir (opt-in disabled until permission granted)"
    } else {
        $InstalledSp = $false
        try {
            $Rel = Invoke-RestMethod -Uri "https://api.github.com/repos/screenpipe/screenpipe/releases/tags/cli-latest" -TimeoutSec 20
            $Asset = $Rel.assets | Where-Object { $_.name -match "windows" -and $_.name -match "\.zip$" } | Select-Object -First 1
            if ($Asset) {
                $TmpZip = Join-Path $env:TEMP "screenpipe-win.zip"
                $TmpExtract = Join-Path $env:TEMP "screenpipe-win-extract"
                if (Test-Path $TmpExtract) { Remove-Item -Recurse -Force $TmpExtract }
                Invoke-WebRequest -Uri $Asset.browser_download_url -OutFile $TmpZip
                Expand-Archive -Path $TmpZip -DestinationPath $TmpExtract -Force
                $FoundExe = Get-ChildItem -Recurse -Filter "screenpipe.exe" -Path $TmpExtract | Select-Object -First 1
                if ($FoundExe) {
                    if (Test-Path $ScreenpipeDir) { Remove-Item -Recurse -Force $ScreenpipeDir }
                    New-Item -ItemType Directory -Force -Path $LocalInstallRoot | Out-Null
                    Move-Item -Path $FoundExe.Directory.FullName -Destination $ScreenpipeDir -Force
                    $InstalledSp = Test-Path $ScreenpipeExe
                    Write-Host "[OK]      Screenpipe installed at $ScreenpipeExe"
                }
                Remove-Item -Force -ErrorAction SilentlyContinue $TmpZip
                Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $TmpExtract
            }
        } catch {
            Write-Host "[WARN]    GitHub Screenpipe download failed; falling back to npm install -g screenpipe"
        }
        if (-not $InstalledSp) {
            npm install -g --no-audit --no-fund screenpipe
        }
    }
}

# 5. Per-user Startup entries
$StartupDir = [Environment]::GetFolderPath("Startup")
$CompanionCmd = if ((Test-Path $TauriExe) -or (-not $SkipTauriBuild)) {
    "@echo off`r`nstart `"`" /B `"$TauriExe`"`r`n"
} else {
    "@echo off`r`ncd /d `"$RepoRoot\apps\desktop`"`r`nstart `"`" /B npm run tauri dev`r`n"
}
Write-IfChanged (Join-Path $StartupDir "Pacteus-Backend.cmd") "@echo off`r`ncd /d `"$RepoRoot\backend`"`r`nstart `"`" /B `".venv\Scripts\python.exe`" -m uvicorn app.main:app --host 127.0.0.1 --port 18420`r`n"
Write-IfChanged (Join-Path $StartupDir "Pacteus-TemporalWorker.cmd") "@echo off`r`ncd /d `"$RepoRoot\backend`"`r`nstart `"`" /B `".venv\Scripts\python.exe`" -m app.jobs.temporal_worker`r`n"
Write-IfChanged (Join-Path $StartupDir "Pacteus-Companion-Tauri.cmd") $CompanionCmd

Write-Host "=== Done ==="
