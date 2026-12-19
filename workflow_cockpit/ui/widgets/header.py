"""Flight Deck HUD header: top crown, Delta icon, status capsule, telemetry, progress rail."""

from __future__ import annotations

import re
from time import monotonic

from rich.style import Style
from rich.text import Text
from textual.app import ComposeResult
from textual.color import Color, Gradient
from textual.containers import Horizontal, Vertical
from textual.timer import Timer
from textual.widgets import Static

from ...services.snapshot import RunSnapshot
from ..palette import palette
from ..theme import active_style
from ..view_model import active_call, format_elapsed, header_status, state_grammar

ANIMATION_INTERVAL = 0.18
GLOW_WIDTH = 10
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_FAULT_STATUSES = frozenset({"failed", "failure", "aborted", "abort", "aborting"})
_STATUS_GLYPHS = {
    "running": "●",
    "initializing": "●",
    "awaiting": "◆",
    "paused": "◆",
    "completed": "✓",
    "success": "✓",
    "failed": "×",
    "failure": "×",
    "aborted": "/",
    "abort": "/",
    "aborting": "/",
}


def _single_line(value: str | None) -> str:
    """Strip control characters and collapse whitespace for single-line HUD fields."""
    return " ".join(_CONTROL_CHARS.sub(" ", value).split()) if value else ""


def _hex6(color: str) -> str:
    """Normalize any Textual-accepted hex color (including 4/8-digit alpha) to Rich-safe #RRGGBB."""
    return Color.parse(color).hex6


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


def _blend_hex(first: str, second: str, factor: float) -> str:
    return Color.parse(first).blend(Color.parse(second), factor).hex6


def _render_pixel_row(top: str, bottom: str, colors: dict[str, str]) -> Text:
    """Render two pixel rows into one terminal line using upper half-block glyphs."""
    line = Text(no_wrap=True)
    for t_key, b_key in zip(top, bottom, strict=True):
        t_col = colors[t_key]
        b_col = colors[b_key]
        if t_col == b_col:
            line.append(" ", Style(bgcolor=t_col))
        else:
            line.append("▀", Style(color=t_col, bgcolor=b_col))
    return line


def _delta_icon_rows(tone: str, bg_top: str, bg_bot: str, *, fault: bool = False) -> tuple[Text, Text]:
    """7x4 half-block Swept-Wing Delta Craft icon spanning the two HUD rows."""
    tone_hex = _hex6(tone)
    signal_hex = _hex6(palette.signal)
    core = tone_hex if fault else _hex6(palette.hold)
    top_row = _render_pixel_row(
        "...S...",
        "..S*S..",
        {".": _hex6(bg_top), "S": signal_hex, "*": tone_hex},
    )
    bot_row = _render_pixel_row(
        ".SS*SS.",
        "SS...SS",
        {".": _hex6(bg_bot), "S": signal_hex, "*": core},
    )
    return top_row, bot_row


def _crown_bar(width: int, tone: str) -> Text:
    """Half-height top gradient crown: signal -> rail -> status tone on deck."""
    width = max(1, width)
    deck = _hex6(palette.deck)
    grad = Gradient(
        (0.0, Color.parse(palette.signal)),
        (0.32, Color.parse(palette.rail)),
        (0.72, Color.parse(palette.rail)),
        (1.0, Color.parse(tone)),
    )
    out = Text(no_wrap=True)
    denom = max(1, width - 1)
    for idx in range(width):
        out.append("▀", Style(color=grad.get_color(idx / denom).hex6, bgcolor=deck))
    return out


def _glow_strip(tone: str, width: int = GLOW_WIDTH) -> Text:
    """Horizontal truecolor fade from deck into the status capsule."""
    if width <= 0:
        return Text()
    base = Color.parse(palette.deck)
    edge = base.blend(Color.parse(tone), 0.22)
    grad = Gradient((0.0, base), (1.0, edge))
    out = Text(no_wrap=True)
    for idx in range(width):
        t = (idx + 1) / width
        out.append(" ", Style(bgcolor=grad.get_color(t * t).hex6))
    return out


def _status_pulse(tone: str, status: str, elapsed: float, *, animate: bool) -> Text:
    """Leading status glyph or animated 3-dot wave inside the status capsule."""
    c_bg, c_fg = Color.parse(tone), Color.parse(palette.ink)
    bg_hex, fg_hex = c_bg.hex6, c_fg.hex6
    if animate:
        phase = (elapsed * 2.4) % 4.0
        pos = phase if phase <= 2.0 else 4.0 - phase
        out = Text(no_wrap=True)
        out.append(" ", Style(bgcolor=bg_hex))
        for idx in range(3):
            dist = min(1.0, abs(pos - idx) / 1.8)
            out.append("●", Style(color=c_fg.blend(c_bg, dist * 0.55).hex6, bgcolor=bg_hex))
        out.append(" ", Style(bgcolor=bg_hex))
        return out
    glyph = _STATUS_GLYPHS.get(status, "●")
    return Text.assemble(
        (" ", Style(bgcolor=bg_hex)),
        (glyph, Style(color=fg_hex, bgcolor=bg_hex, bold=True)),
        (" ", Style(bgcolor=bg_hex)),
    )


def _progress_rail(
    width: int, done: int, total: int, tone: str, *, completed: bool = False, pulse_phase: float | None = None
) -> Text:
    """1-row bottom hairline doubling as a live step-progress bar."""
    width = max(1, width)
    ratio = 1.0 if completed else (max(0.0, min(1.0, done / total)) if total > 0 else 0.0)
    filled = int(round(ratio * width))
    bg, tone_hex, rail_hex = _hex6(palette.ink), _hex6(tone), _hex6(palette.rail)
    out = Text(no_wrap=True)
    if filled > 0:
        filled_chars = ("━" * (filled - 1) + "╸") if filled < width else ("━" * filled)
        base_style = Style(color=tone_hex, bgcolor=bg)
        if pulse_phase is not None and filled > 3:
            head = int(pulse_phase * filled) % filled
            bright = Style(color=_blend_hex(tone_hex, palette.paper, 0.55), bgcolor=bg)
            mid = Style(color=_blend_hex(tone_hex, palette.paper, 0.25), bgcolor=bg)
            if head > 1:
                out.append(filled_chars[: head - 1], base_style)
            if head > 0:
                out.append(filled_chars[head - 1], mid)
            out.append(filled_chars[head], bright)
            if head + 1 < filled:
                out.append(filled_chars[head + 1], mid)
            if head + 2 < filled:
                out.append(filled_chars[head + 2 :], base_style)
        else:
            out.append(filled_chars, base_style)
    if filled < width:
        out.append("─" * (width - filled), Style(color=rail_hex, bgcolor=bg))
    return out


def _theme_swatch(bg: str) -> Text:
    """3-dot visual swatch of the active styling template."""
    bg_hex = _hex6(bg)
    return Text.assemble(
        ("●", Style(color=_hex6(palette.signal), bgcolor=bg_hex)),
        ("●", Style(color=_hex6(palette.hold), bgcolor=bg_hex)),
        ("●", Style(color=_hex6(palette.cold), bgcolor=bg_hex)),
    )


class HeaderRail(Vertical):
    """Flight Deck HUD header: crown, Delta icon, branch, status capsule, telemetry, progress."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._start = monotonic()
        self._status = "idle"
        self._tone = _hex6(self_tone(self._status))
        self._stale = False
        self._terminal = False
        self._done = 0
        self._total = 0
        self._status_visible = True
        self._last_crown_key: tuple[int, str, str, str, str] | None = None
        self._last_progress_key: tuple[int, int, int, str, str, str, bool, bool] | None = None
        self._last_update: tuple[RunSnapshot, int | None, int | None, str | None] | None = None
        self._anim_timer: Timer | None = None

    def compose(self) -> ComposeResult:
        yield Static(id="hud-crown")
        with Horizontal(id="hud-hero"):
            yield Static(id="hud-icon-top")
            yield Static(id="brand")
            yield Static(id="identity")
            yield Static(id="status-glow")
            with Horizontal(id="status-capsule"):
                yield Static(id="status-pulse")
                yield Static(id="run-status")
                yield Static(id="status-cap")
            yield Static(id="run-elapsed")
        with Horizontal(id="hud-telemetry"):
            yield Static(id="hud-icon-bot")
            yield Static(id="hud-eyebrow")
            yield Static(id="run-meta")
            yield Static(id="style-field")
        yield Static(id="hud-progress")

    def on_mount(self) -> None:
        self._tone = _hex6(self_tone(self._status))
        self.update_style()
        self._anim_timer = self.set_interval(ANIMATION_INTERVAL, self._animate_tick, pause=not self._is_animating())

    def on_resize(self) -> None:
        self._sync_animation_timer()
        if self._last_update is not None:
            self._render_pulse()
        self._render_dynamic_rails(force=True)

    def _sub_bg(self) -> str:
        return _blend_hex(palette.deck, palette.ink, 0.45)

    def _rail_width(self) -> int:
        app_width = self.app.size.width if self.is_mounted else 0
        return max(1, self.content_size.width or self.size.width or app_width or 120)

    def _is_animating(self) -> bool:
        if not self.is_mounted or self.app.animation_level == "none":
            return False
        if any(not node.display for node in self.ancestors_with_self):
            return False
        if not self._status_visible or self._stale or self._terminal:
            return False
        return self._status in ("running", "initializing", "aborting")

    def _sync_animation_timer(self) -> None:
        if self._anim_timer is not None:
            self._anim_timer.resume() if self._is_animating() else self._anim_timer.pause()

    def _render_static_chrome(self) -> None:
        sub_bg = self._sub_bg()
        deck, paper = _hex6(palette.deck), _hex6(palette.paper)
        signal, rail = _hex6(palette.signal), _hex6(palette.rail)
        self.query_one("#hud-telemetry", Horizontal).styles.background = sub_bg
        self.query_one("#brand", Static).update(
            Text.assemble(
                ("COCKPIT", Style(color=paper, bgcolor=deck, bold=True)),
                ("  ", Style(bgcolor=deck)),
                ("│", Style(color=signal, bgcolor=deck)),
            )
        )
        self.query_one("#hud-eyebrow", Static).update(
            Text.assemble(
                ("FLIGHT DECK", Style(color=signal, bgcolor=sub_bg)),
                ("  ·", Style(color=rail, bgcolor=sub_bg)),
            )
        )
        self._render_icon()

    def _render_icon(self) -> None:
        top, bot = _delta_icon_rows(self._tone, palette.deck, self._sub_bg(), fault=self._status in _FAULT_STATUSES)
        self.query_one("#hud-icon-top", Static).update(top)
        self.query_one("#hud-icon-bot", Static).update(bot)

    def _render_dynamic_rails(self, *, force: bool = False) -> None:
        width = self._rail_width()
        crown_key = (width, self._tone, palette.signal, palette.rail, palette.deck)
        if force or crown_key != self._last_crown_key:
            self._last_crown_key = crown_key
            self.query_one("#hud-crown", Static).update(_crown_bar(width, self._tone))
        completed = self._status in ("completed", "success")
        progress_anim = self._is_animating() and not completed and self._total > 0 and self._done > 0
        progress_key = (width, self._done, self._total, self._tone, palette.rail, palette.ink, completed, progress_anim)
        if force or progress_anim or progress_key != self._last_progress_key:
            self._last_progress_key = progress_key
            phase = ((monotonic() - self._start) * 0.28) if progress_anim else None
            self.query_one("#hud-progress", Static).update(
                _progress_rail(width, self._done, self._total, self._tone, completed=completed, pulse_phase=phase)
            )

    def _render_pulse(self) -> None:
        self.query_one("#status-pulse", Static).update(
            _status_pulse(self._tone, self._status, monotonic() - self._start, animate=self._is_animating())
        )

    def _animate_tick(self) -> None:
        if not self._is_animating():
            self._sync_animation_timer()
            if self._last_update is None:
                return
        self._render_pulse()
        self._render_dynamic_rails()

    def set_status_visible(self, visible: bool) -> None:
        """Show or hide the status pill (e.g. hidden on outcome screens unless stale)."""
        changed = self._status_visible != visible
        self._status_visible = visible
        self.query_one("#run-status").display = visible
        self.set_class(not visible, "status-hidden")
        if changed and self.is_mounted:
            self._sync_animation_timer()
            if self._last_update is not None:
                self._render_pulse()
            self._render_dynamic_rails()

    def update_snapshot(
        self,
        snapshot: RunSnapshot,
        *,
        done: int | None = None,
        total: int | None = None,
        scope: str | None = None,
    ) -> None:
        self._last_update = (snapshot, done, total, scope)
        status = header_status(snapshot)
        _, word = state_grammar(status)
        tone = _hex6(palette.hold if snapshot.stale else self_tone(status))
        word = _single_line(f"{word} / STALE" if snapshot.stale else word) or "UNKNOWN"

        projection = snapshot.graph_projection
        if done is None:
            done = sum(1 for node in projection.nodes if node.status == "completed") if projection else 0
        if total is None:
            total = len(projection.nodes) if projection else 0
        if scope is None:
            call = active_call(projection) if projection is not None else None
            scope = call.display_scope_path if call else ""

        self._status, self._tone = status, tone
        self._stale, self._terminal = snapshot.stale, snapshot.terminal
        self._done, self._total = done, total
        self._sync_animation_timer()

        ink, paper, deck = _hex6(palette.ink), _hex6(palette.paper), _hex6(palette.deck)
        raised, fog, rail = _hex6(palette.raised), _hex6(palette.fog), _hex6(palette.rail)

        self._render_icon()
        self.query_one("#status-glow", Static).update(_glow_strip(tone))
        self._render_pulse()
        self.query_one("#run-status", Static).update(Text(word, style=Style(color=ink, bgcolor=tone, bold=True)))
        self.query_one("#status-cap", Static).update(Text(" ", style=Style(bgcolor=tone)))
        self.query_one("#run-elapsed", Static).update(
            Text(f" {format_elapsed(snapshot.elapsed_seconds)} ", style=Style(color=paper, bgcolor=raised, bold=True))
        )

        branch = _single_line(snapshot.branch) or "unknown"
        identity = self.query_one("#identity", Static)
        identity.tooltip = Text(branch)
        identity.update(
            Text(branch, style=Style(color=paper, bgcolor=deck, bold=True), overflow="ellipsis", no_wrap=True)
        )

        sub_bg = self._sub_bg()
        sep = ("  ·  ", Style(color=rail, bgcolor=sub_bg))
        run = _single_line(snapshot.abbreviated_run_id) or "—"
        parts: list[tuple[str, Style]] = [
            ("run ", Style(color=fog, bgcolor=sub_bg)),
            (run, Style(color=paper, bgcolor=sub_bg)),
        ]
        if snapshot.adopted:
            parts.extend([sep, ("ADOPTED", Style(color=_hex6(palette.hold), bgcolor=sub_bg, bold=True))])
        elif snapshot.read_only:
            parts.extend([sep, ("VIEW ONLY", Style(color=_hex6(palette.cold), bgcolor=sub_bg, bold=True))])
        if total > 0:
            parts.extend([
                sep,
                ("steps ", Style(color=fog, bgcolor=sub_bg)),
                (f"{done}/{total}", Style(color=tone, bgcolor=sub_bg, bold=True)),
            ])
        clean_scope = _single_line(scope)
        context_label = clean_scope or _single_line(snapshot.workflow_name) or _single_line(snapshot.workflow_id)
        if context_label:
            key_word = "scope " if clean_scope else "workflow "
            parts.extend([
                sep,
                (key_word, Style(color=fog, bgcolor=sub_bg)),
                (context_label, Style(color=paper, bgcolor=sub_bg)),
            ])
        meta_text = Text.assemble(*parts, overflow="ellipsis", no_wrap=True)
        meta = self.query_one("#run-meta", Static)
        meta.tooltip = Text(meta_text.plain)
        meta.update(meta_text)
        self._render_dynamic_rails()

    def update_style(self) -> None:
        """Show the resolved template swatch and name, marking a fallback non-fatally."""
        style = active_style()
        label = _single_line(style.display_name or style.name) or "cockpit"
        sub_bg = self._sub_bg()
        field = self.query_one("#style-field", Static)
        field.set_class(style.is_fallback, "fallback")
        tooltip_text = style.notice if style.is_fallback and style.notice else f"Style: {label}"
        field.tooltip = Text(_single_line(tooltip_text))
        content = Text(no_wrap=True)
        content.append_text(_theme_swatch(sub_bg))
        content.append(" ", Style(bgcolor=sub_bg))
        content.append("STYLE", Style(color=_hex6(palette.fog), bgcolor=sub_bg))
        content.append(" ", Style(bgcolor=sub_bg))
        if style.is_fallback:
            content.append(f"{label} / FALLBACK", Style(color=_hex6(palette.hold), bgcolor=sub_bg))
        else:
            content.append(label, Style(color=_hex6(palette.paper), bgcolor=sub_bg))
        field.update(content)
        self._tone = _hex6(palette.hold if self._stale else self_tone(self._status))
        self._last_crown_key = None
        self._last_progress_key = None
        self._render_static_chrome()
        if self._last_update is not None:
            snapshot, done, total, scope = self._last_update
            self.update_snapshot(snapshot, done=done, total=total, scope=scope)
        else:
            self._render_dynamic_rails(force=True)
