# Per-user Windows startup registration for Pacteus Tauri 2 Companion & Backend (no admin needed)
param(
    [string]$RepoRoot = (Resolve-Path "$PSScriptRoot\..\..").Path
)

$StartupDir = [Environment]::GetFolderPath("Startup")
$BackendCmd = Join-Path $StartupDir "Pacteus-Backend.cmd"
$WorkerCmd = Join-Path $StartupDir "Pacteus-TemporalWorker.cmd"
$DesktopCmd = Join-Path $StartupDir "Pacteus-Companion-Tauri.cmd"

@"
@echo off
cd /d "$RepoRoot\backend"
start "" /B ".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 18420
"@ | Set-Content -Encoding ASCII $BackendCmd

@"
@echo off
cd /d "$RepoRoot\backend"
start "" /B ".venv\Scripts\python.exe" -m app.jobs.temporal_worker
"@ | Set-Content -Encoding ASCII $WorkerCmd

@"
@echo off
cd /d "$RepoRoot\apps\desktop"
start "" /B npm run tauri dev
"@ | Set-Content -Encoding ASCII $DesktopCmd

Write-Host "Installed per-user Windows startup entries:"
Write-Host "  - $BackendCmd"
Write-Host "  - $WorkerCmd"
Write-Host "  - $DesktopCmd"
