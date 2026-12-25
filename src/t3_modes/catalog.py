"""Curated public mode catalog, profile packs, and update helpers."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from .installer import asset_root, sync_skill_symlinks
from .registry import (
    add_mode,
    load_registry,
    normalize_name,
    ordered_modes,
    save_profile,
    save_registry,
    sources_dir,
    use_profile,
)

CATALOG_VERSION = 1
CATALOG_ENV_VAR = "T3_MODES_CATALOG"
DEFAULT_CATALOG_NAME = "registry-index.json"


def bundled_catalog_path() -> Path:
    return asset_root() / DEFAULT_CATALOG_NAME


def catalog_path(index_path: Path | None = None) -> Path:
    if index_path is not None:
        return Path(index_path).expanduser()
    env_path = os.environ.get(CATALOG_ENV_VAR)
    if env_path:
        return Path(env_path).expanduser()
    return bundled_catalog_path()


def load_catalog(index_path: Path | None = None) -> dict[str, Any]:
    """Load the catalog index from an explicit path, T3_MODES_CATALOG, or the bundled file."""
    path = catalog_path(index_path)
    if not path.is_file():
        raise FileNotFoundError(f"Catalog index not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Catalog index must be a JSON object: {path}")
    modes = data.get("modes", [])
    if not isinstance(modes, list):
        raise ValueError(f"Catalog 'modes' must be a list: {path}")
    packs = data.get("packs", {})
    if not isinstance(packs, (dict, list)):
        raise ValueError(f"Catalog 'packs' must be an object or list: {path}")
    normalized = dict(data)
    normalized.setdefault("version", CATALOG_VERSION)
    normalized["modes"] = modes
    normalized["packs"] = packs
    return normalized


def _matches_query(needle: str, *values: Any) -> bool:
    if not needle:
        return True
    chunks: list[str] = []
    for value in values:
        if isinstance(value, str):
            if value:
                chunks.append(value)
        elif isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, str) and item:
                    chunks.append(item)
    return needle in " ".join(chunks).casefold()


def _pack_parts(value: Any) -> tuple[list[str], str, list[str]]:
    if isinstance(value, list):
        return [str(v) for v in value], "", []
    if isinstance(value, dict):
        raw_modes = value.get("modes", [])
        modes = [str(v) for v in raw_modes] if isinstance(raw_modes, list) else []
        raw_description = value.get("description", "")
        description = raw_description if isinstance(raw_description, str) else ""
        raw_tags = value.get("tags", [])
        tags = [str(t) for t in raw_tags] if isinstance(raw_tags, list) else []
        return modes, description, tags
    return [], "", []


def search_catalog(query: str = "", *, index_path: Path | None = None) -> dict[str, Any]:
    """Filter catalog modes and packs by name, description, and tags."""
    catalog = load_catalog(index_path)
    needle = query.strip().casefold()

    modes_raw = catalog.get("modes", [])
    if not isinstance(modes_raw, list):
        modes_raw = []
    matched_modes = [
        mode
        for mode in modes_raw
        if isinstance(mode, dict)
        and _matches_query(needle, mode.get("name", ""), mode.get("description", ""), mode.get("tags", []))
    ]

    packs_raw = catalog.get("packs", {})
    if isinstance(packs_raw, dict):
        matched_packs: Any = {}
        for name, value in packs_raw.items():
            pack_modes, description, tags = _pack_parts(value)
            if _matches_query(needle, str(name), description, tags, pack_modes):
                matched_packs[name] = value
    elif isinstance(packs_raw, list):
        matched_packs = []
        for entry in packs_raw:
            if not isinstance(entry, dict):
                continue
            pack_modes, description, tags = _pack_parts(entry)
            if _matches_query(needle, str(entry.get("name", "")), description, tags, pack_modes):
                matched_packs.append(entry)
    else:
        matched_packs = packs_raw

    result = {k: v for k, v in catalog.items() if k not in ("modes", "packs")}
    result["modes"] = matched_modes
    result["packs"] = matched_packs
    return result


def _run_git(cwd: Path, args: list[str], *, timeout: int = 60) -> subprocess.CompletedProcess[str] | None:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        return subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
            env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def get_git_head(path: Path) -> str | None:
    """Return the HEAD commit SHA when path is inside a git repository."""
    target = Path(path).expanduser()
    if target.is_file():
        target = target.parent
    elif not target.exists():
        return None
    proc = _run_git(target, ["rev-parse", "HEAD"], timeout=15)
    if proc is None or proc.returncode != 0:
        return None
    sha = proc.stdout.strip()
    return sha or None


def _resolve_mode_source(source: str) -> str:
    candidate = Path(source).expanduser()
    if candidate.is_absolute():
        return str(candidate)
    repo_candidate = (asset_root() / candidate).resolve()
    if repo_candidate.exists():
        return str(repo_candidate)
    if candidate.parts and candidate.parts[0] == "modes":
        return str(repo_candidate)
    if source.startswith(("./", "../")):
        return str(repo_candidate)
    return source


def _catalog_packs(catalog: dict[str, Any]) -> list[tuple[str, Any]]:
    packs = catalog.get("packs", {})
    if isinstance(packs, dict):
        return [(str(name), value) for name, value in packs.items()]
    if isinstance(packs, list):
        entries: list[tuple[str, Any]] = []
        for item in packs:
            if isinstance(item, dict) and item.get("name"):
                entries.append((str(item["name"]), item))
        return entries
    return []


def _pack_mode_names(value: Any) -> list[str]:
    if isinstance(value, list):
        raw_modes = value
    elif isinstance(value, dict):
        raw_modes = value.get("modes", [])
    else:
        raw_modes = []
    if not isinstance(raw_modes, list):
        return []
    return [str(item) for item in raw_modes if str(item).strip()]


def _resolve_pack(catalog: dict[str, Any], pack_name: str) -> tuple[str, Any]:
    wanted = normalize_name(pack_name)
    for name, value in _catalog_packs(catalog):
        if normalize_name(name) == wanted:
            return normalize_name(name), value
    raise KeyError(f"Unknown pack: {pack_name}")


def _find_mode_entry(catalog: dict[str, Any], mode_name: str) -> dict[str, Any]:
    wanted = normalize_name(mode_name)
    modes = catalog.get("modes", [])
    if isinstance(modes, list):
        for entry in modes:
            if not isinstance(entry, dict) or not entry.get("name"):
                continue
            if normalize_name(str(entry["name"])) == wanted:
                return entry
    raise KeyError(f"Unknown mode in catalog: {mode_name}")


def install_pack(
    pack_name: str,
    *,
    index_path: Path | None = None,
    activate: bool = True,
    home: Path | None = None,
) -> dict[str, Any]:
    """Register every mode in a catalog pack, save the profile, and optionally activate it."""
    catalog = load_catalog(index_path)
    canonical_pack, pack_value = _resolve_pack(catalog, pack_name)
    mode_names = _pack_mode_names(pack_value)
    if not mode_names:
        raise ValueError(f"Pack has no modes: {pack_name}")

    before = load_registry()
    entries: list[dict[str, Any]] = []
    for raw_name in mode_names:
        mode_entry = _find_mode_entry(catalog, raw_name)
        mode_name = normalize_name(str(mode_entry["name"]))
        raw_source = mode_entry.get("source")
        if not isinstance(raw_source, str) or not raw_source.strip():
            raise ValueError(f"Catalog mode has no source: {mode_name}")
        source = _resolve_mode_source(raw_source)
        existing = before["modes"].get(mode_name)
        enabled = activate if existing is None else bool(existing.get("enabled", False))
        raw_priority = mode_entry.get("priority", 50)
        priority = 50 if raw_priority is None else int(raw_priority)
        raw_phrases = mode_entry.get("stopPhrases") or []
        stop_phrases = [str(p) for p in raw_phrases] if isinstance(raw_phrases, list) else []
        entry = add_mode(
            source,
            name=mode_name,
            enabled=enabled,
            priority=priority,
            stop_phrases=stop_phrases or None,
        )
        entries.append(entry)

    reg = load_registry()
    pinned_commits: dict[str, str | None] = {}
    for entry in entries:
        mode_name = entry["name"]
        stored = reg["modes"].get(mode_name)
        if stored is None:
            continue
        commit = get_git_head(Path(str(entry["source"])))
        pinned_commits[mode_name] = commit
        if commit:
            stored["pinnedCommit"] = commit
        else:
            stored.pop("pinnedCommit", None)
    save_registry(reg)

    profile_name, _ = save_profile(canonical_pack, [entry["name"] for entry in entries])
    if activate:
        use_profile(profile_name)

    sync_skill_symlinks(home)

    final = load_registry()
    summaries: list[dict[str, Any]] = []
    for entry in entries:
        name = entry["name"]
        current = final["modes"].get(name, {})
        summaries.append(
            {
                "name": name,
                "source": current.get("source", entry.get("source", "")),
                "skillPath": current.get("skillPath", entry.get("skillPath", "")),
                "priority": current.get("priority", entry.get("priority", 50)),
                "enabled": bool(current.get("enabled", False)),
                "stopPhrases": list(current.get("stopPhrases", [])),
                "pinnedCommit": current.get("pinnedCommit"),
            }
        )

    return {
        "pack": profile_name,
        "profile": profile_name,
        "activated": bool(activate),
        "activeProfile": final.get("activeProfile"),
        "modes": [summary["name"] for summary in summaries],
        "entries": summaries,
        "pinnedCommits": pinned_commits,
    }


def _is_cloned_source(source: Path) -> bool:
    try:
        base = sources_dir().resolve()
        resolved = source.resolve()
        return resolved != base and base in resolved.parents
    except OSError:
        return False


def update_modes(target: str = "all") -> list[dict[str, Any]]:
    """Pull cloned modes and refresh pinned commits for local modes without touching working trees."""
    reg = load_registry()
    raw_target = target.strip()
    if raw_target.lower() == "all":
        selected = ordered_modes(reg)
    else:
        key = normalize_name(raw_target)
        if key not in reg["modes"]:
            raise KeyError(f"Unknown mode: {target}")
        selected = [reg["modes"][key]]

    results: list[dict[str, Any]] = []
    reg_changed = False

    for mode in selected:
        name = mode["name"]
        raw_source = str(mode.get("source", ""))
        old_commit = mode.get("pinnedCommit") if isinstance(mode.get("pinnedCommit"), str) else None
        source_path = Path(raw_source).expanduser()

        if not raw_source or not source_path.exists():
            results.append({"name": name, "status": "missing", "commit": None})
            continue

        if _is_cloned_source(source_path):
            proc = _run_git(source_path, ["pull", "--ff-only"])
            if proc is None or proc.returncode != 0:
                results.append({"name": name, "status": "error", "commit": get_git_head(source_path)})
                continue
            commit = get_git_head(source_path)
            if commit is None:
                results.append({"name": name, "status": "error", "commit": None})
                continue
            if commit == old_commit:
                results.append({"name": name, "status": "up-to-date", "commit": commit})
            else:
                mode["pinnedCommit"] = commit
                reg_changed = True
                results.append({"name": name, "status": "updated", "commit": commit})
            continue

        commit = get_git_head(source_path)
        if commit is None:
            results.append({"name": name, "status": "not-git", "commit": None})
            continue
        if commit == old_commit:
            results.append({"name": name, "status": "up-to-date", "commit": commit})
        else:
            mode["pinnedCommit"] = commit
            reg_changed = True
            results.append({"name": name, "status": "refreshed", "commit": commit})

    if reg_changed:
        save_registry(reg)
    return results
