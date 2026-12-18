import unittest
from dataclasses import replace
from unittest.mock import patch

from rich.cells import cell_len
from textual.command import CommandPalette

from tests.composition_support import composed_snapshot
from tests.support import FakeSession, StyledApp
from tests.textual.test_review_display import ready_gate
from tests.textual.test_runway_scopes import SnapshotSession
from workflow_cockpit.services.review import FeatureFile, ReviewSnapshot
from workflow_cockpit.services.snapshot import GateState
from workflow_cockpit.ui.screens.cockpit import CockpitScreen
from workflow_cockpit.ui.screens.confirm import ConfirmScreen
from workflow_cockpit.ui.screens.inspector import StepInspector
from workflow_cockpit.ui.view_model import current_key
from workflow_cockpit.ui.widgets import CommandRail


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

    async def test_inspector_populates_details_when_first_step_is_active(self):
        app = RunApp()
        session = FakeSession(status="running")
        session.current_step_id = "prepare"
        async with app.run_test(size=(120, 40)) as pilot:
            app.push_screen(CockpitScreen(session))
            await pilot.pause()
            await pilot.press("i")
            await pilot.pause()
            self.assertIsInstance(app.screen, StepInspector)
            detail = str(app.screen.query_one("#step-details").render())
            self.assertIn("prepare", detail)
            self.assertIn("running", detail)

    async def test_inspector_populates_details_when_run_is_completed(self):
        app = RunApp()
        session = FakeSession(status="success")
        session.current_step_id = None
        snapshot = session.snapshot()
        self.assertEqual(current_key(snapshot.graph_projection), ())
        async with app.run_test(size=(120, 40)) as pilot:
            app.push_screen(CockpitScreen(SnapshotSession(snapshot)))
            await pilot.pause()
            await pilot.press("i")
            await pilot.pause()
            self.assertIsInstance(app.screen, StepInspector)
            detail = str(app.screen.query_one("#step-details").render())
            self.assertIn("prepare", detail)
            self.assertIn("completed", detail)

    async def test_escape_blurs_review_filter_before_leaving_gate_or_changes(self):
        app = RunApp()
        session = FakeSession(status="paused")
        session.gate = ready_gate()
        session.review = ReviewSnapshot(
            feature_dir="specs/demo",
            files=(FeatureFile(path="a.txt"), FeatureFile(path="b.txt")),
        )
        async with app.run_test(size=(120, 40)) as pilot:
            screen = CockpitScreen(session)
            app.push_screen(screen)
            await pilot.pause()
            # Gate mode: Escape blurs #review-filter without collapsing output; second Escape collapses.
            await pilot.press("l", "slash")
            await pilot.pause()
            self.assertEqual(screen.focused.id, "review-filter")
            self.assertTrue(screen.query_one("#output").has_class("expanded"))
            await pilot.press("escape")
            await pilot.pause()
            self.assertIsNone(screen.focused)
            self.assertEqual(screen._focus_mode, "gate")
            self.assertTrue(screen.query_one("#output").has_class("expanded"))
            await pilot.press("escape")
            await pilot.pause()
            self.assertFalse(screen.query_one("#output").has_class("expanded"))
            # Changes mode: first Escape blurs #review-filter while staying in Feature Files.
            await pilot.press("c", "slash", "b")
            await pilot.pause()
            self.assertEqual(screen._focus_mode, "changes")
            self.assertEqual(screen.focused.id, "review-filter")
            await pilot.press("escape")
            await pilot.pause()
            self.assertIsNone(screen.focused)
            self.assertEqual(screen._focus_mode, "changes")
            self.assertEqual(screen.query_one("#review-filter").value, "b")
            # Second Escape leaves changes mode back to default gate mode.
            await pilot.press("escape")
            await pilot.pause()
            self.assertEqual(screen._focus_mode, "gate")
            # Unfocused 'e' returns to default mode directly.
            await pilot.press("c", "e")
            await pilot.pause()
            self.assertEqual(screen._focus_mode, "gate")

    async def test_header_shows_awaiting_decision_for_faulted_interactive_gates(self):
        for state, expected in (
            (GateState.UNVERIFIED, "AWAITING DECISION"),
            (GateState.BLOCKED, "AWAITING DECISION"),
            (GateState.SUBMITTED, "RUNNING"),
        ):
            with self.subTest(state=state):
                app = RunApp()
                session = FakeSession(status="running")
                session.gate = replace(ready_gate(), state=state, token=None)
                async with app.run_test(size=(120, 40)) as pilot:
                    app.push_screen(CockpitScreen(session))
                    await pilot.pause()
                    rendered = str(app.screen.query_one("#run-status").render())
                    self.assertEqual(rendered, expected)

    async def test_third_output_toggle_at_gate_clears_held_mode_for_palette(self):
        app = RunApp()
        session = FakeSession(status="paused")
        session.gate = ready_gate()
        async with app.run_test(size=(120, 40)) as pilot:
            screen = CockpitScreen(session)
            app.push_screen(screen)
            await pilot.pause()
            await pilot.press("l", "l", "l")
            await pilot.pause()
            self.assertEqual(screen._focus_mode, "gate")
            self.assertIsNone(screen._held_mode)
            self.assertFalse(screen._output_expanded)
            seen = []
            with patch.object(app, "search_commands", side_effect=lambda cmds, **_: seen.extend(cmds)):
                screen.action_commands()
            self.assertNotIn("Return to run", [label for label, _, _ in seen])

    async def test_palette_choice_refuses_after_run_becomes_terminal(self):
        app = RunApp()
        session = FakeSession(status="paused")
        session.gate = ready_gate()
        async with app.run_test(size=(120, 40)) as pilot:
            screen = CockpitScreen(session)
            app.push_screen(screen)
            await pilot.pause()
            await pilot.press("ctrl+p", *"approve")
            await pilot.pause()
            session.status = "success"
            screen._refresh()
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            self.assertIs(app.screen, screen)
            self.assertEqual(session.decisions, [])

    async def test_command_rail_prunes_optional_shortcuts_on_resize_and_feedback(self):
        app = RunApp()
        session = FakeSession(status="running")
        async with app.run_test(size=(140, 40)) as pilot:
            screen = CockpitScreen(session)
            app.push_screen(screen)
            await pilot.pause()
            rail = screen.query_one(CommandRail)
            wide_text = str(rail.query_one("#commands").render())
            self.assertIn("Help", wide_text)
            self.assertIn("Steps", wide_text)
            self.assertIn("Abort run", wide_text)

            await pilot.resize_terminal(88, 36)
            await pilot.pause()
            narrow_text = str(rail.query_one("#commands").render())
            self.assertLessEqual(cell_len(narrow_text), rail.content_size.width)
            self.assertNotIn("Help", narrow_text)
            self.assertIn("Commands", narrow_text)
            self.assertIn("Abort run", narrow_text)

            feedback = "Engine output copied"
            rail.set_feedback(feedback)
            await pilot.pause()
            with_feedback = str(rail.query_one("#commands").render())
            self.assertIn(feedback, str(rail.query_one("#feedback").render()))
            self.assertLessEqual(
                cell_len(with_feedback) + cell_len(feedback) + 2,
                rail.content_size.width,
            )
            self.assertNotIn("Steps", with_feedback)
            self.assertIn("Abort run", with_feedback)

            rail.set_feedback("")
            await pilot.resize_terminal(140, 40)
            await pilot.pause()
            restored = str(rail.query_one("#commands").render())
            self.assertIn("Steps", restored)
            self.assertIn("Help", restored)
