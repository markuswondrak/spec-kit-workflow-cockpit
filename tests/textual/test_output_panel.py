import unittest

from rich.style import Style

from tests.support import FakeSession, StyledApp
from workflow_cockpit.services.snapshot import GateSnapshot, GateState
from workflow_cockpit.ui.palette import palette
from workflow_cockpit.ui.screens.cockpit import CockpitScreen
from workflow_cockpit.ui.widgets import TRUNCATION_MARKER, EngineOutput


def paused_gate(**kwargs) -> GateSnapshot:
    defaults = {
        "runtime_step_id": "review",
        "step_id": "review",
        "message": "Review it",
        "options": ("approve", "reject"),
        "state": GateState.BLOCKED,
        "reason": "No live engine process is waiting at this gate; only Abort is available.",
    }
    defaults.update(kwargs)
    return GateSnapshot(**defaults)


class EngineOutputPanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = StyledApp()

    async def test_output_keeps_appending_after_tail_saturates(self):
        session = FakeSession(status="running")
        session.output_lines = ["a", "b"]
        async with self.app.run_test(size=(120, 40)) as pilot:
            self.app.push_screen(CockpitScreen(session))
            await pilot.pause()
            log = self.app.screen.query_one("#engine")
            self.assertEqual(len(log.lines), 2)
            # The bounded tail stays the same length while a new line emits.
            session.output_lines = ["b", "c"]
            session.output_emitted = 3
            self.app.screen._refresh()
            await pilot.pause()
            self.assertEqual(len(log.lines), 3)
            self.assertIn("c", str(log.lines[-1]))

    async def test_output_clears_when_run_leaves_a_gate(self):
        session = FakeSession(status="paused")
        session.output_lines = ["phase one"]
        session.gate = paused_gate(state=GateState.READY, token="t")
        async with self.app.run_test(size=(120, 40)) as pilot:
            self.app.push_screen(CockpitScreen(session))
            await pilot.pause()
            output = self.app.screen.query_one(EngineOutput)
            self.assertEqual(len(output.log().lines), 1)
            session.gate = None
            session.status = "running"
            session.output_lines = ["phase one", "phase two"]
            self.app.screen._refresh()
            await pilot.pause()
            rendered = "\n".join(str(line) for line in output.log().lines)
            self.assertIn("phase two", rendered)
            self.assertNotIn("phase one", rendered)
            self.assertEqual(output.output_text(), "phase two")
            session.output_lines = ["phase one", "phase two", "more"]
            self.app.screen._refresh()
            await pilot.pause()
            self.assertEqual(output.output_text(), "phase two\nmore")

    async def test_output_shows_truncation_marker_after_dropped_lines(self):
        session = FakeSession(status="running")
        session.output_lines = ["kept"]
        session.output_emitted = 5
        async with self.app.run_test(size=(120, 40)) as pilot:
            self.app.push_screen(CockpitScreen(session))
            await pilot.pause()
            rendered = "\n".join(str(line) for line in self.app.screen.query_one("#engine").lines)
            self.assertIn(TRUNCATION_MARKER, rendered)
            self.assertIn("kept", rendered)

    async def test_output_scroll_survives_refresh_when_not_at_tail(self):
        session = FakeSession(status="running")
        session.output_lines = [f"line {index}" for index in range(200)]
        async with self.app.run_test(size=(120, 40)) as pilot:
            self.app.push_screen(CockpitScreen(session))
            await pilot.pause()
            log = self.app.screen.query_one(EngineOutput).log()
            log.scroll_home(animate=False)
            await pilot.pause()
            before = log.scroll_y
            session.output_lines = [*session.output_lines, "appended"]
            self.app.screen._refresh()
            await pilot.pause()
            self.assertEqual(log.scroll_y, before)

    async def test_copy_output_puts_engine_text_on_clipboard(self):
        session = FakeSession(status="running")
        session.output_lines = ["line one", "line two"]
        async with self.app.run_test(size=(120, 40)) as pilot:
            self.app.push_screen(CockpitScreen(session))
            await pilot.pause()
            await pilot.press("y")
            await pilot.pause()
            self.assertEqual(self.app.clipboard, "line one\nline two")
            self.assertIn("copied", str(self.app.screen.query_one("#feedback").render()))

    async def test_copy_output_with_no_retained_lines_is_a_no_op(self):
        session = FakeSession(status="running")
        session.output_lines = []
        self.app._clipboard = "sentinel"
        async with self.app.run_test(size=(120, 40)) as pilot:
            self.app.push_screen(CockpitScreen(session))
            await pilot.pause()
            await pilot.press("y")
            await pilot.pause()
            self.assertEqual(self.app.clipboard, "sentinel")

    async def test_collapsed_output_does_not_horizontally_overflow(self):
        session = FakeSession(status="paused")
        session.gate = paused_gate(state=GateState.READY, token="t")
        session.output_lines = ["a" * 100, "b" * 120]
        async with self.app.run_test(size=(120, 40)) as pilot:
            self.app.push_screen(CockpitScreen(session))
            await pilot.pause()
            log = self.app.screen.query_one(EngineOutput).log()
            self.assertEqual(log.max_scroll_x, 0)
            self.assertLessEqual(log.virtual_size.width, log.scrollable_content_region.width)

    async def test_output_log_highlights_newest_paragraph_with_cap_and_blanks(self):
        accent = Style(bgcolor=palette.deck).bgcolor
        cases = (
            ("blank separation", ["old-1", "old-2", "", "new-1", "new-2"], [False, False, False, True, True]),
            ("five line cap", ["l1", "l2", "l3", "l4", "l5", "l6"], [False, True, True, True, True, True]),
            ("trailing blanks", ["old", "", "new-1", "new-2", "", ""], [False, False, True, True, False, False]),
        )
        for label, lines, expected in cases:
            with self.subTest(case=label):
                app = StyledApp()
                session = FakeSession(status="running")
                session.output_lines = list(lines)
                async with app.run_test(size=(120, 40)) as pilot:
                    app.push_screen(CockpitScreen(session))
                    await pilot.pause()
                    log = app.screen.query_one(EngineOutput).log()
                    highlighted = [
                        any(seg.style is not None and seg.style.bgcolor == accent for seg in log.render_line(y))
                        for y in range(len(lines))
                    ]
                    self.assertEqual(highlighted, expected)


if __name__ == "__main__":
    unittest.main()
