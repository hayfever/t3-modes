"""Command-line entry point for t3-modes."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import __version__
from .hook import run_hook
from .installer import (
    install_providers,
    remove_skill_symlinks,
    run_doctor,
    sync_skill_symlinks,
    uninstall_providers,
)
from .registry import (
    add_mode,
    delete_profile,
    load_registry,
    ordered_modes,
    remove_mode,
    resolve_effective_states,
    save_profile,
    set_mode_enabled,
    toggle_mode,
    use_profile,
    write_project_config,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="t3-modes",
        description="Composable persistent runtime modes across T3 Code providers.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"t3-modes {__version__}")
    sub = parser.add_subparsers(dest="command")

    # add
    p_add = sub.add_parser("add", help="Register a SKILL.md mode from a path, owner/repo, or git URL")
    p_add.add_argument("source", help="Local path, GitHub owner/repo, or git URL")
    p_add.add_argument("--name", help="Override mode name")
    p_add.add_argument("--priority", type=int, default=50, help="Injection order (lower loads first)")
    p_add.add_argument(
        "--stop-phrase",
        action="append",
        dest="stop_phrases",
        help="Session-only stop phrase (repeatable)",
    )
    state_grp = p_add.add_mutually_exclusive_group()
    state_grp.add_argument("--on", action="store_true", default=True, help="Enable immediately (default)")
    state_grp.add_argument("--off", action="store_true", help="Register disabled")

    # remove
    p_rm = sub.add_parser("remove", help="Unregister a mode")
    p_rm.add_argument("name", help="Mode name")
    p_rm.add_argument("--delete-clone", action="store_true", help="Delete cloned repo under sources/")

    # on / off / toggle
    p_on = sub.add_parser("on", help="Enable a mode (or `all`) globally and persistently")
    p_on.add_argument("name", help="Mode name or `all`")

    p_off = sub.add_parser("off", help="Disable a mode (or `all`) globally and persistently")
    p_off.add_argument("name", help="Mode name or `all`")

    p_tog = sub.add_parser("toggle", help="Flip a mode ON/OFF globally")
    p_tog.add_argument("name", help="Mode name")

    # profile
    p_prof = sub.add_parser("profile", help="Manage named mode profiles (save, use, list, delete)")
    prof_sub = p_prof.add_subparsers(dest="profile_cmd")

    p_psave = prof_sub.add_parser("save", help="Save a named profile (defaults to currently enabled modes)")
    p_psave.add_argument("name", help="Profile name")
    p_psave.add_argument("modes", nargs="*", help="Optional explicit mode list (pass --empty for none)")
    p_psave.add_argument("--empty", action="store_true", help="Save an empty profile (all modes off)")

    p_puse = prof_sub.add_parser("use", help="Activate a saved profile globally")
    p_puse.add_argument("name", help="Profile name")

    prof_sub.add_parser("list", help="List saved profiles")

    p_pdel = prof_sub.add_parser("delete", help="Delete a saved profile")
    p_pdel.add_argument("name", help="Profile name")

    # init (project override)
    p_init = sub.add_parser("init", help="Create a per-project .t3-modes.json override in cwd")
    p_init.add_argument("--profile", help="Base profile name for this project")
    p_init.add_argument("--enable", action="append", help="Mode to force ON in this project (repeatable)")
    p_init.add_argument("--disable", action="append", help="Mode to force OFF in this project (repeatable)")
    p_init.add_argument("--dir", default=".", help="Target directory (default: current directory)")

    # list / status
    sub.add_parser("list", help="List registered modes and effective states for cwd")
    sub.add_parser("status", help="Show compact effective status line for cwd")

    # install / uninstall / doctor
    p_inst = sub.add_parser("install", help="Wire t3-modes across Claude Code, Codex, Antigravity, OMP, and Pi")
    p_inst.add_argument(
        "--replace-legacy",
        action="store_true",
        help="Remove standalone think-big and succinct T3 hooks to avoid duplicate injection",
    )
    sub.add_parser("uninstall", help="Remove t3-modes wiring from all providers")
    sub.add_parser("doctor", help="Check provider configs, symlinks, and registered modes")

    # hook
    p_hook = sub.add_parser("hook", help="Run a provider lifecycle hook (reads JSON on stdin)")
    p_hook.add_argument(
        "event",
        choices=(
            "claude-session-start",
            "claude-prompt",
            "codex-session-start",
            "codex-prompt",
            "agy-session-start",
            "agy-pre-invocation",
        ),
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "hook":
        try:
            return run_hook(args.event)
        except Exception:
            if args.event.startswith("agy-"):
                print("{}")
            return 0

    if args.command in (None, "status"):
        reg = load_registry()
        modes = ordered_modes(reg)
        if not modes:
            print("t3-modes: no modes registered")
            return 0
        effective, cfg_path = resolve_effective_states(reg, os.getcwd())
        summary = ", ".join(f"{m['name']}={'ON' if effective[m['name']] else 'OFF'}" for m in modes)
        extras: list[str] = []
        if reg.get("activeProfile"):
            extras.append(f"profile={reg['activeProfile']}")
        if cfg_path:
            extras.append(f"project={cfg_path}")
        suffix = f" ({', '.join(extras)})" if extras else ""
        print(f"t3-modes: {summary}{suffix}")
        return 0

    if args.command == "list":
        reg = load_registry()
        modes = ordered_modes(reg)
        if not modes:
            print("No modes registered. Run `t3-modes add <path|owner/repo>` to add one.")
            return 0
        effective, cfg_path = resolve_effective_states(reg, os.getcwd())
        if reg.get("activeProfile"):
            print(f"Active profile: {reg['activeProfile']}")
        if cfg_path:
            print(f"Project override: {cfg_path}")
        for m in modes:
            name = m["name"]
            eff = effective[name]
            glob = bool(m.get("enabled", False))
            state = "ON " if eff else "OFF"
            override_tag = " [project override]" if eff != glob else ""
            print(f"[{state}] {name} (priority {m.get('priority', 50)}){override_tag} -> {m['skillPath']}")
        return 0

    if args.command == "add":
        enabled = not args.off
        entry = add_mode(
            args.source,
            name=args.name,
            enabled=enabled,
            priority=args.priority,
            stop_phrases=args.stop_phrases,
        )
        sync_skill_symlinks()
        state = "ON" if entry["enabled"] else "OFF"
        print(f"Added mode {entry['name']} [{state}] -> {entry['skillPath']}")
        return 0

    if args.command == "remove":
        if not remove_mode(args.name, delete_clone=args.delete_clone):
            print(f"Mode not found: {args.name}", file=sys.stderr)
            return 1
        remove_skill_symlinks(args.name)
        print(f"Removed mode {args.name}")
        return 0

    if args.command == "on":
        try:
            changed = set_mode_enabled(args.name, True)
        except KeyError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print("Enabled: " + ", ".join(changed))
        return 0

    if args.command == "off":
        try:
            changed = set_mode_enabled(args.name, False)
        except KeyError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print("Disabled: " + ", ".join(changed))
        return 0

    if args.command == "toggle":
        try:
            name, state = toggle_mode(args.name)
        except KeyError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(f"{name}: {'ON' if state else 'OFF'}")
        return 0

    if args.command == "profile":
        pcmd = args.profile_cmd or "list"
        if pcmd == "list":
            reg = load_registry()
            profiles = reg.get("profiles", {})
            active = reg.get("activeProfile")
            if not profiles:
                print("No profiles saved. Run `t3-modes profile save <name>` to create one.")
                return 0
            for pname in sorted(profiles.keys()):
                marker = "*" if pname == active else " "
                mlist = ", ".join(profiles[pname]) if profiles[pname] else "(none)"
                print(f"{marker} {pname}: {mlist}")
            return 0
        if pcmd == "save":
            try:
                selected = [] if args.empty else (args.modes if args.modes else None)
                pname, saved = save_profile(args.name, selected)
            except (KeyError, ValueError) as exc:
                print(str(exc), file=sys.stderr)
                return 1
            mlist = ", ".join(saved) if saved else "(none)"
            print(f"Saved profile {pname}: {mlist}")
            return 0
        if pcmd == "use":
            try:
                pname, enabled, _disabled = use_profile(args.name)
            except KeyError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            mlist = ", ".join(enabled) if enabled else "(none)"
            print(f"Activated profile {pname}: {mlist}")
            return 0
        if pcmd == "delete":
            if not delete_profile(args.name):
                print(f"Profile not found: {args.name}", file=sys.stderr)
                return 1
            print(f"Deleted profile {args.name}")
            return 0

    if args.command == "init":
        out = write_project_config(
            Path(args.dir).expanduser().resolve(),
            profile=args.profile,
            enable=args.enable,
            disable=args.disable,
        )
        print(f"Wrote {out}")
        return 0

    if args.command == "install":
        info = install_providers(replace_legacy=args.replace_legacy)
        print(f"Wired t3-modes across Claude Code, Codex, {len(info['antigravity'])} Antigravity config(s), OMP, and Pi.")
        return 0

    if args.command == "uninstall":
        uninstall_providers()
        print("Removed t3-modes wiring from all providers.")
        return 0

    if args.command == "doctor":
        ok, lines = run_doctor()
        print("\n".join(lines))
        return 0 if ok else 1

    parser.print_help()
    return 1
