"""Zero-dependency MCP JSON-RPC 2.0 server over stdio for t3-modes.

Supports newline-delimited JSON (MCP stdio transport) and Content-Length
framing, auto-detecting the incoming framing and matching it in replies.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import Any, Callable, Iterator

from . import __version__
from .catalog import get_git_head
from .installer import sync_skill_symlinks
from .registry import (
    add_mode,
    load_registry,
    modes_home,
    normalize_name,
    ordered_modes,
    resolve_effective_states,
    save_registry,
    set_mode_enabled,
    toggle_mode,
    use_profile,
)

DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26")

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602


class InvalidParams(Exception):
    """JSON-RPC invalid params error."""


class ToolArgumentError(ValueError):
    """Validation error reported as a tool result with isError true."""


# --- Tool schemas ---

TOOLS: list[dict[str, Any]] = [
    {
        "name": "modes_status",
        "description": (
            "Show the active profile, project override path, and effective ON/OFF "
            "state for every registered mode."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "cwd": {
                    "type": "string",
                    "description": (
                        "Directory used to find the nearest .t3-modes.json project override."
                    ),
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "modes_toggle",
        "description": (
            "Toggle a mode globally, or set it explicitly with enabled. "
            "Use name 'all' with enabled to update every mode."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": (
                        "Registered mode name, or 'all' when enabled is provided."
                    ),
                },
                "enabled": {
                    "type": "boolean",
                    "description": "Explicit global state. Omit to flip the current state.",
                },
            },
            "required": ["name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "modes_profile_list",
        "description": "List saved profiles and the active profile.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "modes_profile_use",
        "description": "Activate a saved profile globally.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Saved profile name.",
                }
            },
            "required": ["name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "modes_add",
        "description": (
            "Register a mode from a local path or git source and sync skill symlinks."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": (
                        "Local path, GitHub owner/repo shorthand, or git URL containing SKILL.md."
                    ),
                },
                "name": {
                    "type": "string",
                    "description": "Override the mode name.",
                },
                "enabled": {
                    "type": "boolean",
                    "description": "Enable the mode immediately (default true).",
                },
                "priority": {
                    "type": "integer",
                    "description": "Injection order; lower loads first (default 50).",
                },
                "stopPhrases": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Session-only stop phrases for this mode.",
                },
            },
            "required": ["source"],
            "additionalProperties": False,
        },
    },
    {
        "name": "modes_eval_summary",
        "description": "Read the latest t3-modes evaluation summary from evals/latest.json.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
]


# --- Argument validation helpers ---


def _reject_unknown_keys(args: dict[str, Any], allowed: set[str]) -> None:
    extra = sorted(set(args) - allowed)
    if extra:
        raise ToolArgumentError(f"Unknown argument(s): {', '.join(extra)}")


def _require_string(args: dict[str, Any], key: str) -> str:
    if key not in args:
        raise ToolArgumentError(f"Missing required argument: {key}")
    value = args[key]
    if not isinstance(value, str) or not value.strip():
        raise ToolArgumentError(f"{key} must be a non-empty string")
    return value


# --- Tool handlers ---


def _tool_modes_status(args: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown_keys(args, {"cwd"})
    cwd = args.get("cwd")
    if cwd is not None and not isinstance(cwd, str):
        raise ToolArgumentError("cwd must be a string")
    registry = load_registry()
    effective, cfg_path = resolve_effective_states(registry, cwd or None)
    modes: list[dict[str, Any]] = []
    for mode in ordered_modes(registry):
        name = str(mode["name"])
        global_state = bool(mode.get("enabled", False))
        state = bool(effective.get(name, global_state))
        modes.append(
            {
                "name": name,
                "enabled": state,
                "globalEnabled": global_state,
                "overridden": state != global_state,
                "priority": int(mode.get("priority", 50)),
                "skillPath": mode.get("skillPath"),
            }
        )
    return {
        "activeProfile": registry.get("activeProfile"),
        "projectOverride": str(cfg_path) if cfg_path else None,
        "modes": modes,
    }


def _tool_modes_toggle(args: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown_keys(args, {"name", "enabled"})
    name = _require_string(args, "name")
    if "enabled" in args:
        enabled = args["enabled"]
        if not isinstance(enabled, bool):
            raise ToolArgumentError("enabled must be a boolean")
        changed = set_mode_enabled(name, enabled)
        key = "all" if name.strip().lower() == "all" else normalize_name(name)
        return {"name": key, "enabled": enabled, "changed": changed}
    if name.strip().lower() == "all":
        raise ToolArgumentError("name 'all' requires an explicit enabled value")
    key, state = toggle_mode(name)
    return {"name": key, "enabled": state}


def _tool_modes_profile_list(args: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown_keys(args, set())
    registry = load_registry()
    active = registry.get("activeProfile")
    profiles = registry.get("profiles", {})
    return {
        "activeProfile": active,
        "profiles": [
            {
                "name": name,
                "modes": list(profiles[name]),
                "active": name == active,
            }
            for name in sorted(profiles)
        ],
    }


def _tool_modes_profile_use(args: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown_keys(args, {"name"})
    name = _require_string(args, "name")
    prof_name, enabled, disabled = use_profile(name)
    return {
        "profile": prof_name,
        "activeProfile": prof_name,
        "enabled": enabled,
        "disabled": disabled,
    }


def _tool_modes_add(args: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown_keys(args, {"source", "name", "enabled", "priority", "stopPhrases"})
    source = _require_string(args, "source")
    name = args.get("name")
    if name is not None and not isinstance(name, str):
        raise ToolArgumentError("name must be a string")
    enabled = args.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ToolArgumentError("enabled must be a boolean")
    priority = args.get("priority", 50)
    if isinstance(priority, bool) or not isinstance(priority, int):
        raise ToolArgumentError("priority must be an integer")
    stop_phrases = args.get("stopPhrases")
    if stop_phrases is not None:
        if not isinstance(stop_phrases, list) or not all(
            isinstance(item, str) for item in stop_phrases
        ):
            raise ToolArgumentError("stopPhrases must be an array of strings")
    entry = add_mode(
        source,
        name=name if name else None,
        enabled=enabled,
        priority=priority,
        stop_phrases=stop_phrases,
    )
    commit = get_git_head(Path(str(entry["source"])))
    if commit:
        reg = load_registry()
        stored = reg["modes"].get(entry["name"])
        if stored is not None:
            stored["pinnedCommit"] = commit
            save_registry(reg)
            entry = stored
    sync_skill_symlinks()
    return {"mode": entry, "symlinksSynced": True}


def _tool_modes_eval_summary(args: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown_keys(args, set())
    path = modes_home() / "evals" / "latest.json"
    if not path.is_file():
        return {
            "available": False,
            "path": str(path),
            "message": "No eval results found yet.",
        }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ToolArgumentError(f"Could not read eval summary at {path}: {exc}") from exc
    if isinstance(data, dict):
        summary = dict(data)
        summary.setdefault("available", True)
        summary.setdefault("path", str(path))
        return summary
    return {"available": True, "path": str(path), "data": data}


TOOL_HANDLERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "modes_status": _tool_modes_status,
    "modes_toggle": _tool_modes_toggle,
    "modes_profile_list": _tool_modes_profile_list,
    "modes_profile_use": _tool_modes_profile_use,
    "modes_add": _tool_modes_add,
    "modes_eval_summary": _tool_modes_eval_summary,
}


# --- JSON-RPC plumbing ---


def _result_response(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _error_response(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": code, "message": message},
    }


def _tool_result(payload: Any) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]
    }


def _tool_error(message: str) -> dict[str, Any]:
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps({"error": message}, ensure_ascii=False),
            }
        ],
        "isError": True,
    }


def _handle_initialize(params: Any) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise InvalidParams("params must be an object")
    requested = params.get("protocolVersion")
    if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS:
        protocol = requested
    else:
        protocol = DEFAULT_PROTOCOL_VERSION
    return {
        "protocolVersion": protocol,
        "capabilities": {"tools": {}},
        "serverInfo": {"name": "t3-modes", "version": __version__},
    }


def _handle_tools_call(params: Any) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise InvalidParams("params must be an object")
    name = params.get("name")
    if not isinstance(name, str) or not name:
        raise InvalidParams("tools/call requires a string name")
    arguments = params.get("arguments")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        return _tool_error("arguments must be an object")
    handler = TOOL_HANDLERS.get(name)
    if handler is None:
        return _tool_error(f"Unknown tool: {name}")
    try:
        payload = handler(arguments)
    except Exception as exc:  # Never let a tool failure kill the server loop.
        detail = str(exc) or exc.__class__.__name__
        return _tool_error(detail)
    return _tool_result(payload)


def _handle_single(message: Any) -> dict[str, Any] | None:
    if not isinstance(message, dict):
        return _error_response(None, INVALID_REQUEST, "Invalid Request")
    has_id = "id" in message
    req_id = message.get("id") if has_id else None
    if "jsonrpc" in message and message.get("jsonrpc") != "2.0":
        return _error_response(req_id, INVALID_REQUEST, "Invalid Request")
    method = message.get("method")
    if not isinstance(method, str):
        return _error_response(req_id, INVALID_REQUEST, "Invalid Request")
    params = message.get("params")
    if params is None:
        params = {}
    try:
        if method == "initialize":
            result: Any = _handle_initialize(params)
        elif method == "notifications/initialized":
            result = {}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            result = _handle_tools_call(params)
        else:
            if not has_id:
                return None
            return _error_response(
                req_id, METHOD_NOT_FOUND, f"Method not found: {method}"
            )
    except InvalidParams as exc:
        if not has_id:
            return None
        return _error_response(req_id, INVALID_PARAMS, str(exc))
    if not has_id:
        return None
    return _result_response(req_id, result)


def _handle_message(message: Any) -> Any:
    if isinstance(message, list):
        if not message:
            return _error_response(None, INVALID_REQUEST, "Invalid Request")
        responses = [
            response
            for response in (_handle_single(item) for item in message)
            if response is not None
        ]
        return responses if responses else None
    return _handle_single(message)


# --- Stdio framing ---


def _to_binary_reader(stream: Any) -> Any:
    buf = getattr(stream, "buffer", None)
    if buf is not None:
        return buf
    if isinstance(stream, (io.BufferedIOBase, io.RawIOBase)):
        return stream
    data = stream.read()
    if isinstance(data, str):
        data = data.encode("utf-8")
    return io.BytesIO(data or b"")


def _write_raw(stream: Any, data: bytes) -> None:
    target = getattr(stream, "buffer", None) or stream
    try:
        target.write(data)
    except TypeError:
        target.write(data.decode("utf-8"))
    try:
        target.flush()
    except (AttributeError, ValueError):
        pass


def _send(stream: Any, message: Any, framing: str) -> None:
    body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framing == "content-length":
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        _write_raw(stream, header + body)
    else:
        _write_raw(stream, body + b"\n")


def _readline(reader: Any) -> bytes | None:
    try:
        line = reader.readline()
    except ValueError:
        return None
    if not line:
        return None
    if isinstance(line, str):
        line = line.encode("utf-8")
    return line


def _read_exact(reader: Any, size: int) -> bytes | None:
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = reader.read(remaining)
        if not chunk:
            return None
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _iter_messages(reader: Any) -> Iterator[tuple[bytes | None, str, str | None]]:
    """Yield (payload, framing, transport_error) for each incoming frame."""
    while True:
        first = _readline(reader)
        if first is None:
            return
        line = first.rstrip(b"\r\n")
        if not line.strip():
            continue
        if line.lower().startswith(b"content-length:"):
            header_value = line.split(b":", 1)[1].strip()
            while True:
                header_line = _readline(reader)
                if header_line is None:
                    return
                if not header_line.strip():
                    break
            try:
                length = int(header_value)
                if length < 0:
                    raise ValueError("negative length")
            except ValueError:
                yield None, "content-length", "Parse error: invalid Content-Length header"
                continue
            payload = _read_exact(reader, length)
            if payload is None:
                yield None, "content-length", "Parse error: unexpected EOF in message body"
                return
            yield payload, "content-length", None
            continue
        yield line, "newline", None


def run_mcp_server(stdin: Any = None, stdout: Any = None) -> int:
    """Run the MCP JSON-RPC server loop until EOF on stdin."""
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout
    reader = _to_binary_reader(in_stream)
    try:
        for payload, framing, transport_error in _iter_messages(reader):
            if transport_error is not None:
                _send(out_stream, _error_response(None, PARSE_ERROR, transport_error), framing)
                continue
            assert payload is not None
            try:
                message = json.loads(payload.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                _send(out_stream, _error_response(None, PARSE_ERROR, "Parse error"), framing)
                continue
            response = _handle_message(message)
            if response is not None:
                _send(out_stream, response, framing)
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        return 130
    return 0
