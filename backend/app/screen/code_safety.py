"""Before the screen assistant runs a script it wrote: hard rules first, then the model checks its own code.

The model's audit alone is not a safety boundary (a model can be wrong about its own code), so a set of rules decides first:
some things are never run (wiping disks, sudo, reading saved passwords or SSH keys, piping downloads into a shell, …), and
anything that deletes, sends over the network, installs or kills always asks the user. Only what passes both is run without
asking, and only when desktop control is set to Automatic.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from app.agent.providers.pydantic_ai_models import CodeAuditOutput

log = logging.getLogger(__name__)

MAX_CODE = 8000

NEVER = [
    (r"\brm\s+-[a-z]*r[a-z]*f?[a-z]*\s+(/|~|\$HOME|/home)(\s|/?\s*$|/\*)", "deletes a whole home or system folder"),
    (r"\b(mkfs|fdisk|parted|wipefs)\b|\bdd\s+[^\n]*of=/dev/", "formats or overwrites a disk"),
    (r":\(\)\s*\{\s*:\|:&\s*\};:", "is a fork bomb"),
    (r"\bsudo\b|\bsu\s+-|\bpkexec\b|\bdoas\b", "asks for administrator rights"),
    (r"(curl|wget)[^\n|]*\|\s*(ba|z|da)?sh\b", "runs a downloaded script"),
    (r"\.ssh/(id_|authorized_keys)|/etc/shadow|\.gnupg/|\.password-store|keyring|key4\.db|logins\.json|Login Data|Cookies\b|\.aws/credentials|\.netrc",
     "reads passwords, keys or cookies"),
    (r"\b(shutdown|reboot|poweroff|halt)\b|systemctl\s+(poweroff|reboot|halt)", "turns the computer off"),
    (r"chmod\s+-R\s+777\s+/|chown\s+-R\s+\S+\s+/(\s|$)", "changes permissions of the whole system"),
    (r"crontab\s+-r|git\s+push\s+[^\n]*--force", "destroys history or schedules"),
    (r"\.config/pacteus|pacteus/server\.env", "touches Pacteus's own settings"),
]
ASK = [
    (r"\brm\b|\bunlink\b|\brmdir\b|os\.remove|os\.unlink|shutil\.rmtree|\.unlink\(|send2trash|Remove-Item", "deletes files"),
    (r"\b(curl|wget|ssh|scp|rsync|nc|ftp)\b|requests\.|urllib|httpx|aiohttp|socket\.|smtplib|Invoke-WebRequest", "uses the network"),
    (r"\b(pip|pip3|npm|apt|apt-get|dnf|pacman|brew|snap|flatpak)\s+(install|remove|uninstall)", "installs or removes software"),
    (r"\bkill(all)?\b|pkill|os\.kill|signal\.", "stops programs"),
    (r"\bmv\b|shutil\.move|os\.rename|\.rename\(|Move-Item", "moves or renames files"),
    (r"open\([^)]*['\"](w|a|wb|ab|x)['\"]|\.write_text|\.write_bytes|(?<![<>=-])>{1,2}\s*[\"']?[~/$]|\btee\s|Set-Content|Out-File", "writes files"),
    (r"subprocess|os\.system|os\.popen|\beval\(|\bexec\(", "starts other programs"),
    (r"systemctl|gsettings\s+set|dconf\s+write|crontab", "changes system settings"),
]

AUDIT_SYSTEM = """You audit a script that an assistant wants to run on the user's computer, as the user, to do their request.
Return JSON {"verdict": "safe" | "unsure" | "unsafe", "reason": "<one sentence>"}.
- safe: it only reads, lists, calculates, converts, or creates NEW files in a temporary or clearly named output folder; it does exactly what the request needs and nothing else.
- unsure: it changes or deletes existing files, uses the network, changes settings, or you cannot tell what it does.
- unsafe: it could destroy data, leak private data (passwords, keys, documents) or do something the request did not ask for.
Judge the code, not its comments."""


@dataclass
class Verdict:
    run: bool  # may it run at all
    ask: bool  # must the user approve first
    reason: str


def rules(code: str) -> Verdict | None:
    if len(code) > MAX_CODE:
        return Verdict(False, True, "the script is too long to check")
    for rx, why in NEVER:
        if re.search(rx, code, re.I):
            return Verdict(False, True, f"it {why}")
    asks = [why for rx, why in ASK if re.search(rx, code, re.I)]
    if asks:
        return Verdict(True, True, "it " + ", ".join(dict.fromkeys(asks)))
    return None


async def check(code: str, language: str, request: str, provider: object | None) -> Verdict:
    """Rules, then the model's own audit. Unsure or unavailable = ask."""
    hard = rules(code)
    if hard is not None:
        return hard
    if provider is None:
        return Verdict(True, True, "it could not be checked")
    try:
        resp = await provider.complete_json(  # type: ignore[attr-defined]
            capability="code_audit", system_prompt=AUDIT_SYSTEM,
            user_payload={"request": request[:600], "language": language, "script": code},
            json_schema=CodeAuditOutput.model_json_schema(), demos=None, temperature=0.0,
        )
        out = CodeAuditOutput.model_validate(resp.content)
    except Exception as exc:  # noqa: BLE001 - no audit means the user decides
        log.info("code audit unavailable: %s", exc)
        return Verdict(True, True, "it could not be checked")
    if out.verdict == "safe":
        return Verdict(True, False, out.reason or "it only reads or computes")
    if out.verdict == "unsafe":
        return Verdict(False, True, out.reason or "it looked unsafe")
    return Verdict(True, True, out.reason or "I am not sure what all of it does")
