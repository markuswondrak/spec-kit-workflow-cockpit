"""Flight Deck HUD header: top crown, Delta icon, status capsule, telemetry, progress rail."""

from __future__ import annotations

from time import monotonic

from rich.style import Style
from rich.text import Text
from textual.app import ComposeResult
from textual.color import Color, Gradient
from textual.containers import Horizontal, Vertical
from textual.widgets import Static

from ...services.snapshot import RunSnapshot
from ..palette import palette
from ..theme import active_style
from ..view_model import active_call, format_elapsed, header_status, state_grammar

ANIMATION_INTERVAL = 0.18
GLOW_WIDTH = 10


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
    return Color.parse(first).blend(Color.parse(second), factor).hex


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
    core = tone if fault else palette.hold
    top_row = _render_pixel_row(
        "...S...",
        "..S*S..",
        {".": bg_top, "S": palette.signal, "*": tone},
    )
    bot_row = _render_pixel_row(
        ".SS*SS.",
        "SS...SS",
        {".": bg_bot, "S": palette.signal, "*": core},
    )
    return top_row, bot_row


def _crown_bar(width: int, tone: str) -> Text:
    """Half-height top gradient crown: signal -> rail -> status tone on deck."""
    width = max(1, width)
    grad = Gradient(
        (0.0, Color.parse(palette.signal)),
        (0.32, Color.parse(palette.rail)),
        (0.72, Color.parse(palette.rail)),
        (1.0, Color.parse(tone)),
    )
    out = Text(no_wrap=True)
    denom = max(1, width - 1)
    for idx in range(width):
        out.append("▀", Style(color=grad.get_color(idx / denom).hex, bgcolor=palette.deck))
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
        out.append(" ", Style(bgcolor=grad.get_color(t * t).hex))
    return out


def _status_pulse(tone: str, status: str, elapsed: float, *, animate: bool) -> Text:
    """Leading status glyph or animated 3-dot wave inside the status capsule."""
    if animate:
        phase = (elapsed * 2.4) % 4.0
        pos = phase if phase <= 2.0 else 4.0 - phase
        c_bg = Color.parse(tone)
        c_fg = Color.parse(palette.ink)
        out = Text(no_wrap=True)
        out.append(" ", Style(bgcolor=tone))
        for idx in range(3):
            dist = min(1.0, abs(pos - idx) / 1.8)
            dot_col = c_fg.blend(c_bg, dist * 0.55).hex
            out.append("●", Style(color=dot_col, bgcolor=tone))
        out.append(" ", Style(bgcolor=tone))
        return out
    glyph = {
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
    }.get(status, "●")
    return Text.assemble(
        (" ", Style(bgcolor=tone)),
        (glyph, Style(color=palette.ink, bgcolor=tone, bold=True)),
        (" ", Style(bgcolor=tone)),
    )


def _progress_rail(
    width: int,
    done: int,
    total: int,
    tone: str,
    *,
    completed: bool = False,
    pulse_phase: float | None = None,
) -> Text:
    """1-row bottom hairline doubling as a live step-progress bar."""
    width = max(1, width)
    if completed:
        ratio = 1.0
    elif total > 0:
        ratio = max(0.0, min(1.0, done / total))
    else:
        ratio = 0.0
    filled = int(round(ratio * width))
    bg = palette.ink
    out = Text(no_wrap=True)
    for idx in range(width):
        if idx < filled:
            ch = "╸" if (idx == filled - 1 and filled < width) else "━"
            col = tone
            if pulse_phase is not None and filled > 3:
                head = int(pulse_phase * filled) % filled
                dist = abs(idx - head)
                if dist == 0:
                    col = _blend_hex(tone, palette.paper, 0.55)
                elif dist == 1:
                    col = _blend_hex(tone, palette.paper, 0.25)
            out.append(ch, Style(color=col, bgcolor=bg))
        else:
            out.append("─", Style(color=palette.rail, bgcolor=bg))
    return out


def _theme_swatch(bg: str) -> Text:
    """3-dot visual swatch of the active styling template."""
    return Text.assemble(
        ("●", Style(color=palette.signal, bgcolor=bg)),
        ("●", Style(color=palette.hold, bgcolor=bg)),
        ("●", Style(color=palette.cold, bgcolor=bg)),
    )


class HeaderRail(Vertical):
    """Flight Deck HUD header: crown, Delta icon, branch, status capsule, telemetry, progress."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._start = monotonic()
        self._status = "idle"
        self._tone = palette.cold
        self._stale = False
        self._terminal = False
        self._done = 0
        self._total = 0
        self._status_visible = True
        self._last_crown_key: tuple[int, str, str, str] | None = None
        self._last_progress_key: tuple[int, int, int, str, bool] | None = None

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
        self._tone = self_tone(self._status)
        self.update_style()
        self._render_static_chrome()
        self._render_dynamic_rails(force=True)
        self.set_interval(ANIMATION_INTERVAL, self._animate_tick)

    def on_resize(self) -> None:
        self._render_dynamic_rails(force=True)

    def _sub_bg(self) -> str:
        return _blend_hex(palette.deck, palette.ink, 0.45)

    def _rail_width(self) -> int:
        return max(1, self.size.width or (self.app.size.width if self.is_mounted else 0) or 120)

    def _is_animating(self) -> bool:
        if not self.is_mounted or self.app.animation_level == "none":
            return False
        if not self._status_visible or self._stale or self._terminal:
            return False
        return self._status in ("running", "initializing", "aborting")

    def _render_static_chrome(self) -> None:
        sub_bg = self._sub_bg()
        self.query_one("#hud-telemetry", Horizontal).styles.background = sub_bg
        self.query_one("#brand", Static).update(
            Text.assemble(
                ("COCKPIT", Style(color=palette.paper, bgcolor=palette.deck, bold=True)),
                ("  ", Style(bgcolor=palette.deck)),
                ("│", Style(color=palette.signal, bgcolor=palette.deck)),
            )
        )
        self.query_one("#hud-eyebrow", Static).update(
            Text.assemble(
                ("FLIGHT DECK", Style(color=palette.signal, bgcolor=sub_bg)),
                ("  ·", Style(color=palette.rail, bgcolor=sub_bg)),
            )
        )
        self._render_icon()

    def _render_icon(self) -> None:
        fault = self._status in ("failed", "failure", "aborted", "abort", "aborting")
        top, bot = _delta_icon_rows(self._tone, palette.deck, self._sub_bg(), fault=fault)
        self.query_one("#hud-icon-top", Static).update(top)
        self.query_one("#hud-icon-bot", Static).update(bot)

    def _render_dynamic_rails(self, *, force: bool = False) -> None:
        width = self._rail_width()
        crown_key = (width, self._tone, palette.signal, palette.deck)
        if force or crown_key != self._last_crown_key:
            self._last_crown_key = crown_key
            self.query_one("#hud-crown", Static).update(_crown_bar(width, self._tone))
        completed = self._status in ("completed", "success")
        anim = self._is_animating()
        progress_key = (width, self._done, self._total, self._tone, completed)
        if force or anim or progress_key != self._last_progress_key:
            self._last_progress_key = progress_key
            phase = ((monotonic() - self._start) * 0.28) if anim else None
            self.query_one("#hud-progress", Static).update(
                _progress_rail(
                    width,
                    self._done,
                    self._total,
                    self._tone,
                    completed=completed,
                    pulse_phase=phase,
                )
            )

    def _render_pulse(self) -> None:
        anim = self._is_animating()
        self.query_one("#status-pulse", Static).update(
            _status_pulse(self._tone, self._status, monotonic() - self._start, animate=anim)
        )

    def _animate_tick(self) -> None:
        if not self._is_animating():
            return
        self._render_pulse()
        self._render_dynamic_rails()

    def set_status_visible(self, visible: bool) -> None:
        """Show or hide the status pill (e.g. hidden on outcome screens unless stale)."""
        self._status_visible = visible
        self.query_one("#run-status").display = visible
        self.set_class(not visible, "status-hidden")

    def update_snapshot(
        self,
        snapshot: RunSnapshot,
        *,
        done: int | None = None,
        total: int | None = None,
        scope: str = "",
    ) -> None:
        status = header_status(snapshot)
        _, word = state_grammar(status)
        tone = self_tone(status)
        if snapshot.stale:
            word = f"{word} / STALE"
            tone = palette.hold

        projection = snapshot.graph_projection
        if done is None:
            done = sum(1 for node in projection.nodes if node.status == "completed") if projection else 0
        if total is None:
            total = len(projection.nodes) if projection else 0
        if not scope and projection is not None:
            call = active_call(projection)
            scope = call.display_scope_path if call else ""

        self._status = status
        self._tone = tone
        self._stale = snapshot.stale
        self._terminal = snapshot.terminal
        self._done = done
        self._total = total

        self._render_icon()
        self.query_one("#status-glow", Static).update(_glow_strip(tone))
        self._render_pulse()
        self.query_one("#run-status", Static).update(
            Text(word, style=Style(color=palette.ink, bgcolor=tone, bold=True))
        )
        self.query_one("#status-cap", Static).update(Text(" ", style=Style(bgcolor=tone)))
        self.query_one("#run-elapsed", Static).update(
            Text(
                f" {format_elapsed(snapshot.elapsed_seconds)} ",
                style=Style(color=palette.paper, bgcolor=palette.raised, bold=True),
            )
        )

        branch = snapshot.branch or "unknown"
        identity = self.query_one("#identity", Static)
        identity.tooltip = Text(branch)
        identity.update(
            Text(
                branch,
                style=Style(color=palette.paper, bgcolor=palette.deck, bold=True),
                overflow="ellipsis",
                no_wrap=True,
            )
        )

        sub_bg = self._sub_bg()
        sep = ("  ·  ", Style(color=palette.rail, bgcolor=sub_bg))
        run = snapshot.abbreviated_run_id or "—"
        parts: list[tuple[str, Style]] = [
            ("run ", Style(color=palette.fog, bgcolor=sub_bg)),
            (run, Style(color=palette.paper, bgcolor=sub_bg)),
        ]
        if snapshot.adopted:
            parts.extend([sep, ("ADOPTED", Style(color=palette.hold, bgcolor=sub_bg, bold=True))])
        elif snapshot.read_only:
            parts.extend([sep, ("VIEW ONLY", Style(color=palette.cold, bgcolor=sub_bg, bold=True))])
        if total > 0:
            parts.extend(
                [
                    sep,
                    ("steps ", Style(color=palette.fog, bgcolor=sub_bg)),
                    (f"{done}/{total}", Style(color=tone, bgcolor=sub_bg, bold=True)),
                ]
            )
        context_label = scope or snapshot.workflow_name or snapshot.workflow_id
        if context_label:
            key_word = "scope " if scope else "workflow "
            parts.extend(
                [
                    sep,
                    (key_word, Style(color=palette.fog, bgcolor=sub_bg)),
                    (context_label, Style(color=palette.paper, bgcolor=sub_bg)),
                ]
            )
        self.query_one("#run-meta", Static).update(Text.assemble(*parts, overflow="ellipsis", no_wrap=True))
        self._render_dynamic_rails()

    def update_style(self) -> None:
        """Show the resolved template swatch and name, marking a fallback non-fatally."""
        style = active_style()
        label = style.display_name or style.name
        sub_bg = self._sub_bg()
        field = self.query_one("#style-field", Static)
        field.set_class(style.is_fallback, "fallback")
        field.tooltip = Text(style.notice if style.is_fallback and style.notice else f"Style: {label}")
        content = Text(no_wrap=True)
        content.append_text(_theme_swatch(sub_bg))
        content.append(" ", Style(bgcolor=sub_bg))
        content.append("STYLE", Style(color=palette.fog, bgcolor=sub_bg))
        content.append(" ", Style(bgcolor=sub_bg))
        if style.is_fallback:
            content.append(f"{label} / FALLBACK", Style(color=palette.hold, bgcolor=sub_bg))
        else:
            content.append(label, Style(color=palette.paper, bgcolor=sub_bg))
        field.update(content)
        self._render_static_chrome()
        self._render_dynamic_rails(force=True)
