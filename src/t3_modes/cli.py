"""Command-line entry point for t3-modes."""

from __future__ import annotations

import argparse
import sys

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
    load_registry,
    ordered_modes,
    remove_mode,
    set_mode_enabled,
    toggle_mode,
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

    # list / status
    sub.add_parser("list", help="List registered modes and states")
    sub.add_parser("status", help="Show compact status line")

    # install / uninstall / doctor
    p_inst = sub.add_parser("install", help="Wire t3-modes across Claude Code, Codex, Antigravity, OMP, and Pi")
    p_inst.add_argument(
        "--replace-legacy",
        action="store_true",
        help="Remove standalone think-big and succinct T3 hooks to avoid duplicate injection",
    )
    sub.add_parser("uninstall", help="Remove t3-modes wiring from all providers")
    sub.add_parser("doctor", help="Check provider configs, symlinks, and registered modes")

    # hook (internal entrypoint for provider hooks)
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
        modes = ordered_modes(load_registry())
        if not modes:
            print("t3-modes: no modes registered")
            return 0
        summary = ", ".join(f"{m['name']}={'ON' if m.get('enabled') else 'OFF'}" for m in modes)
        print(f"t3-modes: {summary}")
        return 0

    if args.command == "list":
        modes = ordered_modes(load_registry())
        if not modes:
            print("No modes registered. Run `t3-modes add <path|owner/repo>` to add one.")
            return 0
        for m in modes:
            state = "ON " if m.get("enabled") else "OFF"
            print(f"[{state}] {m['name']} (priority {m.get('priority', 50)}) -> {m['skillPath']}")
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
