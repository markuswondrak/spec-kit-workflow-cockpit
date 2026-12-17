import unittest
from dataclasses import replace
from unittest.mock import patch

from textual.command import CommandPalette

from tests.composition_support import composed_snapshot
from tests.support import FakeSession, StyledApp
from tests.textual.test_review_display import ready_gate
from tests.textual.test_runway_scopes import SnapshotSession
from workflow_cockpit.ui.screens.cockpit import CockpitScreen
from workflow_cockpit.ui.screens.confirm import ConfirmScreen
from workflow_cockpit.ui.screens.inspector import StepInspector


class RunApp(StyledApp):
    # Match CockpitApp: only the run screen supplies a command palette.
    ENABLE_COMMAND_PALETTE = False


class FocusTests(unittest.IsolatedAsyncioTestCase):
    async def test_zoom_reflows_existing_output_and_yields_to_gate_and_outcome(self):
        app = RunApp()
        session = FakeSession()
        session.output_lines = ["a" * 100]
        async with app.run_test(size=(120, 40)) as pilot:
            screen = CockpitScreen(session)
            app.push_screen(screen)
            await pilot.pause()
            log = screen.query_one("#engine")
            self.assertEqual(len(log.lines), 2)
            await pilot.press("z")
            await pilot.pause()
            self.assertFalse(screen.query_one("#runway").display)
            self.assertEqual(len(log.lines), 1)
            await pilot.press("z")
            await pilot.pause()
            self.assertEqual(len(log.lines), 2)
            await pilot.press("z")
            session.status = "paused"
            session.gate = ready_gate()
            screen._refresh()
            await pilot.pause()
            self.assertTrue(screen.query_one("#runway").display)
            self.assertTrue(screen.query_one("#decide-bar").display)
            await pilot.press("z", "z")
            self.assertTrue(screen.query_one("#decide-bar").display)
            await pilot.press("z")
            session.gate = None
            session.status = "failed"
            screen._refresh()
            await pilot.pause()
            self.assertIn("RUN FAILED", str(screen.query_one("#view-label").render()))
            self.assertTrue(screen.query_one("#overview").display)

    async def test_output_age_is_not_reset_by_polling_or_zoom(self):
        app = RunApp()
        session = FakeSession()
        session.output_lines = []
        async with app.run_test(size=(120, 40)) as pilot:
            screen = CockpitScreen(session)
            app.push_screen(screen)
            await pilot.pause()
            age = screen.query_one("#activity")
            self.assertIn("Waiting", str(age.render()))
            with patch("workflow_cockpit.ui.widgets.monotonic", return_value=10) as clock:
                session.output_lines = ["old", "", "[red]literal[/red]"]
                screen._refresh()
                await pilot.pause()
                clock.return_value = 14
                await pilot.press("z", "y")
                await pilot.pause()
                self.assertIn("4s ago", str(age.render()))
                self.assertEqual(app.clipboard, "\n".join(session.output_lines))
                session.output_lines.append("new")
                screen._refresh()
                await pilot.pause()
                self.assertIn("0s ago", str(age.render()))

    async def test_inspector_opens_on_scoped_step_and_can_fold_without_changing_runway(self):
        app = RunApp()
        session = SnapshotSession(composed_snapshot("collision"))
        async with app.run_test(size=(88, 36)) as pilot:
            screen = CockpitScreen(session)
            app.push_screen(screen)
            await pilot.pause()
            await pilot.press("i")
            await pilot.pause()
            self.assertIsInstance(app.screen, StepInspector)
            detail = app.screen.query_one("#step-details")
            self.assertIn("review-release > review", str(detail.render()))
            await pilot.press("up", "up", "space")
            self.assertFalse(app.screen.query_one("#steps").cursor_node.is_expanded)
            await pilot.press("up")
            self.assertIn("Attempts 2", str(detail.render()))
            await pilot.press("escape")
            self.assertIs(app.screen, screen)
            self.assertTrue(screen.query_one("#decide-bar").display)
            self.assertEqual(session.decisions, [])

    async def test_palette_choice_requires_confirmation_and_cannot_transfer_to_a_new_gate(self):
        app = RunApp()
        session = FakeSession(status="paused")
        session.gate = ready_gate()
        async with app.run_test(size=(120, 40)) as pilot:
            screen = CockpitScreen(session)
            app.push_screen(screen)
            await pilot.pause()
            await pilot.press("ctrl+p")
            self.assertIsInstance(app.screen, CommandPalette)
            await pilot.press(*"approve")
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            self.assertIsInstance(app.screen, ConfirmScreen)
            self.assertEqual(session.decisions, [])
            await pilot.press("escape", "ctrl+p", *"approve")
            await pilot.pause()
            session.gate = replace(session.gate, token="new-gate")
            screen._refresh()
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            self.assertIs(app.screen, screen)
            self.assertEqual(session.decisions, [])
