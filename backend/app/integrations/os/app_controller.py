"""Safe narrow OS Application Controller Executor (TRD §13.3, §15.2, PRD §13)."""
from __future__ import annotations

import os
import platform
import re
import signal
import subprocess
from dataclasses import dataclass
from typing import Callable

from sqlalchemy.orm import Session

from app.infrastructure.models import ConstitutionRule
from app.infrastructure.telemetry import get_or_create_settings, record_telemetry
from app.permissions import service as permissions_svc


@dataclass(frozen=True)
class TrustedAppEntry:
    app_id: str
    display_name: str
    linux_process_names: tuple[str, ...]
    windows_process_names: tuple[str, ...]
    category: str
    unsaved_work_risk: bool = False


# Only applications explicitly registered here may ever be resolved by the executor.
# Arbitrary process names supplied by an LLM are strictly rejected.
TRUSTED_APP_REGISTRY: dict[str, TrustedAppEntry] = {
    "spotify": TrustedAppEntry(
        app_id="spotify",
        display_name="Spotify",
        linux_process_names=("spotify", "com.spotify.Client"),
        windows_process_names=("Spotify.exe",),
        category="music",
        unsaved_work_risk=False,
    ),
    "discord": TrustedAppEntry(
        app_id="discord",
        display_name="Discord",
        linux_process_names=("Discord", "discord", "DiscordPTB", "DiscordCanary"),
        windows_process_names=("Discord.exe",),
        category="chat",
        unsaved_work_risk=False,
    ),
    "steam": TrustedAppEntry(
        app_id="steam",
        display_name="Steam",
        linux_process_names=("steam",),
        windows_process_names=("steam.exe",),
        category="gaming",
        unsaved_work_risk=True,
    ),
    "vlc": TrustedAppEntry(
        app_id="vlc",
        display_name="VLC Media Player",
        linux_process_names=("vlc",),
        windows_process_names=("vlc.exe",),
        category="media",
        unsaved_work_risk=False,
    ),
}


@dataclass(frozen=True)
class AppControlResult:
    executed: bool
    decision: str  # closed_gracefully | denied | blocked_emergency_override | untrusted_target | unsaved_work_safeguard | dry_run_ok | not_running | error
    target: str
    reason: str
    pids_signaled: list[int]


def resolve_trusted_app(target: str) -> TrustedAppEntry | None:
    key = target.strip().lower()
    if key in TRUSTED_APP_REGISTRY:
        return TRUSTED_APP_REGISTRY[key]
    for entry in TRUSTED_APP_REGISTRY.values():
        if entry.display_name.lower() == key:
            return entry
    return None


_SAFE_APP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+-]{1,62}$")


_LINUX_PROCESS_ALIASES: dict[str, tuple[str, ...]] = {
    "firefox": ("firefox", "firefox-bin", "firefox-esr"),
    "chrome": ("chrome", "google-chrome", "chromium", "chromium-browser"),
    "chromium": ("chromium", "chromium-browser", "chrome"),
    "brave": ("brave", "brave-browser"),
}


def list_managed_apps(db: Session) -> list[TrustedAppEntry]:
    """Return built-in trusted apps plus user-approved dynamic distraction apps."""
    entries: dict[str, TrustedAppEntry] = dict(TRUSTED_APP_REGISTRY)
    rules = (
        db.query(ConstitutionRule)
        .filter(ConstitutionRule.active.is_(True), ConstitutionRule.user_approved.is_(True))
        .all()
    )
    for rule in rules:
        scope = rule.scope if isinstance(rule.scope, dict) else {}
        apps = scope.get("applications") or []
        if not isinstance(apps, list):
            continue
        for raw_app in apps:
            app_name = str(raw_app or "").strip()
            low = app_name.lower()
            if (
                not app_name
                or low in entries
                or low in permissions_svc.PROTECTED_SYSTEM_TARGETS
                or not _SAFE_APP_NAME_RE.match(app_name)
            ):
                continue
            proc_names = _LINUX_PROCESS_ALIASES.get(low, (app_name, low))
            entries[low] = TrustedAppEntry(
                app_id=low,
                display_name=app_name,
                linux_process_names=proc_names,
                windows_process_names=(f"{app_name}.exe",),
                category="user_distraction",
                unsaved_work_risk=not bool(scope.get("allow_close")),
            )
    return list(entries.values())


def resolve_managed_app(db: Session, target: str) -> TrustedAppEntry | None:
    builtin = resolve_trusted_app(target)
    if builtin is not None:
        return builtin
    key = target.strip().lower()
    managed = list_managed_apps(db)
    for entry in managed:
        if entry.app_id == key or entry.display_name.lower() == key:
            return entry
    # Match ActivityWatch window/snap identifiers (e.g., "firefox_firefox", "google-chrome")
    if key:
        for entry in managed:
            if len(entry.app_id) >= 4 and (entry.app_id in key or key in entry.app_id):
                return entry
    return None


def _find_pids_linux(process_names: tuple[str, ...]) -> list[int]:
    pids: list[int] = []
    my_pid = os.getpid()
    for name in process_names:
        try:
            proc = subprocess.run(
                ["pgrep", "-i", "-x", name],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            for line in proc.stdout.splitlines():
                line = line.strip()
                if line.isdigit():
                    pid = int(line)
                    if pid != my_pid and pid > 1:
                        pids.append(pid)
        except Exception:
            continue
    return sorted(set(pids))


def request_graceful_close(
    db: Session,
    *,
    target: str,
    actor: str = "enforcement_workflow",
    warned: bool = True,
    confirm_unsaved_work: bool = False,
    dry_run: bool = False,
    signal_fn: Callable[[int, int], None] | None = None,
    pid_finder: Callable[[tuple[str, ...]], list[int]] | None = None,
) -> AppControlResult:
    """
    Execute a graceful application close ONLY if:
    1. Emergency override is NOT active.
    2. Target is NOT a protected system process.
    3. Target resolves in TRUSTED_APP_REGISTRY (no arbitrary LLM process names).
    4. Fresh PermissionService.authorize(db, 'close_app', target=...) succeeds right now.
    5. Unsaved-work safeguard is respected.
    """
    app_settings = get_or_create_settings(db)
    if app_settings.emergency_override:
        permissions_svc.record_audit(
            db,
            "os.close_app",
            actor=actor,
            target=target,
            allowed=False,
            details={"reason": "Emergency override is active; all enforcement disabled"},
        )
        record_telemetry(db, metric_type="permission_denial", component="app_controller", ok=False, detail_code="emergency_override")
        return AppControlResult(False, "blocked_emergency_override", target, "Emergency override is active", [])

    if target.strip().lower() in permissions_svc.PROTECTED_SYSTEM_TARGETS:
        permissions_svc.record_audit(
            db,
            "os.close_app",
            actor=actor,
            target=target,
            allowed=False,
            details={"reason": "Protected system process blocked"},
        )
        record_telemetry(db, metric_type="permission_denial", component="app_controller", ok=False, detail_code="protected_system_target")
        return AppControlResult(False, "denied", target, "Protected system processes cannot be closed", [])

    entry = resolve_managed_app(db, target)
    if entry is None:
        permissions_svc.record_audit(
            db,
            "os.close_app",
            actor=actor,
            target=target,
            allowed=False,
            details={"reason": "Target not in trusted application registry"},
        )
        record_telemetry(db, metric_type="permission_denial", component="app_controller", ok=False, detail_code="untrusted_target")
        return AppControlResult(
            False,
            "untrusted_target",
            target,
            f"'{target}' is not in the trusted application registry",
            [],
        )

    # Fresh authorization check immediately prior to execution (TRD §3.4, §15.2)
    auth = permissions_svc.authorize(db, "close_app", target=entry.display_name, actor=actor)
    if not auth.allowed:
        # Also allow matching canonical app_id in allowlist
        auth = permissions_svc.authorize(db, "close_app", target=entry.app_id, actor=actor)
    if not auth.allowed:
        record_telemetry(db, metric_type="permission_denial", component="app_controller", ok=False, detail_code="permission_denied")
        return AppControlResult(False, "denied", entry.display_name, auth.reason, [])

    if not warned:
        permissions_svc.record_audit(
            db,
            "os.close_app",
            actor=actor,
            target=entry.display_name,
            allowed=False,
            details={"reason": "Warning required before graceful close"},
        )
        return AppControlResult(False, "denied", entry.display_name, "User warning required before close", [])

    if entry.unsaved_work_risk and not confirm_unsaved_work:
        permissions_svc.record_audit(
            db,
            "os.close_app",
            actor=actor,
            target=entry.display_name,
            allowed=False,
            details={"reason": "Aborted due to unsaved-work safeguard"},
        )
        return AppControlResult(
            False,
            "unsaved_work_safeguard",
            entry.display_name,
            "App carries unsaved-work risk and confirmation was not given",
            [],
        )

    if dry_run:
        permissions_svc.record_audit(
            db,
            "os.close_app",
            actor=actor,
            target=entry.display_name,
            allowed=True,
            details={"dry_run": True},
        )
        return AppControlResult(True, "dry_run_ok", entry.display_name, "Dry-run graceful close verified", [])

    sys_name = platform.system().lower()
    if sys_name == "linux":
        finder = pid_finder or _find_pids_linux
        pids = finder(entry.linux_process_names)
        if not pids:
            permissions_svc.record_audit(
                db,
                "os.close_app",
                actor=actor,
                target=entry.display_name,
                allowed=True,
                details={"result": "not_running"},
            )
            return AppControlResult(False, "not_running", entry.display_name, "Application is not currently running", [])

        signaler = signal_fn or os.kill
        signaled: list[int] = []
        for pid in pids:
            try:
                # SIGTERM ONLY — graceful termination request, never SIGKILL
                signaler(pid, signal.SIGTERM)
                signaled.append(pid)
            except ProcessLookupError:
                continue
            except PermissionError:
                continue

        permissions_svc.record_audit(
            db,
            "os.close_app",
            actor=actor,
            target=entry.display_name,
            allowed=True,
            details={"result": "closed_gracefully", "signal": "SIGTERM", "pids": signaled},
        )
        return AppControlResult(
            True,
            "closed_gracefully",
            entry.display_name,
            f"Sent graceful SIGTERM to {len(signaled)} process(es)",
            signaled,
        )

    if sys_name.startswith("win"):
        # Graceful WM_CLOSE via taskkill WITHOUT /F
        try:
            for pname in entry.windows_process_names:
                subprocess.run(["taskkill", "/IM", pname], check=False, timeout=5)
            permissions_svc.record_audit(
                db,
                "os.close_app",
                actor=actor,
                target=entry.display_name,
                allowed=True,
                details={"result": "closed_gracefully", "mechanism": "WM_CLOSE"},
            )
            return AppControlResult(True, "closed_gracefully", entry.display_name, "Requested graceful WM_CLOSE", [])
        except Exception as exc:
            return AppControlResult(False, "error", entry.display_name, str(exc), [])

    return AppControlResult(False, "denied", entry.display_name, f"Unsupported OS: {sys_name}", [])
