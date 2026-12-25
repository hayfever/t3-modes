"""Provider wiring, uninstallation, legacy migration, and doctor checks."""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from .registry import load_registry, modes_home, ordered_modes

HOOK_MARKER_RE = re.compile(r"t3-modes['\"]?\s+hook")
LEGACY_MARKERS = (
    "think-big/hooks/hook.py",
    "succinct/hooks/t3.py",
)


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def asset_root() -> Path:
    root = repo_root()
    if (root / "registry-index.json").is_file():
        return root
    installed = Path(sys.prefix) / "share" / "t3-modes"
    if (installed / "registry-index.json").is_file():
        return installed
    return root


def resolve_cli_bin(root: Path | None = None) -> Path:
    base = root or repo_root()
    bundled = base / "bin" / "t3-modes"
    if bundled.exists():
        return bundled
    found = shutil.which("t3-modes")
    return Path(found) if found else bundled


def load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def agy_hook_targets(home: Path) -> list[Path]:
    targets = [home / ".gemini" / "config" / "hooks.json"]
    t3_agy = home / ".t3" / "userdata" / "providers" / "antigravity"
    if t3_agy.is_dir():
        for instance in sorted(t3_agy.iterdir()):
            cfg = instance / "config"
            if cfg.is_dir():
                targets.append(cfg / "hooks.json")
    return targets


def _matches_t3_modes(command: str) -> bool:
    return bool(HOOK_MARKER_RE.search(command))


def _matches_legacy(command: str) -> bool:
    return any(m in command for m in LEGACY_MARKERS)


def upsert_hook_group(
    groups: list[dict[str, Any]],
    new_group: dict[str, Any],
    *,
    remove_legacy: bool = False,
) -> list[dict[str, Any]]:
    updated: list[dict[str, Any]] = []
    replaced = False
    for group in groups:
        cmds = [str(h.get("command", "")) for h in group.get("hooks", [])]
        matched = any(_matches_t3_modes(c) or (remove_legacy and _matches_legacy(c)) for c in cmds)
        if matched:
            if not replaced:
                updated.append(new_group)
                replaced = True
        else:
            updated.append(group)
    if not replaced:
        updated.append(new_group)
    return updated


def clean_hook_groups(path: Path) -> None:
    if not path.is_file():
        return
    data = load_json(path)
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return
    for event in list(hooks.keys()):
        kept = [
            g
            for g in hooks[event]
            if not any(_matches_t3_modes(str(h.get("command", ""))) for h in g.get("hooks", []))
        ]
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    save_json(path, data)


def sync_skill_symlinks(home: Path | None = None) -> None:
    home_dir = home or Path.home()
    skill_dirs = (
        home_dir / ".claude" / "skills",
        home_dir / ".codex" / "skills",
        home_dir / ".agents" / "skills",
        home_dir / ".gemini" / "config" / "skills",
        home_dir / ".omp" / "agent" / "skills",
    )
    reg = load_registry()
    for mode in ordered_modes(reg):
        skill_file = Path(str(mode["skillPath"]))
        if not skill_file.is_file():
            continue
        skill_dir_src = skill_file.parent
        name = mode["name"]
        for dst_root in skill_dirs:
            dst_root.mkdir(parents=True, exist_ok=True)
            link = dst_root / name
            if link.is_symlink() or not link.exists():
                if link.is_symlink():
                    link.unlink()
                link.symlink_to(
                    skill_dir_src, target_is_directory=skill_dir_src.is_dir()
                )


def remove_skill_symlinks(name: str, home: Path | None = None) -> None:
    home_dir = home or Path.home()
    for rel in (
        ".claude/skills",
        ".codex/skills",
        ".agents/skills",
        ".gemini/config/skills",
        ".omp/agent/skills",
    ):
        link = home_dir / rel / name
        if link.is_symlink():
            link.unlink()


def install_providers(
    *,
    home: Path | None = None,
    replace_legacy: bool = False,
) -> dict[str, Any]:
    home_dir = home or Path.home()
    root = repo_root()
    assets = asset_root()
    cli_bin = resolve_cli_bin(root)
    ext_src = assets / "extensions" / "t3-modes.ts"
    ps1_hook = assets / "hooks" / "t3-modes.ps1"

    # Symlink CLI into ~/.local/bin/t3-modes
    local_bin = home_dir / ".local" / "bin"
    local_bin.mkdir(parents=True, exist_ok=True)
    cli_link = local_bin / "t3-modes"
    same_target = False
    if cli_link.exists():
        try:
            same_target = cli_link.resolve() == cli_bin.resolve()
        except OSError:
            same_target = False
    if not same_target:
        if cli_link.is_symlink() or cli_link.exists():
            cli_link.unlink()
        cli_link.symlink_to(cli_bin)

    cli_cmd = str(cli_link)

    # 1. Claude Code
    claude_path = home_dir / ".claude" / "settings.json"
    claude = load_json(claude_path)
    claude_hooks = claude.setdefault("hooks", {})
    claude_hooks["SessionStart"] = upsert_hook_group(
        claude_hooks.get("SessionStart", []),
        {
            "matcher": "startup|resume|clear|compact|fork",
            "hooks": [
                {
                    "type": "command",
                    "command": f"[ ! -x '{cli_cmd}' ] || '{cli_cmd}' hook claude-session-start",
                    "timeout": 10,
                    "statusMessage": "Loading active t3-modes",
                }
            ],
        },
        remove_legacy=replace_legacy,
    )
    claude_hooks["UserPromptSubmit"] = upsert_hook_group(
        claude_hooks.get("UserPromptSubmit", []),
        {
            "hooks": [
                {
                    "type": "command",
                    "command": f"[ ! -x '{cli_cmd}' ] || '{cli_cmd}' hook claude-prompt",
                    "timeout": 10,
                }
            ],
        },
        remove_legacy=replace_legacy,
    )
    save_json(claude_path, claude)

    # 2. Codex
    codex_path = home_dir / ".codex" / "hooks.json"
    codex = load_json(codex_path)
    codex_hooks = codex.setdefault("hooks", {})
    codex_hooks["SessionStart"] = upsert_hook_group(
        codex_hooks.get("SessionStart", []),
        {
            "matcher": "startup|resume|clear|compact|fork",
            "hooks": [
                {
                    "type": "command",
                    "command": f"[ ! -x '{cli_cmd}' ] || '{cli_cmd}' hook codex-session-start",
                    "commandWindows": (
                        "powershell.exe -NoLogo -NoProfile -NonInteractive "
                        f'-ExecutionPolicy Bypass -File "{ps1_hook}" -Event codex-session-start'
                    ),
                    "timeout": 10,
                    "statusMessage": "Loading active t3-modes",
                }
            ],
        },
        remove_legacy=replace_legacy,
    )
    codex_hooks["UserPromptSubmit"] = upsert_hook_group(
        codex_hooks.get("UserPromptSubmit", []),
        {
            "hooks": [
                {
                    "type": "command",
                    "command": f"[ ! -x '{cli_cmd}' ] || '{cli_cmd}' hook codex-prompt",
                    "commandWindows": (
                        "powershell.exe -NoLogo -NoProfile -NonInteractive "
                        f'-ExecutionPolicy Bypass -File "{ps1_hook}" -Event codex-prompt'
                    ),
                    "timeout": 10,
                }
            ],
        },
        remove_legacy=replace_legacy,
    )
    save_json(codex_path, codex)

    # 3. Antigravity (standalone + all T3 provider instances)
    agy_entry = {
        "SessionStart": [
            {
                "type": "command",
                "command": f"{cli_cmd} hook agy-session-start",
                "timeout": 10,
            }
        ],
        "PreInvocation": [
            {
                "type": "command",
                "command": f"{cli_cmd} hook agy-pre-invocation",
                "timeout": 10,
            }
        ],
    }
    agy_targets = agy_hook_targets(home_dir)
    for target in agy_targets:
        data = load_json(target)
        if replace_legacy:
            for legacy_key in ("think-big", "succinct"):
                data.pop(legacy_key, None)
        data["t3-modes"] = agy_entry
        save_json(target, data)

    # 4. OMP and Pi extensions
    for ext_dir in (
        home_dir / ".omp" / "agent" / "extensions",
        home_dir / ".pi" / "agent" / "extensions",
    ):
        ext_dir.mkdir(parents=True, exist_ok=True)
        link = ext_dir / "t3-modes.ts"
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to(ext_src)
        if replace_legacy:
            legacy_tb = ext_dir / "think-big.ts"
            if legacy_tb.is_symlink() or legacy_tb.exists():
                legacy_tb.unlink()

    sync_skill_symlinks(home_dir)
    return {
        "cli": str(cli_link),
        "claude": str(claude_path),
        "codex": str(codex_path),
        "antigravity": [str(p) for p in agy_targets],
        "ompExtension": str(home_dir / ".omp" / "agent" / "extensions" / "t3-modes.ts"),
        "piExtension": str(home_dir / ".pi" / "agent" / "extensions" / "t3-modes.ts"),
    }


def uninstall_providers(*, home: Path | None = None) -> None:
    home_dir = home or Path.home()
    clean_hook_groups(home_dir / ".claude" / "settings.json")
    clean_hook_groups(home_dir / ".codex" / "hooks.json")

    for target in agy_hook_targets(home_dir):
        if not target.is_file():
            continue
        data = load_json(target)
        if "t3-modes" in data:
            del data["t3-modes"]
            save_json(target, data)

    for rel in (
        ".local/bin/t3-modes",
        ".omp/agent/extensions/t3-modes.ts",
        ".pi/agent/extensions/t3-modes.ts",
    ):
        p = home_dir / rel
        if p.is_symlink() or p.exists():
            p.unlink()


def run_doctor(*, home: Path | None = None) -> tuple[bool, list[str]]:
    home_dir = home or Path.home()
    report: list[str] = []
    ok = True

    reg = load_registry()
    modes = ordered_modes(reg)
    report.append(f"Registry: {modes_home() / 'registry.json'} ({len(modes)} mode(s))")
    for mode in modes:
        sp = Path(str(mode.get("skillPath", "")))
        state = "ON" if mode.get("enabled") else "OFF"
        if sp.is_file():
            report.append(f"  OK  mode {mode['name']} [{state}] priority={mode.get('priority', 50)} -> {sp}")
        else:
            ok = False
            report.append(f"  ERR mode {mode['name']} missing SKILL.md: {sp}")

    checks = [
        ("CLI", home_dir / ".local" / "bin" / "t3-modes"),
        ("OMP extension", home_dir / ".omp" / "agent" / "extensions" / "t3-modes.ts"),
        ("Pi extension", home_dir / ".pi" / "agent" / "extensions" / "t3-modes.ts"),
    ]
    for label, path in checks:
        if path.exists():
            report.append(f"  OK  {label}: {path}")
        else:
            ok = False
            report.append(f"  ERR {label} missing: {path}")

    for label, path in (
        ("Claude hooks", home_dir / ".claude" / "settings.json"),
        ("Codex hooks", home_dir / ".codex" / "hooks.json"),
    ):
        if not path.is_file():
            ok = False
            report.append(f"  ERR {label} missing: {path}")
            continue
        try:
            text = path.read_text(encoding="utf-8")
            json.loads(text)
            if HOOK_MARKER_RE.search(text):
                report.append(f"  OK  {label}: wired ({path})")
            else:
                ok = False
                report.append(f"  ERR {label}: t3-modes hook not found ({path})")
            for legacy in LEGACY_MARKERS:
                if legacy in text:
                    report.append(f"  WARN {label}: legacy hook still present ({legacy})")
        except json.JSONDecodeError as exc:
            ok = False
            report.append(f"  ERR {label}: invalid JSON ({exc})")

    for target in agy_hook_targets(home_dir):
        if not target.is_file():
            ok = False
            report.append(f"  ERR Antigravity hooks missing: {target}")
            continue
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            if "t3-modes" in data:
                report.append(f"  OK  Antigravity hooks: wired ({target})")
            else:
                ok = False
                report.append(f"  ERR Antigravity hooks: t3-modes key missing ({target})")
            for legacy_key in ("think-big", "succinct"):
                if legacy_key in data:
                    report.append(f"  WARN Antigravity hooks: legacy key still present ({legacy_key})")
        except json.JSONDecodeError as exc:
            ok = False
            report.append(f"  ERR Antigravity hooks: invalid JSON ({exc})")

    from .catalog import catalog_path

    catalog_file = catalog_path()
    if catalog_file.is_file():
        try:
            catalog_data = json.loads(catalog_file.read_text(encoding="utf-8"))
            raw_modes = catalog_data.get("modes", []) if isinstance(catalog_data, dict) else []
            count = len(raw_modes) if isinstance(raw_modes, list) else 0
            report.append(f"  OK  catalog: {count} mode(s) ({catalog_file})")
        except (OSError, json.JSONDecodeError) as exc:
            ok = False
            report.append(f"  ERR catalog: invalid JSON ({exc})")

    evals_latest = modes_home() / "evals" / "latest.json"
    if evals_latest.is_file():
        try:
            eval_data = json.loads(evals_latest.read_text(encoding="utf-8"))
            raw_score = (
                eval_data.get("compatibilityScore") if isinstance(eval_data, dict) else None
            )
            if isinstance(raw_score, (int, float)):
                report.append(
                    f"  OK  latest eval: {float(raw_score) * 100:.1f}% ({evals_latest})"
                )
            else:
                ok = False
                report.append(
                    f"  ERR latest eval: missing compatibilityScore ({evals_latest})"
                )
        except (OSError, json.JSONDecodeError) as exc:
            ok = False
            report.append(f"  ERR latest eval: invalid JSON ({exc})")

    return ok, report
