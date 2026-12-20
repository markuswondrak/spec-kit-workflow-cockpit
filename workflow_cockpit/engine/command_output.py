"""Bounded output and diagnostic evidence from one spawned command."""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass

from .normalizer import MAX_LINE_CHARS, OutputNormalizer, clean_output, has_visible_text
from .spawn import LineFormatter

STREAM_TAIL_LINES = 20
MAX_JSON_REPLY_BYTES = 64 * 1024


@dataclass(frozen=True)
class CommandOutputResult:
    """Final bounded output evidence for one spawned command."""

    stream_tail: tuple[str, ...] = ()
    truncated: bool = False
    failure_detail: str = ""


class CommandOutput:
    def __init__(
        self,
        history: OutputNormalizer,
        *,
        structured: bool,
        line_formatter: LineFormatter | None = None,
    ) -> None:
        self.history = history
        self._line_formatter = line_formatter
        self._terminal = OutputNormalizer(max_lines=STREAM_TAIL_LINES)
        self._stdout = OutputNormalizer(max_lines=STREAM_TAIL_LINES) if structured else None
        self._tail: deque[str] = deque(maxlen=STREAM_TAIL_LINES)
        self._pending_blanks: deque[str] = deque(maxlen=STREAM_TAIL_LINES)
        self._pending_blanks_dropped = False
        self._tail_truncated = False
        self._json_reply = bytearray()

    @property
    def partial(self) -> str:
        return self._terminal.partial or (self._stdout.partial if self._stdout is not None else "")

    def terminal(self, data: bytes) -> None:
        self._append(self._format_terminal_lines(self._terminal.feed(data)))

    def stdout(self, data: bytes) -> None:
        assert self._stdout is not None
        remaining = MAX_JSON_REPLY_BYTES + 1 - len(self._json_reply)
        if remaining > 0:
            self._json_reply.extend(data[:remaining])
        self._append(self._stdout.feed(data))

    def _format_terminal_lines(self, lines: Sequence[str]) -> list[str]:
        if not lines or self._line_formatter is None:
            return list(lines)
        formatted: list[str] = []
        for line in lines:
            result = self._line_formatter(line)
            if result is None:
                continue
            formatted.append(
                result[:MAX_LINE_CHARS] if len(result) > MAX_LINE_CHARS else result
            )
        return formatted

    def _append(self, lines: Sequence[str]) -> None:
        if not lines:
            return
        self.history.append_lines(lines)
        for line in lines:
            self._record_tail_line(line)

    def _record_tail_line(self, line: str) -> None:
        if not has_visible_text(line):
            if not self._tail:
                return
            if len(self._pending_blanks) == STREAM_TAIL_LINES:
                self._pending_blanks_dropped = True
            self._pending_blanks.append(line)
            return
        if self._pending_blanks_dropped:
            self._tail_truncated = True
            self._pending_blanks_dropped = False
        while self._pending_blanks:
            if len(self._tail) == STREAM_TAIL_LINES:
                self._tail_truncated = True
            self._tail.append(self._pending_blanks.popleft())
        if len(self._tail) == STREAM_TAIL_LINES:
            self._tail_truncated = True
        self._tail.append(line)

    def finish(self, *, stdout_complete: bool, failed: bool) -> CommandOutputResult:
        self._append(self._format_terminal_lines(self._terminal.finish()))
        detail = ""
        if self._stdout is not None:
            self._append(self._stdout.finish())
            if failed:
                # Structured stdout is parsed on its own, before display normalization.
                detail = (self._json_error() if stdout_complete else "") or "\n".join(self._terminal.lines).strip()
        return CommandOutputResult(
            stream_tail=tuple(self._tail),
            truncated=self._tail_truncated,
            failure_detail=detail,
        )

    def _json_error(self) -> str:
        if len(self._json_reply) > MAX_JSON_REPLY_BYTES:
            return ""
        try:
            payload = json.loads(self._json_reply)
        except (ValueError, RecursionError):
            return ""
        error = payload.get("error") if isinstance(payload, dict) else None
        if not isinstance(error, str):
            return ""
        return clean_output(error.encode("utf-8", errors="replace").decode("utf-8")).strip()
