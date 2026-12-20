"""Helpers for ``agy`` (Antigravity) headless execution and stream-json output.

Pure, bounded helpers: no Textual imports and no engine-internal imports.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..styling.integration import read_default_integration
from .normalizer import MAX_LINE_CHARS, clean_output

AGY_INTEGRATION = "agy"
ALLOW_ALL_TOOLS_VAR = "SPECKIT_AGY_ALLOW_ALL_TOOLS"
INTEGRATION_ALLOW_ALL_TOOLS_VAR = "SPECKIT_INTEGRATION_AGY_ALLOW_ALL_TOOLS"
EXTRA_ARGS_VAR = "SPECKIT_INTEGRATION_AGY_EXTRA_ARGS"
STREAM_JSON_FORMAT = "stream-json"

_MAX_ARG_HINT_CHARS = 80
_MAX_RESULT_PREVIEW_CHARS = 160
_SILENT_EVENTS = frozenset(
    {
        "content_block_start",
        "content_block_stop",
        "message_start",
        "message_stop",
        "ping",
        "heartbeat",
    }
)
_INIT_EVENTS = frozenset({"init", "system", "session_start", "start"})
_MESSAGE_EVENTS = frozenset(
    {
        "assistant",
        "assistant_message",
        "message",
        "text",
        "delta",
        "content",
        "content_block_delta",
        "response",
    }
)
_TOOL_USE_EVENTS = frozenset({"tool_use", "tool_call", "function_call", "action"})
_TOOL_RESULT_EVENTS = frozenset(
    {"tool_result", "function_result", "tool_output", "observation"}
)
_STATUS_EVENTS = frozenset(
    {"status", "progress", "step", "thinking", "reasoning", "thought", "info"}
)
_ERROR_EVENTS = frozenset({"error", "fatal"})
_RESULT_EVENTS = frozenset(
    {"result", "done", "complete", "completed", "final", "turn_end", "turn_complete"}
)
_HINT_KEYS = ("path", "file_path", "file", "command", "cmd", "query", "pattern", "url", "name")


def configure_agy_env(
    env: Mapping[str, str], project_root: Path
) -> tuple[dict[str, str], bool]:
    """Return ``(child_env, stream_json_enabled)`` with ``agy`` defaults applied.

    Only mutates the returned copy when ``.specify/integration.json`` declares
    ``agy``. Existing user overrides are preserved untouched.
    """
    child_env = dict(env)
    descriptor = read_default_integration(Path(project_root) / ".specify")
    if not descriptor.value or descriptor.value.strip().lower() != AGY_INTEGRATION:
        return child_env, False

    if (
        ALLOW_ALL_TOOLS_VAR not in child_env
        and INTEGRATION_ALLOW_ALL_TOOLS_VAR not in child_env
    ):
        child_env[ALLOW_ALL_TOOLS_VAR] = "1"

    raw_extra = child_env.get(EXTRA_ARGS_VAR, "")
    try:
        tokens = shlex.split(raw_extra)
    except ValueError:
        return child_env, False

    has_output_format, format_value = _extract_output_format(tokens)
    if has_output_format:
        stream_json_enabled = (
            format_value is not None
            and format_value.strip().lower() == STREAM_JSON_FORMAT
        )
        return child_env, stream_json_enabled

    if "--" in tokens:
        sep = tokens.index("--")
        updated = [*tokens[:sep], "--output-format", STREAM_JSON_FORMAT, *tokens[sep:]]
    else:
        updated = [*tokens, "--output-format", STREAM_JSON_FORMAT]
    child_env[EXTRA_ARGS_VAR] = shlex.join(updated)
    return child_env, True


def _extract_output_format(tokens: list[str]) -> tuple[bool, str | None]:
    found = False
    value: str | None = None
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--":
            break
        if token == "--output-format":
            found = True
            if index + 1 < len(tokens):
                value = tokens[index + 1]
                index += 2
                continue
            value = None
        elif token.startswith("--output-format="):
            found = True
            value = token.split("=", 1)[1]
        index += 1
    return found, value


def format_agy_stream_line(line: str) -> str | None:
    """Format one ``agy`` ``stream-json`` NDJSON line into readable bounded text.

    Returns ``None`` to omit noisy empty/heartbeat events. Malformed, non-JSON,
    and unrecognized JSON lines pass through safely without raising.
    """
    stripped = line.strip()
    if not stripped or not stripped.startswith("{"):
        return _bound(line)

    try:
        payload = json.loads(stripped)
    except (ValueError, RecursionError):
        return _bound(line)

    if not isinstance(payload, dict):
        return _bound(line)

    event_type = _first_str(payload, "type", "event")
    event_key = event_type.lower() if event_type else ""

    if event_key in _SILENT_EVENTS:
        return None
    if event_key in _INIT_EVENTS:
        return _format_init(event_key, payload)
    if event_key in _TOOL_USE_EVENTS:
        return _format_tool_use(payload)
    if event_key in _TOOL_RESULT_EVENTS:
        return _format_tool_result(payload)
    if event_key in _ERROR_EVENTS:
        return _format_error(payload)
    if event_key in _RESULT_EVENTS:
        return _format_result(payload)
    if event_key in _STATUS_EVENTS:
        return _format_status(payload)
    if event_key in _MESSAGE_EVENTS:
        return _format_message(event_key, payload)
    if not event_key and payload.get("error"):
        return _format_error(payload)

    return _bound(stripped)


def _format_init(event_key: str, payload: dict[str, Any]) -> str:
    subtype = _first_str(payload, "subtype", "status")
    model = _first_str(payload, "model")
    label = f"{event_key}: {subtype}" if subtype else event_key
    if model:
        label = f"{label} (model: {model})"
    return _bound(f"[agy] {label}")


def _format_tool_use(payload: dict[str, Any]) -> str:
    name = _first_str(payload, "name", "tool", "tool_name")
    if not name:
        fn = payload.get("function")
        if isinstance(fn, dict):
            name = _first_str(fn, "name")
    name = name or "tool"
    args = (
        payload.get("input")
        or payload.get("args")
        or payload.get("arguments")
        or payload.get("parameters")
    )
    hint = _extract_arg_hint(args)
    if hint:
        return _bound(f"[tool] {name}: {hint}")
    return _bound(f"[tool] {name}")


def _format_tool_result(payload: dict[str, Any]) -> str:
    name = _first_str(payload, "name", "tool", "tool_name") or "tool"
    error_text = _extract_error_text(payload.get("error"))
    is_error = bool(payload.get("is_error")) or bool(error_text)
    status = _first_str(payload, "status")
    if status and status.lower() in {"error", "failed", "failure"}:
        is_error = True
    if is_error:
        detail = error_text or _first_str(payload, "content", "output", "message")
        suffix = f"error: {_shorten(detail, _MAX_RESULT_PREVIEW_CHARS)}" if detail else "error"
        return _bound(f"[tool result] {name}: {suffix}")
    return _bound(f"[tool result] {name}: {status or 'ok'}")


def _format_error(payload: dict[str, Any]) -> str:
    msg = _extract_error_text(payload.get("error")) or _first_str(
        payload, "message", "detail", "text"
    )
    if not msg:
        return _bound("[error] unknown error")
    return _bound(f"[error] {msg}")


def _format_status(payload: dict[str, Any]) -> str | None:
    msg = _first_str(payload, "message", "text", "thinking", "reasoning", "detail", "status", "phase")
    if not msg:
        return None
    return _bound(f"[agy] {msg}")


def _format_result(payload: dict[str, Any]) -> str:
    parts: list[str] = []
    status = _first_str(payload, "subtype", "status")
    error_text = _extract_error_text(payload.get("error"))
    is_error = bool(payload.get("is_error")) or bool(error_text)
    if status:
        parts.append(status)
    elif is_error:
        parts.append("error")
    duration_ms = payload.get("duration_ms")
    if isinstance(duration_ms, (int, float)) and not isinstance(duration_ms, bool):
        parts.append(f"{duration_ms / 1000.0:.1f}s")
    summary = _first_str(payload, "result", "summary", "text", "response", "message")
    if error_text:
        parts.append(f"error: {_shorten(error_text, _MAX_RESULT_PREVIEW_CHARS)}")
    elif summary:
        parts.append(_shorten(summary, _MAX_RESULT_PREVIEW_CHARS))
    if not parts:
        return _bound("[done]")
    return _bound(f"[done] {' | '.join(parts)}")


def _format_message(event_key: str, payload: dict[str, Any]) -> str | None:
    role = _first_str(payload, "role")
    if event_key == "message" and role and role.lower() == "user":
        return None

    delta = payload.get("delta")
    if isinstance(delta, dict):
        delta_type = _first_str(delta, "type")
        if delta_type == "input_json_delta":
            return None
        delta_text = _first_str(delta, "text", "content", "thinking")
        if not delta_text or not delta_text.strip():
            return None
        return _bound(delta_text)
    if isinstance(delta, str):
        if not delta.strip():
            return None
        return _bound(delta)

    direct_text = _first_str(payload, "text", "response")
    if direct_text and direct_text.strip():
        return _bound(direct_text)

    if "content" in payload:
        formatted = _format_content(payload["content"])
        if formatted is not None:
            return formatted

    message = payload.get("message")
    if isinstance(message, dict):
        msg_role = _first_str(message, "role")
        if msg_role and msg_role.lower() == "user":
            return None
        msg_text = _first_str(message, "text")
        if msg_text:
            return _bound(msg_text)
        if "content" in message:
            return _format_content(message["content"])
    elif isinstance(message, str) and message.strip():
        return _bound(message)

    return None


def _format_content(content: Any) -> str | None:
    if isinstance(content, str):
        return _bound(content) if content.strip() else None
    if not isinstance(content, list):
        return None
    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            if block.strip():
                parts.append(block.strip())
            continue
        if not isinstance(block, dict):
            continue
        block_type = _first_str(block, "type")
        if block_type in {"tool_use", "tool_call", "function_call"}:
            parts.append(_format_tool_use(block))
            continue
        text = _first_str(block, "text", "content", "thinking")
        if text and text.strip():
            parts.append(text.strip())
    if not parts:
        return None
    return _bound(" ".join(parts))


def _extract_arg_hint(args: Any) -> str:
    if isinstance(args, str):
        return _shorten(args, _MAX_ARG_HINT_CHARS) if args.strip() else ""
    if not isinstance(args, dict):
        return ""
    for key in _HINT_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return _shorten(value, _MAX_ARG_HINT_CHARS)
    return ""


def _extract_error_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return _first_str(value, "message", "error", "detail", "text")
    return ""


def _first_str(mapping: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _shorten(text: str, limit: int) -> str:
    single = _single_line(text)
    if len(single) <= limit:
        return single
    return single[: limit - 1] + "…"


def _single_line(text: str) -> str:
    cleaned = clean_output(text)
    if "\n" not in cleaned:
        return cleaned
    return " ".join(part.strip() for part in cleaned.splitlines() if part.strip())


def _bound(text: str) -> str:
    single = _single_line(text)
    if len(single) > MAX_LINE_CHARS:
        return single[: MAX_LINE_CHARS - 1] + "…"
    return single
