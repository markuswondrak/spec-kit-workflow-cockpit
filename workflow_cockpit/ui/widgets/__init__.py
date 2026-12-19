"""Reusable Cockpit widgets sharing the flight-recorder visual vocabulary."""

from __future__ import annotations

from time import monotonic

from rich.cells import cell_len
from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.strip import Strip
from textual.widgets import OptionList, RichLog, Static
from textual.widgets.option_list import Option

from ...services.snapshot import RunSnapshot
from ..palette import palette
from ..theme import active_style
from ..view_model import current_key, format_elapsed, header_status, render_runway, state_grammar
from .gate import GateDecisionBar
from .indicator import BounceIndicator
from .review import FeatureFileList, FeatureFileSelect, MarkdownDocumentView, ReviewDocumentView

__all__ = [
    "TRUNCATION_MARKER",
    "BounceIndicator",
    "CommandRail",
    "EngineOutput",
    "ErrorStrip",
    "FeatureFileList",
    "FeatureFileSelect",
    "GateDecisionBar",
    "HeaderRail",
    "MarkdownDocumentView",
    "ResizeGuard",
    "ReviewDocumentView",
    "Runway",
]

def status_tone(status: str) -> str:
    """Runway tone for a node status, read from the active palette."""
    return {
        "running": palette.signal,
        "paused": palette.hold,
        "completed": palette.signal,
        "skipped": palette.fog,
        "aborted": palette.fault,
        "failed": palette.fault,
        "pending": palette.fog,
    }.get(status, palette.fog)


def active_tone() -> str:
    """The pinned tone for the current phase, used by no non-active phase."""
    return palette.cold


TRUNCATION_MARKER = "... earlier output truncated ..."


def _text(*parts) -> Text:
    return Text.assemble(*parts)


class HeaderRail(Horizontal):
    """Product identity, run state, branch, elapsed, run ID."""

    def compose(self) -> ComposeResult:
        yield Static(_text(("C/ ", f"bold {palette.signal}"), ("Cockpit", f"bold {palette.paper}")), id="brand")
        yield Static(id="identity")
        yield Static(id="style-field")
        yield Static(id="run-meta")
        yield Static(id="run-status")

    def update_snapshot(self, snapshot: RunSnapshot) -> None:
        status = header_status(snapshot)
        _, word = state_grammar(status)
        tone = self_tone(status)
        if snapshot.stale:
            word = f"{word} / STALE"
            tone = palette.hold
        self.query_one("#run-status", Static).update(_text((word, f"bold {tone}")))
        branch = snapshot.branch or "unknown"
        identity = self.query_one("#identity", Static)
        identity.tooltip = Text(branch)
        identity.update(
            Text.assemble(("branch ", palette.fog), (branch, palette.paper), overflow="ellipsis", no_wrap=True)
        )
        run = snapshot.abbreviated_run_id or "—"
        parts = [
            ("run ", palette.fog),
            (run, palette.paper),
            ("  total ", palette.fog),
            (format_elapsed(snapshot.elapsed_seconds), palette.paper),
        ]
        if snapshot.adopted:
            parts.append(("  ADOPTED", f"bold {palette.hold}"))
        elif snapshot.read_only:
            parts.append(("  VIEW ONLY", f"bold {palette.cold}"))
        self.query_one("#run-meta", Static).update(_text(*parts))

    def on_mount(self) -> None:
        self.update_style()

    def update_style(self) -> None:
        """Show the resolved template name, marking a fallback non-fatally."""
        style = active_style()
        label = style.display_name or style.name
        field = self.query_one("#style-field", Static)
        field.set_class(style.is_fallback, "fallback")
        if style.is_fallback:
            field.update(_text(("STYLE ", palette.fog), (f"{label} / FALLBACK", palette.hold)))
        else:
            field.update(_text(("STYLE ", palette.fog), (label, palette.paper)))


def self_tone(status: str) -> str:
    """Header run-state tone, read from the active palette."""
    return {
        "running": palette.cold,
        "initializing": palette.cold,
        "awaiting": palette.hold,
        "paused": palette.hold,
        "aborting": palette.fault,
        "completed": palette.signal,
        "success": palette.signal,
        "failed": palette.fault,
        "failure": palette.fault,
        "aborted": palette.fault,
        "abort": palette.fault,
    }.get(status, palette.paper)


class Runway(OptionList):
    """Read-only declared graph; the current node is emphasized in place.

    Labels that do not fit the sidebar are tail-truncated, never middle-cut, and
    hovering a row reveals its complete declared label as a tooltip. Textual 8
    exposes tooltips per widget rather than per ``Option``, so the hover target
    is resolved in the widget layer against the full labels held as plain data.
    """

    can_focus = False

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._full_labels: dict[str, str] = {}
        self._current = ()
        self._rows = []
        self._height = 0

    def update_projection(self, projection) -> None:
        scroll_y = self.scroll_y
        option_padding = self.get_component_styles("option-list--option").padding.width
        width = max(12, (self.size.width or 34) - option_padding - 1)
        rows = render_runway(projection, width=width)
        current = current_key(projection) if projection else ()
        reposition = current != self._current or self.size.height != self._height
        if rows == self._rows and not reposition:
            return
        self._rows = rows
        self._full_labels = {
            row.id: row.full_label if len(row.key) == 1 else f"{row.full_label}\n{row.scope_path}" for row in rows
        }
        options: list[Option] = []
        for index, row in enumerate(rows):
            tone = status_tone(row.status)
            if row.key == current:
                if row.status in ("running", "pending"):
                    tone = active_tone()
                prompt = _text((row.text, f"bold {tone} on {palette.selection}"))
                if reposition:
                    scroll_y = max(0, index - self.size.height // 2)
            else:
                prompt = _text((row.text, palette.fog if row.status in ("pending", "skipped") else palette.paper))
                start = len(row.text) - len(row.text.lstrip(" ├│"))
                prompt.stylize(tone, start, start + 1)
            options.append(Option(prompt, id=row.id))
        self._current = current
        self._height = self.size.height
        self.clear_options()
        self.add_options(options)
        self.scroll_to(y=scroll_y, animate=False)

    def _on_mouse_move(self, event) -> None:
        super()._on_mouse_move(event)
        index = event.style.meta.get("option")
        option = self.get_option_at_index(index) if index is not None else None
        self.tooltip = self._full_labels.get(str(option.id)) if option is not None else None

    def _on_leave(self, event) -> None:
        super()._on_leave(event)
        self.tooltip = None


class OutputLog(RichLog):
    """Accent the newest paragraph without modifying the retained stream."""

    def render_line(self, y: int) -> Strip:
        strip = super().render_line(y)
        index = self.scroll_offset.y + y
        if len(self.lines) - 5 <= index < len(self.lines) and strip.text.strip():
            separated = False
            for line in self.lines[index + 1:]:
                if not line.text.strip():
                    separated = True
                elif separated:
                    return strip
            return Strip([Segment(strip.text, Style(bgcolor=palette.deck, color=palette.paper))])
        return strip


class EngineOutput(Vertical):
    """Read-only bounded RichLog fed from the supervisor's normalizer."""

    #: Maximum retained copy lines, matching the RichLog line bound.
    MAX_COPY_LINES = 2000

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._copy_lines: list[str] = []
        self._last_output: float | None = None
        self._last_width = 0

    def compose(self) -> ComposeResult:
        with Horizontal(id="output-heading"):
            yield Static(id="output-title")
            yield Static(id="activity")
        yield OutputLog(
            id="engine", highlight=False, markup=False, wrap=True, min_width=1, max_lines=self.MAX_COPY_LINES
        )

    def on_resize(self) -> None:
        # RichLog wraps only at write time. Reflow the bounded tail on zoom or resize.
        width = self.size.width
        if width and width != self._last_width:
            if self._last_width and self._copy_lines:
                self.call_after_refresh(self._reflow)
            self._last_width = width

    def _write(self, lines: list[str]) -> None:
        log = self.log()
        width = log.scrollable_content_region.width or None
        if width:
            # Ignore older lines that cannot fit even before word wrapping.
            remaining = self.MAX_COPY_LINES
            for index in range(len(lines) - 1, -1, -1):
                remaining -= max(1, (cell_len(lines[index]) + width - 1) // width)
                if remaining <= 0:
                    lines = lines[index:]
                    break
        log.write(Text("\n".join(lines)), width=width, scroll_end=False)

    def _reflow(self) -> None:
        log = self.log()
        position = log.scroll_y / log.max_scroll_y if log.max_scroll_y else 1
        log.clear()
        if self._copy_lines:
            self._write(self._copy_lines)
            log.scroll_to(y=round(position * log.max_scroll_y), animate=False)

    def set_state(self, snapshot: RunSnapshot, expanded: bool, full: bool) -> None:
        self.query_one("#output-title", Static).update(_text(("Engine Output", f"bold {palette.fog}")))
        activity = self.query_one("#activity", Static)
        activity.display = (
            snapshot.status in ("running", "initializing", "aborting")
            and not snapshot.awaiting_decision and not snapshot.read_only and not snapshot.terminal
        )
        if activity.display:
            age = None if self._last_output is None else int(monotonic() - self._last_output)
            activity.update("Waiting for output" if age is None else f"Last output {age}s ago")
        if not expanded and self.has_class("expanded"):
            self.log().scroll_end(animate=False)
        self.set_class(expanded, "expanded")
        self.set_class(full, "full-canvas")

    def log(self) -> RichLog:
        return self.query_one("#engine", RichLog)

    def append_lines(self, lines: list[str], reset: bool = False) -> None:
        log = self.log()
        at_tail = reset or log.scroll_y >= max(0, log.virtual_size.height - log.size.height)
        if reset:
            log.clear()
            self._copy_lines.clear()
            self._last_output = None
        if not lines:
            return
        self._last_output = monotonic()
        self._copy_lines.extend(lines)
        del self._copy_lines[: -self.MAX_COPY_LINES]
        self._write(lines)
        if at_tail:
            log.scroll_end(animate=False)

    def output_text(self) -> str:
        """The retained engine output, joinable for an explicit copy action."""
        return "\n".join(self._copy_lines)


class CommandRail(Horizontal):
    """Bottom actions; destructive actions are always labeled."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._shortcuts: list[tuple[str, str]] = []
        self._feedback = ""

    def compose(self) -> ComposeResult:
        yield Static(id="commands")
        yield Static(id="feedback")

    def on_resize(self) -> None:
        if self._shortcuts:
            self._render_actions()

    def set_actions(self, actions: list[tuple[str, str]]) -> None:
        self._shortcuts = actions
        self._render_actions()

    def _render_actions(self) -> None:
        commands = Text(no_wrap=True)
        visible = dict(self._shortcuts)
        available = self.content_size.width - (cell_len(self._feedback) + 2 if self._feedback else 0)
        for optional in ("?", "i", "y", "/", "End", "l"):
            if sum(len(key) + len(label) + 5 for key, label in visible.items()) <= available:
                break
            visible.pop(optional, None)
        for key, label in visible.items():
            item = Text.assemble(
                (f" {key} ", f"bold {palette.paper} on {palette.raised}"),
                (f" {label}  ", palette.fog),
            )
            if key == "x":
                item.on(click="screen.abort")
            commands.append(item)
        self.query_one("#commands", Static).update(commands)

    def set_feedback(self, message: str) -> None:
        """Transient success feedback, shown on the rail for a short while."""
        self._feedback = message
        self.query_one("#feedback", Static).update(_text((message, palette.signal)) if message else "")
        self._render_actions()


class ErrorStrip(Static):
    """Persistent, actionable error strip above the command rail.

    The strip states the failed operation, the authoritative run state, and the
    next available action. It stays visible until every source clears.
    """

    def on_mount(self) -> None:
        self.display = False

    def show(self, message: str) -> None:
        self.update(_text((f"  {message}", palette.fault)))
        self.display = True

    def clear(self) -> None:
        self.update("")
        self.display = False


class ResizeGuard(Static):
    """Blocking resize instruction shown below the minimum terminal size."""

    def render_size(self, width: int, height: int) -> None:
        self.update(
            _text(
                ("MORE ROOM TO WORK\n\n", f"bold {palette.hold}"),
                (f"Terminal  {width} x {height}\n", palette.paper),
                ("Required  88 x 36\n\n", palette.fog),
                ("Resize to continue. Your place is preserved.\n[q] exit", palette.paper),
            )
        )
