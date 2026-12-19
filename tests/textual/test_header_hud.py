"""Textual tests for the four-row Flight Deck HUD HeaderRail."""

from __future__ import annotations

import unittest

from rich.cells import cell_len
from rich.text import Text
from textual.app import App, ComposeResult
from textual.color import Color

from tests.composition_support import composed_snapshot
from tests.support import STYLES, FakeSession, StyledApp
from tests.textual.test_runway_scopes import SnapshotSession
from workflow_cockpit.services.snapshot import GateSnapshot, GateState, RunSnapshot
from workflow_cockpit.styling.loader import TemplateRepository
from workflow_cockpit.styling.resolver import ResolvedStyle
from workflow_cockpit.styling.tokens import NEUTRAL_TOKENS, StylingTemplate, default_template
from workflow_cockpit.ui.palette import palette
from workflow_cockpit.ui.screens.cockpit import CockpitScreen
from workflow_cockpit.ui.theme import install_style
from workflow_cockpit.ui.widgets import HeaderRail


class _HeaderOnlyApp(App):
    CSS_PATH = str(STYLES)

    def __init__(self, resolved: ResolvedStyle) -> None:
        super().__init__()
        install_style(self, resolved)

    def compose(self) -> ComposeResult:
        yield HeaderRail(id="header")


class HeaderHudTests(unittest.IsolatedAsyncioTestCase):
    async def test_hud_rows_delta_icon_and_progress_rail_render(self):
        app = StyledApp()
        session = FakeSession(status="paused")
        session.current_step_id = "review"
        async with app.run_test(size=(120, 40)) as pilot:
            app.push_screen(CockpitScreen(session))
            await pilot.pause()
            header = app.screen.query_one(HeaderRail)
            self.assertEqual(header.region.height, 4)
            self.assertEqual(cell_len(str(header.query_one("#hud-icon-top").render())), 7)
            self.assertEqual(cell_len(str(header.query_one("#hud-icon-bot").render())), 7)
            self.assertEqual(cell_len(str(header.query_one("#hud-crown").render())), 120)
            progress = str(header.query_one("#hud-progress").render())
            self.assertEqual(cell_len(progress), 120)
            self.assertIn("━", progress)
            self.assertIn("─", progress)
            self.assertEqual(str(header.query_one("#run-status").render()), "PAUSED")
            self.assertIn("00:12", str(header.query_one("#run-elapsed").render()))
            meta = str(header.query_one("#run-meta").render())
            self.assertIn("ef123456", meta)
            self.assertIn("steps 1/3", meta)

    async def test_outcome_hides_status_capsule_unless_stale_and_keeps_elapsed(self):
        app = StyledApp()
        session = FakeSession(status="success")
        async with app.run_test(size=(120, 40)) as pilot:
            app.push_screen(CockpitScreen(session))
            await pilot.pause()
            header = app.screen.query_one(HeaderRail)
            self.assertTrue(header.has_class("status-hidden"))
            self.assertFalse(header.query_one("#run-status").display)
            self.assertTrue(header.query_one("#run-elapsed").display)
            progress = str(header.query_one("#hud-progress").render())
            self.assertEqual(progress, "━" * 120)

            session.stale = True
            app.screen._refresh()
            await pilot.pause()
            self.assertFalse(header.has_class("status-hidden"))
            self.assertTrue(header.query_one("#run-status").display)
            self.assertIn("STALE", str(header.query_one("#run-status").render()))

    async def test_adopted_and_view_only_markers_render_in_telemetry(self):
        for adopted, read_only, expected in (
            (True, False, "ADOPTED"),
            (False, True, "VIEW ONLY"),
        ):
            with self.subTest(expected=expected):
                app = StyledApp()
                session = FakeSession(status="running")
                session.adopted_run = "cockpit-demo" if adopted else None
                session.read_only = read_only
                async with app.run_test(size=(120, 40)) as pilot:
                    app.push_screen(CockpitScreen(session))
                    await pilot.pause()
                    meta = str(app.screen.query_one("#run-meta").render())
                    self.assertIn(expected, meta)

    async def test_compact_viewport_hides_chrome_and_keeps_core_identity_visible(self):
        app = StyledApp()
        session = FakeSession(status="paused")
        session.gate = GateSnapshot(
            runtime_step_id="review",
            step_id="review",
            message="Review it",
            options=("approve", "reject"),
            state=GateState.READY,
            token="tok",
        )
        async with app.run_test(size=(88, 36)) as pilot:
            app.push_screen(CockpitScreen(session))
            await pilot.pause()
            header = app.screen.query_one(HeaderRail)
            self.assertEqual(header.region.height, 4)
            self.assertFalse(header.query_one("#brand").display)
            self.assertFalse(header.query_one("#hud-eyebrow").display)
            self.assertFalse(header.query_one("#status-glow").display)
            self.assertTrue(header.query_one("#hud-icon-top").display)
            self.assertTrue(header.query_one("#identity").display)
            self.assertEqual(str(header.query_one("#run-status").render()), "AWAITING DECISION")
            self.assertEqual(cell_len(str(header.query_one("#hud-crown").render())), 88)
            self.assertEqual(cell_len(str(header.query_one("#hud-progress").render())), 88)

    async def test_animation_none_uses_static_status_marker(self):
        app = StyledApp()
        app.animation_level = "none"
        session = FakeSession(status="running")
        async with app.run_test(size=(120, 40)) as pilot:
            app.push_screen(CockpitScreen(session))
            await pilot.pause()
            header = app.screen.query_one(HeaderRail)
            self.assertFalse(header._is_animating())
            self.assertEqual(str(header.query_one("#status-pulse").render()).strip(), "●")

    async def test_resize_reflows_crown_and_progress_rails(self):
        app = StyledApp()
        session = FakeSession(status="running")
        async with app.run_test(size=(120, 40)) as pilot:
            app.push_screen(CockpitScreen(session))
            await pilot.pause()
            header = app.screen.query_one(HeaderRail)
            self.assertEqual(cell_len(str(header.query_one("#hud-crown").render())), 120)
            await pilot.resize_terminal(144, 46)
            await pilot.pause()
            self.assertEqual(cell_len(str(header.query_one("#hud-crown").render())), 144)
            self.assertEqual(cell_len(str(header.query_one("#hud-progress").render())), 144)

    async def test_aborting_to_aborted_clears_progress_pulse_highlight(self):
        app = StyledApp()
        session = FakeSession(status="aborting")
        session.current_step_id = "review"
        async with app.run_test(size=(120, 40)) as pilot:
            app.push_screen(CockpitScreen(session))
            await pilot.pause()
            header = app.screen.query_one(HeaderRail)
            self.assertTrue(header._is_animating())
            self.assertTrue(header._anim_timer._active.is_set())
            header._animate_tick()
            aborting_progress = header.query_one("#hud-progress").render()
            aborting_styles = {str(span.style) for span in aborting_progress.spans}
            self.assertGreater(len(aborting_styles), 2)

            session.status = "aborted"
            app.screen._refresh()
            await pilot.pause()
            self.assertFalse(header._is_animating())
            self.assertFalse(header._anim_timer._active.is_set())
            aborted_progress = header.query_one("#hud-progress").render()
            aborted_styles = {str(span.style) for span in aborted_progress.spans}
            self.assertEqual(len(aborted_styles), 2)
            self.assertEqual(str(header.query_one("#status-pulse").render()).strip(), "/")

    async def test_animation_pauses_under_resize_guard_and_hidden_status(self):
        app = StyledApp()
        session = SnapshotSession(
            RunSnapshot(
                run_id="cockpit-ef123456",
                workflow_id="demo",
                workflow_name="Demo Workflow",
                status="running",
                branch="main",
                elapsed_seconds=12,
            )
        )
        async with app.run_test(size=(120, 40)) as pilot:
            app.push_screen(CockpitScreen(session))
            await pilot.pause()
            header = app.screen.query_one(HeaderRail)
            header.update_snapshot(session.snapshot(), done=1, total=3)
            self.assertTrue(header._is_animating())
            self.assertEqual(str(header.query_one("#status-pulse").render()).strip(), "●●●")

            await pilot.resize_terminal(80, 30)
            await pilot.pause()
            self.assertFalse(header._is_animating())
            header._animate_tick()
            self.assertFalse(header._anim_timer._active.is_set())

            await pilot.resize_terminal(120, 40)
            await pilot.pause()
            self.assertTrue(header._is_animating())
            self.assertTrue(header._anim_timer._active.is_set())
            self.assertEqual(cell_len(str(header.query_one("#hud-crown").render())), 120)

            header.update_snapshot(session.snapshot(), done=1, total=3)
            header._animate_tick()
            pulsing_progress = header.query_one("#hud-progress").render()
            self.assertGreater(len({str(span.style) for span in pulsing_progress.spans}), 2)

            header.set_status_visible(False)
            self.assertFalse(header._is_animating())
            self.assertFalse(header._anim_timer._active.is_set())
            hidden_progress = header.query_one("#hud-progress").render()
            self.assertEqual(len({str(span.style) for span in hidden_progress.spans}), 2)

    async def test_multiline_and_markup_fields_stay_single_line_literal_with_tooltips(self):
        for size in ((88, 36), (120, 40)):
            with self.subTest(size=size):
                snap = RunSnapshot(
                    run_id="cockpit-12345678",
                    workflow_id="wf-id",
                    workflow_name="Line1\nLine2\x1b[31m [bold]wf[/bold] " + "w" * 80,
                    status="running",
                    branch="feat/line1\nline2/[red]branch[/red]-" + "b" * 80,
                    elapsed_seconds=3661,
                    adopted=True,
                )
                app = StyledApp()
                async with app.run_test(size=size) as pilot:
                    app.push_screen(CockpitScreen(SnapshotSession(snap)))
                    await pilot.pause()
                    header = app.screen.query_one(HeaderRail)
                    self.assertEqual(header.region.height, 4)
                    identity = header.query_one("#identity")
                    meta = header.query_one("#run-meta")
                    self.assertEqual(identity.region.height, 1)
                    self.assertEqual(meta.region.height, 1)
                    identity_text = str(identity.render())
                    meta_text = str(meta.render())
                    self.assertNotIn("\n", identity_text)
                    self.assertNotIn("\n", meta_text)
                    self.assertIn("line2/[red]branch[/red]", identity_text)
                    self.assertIn("Line2", meta_text)
                    self.assertIn("[bold]wf[/bold]", meta_text)
                    self.assertIsInstance(identity.tooltip, Text)
                    self.assertIsInstance(meta.tooltip, Text)
                    self.assertIn("line2/[red]branch[/red]", identity.tooltip.plain)
                    self.assertIn("[bold]wf[/bold]", meta.tooltip.plain)

    async def test_nested_scope_renders_scope_label_in_telemetry(self):
        app = StyledApp()
        session = SnapshotSession(composed_snapshot("collision"))
        async with app.run_test(size=(120, 40)) as pilot:
            app.push_screen(CockpitScreen(session))
            await pilot.pause()
            meta = app.screen.query_one("#run-meta")
            rendered = str(meta.render())
            self.assertIn("scope review-release", rendered)
            self.assertNotIn("workflow ", rendered)
            self.assertIsInstance(meta.tooltip, Text)
            self.assertIn("scope review-release", meta.tooltip.plain)

    async def test_alpha_hex_template_colors_render_without_rich_parse_error(self):
        alpha_tokens = {role: f"{hex_col}cc" for role, hex_col in NEUTRAL_TOKENS.items()}
        template = StylingTemplate(name="alpha-custom", label="Alpha Custom", tokens=alpha_tokens)
        resolved = ResolvedStyle(template=template, source="override", requested="alpha-custom")
        app = _HeaderOnlyApp(resolved)
        try:
            async with app.run_test(size=(120, 40)) as pilot:
                await pilot.pause()
                header = app.query_one(HeaderRail)
                header.update_snapshot(
                    RunSnapshot(
                        run_id="cockpit-ef123456",
                        workflow_id="demo",
                        workflow_name="Demo Workflow",
                        status="running",
                        branch="main",
                        elapsed_seconds=12,
                    ),
                    done=1,
                    total=3,
                )
                header._animate_tick()
                await pilot.pause()
                self.assertEqual(header.region.height, 4)
                self.assertEqual(cell_len(str(header.query_one("#hud-crown").render())), 120)
                self.assertEqual(cell_len(str(header.query_one("#hud-progress").render())), 120)
                self.assertIn("Alpha Custom", str(header.query_one("#style-field").render()))
        finally:
            install_style(app, ResolvedStyle(template=default_template(), source="default"))

    async def test_update_style_refreshes_snapshot_rendered_widgets(self):
        app = StyledApp()
        session = FakeSession(status="running")
        claude = TemplateRepository.load().resolve("claude")
        assert claude is not None
        try:
            async with app.run_test(size=(120, 40)) as pilot:
                app.push_screen(CockpitScreen(session))
                await pilot.pause()
                header = app.screen.query_one(HeaderRail)
                install_style(app, ResolvedStyle(template=claude, source="override", requested="claude"))
                header.update_style()
                await pilot.pause()
                status_render = header.query_one("#run-status").render()
                expected_bg = Color.parse(claude.tokens["cold"])
                self.assertTrue(
                    any(span.style.background == expected_bg for span in status_render.spans if span.style)
                )
                self.assertIn("Claude", str(header.query_one("#style-field").render()))
        finally:
            install_style(app, ResolvedStyle(template=default_template(), source="default"))

    async def test_unknown_status_and_missing_projection_render_cleanly(self):
        app = StyledApp()
        session = SnapshotSession(
            RunSnapshot(run_id="", status="mystery_state", graph_projection=None, branch=None)
        )
        session.definition = None
        async with app.run_test(size=(120, 40)) as pilot:
            app.push_screen(CockpitScreen(session))
            await pilot.pause()
            header = app.screen.query_one(HeaderRail)
            self.assertEqual(header.region.height, 4)
            self.assertEqual(str(header.query_one("#run-status").render()), "MYSTERY_STATE")
            self.assertEqual(str(header.query_one("#identity").render()), "unknown")
            meta = str(header.query_one("#run-meta").render())
            self.assertEqual(meta, "run —")
            self.assertEqual(str(header.query_one("#hud-progress").render()), "─" * 120)

    async def test_failed_status_uses_fault_marker_and_icon_core(self):
        app = StyledApp()
        session = FakeSession(status="failed")
        async with app.run_test(size=(120, 40)) as pilot:
            app.push_screen(CockpitScreen(session))
            await pilot.pause()
            header = app.screen.query_one(HeaderRail)
            self.assertEqual(str(header.query_one("#status-pulse").render()).strip(), "×")
            bot_icon = header.query_one("#hud-icon-bot").render()
            fault_color = Color.parse(palette.fault)
            span_colors = {
                span.style.foreground for span in bot_icon.spans if span.style and span.style.foreground
            }
            self.assertIn(fault_color, span_colors)


if __name__ == "__main__":
    unittest.main()
