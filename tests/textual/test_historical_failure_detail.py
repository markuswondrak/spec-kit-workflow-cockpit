"""Rendered persisted outcomes without a live-stream failure excerpt."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from tests.resume_support import write_launch_copy
from tests.support import (
    FakeGit,
    FakeReviewService,
    FakeSession,
    FakeSupervisor,
    StyledApp,
    compatibility_result,
    write_run,
)
from workflow_cockpit.services.run_state import RunStateData
from workflow_cockpit.session.cockpit_session import CockpitSession
from workflow_cockpit.session.dependencies import CockpitEnvironment, CockpitServices, EngineRuntime
from workflow_cockpit.session.lifecycle import STREAM_DETAIL_LABEL, classify_outcome
from workflow_cockpit.ui.screens.cockpit import CockpitScreen

LIVE_ONLY = "LIVE-ONLY-DIAGNOSTIC"


class HistoricalFailureDetailTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def make_session(self):
        environment = CockpitEnvironment(self.root, compatibility_result())
        services = replace(
            CockpitServices.for_environment(environment),
            git=FakeGit(),
            review_source=FakeReviewService(),
        )
        supervisor = FakeSupervisor()
        supervisor.output_lines = [LIVE_ONLY]
        supervisor.output_emitted = 1
        engine = replace(EngineRuntime.for_environment(environment), supervisor=supervisor)
        return CockpitSession(environment, services=services, engine=engine)

    async def test_fresh_inspection_renders_persisted_fallbacks_without_claiming_run(self):
        cases = (
            ("step error", "PERSISTED-STEP-ERROR", "PERSISTED-RUN-ERROR"),
            ("run error", None, "PERSISTED-RUN-ERROR"),
            ("generic status", None, None),
        )
        for name, step_error, run_error in cases:
            with self.subTest(source=name):
                run_id = f"cockpit-{name.replace(' ', '-')}"
                run_dir = write_run(
                    self.root,
                    run_id,
                    status="failed",
                    current_step_id="prepare",
                    error=run_error,
                    step_results={
                        "prepare": {
                            "type": "command",
                            "status": "failed",
                            "output": {"stderr": " ", "stdout": ""},
                            "error": step_error,
                        }
                    },
                )
                write_launch_copy(self.root, run_id)
                state_before = (run_dir / "state.json").read_bytes()
                session = self.make_session()
                inspected = session.inspect(run_id)
                self.assertTrue(inspected.read_only)
                self.assertFalse(inspected.adopted)
                self.assertIsNone(session.engine.supervisor.run_id)
                self.assertFalse((run_dir / ".cockpit-owner.json").exists())

                app = StyledApp()
                async with app.run_test(size=(120, 40)) as pilot:
                    app.push_screen(CockpitScreen(session))
                    await pilot.pause()
                    screen = app.screen
                    heading = str(screen.query_one("#view-label").render())
                    rendered = str(screen.query_one("#overview-content").render())
                    self.assertIn("RUN FAILED", heading)
                    self.assertIn(step_error or run_error or "Engine status: failed", rendered)
                    if step_error:
                        self.assertNotIn(run_error, rendered)
                    self.assertNotIn(STREAM_DETAIL_LABEL, rendered)
                    self.assertNotIn(LIVE_ONLY, rendered)
                    self.assertFalse(screen._output_expanded)
                    self.assertNotIn("resume", str(screen.query_one("#command-rail").render()).lower())
                self.assertEqual((run_dir / "state.json").read_bytes(), state_before)
                self.assertFalse((run_dir / ".cockpit-owner.json").exists())
                self.assertFalse((self.root / ".specify/workflows/runs/current_run").exists())

    async def test_completed_and_aborted_outcomes_never_render_live_tail(self):
        for status, expected_heading, expected_detail in (
            ("completed", "RUN COMPLETE", ""),
            ("aborted", "RUN FAILED", "PERSISTED-ABORT-ERROR"),
        ):
            with self.subTest(status=status):
                session = FakeSession(status="running")
                session.output_lines = [LIVE_ONLY]
                state = RunStateData(
                    status=status,
                    current_step_id="prepare",
                    step_results={
                        "prepare": {
                            "type": "command",
                            "status": status,
                            "output": {"stderr": "", "stdout": "  "},
                        }
                    },
                    error=expected_detail,
                )
                outcome = classify_outcome(
                    contract_error=None,
                    abort_requested=False,
                    reaped=True,
                    state=state,
                    stream_tail=session.output_lines,
                )
                original_snapshot = session.snapshot

                def terminal_snapshot(base=original_snapshot, result=outcome, engine_status=status):
                    return replace(
                        base(),
                        status=result.kind.value,
                        engine_status=engine_status,
                        outcome=result,
                    )

                session.snapshot = terminal_snapshot
                app = StyledApp()
                async with app.run_test(size=(120, 40)) as pilot:
                    app.push_screen(CockpitScreen(session))
                    await pilot.pause()
                    heading = str(app.screen.query_one("#view-label").render())
                    rendered = str(app.screen.query_one("#overview-content").render())
                    self.assertIn(expected_heading, heading)
                    if expected_detail:
                        self.assertIn(expected_detail, rendered)
                    self.assertNotIn(STREAM_DETAIL_LABEL, rendered)
                    self.assertNotIn(LIVE_ONLY, rendered)
                    self.assertFalse(app.screen._output_expanded)


if __name__ == "__main__":
    unittest.main()
