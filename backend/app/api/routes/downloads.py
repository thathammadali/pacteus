"""Public download endpoints serving Desktop (.exe) and Mobile (.apk) installers from this Pacteus server."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from app.config import settings

router = APIRouter(prefix="/api/v1/downloads", tags=["downloads"])

_REPO_ROOT = Path(__file__).resolve().parents[4]
_DESKTOP_FILENAME = "Pacteus-windows-x64-setup.exe"
_MOBILE_FILENAME = "Pacteus-android.apk"


def _locate_installer(filename: str) -> Path | None:
    candidates: list[Path] = []
    if settings.web_dir:
        candidates.append(Path(settings.web_dir).resolve() / "download" / filename)
    candidates.append(_REPO_ROOT / "apps" / "web" / "public" / "download" / filename)
    candidates.append(_REPO_ROOT / "apps" / "web" / "dist" / "download" / filename)
    for path in candidates:
        if path.is_file():
            return path
    return None


@router.get("/status")
def downloads_status(request: Request) -> dict:
    base = str(request.base_url).rstrip("/")
    desktop_file = _locate_installer(_DESKTOP_FILENAME)
    mobile_file = _locate_installer(_MOBILE_FILENAME)
    return {
        "server_url": base,
        "desktop_available": desktop_file is not None,
        "desktop_filename": _DESKTOP_FILENAME,
        "desktop_size_mb": round(desktop_file.stat().st_size / (1024 * 1024), 2) if desktop_file else None,
        "desktop_windows_url": "/api/v1/downloads/desktop" if desktop_file else None,
        "mobile_apk_available": mobile_file is not None,
        "mobile_filename": _MOBILE_FILENAME,
        "mobile_size_mb": round(mobile_file.stat().st_size / (1024 * 1024), 2) if mobile_file else None,
        "mobile_apk_url": "/api/v1/downloads/mobile" if mobile_file else None,
        "mobile_pwa_supported": True,
    }


@router.get("/desktop")
def download_desktop_installer() -> FileResponse:
    path = _locate_installer(_DESKTOP_FILENAME)
    if path is None:
        raise HTTPException(status_code=404, detail="Desktop installer not found on this server.")
    return FileResponse(
        path=path,
        filename=_DESKTOP_FILENAME,
        media_type="application/vnd.microsoft.portable-executable",
    )


@router.get("/mobile")
def download_mobile_apk() -> FileResponse:
    path = _locate_installer(_MOBILE_FILENAME)
    if path is None:
        raise HTTPException(
            status_code=404,
            detail="Android APK is not uploaded to this server yet. Use Install Mobile Web App (Add to Home Screen).",
        )
    return FileResponse(
        path=path,
        filename=_MOBILE_FILENAME,
        media_type="application/vnd.android.package-archive",
    )
