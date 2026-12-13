"""Normalize engine output: decode, strip controls, bound the retained tail."""

from __future__ import annotations

import codecs
import io
import re
from collections import deque
from collections.abc import Sequence

_OSC = r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
_CSI = r"\x1b\[[0-?]*[ -/]*[@-~]"
_CHARSET = r"\x1b[()][0-9A-Za-z]"
_FE_ESCAPE = r"\x1b[@-Z\\-_]"
_ANSI_RE = re.compile(f"{_OSC}|{_CSI}|{_CHARSET}|{_FE_ESCAPE}")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
MAX_LINE_CHARS = 8192


def clean_output(text: str) -> str:
    text = _ANSI_RE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return _CONTROL_RE.sub("", text)


class OutputNormalizer:
    """Accumulate complete lines plus the current partial line.

    The retained tail is bounded; when it overflows the oldest lines are
    dropped and ``truncated`` becomes true so the UI can show one marker.
    """

    def __init__(self, max_lines: int = 2000) -> None:
        self.max_lines = max_lines
        self._lines: deque[str] = deque(maxlen=max_lines)
        self._partial = ""
        self._decoder = io.IncrementalNewlineDecoder(
            codecs.getincrementaldecoder("utf-8")("replace"), True
        )
        self.truncated = False
        self._emitted = 0

    @property
    def partial(self) -> str:
        return clean_output(self._partial)

    @property
    def emitted(self) -> int:
        """Total completed lines ever emitted, independent of the bounded tail."""
        return self._emitted

    @property
    def lines(self) -> list[str]:
        return list(self._lines)

    def tail(self, count: int) -> list[str]:
        if count <= 0:
            return []
        return list(self._lines)[-count:]

    def feed(self, data: bytes | str) -> list[str]:
        """Feed a chunk; return the newly completed lines."""
        text = data.replace("\r\n", "\n").replace("\r", "\n") if isinstance(data, str) else self._decoder.decode(data)
        return self._feed_text(text)

    def finish(self) -> list[str]:
        completed = self._feed_text(self._decoder.decode(b"", final=True))
        if self._partial:
            completed.append(self.partial)
            self.append_lines(completed[-1:])
            self._partial = ""
        return completed

    def _feed_text(self, text: str) -> list[str]:
        parts = (self._partial + text).split("\n")
        self._partial = parts.pop()[-MAX_LINE_CHARS:]
        completed = [clean_output(line)[-MAX_LINE_CHARS:] for line in parts]
        self.append_lines(completed)
        return completed

    def append_lines(self, lines: Sequence[str]) -> None:
        for line in lines:
            if len(self._lines) == self.max_lines:
                self.truncated = True
            self._lines.append(line)
        self._emitted += len(lines)
