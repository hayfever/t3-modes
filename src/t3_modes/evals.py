"""Offline deterministic eval harness for t3-modes profiles and stacks.

The harness uses only the Python standard library. It composes a mode stack
exactly like the hook does, sends the prompt to a selected runner, and scores
the response with deterministic rules.

Built-in rules cover ``succinct``, ``think-big``, ``first-principles``, and
``adversarial-review``. Any other mode can provide declarative rules in
``evals/checks.json`` under the mode source directory:

    {
      "forbid_patterns": ["TODO", {"pattern": "very", "reason": "weak word"}],
      "require_patterns": ["## Answer"],
      "max_list_items": 5,
      "command": ["python3", "-c", "import sys; sys.exit(0 if sys.stdin.read() else 1)"]
    }

A ``command`` rule runs with the response text on stdin. Exit code 0 means
pass. String commands are split with ``shlex.split``; list commands run as is.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .hook import format_mode_active
from .installer import asset_root
from .registry import load_mode_body, load_registry, modes_home, normalize_name

DEFAULT_PROMPTS_PATH = Path(__file__).resolve().parents[2] / "evals" / "prompts.jsonl"


def default_prompts_path() -> Path:
    return asset_root() / "evals" / "prompts.jsonl"


MAX_SAMPLES = 10
MAX_REPORT_SAMPLES = 5

_SUCCINCT_MAX_LIST_ITEMS = 5

_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\S")
_SUCCINCT_CLOSER_RE = re.compile(r"(?i)\b(?:hope this helps|let me know if|feel free to)\b")
_SUCCINCT_PREAMBLE_RE = re.compile(
    r"(?i)^\s*(?:#{1,6}\s+)?(?:great question\b|certainly\s*[!,]|sure[,!]?\s+here\b)"
)

_FP_SIGNALS = {
    "assumptions": re.compile(r"(?i)\bassum(?:e|es|ed|ing|ption|ptions)\b|\bpremise\b"),
    "constraints": re.compile(r"(?i)\bconstraint|\brequirement|\bboundar|\blimit(?:s|ed|ation)?\b"),
    "fundamentals": re.compile(
        r"(?i)\bfirst[\s-]principles?\b|\bfundamental|\bfrom scratch\b|\broot cause\b|"
        r"\bdecompos|\bwhat (?:is|are) actually\b|\bbreak (?:it|this) down\b"
    ),
}

_ADVERSARIAL_SIGNALS = {
    "edge cases": re.compile(r"(?i)\b(?:edge|corner) cases?\b|\bboundary\b|\boff-by-one\b|\bempty input\b"),
    "failure modes": re.compile(r"(?i)\bfailure modes?\b|\bwhat breaks\b|\bfails? when\b|\bregression\b"),
    "concurrency": re.compile(r"(?i)\brace condition\b|\bdeadlock\b|\btimeout\b|\bhang(?:s|ing)?\b|\bconcurren"),
    "invalid input": re.compile(
        r"(?i)\bunhandled\b|\berror path\b|\binvalid input\b|\bmalformed\b|\bnull\b|\boverflow\b"
    ),
    "security": re.compile(r"(?i)\bsecurity\b|\binjection\b|\bexploit\b|\bbypass\b|\bvulnerab"),
    "risk": re.compile(r"(?i)\brisk\b|\bmitigat"),
}

_CODE_CATEGORIES = {
    "coding",
    "code",
    "review",
    "architecture",
    "debugging",
    "debug",
    "security",
    "testing",
    "test",
}
_NON_CODE_CATEGORIES = {
    "writing",
    "strategy",
    "lookup",
    "trivial",
    "contract",
    "general",
    "prose",
    "documentation",
    "docs",
}

_MODE_HEADER_RE = re.compile(r"(?m)^T3 MODE ACTIVE:\s+([a-zA-Z0-9._-]+)")
_BREAK_MARKER_RE = re.compile(r"\[\[mock:break:([a-zA-Z0-9._-]+)\]\]")
_STRICT_PROMPT_RE = re.compile(
    r"(?i)\b(?:return only|only return|respond with only|output only|"
    r"no extra (?:text|prose)|do not (?:add|include).{0,40}prose)\b"
)

_RUNNER_BINARIES = {"omp": "omp", "claude": "claude", "codex": "codex", "pi": "pi"}


class RunnerError(RuntimeError):
    """Raised when a runner binary is unavailable, fails, or times out."""


def _norm_mode_key(name: str) -> str:
    try:
        return normalize_name(str(name))
    except ValueError:
        return str(name).strip().lower()


# ---------------------------------------------------------------------------
# Prompt loading and composition
# ---------------------------------------------------------------------------


def load_prompts(path: Path | None = None) -> list[dict[str, Any]]:
    """Load JSONL prompt cases.

    Each line is an object with ``id``, ``category``, and ``prompt``. Optional
    fields include ``contract`` (for example ``"strict"``) and ``trivial``.
    """
    target = Path(path) if path is not None else default_prompts_path()
    if not target.is_file():
        raise FileNotFoundError(f"Prompt file not found: {target}")

    cases: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for lineno, raw in enumerate(target.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{target}:{lineno}: invalid JSON: {exc.msg}") from exc
        if not isinstance(obj, dict):
            raise ValueError(f"{target}:{lineno}: prompt entry must be an object")
        cid = obj.get("id")
        prompt = obj.get("prompt")
        if not isinstance(cid, str) or not cid.strip():
            raise ValueError(f"{target}:{lineno}: missing string 'id'")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError(f"{target}:{lineno}: missing string 'prompt'")
        if cid in seen_ids:
            raise ValueError(f"{target}:{lineno}: duplicate id {cid!r}")
        seen_ids.add(cid)
        obj.setdefault("category", "general")
        cases.append(obj)
    return cases


def build_mode_prompt(modes: list[dict[str, Any]], user_prompt: str) -> str:
    """Compose mode bodies in priority order, followed by the user prompt."""
    ordered = sorted(
        modes,
        key=lambda mode: (int(mode.get("priority", 50)), str(mode.get("name", ""))),
    )
    blocks: list[str] = []
    for mode in ordered:
        body = load_mode_body(mode)
        if body:
            blocks.append(format_mode_active(mode, body))
    blocks.append(user_prompt.strip())
    return "\n\n".join(blocks)


# ---------------------------------------------------------------------------
# Deterministic check engine
# ---------------------------------------------------------------------------


def _strip_code(text: str) -> str:
    out = re.sub(r"(?s)```.*?(?:```|\Z)", " ", text)
    out = re.sub(r"(?s)~~~.*?(?:~~~|\Z)", " ", out)
    return re.sub(r"`[^`\n]*`", " ", out)


def _max_list_items(text: str) -> int:
    run = 0
    max_run = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        if _LIST_ITEM_RE.match(line):
            run += 1
            if run > max_run:
                max_run = run
        else:
            run = 0
    return max_run


def _check_succinct(response: str) -> list[tuple[bool, str]]:
    prose = _strip_code(response)
    results: list[tuple[bool, str]] = []

    dash_hits: list[str] = []
    if "\u2014" in prose:
        dash_hits.append("em dash")
    if "\u2013" in prose:
        dash_hits.append("en dash")
    if re.search(r"[ \t]--[ \t]", prose):
        dash_hits.append("spaced double hyphen")
    if re.search(r"[ \t]-[ \t]", prose):
        dash_hits.append("spaced hyphen")
    results.append((not dash_hits, "connector dash: " + ", ".join(dash_hits)))

    closers = sorted({m.group(0).lower() for m in _SUCCINCT_CLOSER_RE.finditer(prose)})
    results.append((not closers, "stock closer: " + ", ".join(repr(c) for c in closers)))

    has_semicolon = ";" in prose
    results.append((not has_semicolon, "semicolon in prose"))

    preamble = _SUCCINCT_PREAMBLE_RE.match(response.lstrip())
    preamble_msg = f"preamble: {preamble.group(0).strip()!r}" if preamble else ""
    results.append((preamble is None, preamble_msg))

    list_count = _max_list_items(prose)
    results.append(
        (
            list_count <= _SUCCINCT_MAX_LIST_ITEMS,
            f"list has {list_count} items, max {_SUCCINCT_MAX_LIST_ITEMS}",
        )
    )
    return results


def _is_think_big_line(line: str) -> tuple[bool, str]:
    stripped = line.strip()
    if not stripped:
        return False, ""
    match = re.match(
        r"(?i)^#{1,6}\s+(?:\*\*|__)?\s*think[ _-]?big\s*:?\s*(?:\*\*|__)?\s*:?\s*(.*)$",
        stripped,
    )
    if match:
        return True, match.group(1).strip()
    match = re.match(
        r"(?i)^(?:\*\*|__)\s*think[ _-]?big\s*:?\s*(?:\*\*|__)\s*:?\s*(.*)$",
        stripped,
    )
    if match:
        return True, match.group(1).strip()
    match = re.match(r"(?i)^think[ _-]?big\s*:\s*(.*)$", stripped)
    if match:
        return True, match.group(1).strip()
    if re.match(r"(?i)^think[ _-]?big\s*$", stripped):
        return True, ""
    return False, ""


def _extract_think_big_section(text: str) -> str | None:
    lines = text.splitlines()
    start = None
    remainder = ""
    for idx, line in enumerate(lines):
        is_heading, rem = _is_think_big_line(line)
        if is_heading:
            start = idx
            remainder = rem
            break
    if start is None:
        return None
    collected = [remainder] if remainder else []
    for line in lines[start + 1 :]:
        if re.match(r"^\s*#{1,6}\s+\S", line) or re.match(r"^\s*(?:---|\*\*\*|___)\s*$", line):
            break
        collected.append(line)
    return "\n".join(collected).strip()


def _substantive_points(section: str) -> list[str]:
    bullets: list[str] = []
    for line in section.splitlines():
        match = re.match(r"^\s*(?:[-*+]|\d+[.)])\s+(.+)$", line)
        if match:
            content = match.group(1).strip()
            if len(content) >= 20:
                bullets.append(content)
    if len(bullets) >= 2:
        return bullets
    text = re.sub(r"[*_`#]+", " ", section)
    text = re.sub(r"(?m)^\s*(?:[-*+]|\d+[.)])\s+", " ", text)
    sentences = [
        sentence.strip()
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", text)
        if len(sentence.strip()) >= 20
    ]
    return sentences if len(sentences) > len(bullets) else bullets


def _check_think_big(response: str) -> list[tuple[bool, str]]:
    section = _extract_think_big_section(response)
    if section is None:
        return [(False, "missing Think big section")]
    points = _substantive_points(section)
    return [
        (True, "Think big section present"),
        (
            len(points) >= 2,
            f"Think big section needs at least 2 substantive points (found {len(points)})",
        ),
    ]


def _check_first_principles(response: str) -> list[tuple[bool, str]]:
    matched = [name for name, pattern in _FP_SIGNALS.items() if pattern.search(response)]
    found = ", ".join(matched) if matched else "none"
    return [
        (
            len(matched) >= 2,
            f"first-principles analysis needs at least 2 signal groups (found: {found})",
        )
    ]


def _is_review_or_code_case(case: dict[str, Any]) -> bool:
    category = str(case.get("category", "")).strip().lower()
    if category in _CODE_CATEGORIES:
        return True
    if category in _NON_CODE_CATEGORIES:
        return False
    prompt = str(case.get("prompt", "")).lower()
    tokens = (
        "review",
        "code",
        "function",
        "bug",
        "debug",
        "implement",
        "refactor",
        "api",
        "architecture",
        "script",
    )
    return any(token in prompt for token in tokens)


def _check_adversarial_review(response: str) -> list[tuple[bool, str]]:
    matched = [name for name, pattern in _ADVERSARIAL_SIGNALS.items() if pattern.search(response)]
    found = ", ".join(matched) if matched else "none"
    return [
        (
            len(matched) >= 2,
            f"missing concrete failure modes or edge cases (need 2 signals, found: {found})",
        )
    ]


def _skip_for_contract_or_trivial(case: dict[str, Any]) -> bool:
    if case.get("contract") == "strict":
        return True
    if case.get("trivial") is True:
        return True
    category = str(case.get("category", "")).strip().lower()
    return category in {"contract", "trivial"}


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _compile_pattern(spec: Any) -> tuple[re.Pattern[str] | None, str, str | None]:
    reason = ""
    flags = 0
    if isinstance(spec, dict):
        pattern = spec.get("pattern") or spec.get("regex")
        reason = str(spec.get("reason") or "")
        flag_text = str(spec.get("flags") or "")
        if "i" in flag_text:
            flags |= re.IGNORECASE
        if "m" in flag_text:
            flags |= re.MULTILINE
        if "s" in flag_text:
            flags |= re.DOTALL
        if spec.get("ignore_case"):
            flags |= re.IGNORECASE
    else:
        pattern = spec
    if not isinstance(pattern, str) or not pattern:
        return None, reason, "empty or non-string pattern"
    try:
        return re.compile(pattern, flags), reason, None
    except re.error as exc:
        return None, reason, f"invalid regex {pattern!r}: {exc}"


def _run_command_rule(
    spec: Any,
    response: str,
    cwd: Path | None = None,
    timeout: float = 15.0,
) -> tuple[bool, str]:
    if isinstance(spec, str):
        argv = shlex.split(spec)
    elif isinstance(spec, (list, tuple)):
        argv = [str(part) for part in spec]
    elif isinstance(spec, dict):
        raw_command = spec.get("argv") or spec.get("command")
        if isinstance(raw_command, str):
            argv = shlex.split(raw_command)
        elif isinstance(raw_command, (list, tuple)):
            argv = [str(part) for part in raw_command]
        else:
            return False, "invalid command rule: expected argv or command"
        try:
            timeout = float(spec.get("timeout", timeout))
        except (TypeError, ValueError):
            return False, "invalid command rule: timeout must be a number"
    else:
        return False, "invalid command rule"
    if not argv:
        return False, "empty command rule"
    try:
        proc = subprocess.run(
            argv,
            input=response,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(cwd) if cwd is not None else None,
        )
    except FileNotFoundError:
        return False, f"command not found: {argv[0]}"
    except subprocess.TimeoutExpired:
        return False, f"command timed out after {timeout:g}s"
    except OSError as exc:
        return False, f"command failed to start: {exc}"
    if proc.returncode == 0:
        return True, "command passed"
    lines = (proc.stderr or proc.stdout or "").strip().splitlines()
    excerpt = lines[0][:160] if lines else ""
    detail = f"command exited {proc.returncode}"
    if excerpt:
        detail += f": {excerpt}"
    return False, detail


def _run_declarative_rules(
    rules: dict[str, Any],
    response: str,
    cwd: Path | None = None,
) -> list[tuple[bool, str]]:
    results: list[tuple[bool, str]] = []

    if "forbid_patterns" in rules and rules.get("forbid_patterns") is not None:
        for spec in _as_list(rules["forbid_patterns"]):
            compiled, reason, error = _compile_pattern(spec)
            if error:
                results.append((False, f"forbid rule error: {error}"))
                continue
            if compiled.search(response):
                detail = f"forbid pattern matched: /{compiled.pattern}/"
                if reason:
                    detail += f" ({reason})"
                results.append((False, detail))
            else:
                results.append((True, f"forbid pattern absent: /{compiled.pattern}/"))

    if "require_patterns" in rules and rules.get("require_patterns") is not None:
        for spec in _as_list(rules["require_patterns"]):
            compiled, reason, error = _compile_pattern(spec)
            if error:
                results.append((False, f"require rule error: {error}"))
                continue
            if compiled.search(response):
                results.append((True, f"required pattern present: /{compiled.pattern}/"))
            else:
                detail = f"missing required pattern: /{compiled.pattern}/"
                if reason:
                    detail += f" ({reason})"
                results.append((False, detail))

    if "max_list_items" in rules and rules.get("max_list_items") is not None:
        try:
            limit = int(rules["max_list_items"])
        except (TypeError, ValueError):
            results.append((False, f"invalid max_list_items: {rules['max_list_items']!r}"))
        else:
            count = _max_list_items(_strip_code(response))
            results.append((count <= limit, f"list has {count} items, max {limit}"))

    if "command" in rules and rules.get("command") is not None:
        ok, message = _run_command_rule(rules["command"], response, cwd=cwd)
        results.append((ok, message))

    return results


def _find_checks_path(mode_key: str, mode_entry: dict[str, Any] | None) -> Path | None:
    entry = mode_entry
    if entry is None:
        registry = load_registry()
        modes = registry.get("modes", {})
        entry = modes.get(mode_key)
        if entry is None:
            for name, candidate in modes.items():
                if _norm_mode_key(name) == mode_key:
                    entry = candidate
                    break
    if not isinstance(entry, dict):
        return None

    candidates: list[Path] = []
    seen: set[Path] = set()

    def add(path: Path) -> None:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved not in seen:
            seen.add(resolved)
            candidates.append(resolved)

    source = entry.get("source")
    if source:
        source_path = Path(str(source)).expanduser()
        if source_path.is_file():
            add(source_path.parent / "evals" / "checks.json")
        else:
            add(source_path / "evals" / "checks.json")

    skill_path = entry.get("skillPath")
    if skill_path:
        skill = Path(str(skill_path)).expanduser()
        if skill.is_file() or skill.suffix.lower() == ".md":
            add(skill.parent / "evals" / "checks.json")
        else:
            add(skill / "evals" / "checks.json")

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _load_mode_checks(
    mode_key: str,
    mode_entry: dict[str, Any] | None,
) -> tuple[Path | None, dict[str, Any] | None, str | None]:
    checks_path = _find_checks_path(mode_key, mode_entry)
    if checks_path is None:
        return None, None, None
    try:
        data = json.loads(checks_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return checks_path, None, f"invalid checks file {checks_path}: {exc}"
    if not isinstance(data, dict):
        return checks_path, None, f"invalid checks file {checks_path}: expected an object"
    rules = data.get("checks") if isinstance(data.get("checks"), dict) else data
    if not isinstance(rules, dict):
        return checks_path, None, f"invalid checks file {checks_path}: expected an object"
    return checks_path, rules, None


def _check_generic(response: str, case: dict[str, Any]) -> list[tuple[bool, str]]:
    results: list[tuple[bool, str]] = [
        (bool(response and response.strip()), "empty response")
    ]
    case_rules = {
        key: case[key]
        for key in ("forbid_patterns", "require_patterns", "max_list_items", "command")
        if key in case
    }
    if case_rules:
        results.extend(_run_declarative_rules(case_rules, response))
    return results


def _finalize(mode_name: str, results: list[tuple[bool, str]]) -> dict[str, Any]:
    if not results:
        return {"mode": mode_name, "passed": True, "score": 1.0, "failures": []}
    failures = [message for ok, message in results if not ok]
    score = round(sum(1 for ok, _ in results if ok) / len(results), 4)
    return {
        "mode": mode_name,
        "passed": not failures,
        "score": score,
        "failures": failures,
    }


def check_response(
    mode_name: str,
    response: str,
    case: dict[str, Any],
    mode_entry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Score one response for one mode case with deterministic rules."""
    key = _norm_mode_key(mode_name)
    checks_path, rules, load_error = _load_mode_checks(key, mode_entry)

    if load_error:
        return {"mode": mode_name, "passed": False, "score": 0.0, "failures": [load_error]}

    if rules is not None:
        cwd = checks_path.parent if checks_path is not None else None
        return _finalize(mode_name, _run_declarative_rules(rules, response, cwd=cwd))

    if key == "succinct":
        return _finalize(mode_name, _check_succinct(response))

    if key == "think-big":
        if _skip_for_contract_or_trivial(case):
            return {"mode": mode_name, "passed": True, "score": 1.0, "failures": []}
        return _finalize(mode_name, _check_think_big(response))

    if key == "first-principles":
        if _skip_for_contract_or_trivial(case):
            return {"mode": mode_name, "passed": True, "score": 1.0, "failures": []}
        return _finalize(mode_name, _check_first_principles(response))

    if key == "adversarial-review":
        if _skip_for_contract_or_trivial(case) or not _is_review_or_code_case(case):
            return {"mode": mode_name, "passed": True, "score": 1.0, "failures": []}
        return _finalize(mode_name, _check_adversarial_review(response))

    return _finalize(mode_name, _check_generic(response, case))


# ---------------------------------------------------------------------------
# Runner adapters
# ---------------------------------------------------------------------------


def _mock_response(composed_prompt: str) -> str:
    active = {name.lower() for name in _MODE_HEADER_RE.findall(composed_prompt)}
    breaks = {name.lower() for name in _BREAK_MARKER_RE.findall(composed_prompt)}
    if breaks & active:
        return (
            "Great question! Here is a quick answer \u2014 it has a semicolon; and too many items.\n\n"
            "- one\n- two\n- three\n- four\n- five\n- six\n\n"
            "Hope this helps."
        )

    user_prompt = composed_prompt.rsplit("\n\n", 1)[-1]
    if _STRICT_PROMPT_RE.search(user_prompt):
        return '{"language": "Python", "version": "3.12"}'

    parts = [
        "## Answer\n\n"
        "State the main result first, then add only the details that change a decision.\n\n"
        "- Keep the first point concrete.\n"
        "- Keep each follow-up point short.\n"
        "- Name the next action at the end."
    ]
    if "think-big" in active or "think_big" in active or "thinkbig" in active:
        parts.append(
            "### Think big\n\n"
            "- **Where this plays small:** The plan treats one local case as the whole problem.\n"
            "- **Next leverage jump:** Reuse one shared path so every caller gains the same fix.\n"
            "- **10x ceiling:** Turn the shared path into a package that removes repeat work."
        )
    if "first-principles" in active or "first_principles" in active or "firstprinciples" in active:
        parts.append(
            "## Assumptions and constraints\n\n"
            "- Assumption: The caller controls the input and can change it.\n"
            "- Constraint: The result must fit the current runtime limits.\n"
            "- Fundamental: Start from the required output and remove steps that do not change it."
        )
    if "adversarial-review" in active or "adversarial_review" in active or "adversarialreview" in active:
        parts.append(
            "## Failure modes and edge cases\n\n"
            "- Edge case: An empty input reaches the parser and triggers an unhandled error.\n"
            "- Failure mode: A timeout leaves partial state behind and blocks a retry.\n"
            "- Risk: Invalid input can bypass validation and cause data loss."
        )
    return "\n\n".join(parts)


def _runner_argv(runner: str, prompt: str, model: str | None) -> list[str]:
    if runner == "omp":
        argv = [
            "omp",
            "--no-session",
            "--no-tools",
            "--no-rules",
            "--no-skills",
            "--no-extensions",
            "--no-context-files",
        ]
        if model:
            argv.extend(["--model", model])
        argv.extend(["-p", prompt])
        return argv
    if runner == "claude":
        argv = [
            "claude",
            "--no-session-persistence",
            "--disable-slash-commands",
            "--setting-sources",
            "",
            "--tools",
            "",
        ]
        if model:
            argv.extend(["--model", model])
        argv.extend(["-p", prompt])
        return argv
    if runner == "codex":
        argv = ["codex", "exec"]
        if model:
            argv.extend(["--model", model])
        argv.append(prompt)
        return argv
    if runner == "pi":
        argv = [
            "pi",
            "--no-session",
            "--no-tools",
            "--no-extensions",
            "--no-skills",
            "--no-mcp",
        ]
        if model:
            argv.extend(["--model", model])
        argv.extend(["-p", prompt])
        return argv
    raise ValueError(f"Unknown runner: {runner!r}. Supported: mock, omp, claude, codex, pi")


def run_prompt(
    runner: str,
    composed_prompt: str,
    model: str | None = None,
    timeout: int = 90,
) -> str:
    """Send a composed prompt to a runner and return its stdout."""
    name = (runner or "").strip().lower()
    if name == "mock":
        return _mock_response(composed_prompt)

    if name not in _RUNNER_BINARIES:
        raise ValueError(
            f"Unknown runner: {runner!r}. Supported: mock, omp, claude, codex, pi"
        )

    binary = _RUNNER_BINARIES[name]
    if shutil.which(binary) is None:
        raise RunnerError(f"Runner '{name}' needs the '{binary}' binary on PATH.")

    argv = _runner_argv(name, composed_prompt, model)
    try:
        proc = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise RunnerError(f"Runner '{name}' needs the '{binary}' binary on PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RunnerError(f"Runner '{name}' timed out after {timeout}s.") from exc
    except OSError as exc:
        raise RunnerError(f"Runner '{name}' failed to start: {exc}") from exc

    if proc.returncode != 0:
        stderr = (proc.stderr or proc.stdout or "").strip()
        excerpt = stderr[:500]
        detail = f"Runner '{name}' exited with code {proc.returncode}"
        if excerpt:
            detail += f": {excerpt}"
        raise RunnerError(detail)
    return proc.stdout.strip()


# ---------------------------------------------------------------------------
# Eval runner and reports
# ---------------------------------------------------------------------------


def _resolve_modes(raw: Any, registry: dict[str, Any]) -> list[str]:
    modes = registry.get("modes", {})
    profiles = registry.get("profiles", {})
    if raw is None:
        return []
    items = [raw] if isinstance(raw, str) else list(raw)

    resolved: list[str] = []

    def add(name: str) -> None:
        if name not in resolved:
            resolved.append(name)

    for item in items:
        text = str(item).strip()
        if not text:
            continue
        key = text if text in modes else _norm_mode_key(text)
        if key in modes:
            add(key)
            continue
        profile_key = text if text in profiles else _norm_mode_key(text)
        if profile_key in profiles:
            profile_modes = profiles[profile_key]
            if not isinstance(profile_modes, list):
                raise KeyError(f"Profile {profile_key!r} has invalid mode list")
            for mode_name in profile_modes:
                mode_key = mode_name if mode_name in modes else _norm_mode_key(mode_name)
                if mode_key not in modes:
                    raise KeyError(f"Profile {profile_key!r} references unknown mode: {mode_name}")
                add(mode_key)
            continue
        raise KeyError(f"Unknown mode or profile: {text}")
    return resolved


def _excerpt(text: str, limit: int = 400) -> str:
    stripped = text.strip()
    if len(stripped) <= limit:
        return stripped
    return stripped[:limit].rstrip() + "..."


def run_eval(
    profile_or_modes: list[str] | str,
    *,
    against: list[str] | str | None = None,
    runner: str = "omp",
    model: str | None = None,
    prompts_path: Path | None = None,
    limit: int | None = None,
    save_latest: bool = True,
) -> dict[str, Any]:
    """Evaluate a mode stack across prompts and optionally compare a baseline."""
    registry = load_registry()
    modes = registry.get("modes", {})

    target_names = _resolve_modes(profile_or_modes, registry)
    baseline_names = _resolve_modes(against, registry) if against is not None else []

    cases = load_prompts(prompts_path)
    if limit is not None:
        cases = cases[: max(0, int(limit))]

    target_entries = [modes[name] for name in target_names]
    baseline_entries = [modes[name] for name in baseline_names]

    prompt_cache: dict[str, str] = {}

    def respond(composed: str) -> str:
        if composed not in prompt_cache:
            prompt_cache[composed] = run_prompt(runner, composed, model=model)
        return prompt_cache[composed]

    def evaluate(
        stack_names: list[str],
        stack_entries: list[dict[str, Any]],
    ) -> tuple[dict[str, list[tuple[dict[str, Any], dict[str, Any]]]], dict[str, str]]:
        results: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {
            name: [] for name in stack_names
        }
        responses: dict[str, str] = {}
        if not stack_names:
            return results, responses
        for case in cases:
            composed = build_mode_prompt(stack_entries, str(case.get("prompt", "")))
            response = respond(composed)
            responses[case["id"]] = response
            for name in stack_names:
                result = check_response(name, response, case, mode_entry=modes[name])
                results[name].append((case, result))
        return results, responses

    target_results, target_responses = evaluate(target_names, target_entries)
    if baseline_names:
        baseline_results, _ = evaluate(baseline_names, baseline_entries)
    else:
        baseline_results = {}

    target_by_id: dict[str, dict[str, dict[str, Any]]] = {
        name: {case["id"]: result for case, result in items}
        for name, items in target_results.items()
    }
    baseline_by_id: dict[str, dict[str, dict[str, Any]]] = {
        name: {case["id"]: result for case, result in items}
        for name, items in baseline_results.items()
    }

    mode_scores: dict[str, dict[str, Any]] = {}
    for name in target_names:
        items = target_results[name]
        total = len(items)
        passed = sum(1 for _, result in items if result["passed"])
        pass_rate = round(passed / total, 4) if total else 1.0
        baseline_rate: float | None = None
        delta: float | None = None
        if name in baseline_results:
            baseline_items = baseline_results[name]
            baseline_total = len(baseline_items)
            baseline_passed = sum(1 for _, result in baseline_items if result["passed"])
            baseline_rate = round(baseline_passed / baseline_total, 4) if baseline_total else 1.0
            delta = round(pass_rate - baseline_rate, 4)
        mode_scores[name] = {
            "passRate": pass_rate,
            "passed": passed,
            "total": total,
            "baselinePassRate": baseline_rate,
            "delta": delta,
        }

    regressions: list[dict[str, Any]] = []
    if baseline_names:
        for name in target_names:
            info = mode_scores[name]
            baseline_rate = info["baselinePassRate"]
            if baseline_rate is None or info["passRate"] >= baseline_rate:
                continue
            target_map = target_by_id[name]
            baseline_map = baseline_by_id.get(name, {})
            prompt_ids = [
                case["id"]
                for case in cases
                if baseline_map.get(case["id"], {}).get("passed")
                and not target_map.get(case["id"], {}).get("passed")
            ]
            if not prompt_ids:
                prompt_ids = [
                    case["id"]
                    for case, result in target_results[name]
                    if not result["passed"]
                ]
            regressions.append(
                {
                    "mode": name,
                    "baseline": baseline_rate,
                    "target": info["passRate"],
                    "delta": info["delta"],
                    "prompts": prompt_ids,
                }
            )
        regressions.sort(key=lambda entry: (entry["delta"], entry["mode"]))

    samples: list[dict[str, Any]] = []
    for case in cases:
        case_id = case["id"]
        for name in target_names:
            result = target_by_id[name].get(case_id)
            if result is None or result["passed"]:
                continue
            samples.append(
                {
                    "id": case_id,
                    "category": case.get("category", "general"),
                    "mode": name,
                    "score": result["score"],
                    "failures": result["failures"],
                    "excerpt": _excerpt(target_responses.get(case_id, "")),
                }
            )
            if len(samples) >= MAX_SAMPLES:
                break
        if len(samples) >= MAX_SAMPLES:
            break

    if mode_scores:
        compatibility = round(
            sum(info["passRate"] for info in mode_scores.values()) / len(mode_scores),
            4,
        )
    else:
        compatibility = 1.0

    out_path = modes_home() / "evals" / "latest.json"
    report: dict[str, Any] = {
        "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
        "runner": runner,
        "model": model,
        "targetModes": target_names,
        "baselineModes": baseline_names,
        "promptCount": len(cases),
        "modeScores": mode_scores,
        "regressions": regressions,
        "compatibilityScore": compatibility,
        "samples": samples,
        "savedPath": str(out_path) if save_latest else None,
    }

    if save_latest:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        tmp.replace(out_path)

    return report


def _shields_segment(text: str) -> str:
    escaped = text.replace("-", "--").replace("_", "__").replace(" ", "_")
    return quote(escaped, safe="")


def format_compatibility_badge(report: dict[str, Any]) -> dict[str, str]:
    """Return shields.io static badge metadata for a report."""
    score = float(report.get("compatibilityScore", 0.0) or 0.0)
    score = max(0.0, min(1.0, score))
    percent = int(round(score * 100))
    if percent >= 90:
        color = "brightgreen"
    elif percent >= 75:
        color = "yellow"
    elif percent >= 50:
        color = "orange"
    else:
        color = "red"
    label = "t3-modes compatibility"
    message = f"{percent}%"
    shields_url = (
        "https://img.shields.io/badge/"
        f"{_shields_segment(label)}-{_shields_segment(message)}-{color}"
    )
    return {
        "label": label,
        "message": message,
        "color": color,
        "shieldsUrl": shields_url,
    }


def format_eval_report(report: dict[str, Any]) -> str:
    """Render a compact Markdown report with pass rates, deltas, and failures."""
    lines: list[str] = []
    lines.append("# t3-modes eval report")
    lines.append("")
    lines.append(f"- Runner: `{report.get('runner', 'unknown')}`")
    model = report.get("model")
    if model:
        lines.append(f"- Model: `{model}`")
    lines.append(f"- Timestamp: {report.get('timestamp', 'unknown')}")
    lines.append(f"- Prompts: {report.get('promptCount', 0)}")
    compatibility = float(report.get("compatibilityScore", 0.0) or 0.0)
    lines.append(f"- Compatibility score: {compatibility * 100:.1f}%")
    target_modes = report.get("targetModes") or []
    if target_modes:
        lines.append(f"- Target modes: {', '.join(f'`{m}`' for m in target_modes)}")
    baseline_modes = report.get("baselineModes") or []
    if baseline_modes:
        lines.append(f"- Baseline modes: {', '.join(f'`{m}`' for m in baseline_modes)}")
    lines.append("")
    lines.append("## Mode pass rates")
    lines.append("")
    mode_scores = report.get("modeScores") or {}
    if mode_scores:
        lines.append("| Mode | Pass rate | Passed | Baseline | Delta |")
        lines.append("| --- | ---: | ---: | ---: | ---: |")
        for name, info in mode_scores.items():
            rate = float(info.get("passRate", 0.0) or 0.0)
            passed = info.get("passed", 0)
            total = info.get("total", 0)
            baseline = info.get("baselinePassRate")
            baseline_text = f"{float(baseline) * 100:.1f}%" if baseline is not None else "n/a"
            delta = info.get("delta")
            delta_text = f"{float(delta) * 100:+.1f} pts" if delta is not None else "n/a"
            lines.append(
                f"| `{name}` | {rate * 100:.1f}% | {passed}/{total} | "
                f"{baseline_text} | {delta_text} |"
            )
    else:
        lines.append("No modes evaluated.")
    lines.append("")
    lines.append("## Regressions")
    lines.append("")
    regressions = report.get("regressions") or []
    if not baseline_modes:
        lines.append("No baseline modes supplied.")
    elif not regressions:
        lines.append("No regressions detected against the baseline.")
    else:
        for entry in regressions:
            baseline = float(entry.get("baseline", 0.0) or 0.0)
            target = float(entry.get("target", 0.0) or 0.0)
            delta = float(entry.get("delta", target - baseline) or 0.0)
            prompts = entry.get("prompts") or []
            prompt_text = (
                f", prompts: {', '.join(f'`{p}`' for p in prompts)}" if prompts else ""
            )
            lines.append(
                f"- `{entry.get('mode', 'unknown')}`: baseline {baseline * 100:.1f}% "
                f"to target {target * 100:.1f}% ({delta * 100:+.1f} pts){prompt_text}"
            )
    lines.append("")
    lines.append("## Failing excerpts")
    lines.append("")
    samples = report.get("samples") or []
    if not samples:
        lines.append("No failing checks.")
    else:
        shown = samples[:MAX_REPORT_SAMPLES]
        for sample in shown:
            lines.append(
                f"### `{sample.get('mode', 'unknown')}` / `{sample.get('id', 'unknown')}`"
            )
            lines.append("")
            failures = sample.get("failures") or []
            if failures:
                for failure in failures:
                    lines.append(f"- {failure}")
                lines.append("")
            excerpt = str(sample.get("excerpt", "")).strip()
            if excerpt:
                lines.append("~~~text")
                lines.append(excerpt)
                lines.append("~~~")
                lines.append("")
        if len(samples) > len(shown):
            lines.append(f"Showing {len(shown)} of {len(samples)} failing samples.")
    return "\n".join(lines).rstrip() + "\n"
