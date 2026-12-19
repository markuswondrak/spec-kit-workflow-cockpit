"""Textual tests for the four-row Flight Deck HUD HeaderRail."""

from __future__ import annotations

import unittest

from rich.cells import cell_len

from tests.support import FakeSession, StyledApp
from workflow_cockpit.services.snapshot import GateSnapshot, GateState
from workflow_cockpit.ui.screens.cockpit import CockpitScreen
from workflow_cockpit.ui.widgets import HeaderRail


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


if __name__ == "__main__":
    unittest.main()
