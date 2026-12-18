import unittest
from dataclasses import replace

from tests.support import FakeSession, StyledApp
from workflow_cockpit.services.run_state import RunStateData
from workflow_cockpit.session.lifecycle import STREAM_DETAIL_LABEL, classify_outcome
from workflow_cockpit.ui.screens.cockpit import CockpitScreen
from workflow_cockpit.ui.widgets import EngineOutput


def failure_session(
    *,
    status="failed",
    result=None,
    stream=("stream-only diagnostic",),
    error="persisted run diagnostic",
):
    state = RunStateData(
        status=status,
        current_step_id="finish",
        step_results={"finish": result} if result is not None else {},
        error=error,
    )
    outcome = classify_outcome(
        contract_error=None,
        abort_requested=False,
        reaped=True,
        state=state,
        stream_tail=stream,
    )
    session = FakeSession(status="success" if status == "completed" else status)
    session.output_lines = list(stream)
    original_snapshot = session.snapshot
    session.snapshot = lambda: replace(original_snapshot(), status=status, outcome=outcome)
    return session


class FailureSummaryScreenTests(unittest.IsolatedAsyncioTestCase):
    async def test_closed_drawer_shows_newest_excerpt_but_retains_full_output(self):
        stream = ("older diagnostic omitted from summary",) + tuple(
            f"recent diagnostic {index}" for index in range(20)
        )
        session = failure_session(result={"type": "command", "output": {}}, stream=stream)
        app = StyledApp()
        async with app.run_test(size=(120, 40)) as pilot:
            app.push_screen(CockpitScreen(session))
            await pilot.pause()
            screen = app.screen
            overview = str(screen.query_one("#overview-content").render())
            output = screen.query_one(EngineOutput)
            self.assertFalse(output.has_class("expanded"))
            self.assertIn(f"{STREAM_DETAIL_LABEL}\n", overview)
            self.assertIn("recent diagnostic 19", overview)
            self.assertNotIn("older diagnostic omitted from summary", overview)
            body = overview.split(f"{STREAM_DETAIL_LABEL}\n", 1)[1]
            self.assertTrue(body.startswith(("…", "...")), body)
            retained = output.output_text()
            self.assertEqual(retained, "\n".join(stream))
            await pilot.press("l")
            await pilot.pause()
            self.assertTrue(output.has_class("expanded"))
            self.assertEqual(output.output_text(), retained)
            self.assertIn("older diagnostic omitted from summary", output.output_text())

    async def test_stream_markup_is_rendered_literally(self):
        literal = "[bold red]literal[/bold red] <tag>"
        session = failure_session(result={"type": "command", "output": {}}, stream=(literal,))
        app = StyledApp()
        async with app.run_test(size=(120, 40)) as pilot:
            app.push_screen(CockpitScreen(session))
            await pilot.pause()
            overview = str(app.screen.query_one("#overview-content").render())
            self.assertIn(f"{STREAM_DETAIL_LABEL}\n{literal}", overview)

    async def test_excerpt_is_literal_and_keeps_newest_suffix(self):
        suffix = "FINAL DIAGNOSTIC [bold red]literal[/bold red] <tag>"
        stream = ("old prefix " + "x" * 2100 + suffix,)
        session = failure_session(result={"type": "integration", "output": {}}, stream=stream)
        app = StyledApp()
        async with app.run_test(size=(120, 40)) as pilot:
            app.push_screen(CockpitScreen(session))
            await pilot.pause()
            overview = str(app.screen.query_one("#overview-content").render())
            self.assertIn(f"{STREAM_DETAIL_LABEL}\n", overview)
            self.assertIn(suffix, overview)
            self.assertNotIn("old prefix", overview)
            body = overview.split(f"{STREAM_DETAIL_LABEL}\n", 1)[1].split("\n\n", 1)[0]
            self.assertTrue(body.startswith(("…", "...")), body[:80])
            self.assertLessEqual(len(body), 2000)
            self.assertEqual(app.screen.query_one(EngineOutput).output_text(), stream[0])

    async def test_captured_stderr_then_stdout_precede_live_stream(self):
        for output, expected, excluded in (
            (
                {"stderr": "captured stderr diagnostic", "stdout": "captured stdout diagnostic"},
                "captured stderr diagnostic",
                "captured stdout diagnostic",
            ),
            (
                {"stderr": " \n ", "stdout": "captured stdout diagnostic"},
                "captured stdout diagnostic",
                "captured stderr diagnostic",
            ),
        ):
            with self.subTest(output=output):
                session = failure_session(result={"type": "command", "output": output})
                app = StyledApp()
                async with app.run_test(size=(120, 40)) as pilot:
                    app.push_screen(CockpitScreen(session))
                    await pilot.pause()
                    overview = str(app.screen.query_one("#overview-content").render())
                    self.assertIn(expected, overview)
                    self.assertNotIn(excluded, overview)
                    self.assertNotIn("stream-only diagnostic", overview)
                    self.assertNotIn(STREAM_DETAIL_LABEL, overview)

    async def test_excluded_outcomes_and_step_types_use_persisted_detail(self):
        cases = (
            ("failed", {"type": "shell", "output": {}}),
            ("failed", {"type": "unknown", "output": {}}),
            ("failed", {"output": {}}),
            ("failed", None),
            ("aborted", {"type": "command", "output": {}}),
            ("completed", {"type": "command", "output": {}}),
        )
        for status, result in cases:
            with self.subTest(status=status, result=result):
                session = failure_session(status=status, result=result)
                app = StyledApp()
                async with app.run_test(size=(120, 40)) as pilot:
                    app.push_screen(CockpitScreen(session))
                    await pilot.pause()
                    overview = str(app.screen.query_one("#overview-content").render())
                    self.assertNotIn(STREAM_DETAIL_LABEL, overview)
                    self.assertNotIn("stream-only diagnostic", overview)
                    if status != "completed":
                        self.assertIn("persisted run diagnostic", overview)

    async def test_invisible_stream_falls_back_without_stream_label(self):
        for invisible in ("\u200b", "\u200d", "\ufeff"):
            with self.subTest(invisible=invisible):
                session = failure_session(
                    result={"type": "command", "output": {}},
                    stream=(invisible,),
                )
                app = StyledApp()
                async with app.run_test(size=(120, 40)) as pilot:
                    app.push_screen(CockpitScreen(session))
                    await pilot.pause()
                    overview = str(app.screen.query_one("#overview-content").render())
                    self.assertIn("persisted run diagnostic", overview)
                    self.assertNotIn(STREAM_DETAIL_LABEL, overview)


if __name__ == "__main__":
    unittest.main()
