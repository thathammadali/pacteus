# ==============================================================================
# Pacteus Idempotent Uninstaller (Windows PowerShell)
# Removes per-user Startup entries, Desktop app/collector tools, and optionally
# build caches (-PurgeBuild) or user data (-PurgeData).
# ==============================================================================
param(
    [string]$RepoRoot = (Resolve-Path "$PSScriptRoot\..").Path,
    [switch]$DryRun,
    [switch]$KeepCollectors,
    [switch]$PurgeBuild,
    [switch]$PurgeData
)

$ErrorActionPreference = "Stop"

function Remove-IfExists {
    param([string]$Path)
    if (-not (Test-Path $Path)) {
        Write-Host "[OK]      Already absent: $Path"
        return
    }
    if ($DryRun) {
        Write-Host "[DRY-RUN] Would remove: $Path"
        return
    }
    Remove-Item -Recurse -Force $Path
    Write-Host "[APPLY]   Removed: $Path"
}

Write-Host "=== Pacteus Idempotent Uninstaller (Windows) ==="

$StartupDir = [Environment]::GetFolderPath("Startup")
foreach ($File in @("Pacteus-Backend.cmd", "Pacteus-TemporalWorker.cmd", "Pacteus-Companion-Tauri.cmd", "PersonalOS-Backend.cmd", "PersonalOS-TemporalWorker.cmd", "PersonalOS-Companion-Tauri.cmd")) {
    Remove-IfExists (Join-Path $StartupDir $File)
}

$LocalInstallRoot = Join-Path $env:LOCALAPPDATA "pacteus"
if ($KeepCollectors) {
    Write-Host "[OK]      Keeping collectors in $LocalInstallRoot (-KeepCollectors)"
} else {
    Remove-IfExists $LocalInstallRoot
}

if ($PurgeBuild) {
    foreach ($Rel in @("backend\.venv", "apps\web\node_modules", "apps\web\.next", "apps\web\out", "apps\desktop\node_modules", "apps\desktop\dist", "apps\desktop\src-tauri\target")) {
        Remove-IfExists (Join-Path $RepoRoot $Rel)
    }
} else {
    Write-Host "[OK]      Preserved build caches (pass -PurgeBuild to remove)"
}

if ($PurgeData) {
    $CfgDir = Join-Path ([Environment]::GetFolderPath("ApplicationData")) "pacteus"
    Remove-IfExists $CfgDir
    Get-ChildItem -Path (Join-Path $RepoRoot "backend\data") -Filter "*.db*" -ErrorAction SilentlyContinue | ForEach-Object {
        Remove-IfExists $_.FullName
    }
} else {
    Write-Host "[OK]      Preserved local user data & DBs (pass -PurgeData to delete)"
}

Write-Host "=== Done ==="
