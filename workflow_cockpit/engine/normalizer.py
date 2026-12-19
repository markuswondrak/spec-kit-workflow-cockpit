"""Normalize engine output: decode, strip controls, bound the retained tail."""

from __future__ import annotations

import codecs
import io
import re
import unicodedata
from collections import deque
from collections.abc import Sequence

_OSC = r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
_CSI = r"\x1b\[[0-?]*[ -/]*[@-~]"
_CHARSET = r"\x1b[()][0-9A-Za-z]"
_FE_ESCAPE = r"\x1b[@-Z\\-_]"
_ANSI_RE = re.compile(f"{_OSC}|{_CSI}|{_CHARSET}|{_FE_ESCAPE}")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_INVISIBLE_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Cn", "Mn", "Me"})
MAX_LINE_CHARS = 8192


def clean_output(text: str) -> str:
    text = _ANSI_RE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return _CONTROL_RE.sub("", text)


def has_visible_text(text: str) -> bool:
    """Whether text contains a character that can contribute a visible glyph."""
    return any(
        not character.isspace()
        and unicodedata.category(character) not in _INVISIBLE_CATEGORIES
        for character in text
    )


class OutputNormalizer:
    """Accumulate complete lines plus the current partial line.

    The retained tail is bounded; when it overflows the oldest lines are
    dropped and ``truncated`` becomes true so the UI can show one marker.
    """

    def __init__(self, max_lines: int = 2000) -> None:
        self.max_lines = max_lines
        self._lines: deque[str] = deque(maxlen=max_lines)
        self._partial = ""
        self._utf8 = codecs.getincrementaldecoder("utf-8")("replace")
        self._newlines = io.IncrementalNewlineDecoder(None, True)
        self._ansi_state = "normal"
        self._finished = False
        self.truncated = False
        self._emitted = 0

    @property
    def partial(self) -> str:
        return self._partial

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

    def final_tail(self, count: int) -> list[str]:
        """Include any pending fragment without mutating decoder or retained state."""
        if count <= 0:
            return []
        lines = list(self._lines)
        if not self._finished:
            utf8_state = self._utf8.getstate()
            newline_state = self._newlines.getstate()
            ansi_state = self._ansi_state
            try:
                decoded = self._utf8.decode(b"", final=True)
                text = self._newlines.decode(decoded, final=True)
                pending = self._clean(text)
            finally:
                self._utf8.setstate(utf8_state)
                self._newlines.setstate(newline_state)
                self._ansi_state = ansi_state
            parts = (self._partial + pending).split("\n")
            for part in parts[:-1]:
                lines.append(part[-MAX_LINE_CHARS:])
            if parts[-1]:
                lines.append(parts[-1][-MAX_LINE_CHARS:])
        return lines[-count:]

    def feed(self, data: bytes | str) -> list[str]:
        """Feed a chunk; return the newly completed lines."""
        if self._finished:
            return []
        decoded = data if isinstance(data, str) else self._utf8.decode(data)
        text = self._newlines.decode(decoded)
        return self._feed_text(text)

    def finish(self) -> list[str]:
        """Flush decoders and any final unterminated fragment once."""
        if self._finished:
            return []
        self._finished = True
        decoded = self._utf8.decode(b"", final=True)
        text = self._newlines.decode(decoded, final=True)
        completed = self._feed_text(text)
        if self._partial:
            completed.append(self._partial)
            self.append_lines(completed[-1:])
            self._partial = ""
        return completed

    def _feed_text(self, text: str) -> list[str]:
        if not text:
            return []
        cleaned = self._clean(text)
        if not cleaned:
            return []
        parts = (self._partial + cleaned).split("\n")
        self._partial = parts.pop()[-MAX_LINE_CHARS:]
        completed = [line[-MAX_LINE_CHARS:] for line in parts]
        self.append_lines(completed)
        return completed

    def _clean(self, text: str) -> str:
        if self._ansi_state == "normal" and "\x1b" not in text:
            return _CONTROL_RE.sub("", text)
        cleaned: list[str] = []
        state = self._ansi_state
        for char in text:
            if state == "normal":
                if char == "\x1b":
                    state = "escape"
                else:
                    cleaned.append(char)
            elif state == "escape":
                if char == "[":
                    state = "csi"
                elif char == "]":
                    state = "osc"
                elif char in "()":
                    state = "charset"
                elif char == "\x1b":
                    state = "escape"
                elif "@" <= char <= "Z" or "\\" <= char <= "_":
                    state = "normal"
                elif " " <= char <= "/":
                    state = "escape-intermediate"
                else:
                    state = "normal"
                    cleaned.append(char)
            elif state == "csi":
                if "@" <= char <= "~":
                    state = "normal"
                elif char == "\x1b":
                    state = "escape"
            elif state == "osc":
                if char == "\x07":
                    state = "normal"
                elif char == "\x1b":
                    state = "osc-escape"
            elif state == "osc-escape":
                if char in ("\\", "\x07"):
                    state = "normal"
                elif char == "\x1b":
                    state = "osc-escape"
                else:
                    state = "osc"
            elif state == "charset":
                state = "escape" if char == "\x1b" else "normal"
            elif state == "escape-intermediate":
                if "@" <= char <= "~":
                    state = "normal"
                elif char == "\x1b":
                    state = "escape"
        self._ansi_state = state
        return _CONTROL_RE.sub("", "".join(cleaned))

    def append_lines(self, lines: Sequence[str]) -> None:
        for line in lines:
            if len(self._lines) == self.max_lines:
                self.truncated = True
            self._lines.append(line)
        self._emitted += len(lines)
