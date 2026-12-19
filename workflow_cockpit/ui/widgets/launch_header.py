"""Flight Deck HUD header for the Launch Bay, matching Cockpit's HeaderRail."""

from __future__ import annotations

from rich.style import Style
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Static

from ..palette import palette
from ..theme import active_style
from .header import (
    _blend_hex,
    _crown_bar,
    _delta_icon_rows,
    _glow_strip,
    _hex6,
    _single_line,
    _theme_swatch,
)


class LaunchHeaderRail(Vertical):
    """Four-row Flight Deck HUD for pre-launch standby: crown, Delta icon, status, telemetry."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._tone = _hex6(palette.signal)
        self._fault = False
        self._last_crown_key: tuple[int, str, str, str, str] | None = None
        self._last_rail_key: tuple[int, str, str] | None = None
        self._last_state: tuple[str, bool, str, str, int, int, bool] | None = None

    def compose(self) -> ComposeResult:
        yield Static(id="launch-hud-crown")
        with Horizontal(id="launch-hud-hero"):
            yield Static(id="launch-icon-top")
            yield Static(id="launch-brand")
            yield Static(id="launch-identity")
            yield Static(id="launch-status-glow")
            with Horizontal(id="launch-status-capsule"):
                yield Static(id="launch-status-glyph")
                yield Static(id="run-status")
                yield Static(id="launch-status-cap")
            yield Static(id="launch-chip")
        with Horizontal(id="launch-hud-telemetry"):
            yield Static(id="launch-icon-bot")
            yield Static(id="launch-hud-eyebrow")
            yield Static(id="launch-meta")
            yield Static(id="style-note")
        yield Static(id="launch-hud-rail")

    def on_mount(self) -> None:
        self.update_style()

    def on_resize(self) -> None:
        self._render_rails(force=True)

    def _sub_bg(self) -> str:
        return _blend_hex(palette.deck, palette.ink, 0.45)

    def _rail_width(self) -> int:
        app_width = self.app.size.width if self.is_mounted else 0
        return max(1, self.content_size.width or self.size.width or app_width or 120)

    def _render_static_chrome(self) -> None:
        sub_bg = self._sub_bg()
        deck, paper = _hex6(palette.deck), _hex6(palette.paper)
        signal, rail = _hex6(palette.signal), _hex6(palette.rail)
        self.query_one("#launch-hud-telemetry", Horizontal).styles.background = sub_bg
        self.query_one("#launch-brand", Static).update(
            Text.assemble(
                ("COCKPIT", Style(color=paper, bgcolor=deck, bold=True)),
                ("  ", Style(bgcolor=deck)),
                ("│", Style(color=signal, bgcolor=deck)),
            )
        )
        self.query_one("#launch-hud-eyebrow", Static).update(
            Text.assemble(
                ("LAUNCH BAY", Style(color=signal, bgcolor=sub_bg)),
                ("  ·  ", Style(color=rail, bgcolor=sub_bg)),
            )
        )
        top, bot = _delta_icon_rows(self._tone, deck, sub_bg, fault=self._fault)
        self.query_one("#launch-icon-top", Static).update(top)
        self.query_one("#launch-icon-bot", Static).update(bot)

    def _render_rails(self, *, force: bool = False) -> None:
        width = self._rail_width()
        crown_key = (width, self._tone, palette.signal, palette.rail, palette.deck)
        if force or crown_key != self._last_crown_key:
            self._last_crown_key = crown_key
            self.query_one("#launch-hud-crown", Static).update(_crown_bar(width, self._tone))
        rail_key = (width, palette.rail, palette.ink)
        if force or rail_key != self._last_rail_key:
            self._last_rail_key = rail_key
            self.query_one("#launch-hud-rail", Static).update(
                Text("─" * width, style=Style(color=_hex6(palette.rail), bgcolor=_hex6(palette.ink)), no_wrap=True)
            )

    def update_launch(
        self,
        *,
        branch: str,
        dirty: bool,
        project_root: str,
        engine_label: str = "",
        workflow_count: int = 0,
        adoptable_count: int = 0,
        unavailable: bool = False,
    ) -> None:
        self._last_state = (
            branch,
            dirty,
            project_root,
            engine_label,
            workflow_count,
            adoptable_count,
            unavailable,
        )
        if unavailable:
            self._tone = _hex6(palette.fault)
            self._fault = True
            glyph, word = "!", "UNAVAILABLE"
        elif dirty:
            self._tone = _hex6(palette.hold)
            self._fault = False
            glyph, word = "◆", "STANDBY"
        else:
            self._tone = _hex6(palette.signal)
            self._fault = False
            glyph, word = "◆", "STANDBY"

        ink, paper, deck = _hex6(palette.ink), _hex6(palette.paper), _hex6(palette.deck)
        raised, fog, rail = _hex6(palette.raised), _hex6(palette.fog), _hex6(palette.rail)
        signal, hold = _hex6(palette.signal), _hex6(palette.hold)
        tone = self._tone

        self._render_static_chrome()
        self.query_one("#launch-status-glow", Static).update(_glow_strip(tone))
        self.query_one("#launch-status-glyph", Static).update(
            Text(f" {glyph} ", style=Style(color=ink, bgcolor=tone, bold=True))
        )
        self.query_one("#run-status", Static).update(
            Text(word, style=Style(color=ink, bgcolor=tone, bold=True))
        )
        self.query_one("#launch-status-cap", Static).update(Text(" ", style=Style(bgcolor=tone)))

        noun = "WORKFLOW" if workflow_count == 1 else "WORKFLOWS"
        self.query_one("#launch-chip", Static).update(
            Text(f" {workflow_count} {noun} ", style=Style(color=paper, bgcolor=raised, bold=True))
        )

        clean_branch = _single_line(branch) or "unknown"
        wt_label = "dirty worktree" if dirty else "clean worktree"
        wt_color = hold if dirty else signal
        identity = self.query_one("#launch-identity", Static)
        identity.tooltip = Text(f"{clean_branch} ({wt_label})")
        identity.update(
            Text.assemble(
                (clean_branch, Style(color=paper, bgcolor=deck, bold=True)),
                ("   ", Style(bgcolor=deck)),
                (wt_label, Style(color=wt_color, bgcolor=deck)),
                overflow="ellipsis",
                no_wrap=True,
            )
        )

        sub_bg = self._sub_bg()
        sep = ("  ·  ", Style(color=rail, bgcolor=sub_bg))
        parts: list[tuple[str, Style]] = []
        clean_root = _single_line(project_root)
        if clean_root:
            parts.extend([
                ("project ", Style(color=fog, bgcolor=sub_bg)),
                (clean_root, Style(color=paper, bgcolor=sub_bg)),
            ])
        clean_engine = _single_line(engine_label)
        if clean_engine:
            if parts:
                parts.append(sep)
            parts.extend([
                ("engine ", Style(color=fog, bgcolor=sub_bg)),
                (clean_engine, Style(color=paper, bgcolor=sub_bg)),
            ])
        if adoptable_count > 0:
            if parts:
                parts.append(sep)
            parts.extend([
                ("adoptable ", Style(color=fog, bgcolor=sub_bg)),
                (str(adoptable_count), Style(color=hold, bgcolor=sub_bg, bold=True)),
            ])
        meta_text = Text.assemble(*parts, overflow="ellipsis", no_wrap=True)
        meta = self.query_one("#launch-meta", Static)
        meta.tooltip = Text(meta_text.plain)
        meta.update(meta_text)
        self._render_rails()

    def update_style(self) -> None:
        """Show the active style swatch and name, preserving any fallback notice."""
        style = active_style()
        label = _single_line(style.display_name or style.name) or "cockpit"
        sub_bg = self._sub_bg()
        note = self.query_one("#style-note", Static)
        note.set_class(style.is_fallback, "fallback")
        tooltip_text = style.notice if style.is_fallback and style.notice else f"Style: {label}"
        note.tooltip = Text(_single_line(tooltip_text))

        content = Text(no_wrap=True)
        content.append_text(_theme_swatch(sub_bg))
        content.append(" ", Style(bgcolor=sub_bg))
        content.append("STYLE", Style(color=_hex6(palette.fog), bgcolor=sub_bg))
        content.append(" ", Style(bgcolor=sub_bg))
        if style.is_fallback:
            content.append(label, Style(color=_hex6(palette.paper), bgcolor=sub_bg))
            if style.notice:
                content.append(f" / {_single_line(style.notice)}", Style(color=_hex6(palette.hold), bgcolor=sub_bg))
        else:
            content.append(label, Style(color=_hex6(palette.paper), bgcolor=sub_bg))
        note.update(content)

        self._last_crown_key = None
        self._last_rail_key = None
        if self._last_state is not None:
            branch, dirty, root, eng, wf_count, adoptable, unavailable = self._last_state
            self.update_launch(
                branch=branch,
                dirty=dirty,
                project_root=root,
                engine_label=eng,
                workflow_count=wf_count,
                adoptable_count=adoptable,
                unavailable=unavailable,
            )
        else:
            self._render_static_chrome()
            self._render_rails(force=True)
