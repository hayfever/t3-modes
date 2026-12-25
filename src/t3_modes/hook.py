"""Unified cross-provider hook runner for Claude Code, Codex, and Antigravity.

Runs once per lifecycle event for ALL registered modes (one fast process instead
of N separate hooks), unwraps T3 Code's <user_request> envelope, handles both
`/modes ...` and `/<mode> ...` toggles, and syncs mid-session deltas across open
threads with zero duplicate injection.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

from .registry import (
    load_mode_body,
    load_registry,
    ordered_modes,
    save_registry,
    sessions_dir,
)

T3_USER_REQUEST_RE = re.compile(
    r"<t3_code_instructions>[\s\S]*?</t3_code_instructions>[\s\S]*?<user_request>([\s\S]*?)</user_request>",
    re.IGNORECASE,
)
MODES_CMD_RE = re.compile(
    r"^\s*[/\$](?:t3-)?modes(?:\s+(status|list|on|off|toggle)(?:\s+([a-z0-9_-]+))?)?\s*$",
    re.IGNORECASE,
)


def unwrap_prompt(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    m = T3_USER_REQUEST_RE.search(text)
    return (m.group(1) if m else text).strip()


def session_file(provider: str, session_id: str) -> Path:
    digest = hashlib.sha256(f"{provider}:{session_id}".encode("utf-8")).hexdigest()[:24]
    return sessions_dir() / f"{digest}.json"


def read_session(provider: str, session_id: str) -> dict[str, Any]:
    if not session_id:
        return {"modes": {}}
    try:
        data = json.loads(session_file(provider, session_id).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("modes", {})
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"modes": {}}


def write_session(provider: str, session_id: str, state: dict[str, Any]) -> None:
    if not session_id:
        return
    try:
        sdir = sessions_dir()
        sdir.mkdir(parents=True, exist_ok=True)
        state["updatedAt"] = time.time()
        session_file(provider, session_id).write_text(json.dumps(state), encoding="utf-8")
        entries = list(sdir.iterdir())
        if len(entries) > 96:
            cutoff = time.time() - 7 * 86400
            for entry in entries:
                try:
                    if entry.stat().st_mtime < cutoff:
                        entry.unlink(missing_ok=True)
                except OSError:
                    pass
    except OSError:
        pass


def format_mode_active(mode: dict[str, Any], body: str) -> str:
    name = mode["name"]
    phrases = mode.get("stopPhrases") or []
    pause_hint = f' "{phrases[0]}" pauses it for this session.' if phrases else ""
    return (
        f"T3 MODE ACTIVE: {name} (persistent global mode). "
        f"Apply these rules alongside the user's request.{pause_hint} "
        f"`/{name} off` or `t3-modes off {name}` turns it off globally.\n\n{body}"
    )


def format_mode_off(name: str) -> str:
    return (
        f"T3 MODE OFF: {name}. Ignore the `{name}` rules injected earlier in this "
        "conversation and stop applying them."
    )


def parse_mode_command(
    prompt: str,
    registry: dict[str, Any],
    session_modes: dict[str, dict[str, Any]],
) -> tuple[str, str | None, str | None] | None:
    """Return (kind, action, target_mode) or None.

    kind: "modes" (global /modes command) | "mode" (per-mode command)
    """
    if not prompt:
        return None

    m = MODES_CMD_RE.match(prompt)
    if m:
        action = (m.group(1) or "status").lower()
        target = m.group(2).lower() if m.group(2) else None
        return ("modes", action, target)

    lower = prompt.lower()
    modes = registry.get("modes", {})

    # Direct per-mode slash/dollar command: /<name> [on|off|toggle|status|stop|pause]
    direct = re.match(
        r"^\s*[/\$](?:skill:)?([a-z0-9_-]+)(?::[a-z0-9_-]+)?(?:\s+(on|off|toggle|status|stop|pause))?\s*$",
        lower,
    )
    if direct:
        cand = direct.group(1)
        if cand in modes:
            arg = direct.group(2) or "session-on"
            if arg in ("stop", "pause"):
                arg = "session-off"
            return ("mode", arg, cand)

    # Registered stop phrases (only trigger when that mode is currently active)
    for name, mode in modes.items():
        phrases = [p.lower() for p in (mode.get("stopPhrases") or [])]
        if lower in phrases:
            sstate = session_modes.get(name, {})
            active = bool(sstate.get("injected", False)) or (
                bool(mode.get("enabled", False)) and not bool(sstate.get("paused", False))
            )
            if active:
                return ("mode", "session-off", name)

    return None


def status_summary(registry: dict[str, Any]) -> str:
    items = ordered_modes(registry)
    if not items:
        return "No modes registered in t3-modes."
    parts = [f"{m['name']}={'ON' if m.get('enabled') else 'OFF'}" for m in items]
    return "t3-modes status: " + ", ".join(parts)


def handle_command(
    parsed: tuple[str, str | None, str | None],
    registry: dict[str, Any],
    session: dict[str, Any],
) -> str:
    kind, action, target = parsed
    modes = registry.get("modes", {})
    smodes = session.setdefault("modes", {})

    if kind == "modes" and action in ("status", "list"):
        return (
            f"The user checked t3-modes status. {status_summary(registry)}. "
            "Report this concisely in one line."
        )

    if kind == "modes" and action in ("on", "off", "toggle"):
        if not target:
            return (
                f"The user ran /modes {action} without naming a mode. "
                f"{status_summary(registry)}. Tell the user to specify a mode name or `all`."
            )
        targets = sorted(modes.keys()) if target == "all" else ([target] if target in modes else [])
        if not targets:
            return (
                f"The user tried to {action} unknown mode `{target}`. "
                f"{status_summary(registry)}. Tell the user in one line."
            )
        blocks: list[str] = []
        changed_summary: list[str] = []
        for name in targets:
            next_on = (not bool(modes[name].get("enabled"))) if action == "toggle" else (action == "on")
            modes[name]["enabled"] = next_on
            changed_summary.append(f"{name}={'ON' if next_on else 'OFF'}")
            if next_on:
                body = load_mode_body(modes[name])
                smodes[name] = {"injected": True, "paused": False}
                if body:
                    blocks.append(format_mode_active(modes[name], body))
            else:
                smodes[name] = {"injected": False, "paused": False}
                blocks.append(format_mode_off(name))
        save_registry(registry)
        confirm = (
            f"The user updated persistent global modes: {', '.join(changed_summary)}. "
            "Confirm in one short line."
        )
        blocks.append(confirm)
        return "\n\n".join(blocks)

    # Per-mode command
    assert target is not None
    mode = modes[target]
    if action == "status":
        state = "ON" if mode.get("enabled") else "OFF"
        return (
            f"The user checked `{target}` mode status. Global persistent `{target}` mode is {state}. "
            "Report this in one short line."
        )

    if action == "toggle":
        action = "off" if mode.get("enabled") else "on"

    if action == "on":
        mode["enabled"] = True
        save_registry(registry)
        smodes[target] = {"injected": True, "paused": False}
        body = load_mode_body(mode)
        confirm = (
            f"The user turned `{target}` mode ON globally and persistently across all providers. "
            "Confirm in one short line."
        )
        return f"{confirm}\n\n{format_mode_active(mode, body)}" if body else confirm

    if action == "off":
        mode["enabled"] = False
        save_registry(registry)
        smodes[target] = {"injected": False, "paused": False}
        return (
            f"{format_mode_off(target)}\n\n"
            f"The user turned `{target}` mode OFF globally and persistently across all providers. "
            "Confirm in one short line."
        )

    if action == "session-on":
        smodes[target] = {"injected": True, "paused": False}
        body = load_mode_body(mode)
        confirm = f"The user enabled `{target}` mode for this session. Confirm in one short line."
        return f"{confirm}\n\n{format_mode_active(mode, body)}" if body else confirm

    # session-off
    smodes[target] = {"injected": False, "paused": True}
    return (
        f"{format_mode_off(target)}\n\n"
        f"The user paused `{target}` mode for this session only (the global state was not changed). "
        "Confirm in one short line."
    )


def sync_all_modes(
    registry: dict[str, Any],
    session: dict[str, Any],
    *,
    force_reinject: bool = False,
) -> str:
    smodes = session.setdefault("modes", {})
    blocks: list[str] = []

    for mode in ordered_modes(registry):
        name = mode["name"]
        enabled = bool(mode.get("enabled", False))
        sstate = smodes.get(name, {})
        injected = bool(sstate.get("injected", False))
        paused = bool(sstate.get("paused", False))

        if paused:
            if not enabled:
                smodes[name] = {"injected": False, "paused": False}
            continue

        if enabled and (force_reinject or not injected):
            body = load_mode_body(mode)
            if body:
                smodes[name] = {"injected": True, "paused": False}
                blocks.append(format_mode_active(mode, body))
        elif not enabled and injected:
            smodes[name] = {"injected": False, "paused": False}
            blocks.append(format_mode_off(name))

    # Clean up modes that were removed from registry while session was open
    for name in list(smodes.keys()):
        if name not in registry.get("modes", {}):
            if smodes[name].get("injected"):
                blocks.append(format_mode_off(name))
            del smodes[name]

    return "\n\n---\n\n".join(blocks)


def read_stdin_json() -> dict[str, Any]:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def emit_agy(message: str) -> None:
    if not message:
        print("{}")
        return
    print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": message}}]}))


def run_hook(mode_event: str) -> int:
    data = read_stdin_json()
    registry = load_registry()

    if mode_event in ("claude-session-start", "codex-session-start"):
        provider = "claude" if mode_event.startswith("claude") else "codex"
        session_id = str(data.get("session_id") or data.get("sessionId") or "")
        session = read_session(provider, session_id)
        msg = sync_all_modes(registry, session, force_reinject=True)
        write_session(provider, session_id, session)
        if msg:
            print(msg)
        return 0

    if mode_event in ("claude-prompt", "codex-prompt"):
        provider = "claude" if mode_event.startswith("claude") else "codex"
        session_id = str(data.get("session_id") or data.get("sessionId") or "")
        session = read_session(provider, session_id)
        prompt = unwrap_prompt(str(data.get("prompt") or ""))
        parsed = parse_mode_command(prompt, registry, session.get("modes", {}))
        if parsed:
            msg = handle_command(parsed, registry, session)
        else:
            msg = sync_all_modes(registry, session, force_reinject=False)
        write_session(provider, session_id, session)
        if msg:
            print(msg)
        return 0

    if mode_event == "agy-session-start":
        session_id = str(data.get("conversationId") or "")
        session = read_session("agy", session_id)
        msg = sync_all_modes(registry, session, force_reinject=True)
        write_session("agy", session_id, session)
        emit_agy(msg)
        return 0

    if mode_event == "agy-pre-invocation":
        if data.get("invocationNum", 0) != 0:
            emit_agy("")
            return 0
        session_id = str(data.get("conversationId") or "")
        session = read_session("agy", session_id)
        initial_steps = data.get("initialNumSteps")
        last_steps = session.get("lastSteps")
        compacted = (
            isinstance(initial_steps, int)
            and isinstance(last_steps, int)
            and initial_steps < last_steps
        )
        prompt = unwrap_prompt(str(data.get("lastUserInput") or ""))
        parsed = parse_mode_command(prompt, registry, session.get("modes", {}))
        if parsed:
            msg = handle_command(parsed, registry, session)
        else:
            msg = sync_all_modes(registry, session, force_reinject=compacted)
        if isinstance(initial_steps, int):
            session["lastSteps"] = initial_steps
        write_session("agy", session_id, session)
        emit_agy(msg)
        return 0

    return 0
