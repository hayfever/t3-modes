"""Persistent mode registry and SKILL.md loader."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

REGISTRY_VERSION = 1
FRONTMATTER_NAME_RE = re.compile(r"(?m)^name:\s*['\"]?([a-zA-Z0-9][a-zA-Z0-9._-]*)['\"]?\s*$")
GITHUB_SHORTHAND_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def modes_home() -> Path:
    return Path(os.environ.get("T3_MODES_HOME", Path.home() / ".t3" / "modes"))


def registry_path() -> Path:
    return modes_home() / "registry.json"


def sessions_dir() -> Path:
    return modes_home() / ".sessions"


def sources_dir() -> Path:
    return modes_home() / "sources"


def load_registry() -> dict[str, Any]:
    path = registry_path()
    if not path.is_file():
        return {"version": REGISTRY_VERSION, "modes": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("modes"), dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"version": REGISTRY_VERSION, "modes": {}}


def save_registry(data: dict[str, Any]) -> None:
    path = registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def strip_frontmatter(text: str) -> str:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return text.strip()
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            return "\n".join(lines[idx + 1 :]).strip()
    return text.strip()


def extract_frontmatter_name(text: str) -> str | None:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            fm = "\n".join(lines[1:idx])
            m = FRONTMATTER_NAME_RE.search(fm)
            return m.group(1).lower() if m else None
    return None


def find_skill_file(source: Path) -> Path:
    if source.is_file():
        return source.resolve()
    direct = source / "SKILL.md"
    if direct.is_file():
        return direct.resolve()
    skills_dir = source / "skills"
    if skills_dir.is_dir():
        candidates = sorted(skills_dir.glob("*/SKILL.md"))
        if len(candidates) == 1:
            return candidates[0].resolve()
        if len(candidates) > 1:
            names = ", ".join(c.parent.name for c in candidates)
            raise ValueError(
                f"Multiple SKILL.md files found under {skills_dir} ({names}); pass a direct path to one."
            )
    raise FileNotFoundError(f"No SKILL.md found at {source}")


def load_mode_body(mode: dict[str, Any]) -> str:
    skill_path = Path(str(mode.get("skillPath", "")))
    try:
        return strip_frontmatter(skill_path.read_text(encoding="utf-8"))
    except OSError:
        return ""


def ordered_modes(registry: dict[str, Any]) -> list[dict[str, Any]]:
    modes = list(registry.get("modes", {}).values())
    return sorted(modes, key=lambda m: (int(m.get("priority", 50)), str(m.get("name", ""))))


def normalize_name(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", raw.strip().lower()).strip("-")
    if not cleaned:
        raise ValueError(f"Invalid mode name: {raw!r}")
    return cleaned


def resolve_source(source: str, explicit_name: str | None = None) -> tuple[str, Path, Path]:
    """Resolve a local path, owner/repo shorthand, or git URL into (name, source_root, skill_path)."""
    candidate = Path(source).expanduser()
    if candidate.exists():
        resolved = candidate.resolve()
        skill_path = find_skill_file(resolved)
        fm_name = extract_frontmatter_name(skill_path.read_text(encoding="utf-8"))
        default_name = fm_name or (resolved.stem if resolved.is_file() else resolved.name)
        name = normalize_name(explicit_name or default_name)
        return name, resolved, skill_path

    # GitHub shorthand or git URL
    url = f"https://github.com/{source}.git" if GITHUB_SHORTHAND_RE.match(source) else source
    if not (url.startswith("https://") or url.startswith("http://") or url.startswith("git@")):
        raise FileNotFoundError(f"Source path not found and not a git URL: {source}")

    repo_guess = explicit_name or url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
    clone_name = normalize_name(repo_guess)
    target = sources_dir() / clone_name
    target.parent.mkdir(parents=True, exist_ok=True)

    if target.exists():
        subprocess.run(["git", "-C", str(target), "pull", "--ff-only"], check=True)
    else:
        subprocess.run(["git", "clone", "--depth", "1", url, str(target)], check=True)

    skill_path = find_skill_file(target)
    fm_name = extract_frontmatter_name(skill_path.read_text(encoding="utf-8"))
    name = normalize_name(explicit_name or fm_name or clone_name)
    return name, target, skill_path


def add_mode(
    source: str,
    *,
    name: str | None = None,
    enabled: bool = True,
    priority: int = 50,
    stop_phrases: list[str] | None = None,
) -> dict[str, Any]:
    mode_name, source_root, skill_path = resolve_source(source, explicit_name=name)
    reg = load_registry()
    existing = reg["modes"].get(mode_name, {})
    phrases = [p.strip().lower() for p in (stop_phrases or existing.get("stopPhrases") or []) if p.strip()]
    if not phrases:
        phrases = [f"pause {mode_name}", f"stop {mode_name}"]
    entry = {
        "name": mode_name,
        "source": str(source_root),
        "skillPath": str(skill_path),
        "enabled": bool(enabled),
        "priority": int(priority),
        "stopPhrases": phrases,
        "addedAt": existing.get("addedAt") or dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    reg["modes"][mode_name] = entry
    save_registry(reg)
    return entry


def remove_mode(name: str, *, delete_clone: bool = False) -> bool:
    key = normalize_name(name)
    reg = load_registry()
    entry = reg["modes"].pop(key, None)
    if entry is None:
        return False
    save_registry(reg)
    if delete_clone:
        src = Path(str(entry.get("source", "")))
        try:
            if src.is_dir() and sources_dir().resolve() in src.resolve().parents:
                shutil.rmtree(src)
        except OSError:
            pass
    return True


def set_mode_enabled(name: str, enabled: bool) -> list[str]:
    reg = load_registry()
    changed: list[str] = []
    if name.strip().lower() == "all":
        for key, mode in reg["modes"].items():
            mode["enabled"] = bool(enabled)
            changed.append(key)
    else:
        key = normalize_name(name)
        if key not in reg["modes"]:
            raise KeyError(f"Unknown mode: {name}")
        reg["modes"][key]["enabled"] = bool(enabled)
        changed.append(key)
    save_registry(reg)
    return sorted(changed)


def toggle_mode(name: str) -> tuple[str, bool]:
    key = normalize_name(name)
    reg = load_registry()
    if key not in reg["modes"]:
        raise KeyError(f"Unknown mode: {name}")
    next_state = not bool(reg["modes"][key].get("enabled", False))
    reg["modes"][key]["enabled"] = next_state
    save_registry(reg)
    return key, next_state
