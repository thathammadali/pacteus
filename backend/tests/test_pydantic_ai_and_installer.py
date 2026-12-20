"""Tests for PydanticAIProvider (typed outputs, zero tools) and installer idempotency."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.agent.providers.factory import get_default_provider
from app.agent.providers.pydantic_ai_provider import PydanticAIProvider
from app.agent.runtime import orchestrator
from app.agent.runtime.validator import get_output_schema, validate_capability_output

REPO_ROOT = Path(__file__).resolve().parents[2]

INSTALL_SH = REPO_ROOT / "infrastructure" / "install.sh"
UNINSTALL_SH = REPO_ROOT / "infrastructure" / "uninstall.sh"

@pytest.fixture(autouse=True)
def _isolated_pacteus_config(tmp_path, monkeypatch):
    """The installer generates ~/.config/pacteus/{server.env,server.json}; keep tests off the real config dir."""
    monkeypatch.setenv("PACTEUS_CONFIG_DIR", str(tmp_path / "pacteus-config"))


def test_default_provider_is_pydantic_ai() -> None:
    prov = get_default_provider()
    assert isinstance(prov, PydanticAIProvider)


@pytest.mark.asyncio
async def test_pydantic_ai_provider_structured_extraction_and_text_reply(db_session) -> None:
    def responder(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        text = str(messages)
        if "intent_routing" in text or "Label every intent" in text:
            payload = {"intents": ["task_or_commitment"], "needs_clarification": False}
            return ModelResponse(parts=[TextPart(json.dumps(payload))])
        if "commitment" in text.lower() or "USER's own actions" in text:
            payload = {
                "items": [
                    {
                        "kind": "commitment",
                        "target_ref": None,
                        "description": "Send architecture summary to Bilal",
                        "due_phrase": "tomorrow evening",
                        "counterparty": "Bilal",
                        "quadrant": None,
                        "is_important": True,
                        "needs_clarification": False,
                    }
                ]
            }
            return ModelResponse(parts=[TextPart(json.dumps(payload))])
        return ModelResponse(parts=[TextPart("Noted cleanly via Pydantic AI.")])

    provider = PydanticAIProvider(pydantic_model=FunctionModel(responder), model_name="test-pydantic-ai")

    # Direct typed complete_json check
    resp = await provider.complete_json(
        capability="commitment_extraction",
        system_prompt="Extract only the USER's own actions.",
        user_payload={"input": {"message": "I will send architecture summary to Bilal tomorrow evening"}, "context": {}},
        json_schema=get_output_schema("commitment_extraction"),
    )
    validated = validate_capability_output("commitment_extraction", resp.content)
    assert validated["items"][0]["counterparty"] == "Bilal"

    # End-to-end orchestrator check using PydanticAIProvider
    turn = await orchestrator.handle_chat_message(
        db_session,
        content="I will send architecture summary to Bilal tomorrow evening",
        provider=provider,
    )
    assert turn["llm_offline"] is False
    assert len(turn["proposals"]) == 1
    assert turn["proposals"][0].command_type == "commitments.create"

    # Text completion check
    txt = await provider.complete_text(system_prompt="Be concise.", user_prompt="Hello")
    assert "Pydantic AI" in txt.content


def test_installer_is_strictly_idempotent_and_includes_activitywatch_and_screenpipe(tmp_path: Path) -> None:
    install_root = tmp_path / "share"
    bin_dir = tmp_path / "bin"
    systemd_dir = tmp_path / "systemd"
    autostart_dir = tmp_path / "autostart"
    applications_dir = tmp_path / "applications"

    # 1. Dry-run with defaults enabled verifies Rust, Tauri 2 build, ActivityWatch & Screenpipe are planned without writing files
    dry = subprocess.run(
        [
            str(INSTALL_SH),
            "--dry-run",
            "--skip-backend",
            "--skip-node",
            "--install-root",
            str(install_root),
            "--bin-dir",
            str(bin_dir),
            "--systemd-dir",
            str(systemd_dir),
            "--autostart-dir",
            str(autostart_dir),
            "--applications-dir",
            str(applications_dir),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Rust" in dry.stdout
    assert "ActivityWatch" in dry.stdout
    assert "Screenpipe" in dry.stdout
    assert not systemd_dir.exists()

    # Dry-run with --skip-backend only (so --skip-node is off) also plans Tauri 2 binary build
    dry_tauri = subprocess.run(
        [
            str(INSTALL_SH),
            "--dry-run",
            "--skip-backend",
            "--install-root",
            str(install_root),
            "--bin-dir",
            str(bin_dir),
            "--systemd-dir",
            str(systemd_dir),
            "--autostart-dir",
            str(autostart_dir),
            "--applications-dir",
            str(applications_dir),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Tauri 2" in dry_tauri.stdout

    # 2. Pre-create mock collector binaries in temp bin_dir to verify collector skip-if-installed idempotency
    bin_dir.mkdir(parents=True, exist_ok=True)
    for exe in ("aw-qt", "screenpipe"):
        p = bin_dir / exe
        p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        p.chmod(0o755)
    (install_root / "activitywatch").mkdir(parents=True, exist_ok=True)
    aw_mock = install_root / "activitywatch" / "aw-qt"
    aw_mock.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    aw_mock.chmod(0o755)

    cmd = [
        str(INSTALL_SH),
        "--skip-backend",
        "--skip-node",
        "--skip-rust",
        "--skip-system-deps",
        "--skip-tauri-build",
        "--install-root",
        str(install_root),
        "--bin-dir",
        str(bin_dir),
        "--systemd-dir",
        str(systemd_dir),
        "--autostart-dir",
        str(autostart_dir),
        "--applications-dir",
        str(applications_dir),
    ]

    # First real run creates all 6 systemd units + autostart + desktop application launcher on dedicated port 18420
    run1 = subprocess.run(cmd, capture_output=True, text=True, check=True)
    assert "[APPLY]   Updated:" in run1.stdout
    assert "ActivityWatch already installed" in run1.stdout
    assert "Screenpipe already installed" in run1.stdout
    for unit in (
        "pacteus-backend.service",
        "pacteus-desktop.service",
        "pacteus-temporal-worker.service",
        "pacteus-activitywatch.service",
        "pacteus-aw-watcher.service",
        "pacteus-screenpipe.service",
    ):
        assert (systemd_dir / unit).exists()
    assert "--port 18420" in (systemd_dir / "pacteus-backend.service").read_text(encoding="utf-8")
    assert (autostart_dir / "pacteus-companion.desktop").exists()
    assert (applications_dir / "pacteus.desktop").exists()

    # Second run MUST perform zero file writes (100% idempotent)
    run2 = subprocess.run(cmd, capture_output=True, text=True, check=True)
    assert "[APPLY]   Updated:" not in run2.stdout
    assert run2.stdout.count("[OK]      Unchanged:") >= 8


def test_uninstaller_removes_installed_artifacts_and_is_idempotent(tmp_path: Path) -> None:
    install_root = tmp_path / "share"
    bin_dir = tmp_path / "bin"
    systemd_dir = tmp_path / "systemd"
    autostart_dir = tmp_path / "autostart"
    applications_dir = tmp_path / "applications"

    bin_dir.mkdir(parents=True, exist_ok=True)
    for exe in ("pacteus", "pacteus-companion", "aw-qt", "screenpipe"):
        p = bin_dir / exe
        p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        p.chmod(0o755)
    (install_root / "activitywatch").mkdir(parents=True, exist_ok=True)
    (install_root / "activitywatch" / "aw-qt").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (install_root / "activitywatch" / "aw-qt").chmod(0o755)

    subprocess.run(
        [
            str(INSTALL_SH),
            "--skip-backend",
            "--skip-node",
            "--skip-rust",
            "--skip-system-deps",
            "--skip-tauri-build",
            "--install-root",
            str(install_root),
            "--bin-dir",
            str(bin_dir),
            "--systemd-dir",
            str(systemd_dir),
            "--autostart-dir",
            str(autostart_dir),
            "--applications-dir",
            str(applications_dir),
        ],
        capture_output=True,
        text=True,
        check=True,
    )

    uncmd = [
        str(UNINSTALL_SH),
        "--install-root",
        str(install_root),
        "--bin-dir",
        str(bin_dir),
        "--systemd-dir",
        str(systemd_dir),
        "--autostart-dir",
        str(autostart_dir),
        "--applications-dir",
        str(applications_dir),
    ]
    un1 = subprocess.run(uncmd, capture_output=True, text=True, check=True)
    assert "[APPLY]   Removed:" in un1.stdout
    assert not install_root.exists()
    assert not (bin_dir / "pacteus").exists()
    assert not (bin_dir / "screenpipe").exists()
    assert not (systemd_dir / "pacteus-backend.service").exists()
    assert not (systemd_dir / "pacteus-desktop.service").exists()
    assert not (autostart_dir / "pacteus-companion.desktop").exists()
    assert not (applications_dir / "pacteus.desktop").exists()

    # Second run is 100% idempotent
    un2 = subprocess.run(uncmd, capture_output=True, text=True, check=True)
    assert "[APPLY]   Removed:" not in un2.stdout
    assert "[OK]      Already absent:" in un2.stdout


def test_installer_detects_non_executable_activitywatch_appimage(tmp_path: Path) -> None:
    install_root = tmp_path / "share"
    bin_dir = tmp_path / "bin"
    systemd_dir = tmp_path / "systemd"
    autostart_dir = tmp_path / "autostart"
    applications_dir = tmp_path / "applications"

    # Simulate ActivityWatch Tauri edition extracted without +x bits (as produced earlier by python -m zipfile)
    aw_appimage = install_root / "activitywatch" / "aw-tauri" / "aw-tauri.AppImage"
    aw_appimage.parent.mkdir(parents=True, exist_ok=True)
    aw_appimage.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    aw_appimage.chmod(0o644)

    bin_dir.mkdir(parents=True, exist_ok=True)
    sp = bin_dir / "screenpipe"
    sp.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    sp.chmod(0o755)

    res = subprocess.run(
        [
            str(INSTALL_SH),
            "--skip-backend",
            "--skip-node",
            "--skip-rust",
            "--skip-system-deps",
            "--skip-tauri-build",
            "--install-root",
            str(install_root),
            "--bin-dir",
            str(bin_dir),
            "--systemd-dir",
            str(systemd_dir),
            "--autostart-dir",
            str(autostart_dir),
            "--applications-dir",
            str(applications_dir),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert f"ActivityWatch already installed ({aw_appimage})" in res.stdout
    assert (aw_appimage.stat().st_mode & 0o111) != 0
    assert (bin_dir / "activitywatch").is_symlink()
    assert (bin_dir / "aw-tauri").is_symlink()
    assert str(bin_dir / "activitywatch") in (systemd_dir / "pacteus-activitywatch.service").read_text(encoding="utf-8")

    un = subprocess.run(
        [
            str(UNINSTALL_SH),
            "--install-root",
            str(install_root),
            "--bin-dir",
            str(bin_dir),
            "--systemd-dir",
            str(systemd_dir),
            "--autostart-dir",
            str(autostart_dir),
            "--applications-dir",
            str(applications_dir),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert not (bin_dir / "activitywatch").exists()
    assert not (bin_dir / "aw-tauri").exists()
    assert "[APPLY]   Removed:" in un.stdout


def test_interventions_route_into_active_or_new_chat(db_session) -> None:
    from app.interventions.service import create_intervention

    # 1. With no recent conversation, intervention starts a new conversation and posts inline
    iv1 = create_intervention(
        db_session,
        category="focus_check",
        level=2,
        urgency="medium",
        message="You have spent 25m outside your stated task.",
        explanation="Deterministic test",
    )
    convs = orchestrator.list_conversations(db_session)
    assert len(convs) == 1
    msgs1 = orchestrator.get_messages(db_session, convs[0].id)
    assert len(msgs1) == 1
    assert msgs1[0].content == iv1.message
    assert msgs1[0].metadata_json["kind"] == "intervention"

    # 2. Within the active window, next intervention appends into the active conversation
    iv2 = create_intervention(
        db_session,
        category="rule_violation",
        level=1,
        urgency="low",
        message="Quick check-in on Spotify rule.",
        cooldown_key="test:spotify",
    )
    convs_after = orchestrator.list_conversations(db_session)
    assert len(convs_after) == 1
    msgs2 = orchestrator.get_messages(db_session, convs_after[0].id)
    assert len(msgs2) == 2
    assert msgs2[1].content == iv2.message
