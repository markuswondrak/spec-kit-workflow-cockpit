"""Bounded output and diagnostic evidence from one spawned command."""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Sequence

from .normalizer import OutputNormalizer, clean_output

STREAM_TAIL_LINES = 20
MAX_JSON_REPLY_BYTES = 64 * 1024


class CommandOutput:
    def __init__(self, history: OutputNormalizer, *, structured: bool) -> None:
        self.history = history
        self._terminal = OutputNormalizer(max_lines=STREAM_TAIL_LINES)
        self._stdout = OutputNormalizer(max_lines=STREAM_TAIL_LINES) if structured else None
        self._tail: deque[str] = deque(maxlen=STREAM_TAIL_LINES)
        self._json_reply = bytearray()

    @property
    def partial(self) -> str:
        return self._terminal.partial or (self._stdout.partial if self._stdout is not None else "")

    def terminal(self, data: bytes) -> None:
        self._append(self._terminal.feed(data))

    def stdout(self, data: bytes) -> None:
        assert self._stdout is not None
        remaining = MAX_JSON_REPLY_BYTES + 1 - len(self._json_reply)
        if remaining > 0:
            self._json_reply.extend(data[:remaining])
        self._append(self._stdout.feed(data))

    def _append(self, lines: Sequence[str]) -> None:
        self.history.append_lines(lines)
        self._tail.extend(lines)

    def finish(self, *, stdout_complete: bool, failed: bool) -> tuple[tuple[str, ...], str]:
        self._append(self._terminal.finish())
        detail = ""
        if self._stdout is not None:
            self._append(self._stdout.finish())
            if failed:
                # Structured stdout is parsed on its own, before display normalization.
                detail = (self._json_error() if stdout_complete else "") or "\n".join(self._terminal.lines).strip()
        return tuple(self._tail), detail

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
