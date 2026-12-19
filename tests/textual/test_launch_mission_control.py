"""Textual tests for the Tactical Mission Control Launch Screen and LaunchHeaderRail."""

from __future__ import annotations

import unittest
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from textual.app import App

from tests.support import STYLES, FakeSession, StyledApp
from workflow_cockpit.services.definition import InputSpec, StepSpec, WorkflowDefinition
from workflow_cockpit.services.run_catalog import RunDescriptor
from workflow_cockpit.styling import TemplateRepository, resolve_style
from workflow_cockpit.ui.screens.launch import LaunchScreen
from workflow_cockpit.ui.theme import install_style
from workflow_cockpit.ui.widgets import LaunchHeaderRail


@dataclass
class _Entry:
    id: str
    name: str
    version: str = "1.0.0"
    description: str = ""
    source: str = ""
    enabled: bool = True
    raw: dict | None = None


def _two_workflow_session() -> FakeSession:
    session = FakeSession()
    wf_a = WorkflowDefinition(
        id="alpha",
        name="Alpha Pipeline",
        version="2.1.0",
        description="Runs planning, a review gate, and delivery.",
        inputs=(
            InputSpec(name="spec", type="string", required=True, prompt="Feature spec"),
            InputSpec(name="gate_verdict", type="string"),
        ),
        steps=(
            StepSpec(id="plan", label="plan", type="command"),
            StepSpec(
                id="plan-gate",
                label="plan-gate",
                type="gate",
                gate=True,
                options=("approve", "reject"),
                verdict_input="gate_verdict",
            ),
            StepSpec(id="ship", label="ship", type="command"),
        ),
    )
    wf_b = WorkflowDefinition(
        id="beta",
        name="Beta Quick Fix",
        version="0.9.0",
        description="Single shell diagnostic step.",
        inputs=(),
        steps=(StepSpec(id="check", label="check", type="shell"),),
    )
    defs = {"alpha": wf_a, "beta": wf_b}
    session.list_workflows = lambda: (
        _Entry(id="alpha", name=wf_a.name, version=wf_a.version, description=wf_a.description),
        _Entry(id="beta", name=wf_b.name, version=wf_b.version, description=wf_b.description),
    )
    session.select = lambda wf_id: defs[wf_id]
    return session


class LaunchMissionControlTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = StyledApp()

    async def test_launch_header_is_four_row_flight_deck_hud(self):
        session = _two_workflow_session()
        report = SimpleNamespace(compatibility=SimpleNamespace(raw="specify 1.4.2"))
        async with self.app.run_test(size=(138, 40)) as pilot:
            screen = LaunchScreen(session, report)
            self.app.push_screen(screen)
            await pilot.pause()
            header = screen.query_one("#launch-header", LaunchHeaderRail)
            self.assertEqual(header.region.height, 4)
            self.assertIn("STANDBY", str(screen.query_one("#run-status").render()))
            self.assertIn("2 WORKFLOWS", str(screen.query_one("#launch-chip").render()))
            self.assertIn("main", str(screen.query_one("#launch-identity").render()))
            self.assertIn("specify 1.4.2", str(screen.query_one("#launch-meta").render()))
            self.assertIn("Cockpit", str(screen.query_one("#style-note").render()))

    async def test_briefing_updates_live_when_navigating_workflows(self):
        session = _two_workflow_session()
        async with self.app.run_test(size=(138, 40)) as pilot:
            screen = LaunchScreen(session)
            self.app.push_screen(screen)
            await pilot.pause()

            self.assertIn("Alpha Pipeline", str(screen.query_one("#briefing-name").render()))
            self.assertIn("approve / reject", str(screen.query_one("#briefing-runway").render()))
            inputs_text = str(screen.query_one("#briefing-inputs").render())
            self.assertIn("spec*", inputs_text)
            self.assertNotIn("gate_verdict", inputs_text)

            await pilot.press("j")
            await pilot.pause()

            self.assertIn("Beta Quick Fix", str(screen.query_one("#briefing-name").render()))
            self.assertIn("Single shell diagnostic step.", str(screen.query_one("#briefing-description").render()))
            self.assertIn("check", str(screen.query_one("#briefing-runway").render()))
            self.assertIn("No launch inputs required", str(screen.query_one("#briefing-inputs").render()))

    async def test_escape_returns_from_configuration_to_briefing(self):
        session = _two_workflow_session()
        async with self.app.run_test(size=(138, 40)) as pilot:
            screen = LaunchScreen(session)
            self.app.push_screen(screen)
            await pilot.pause()

            await pilot.press("enter")
            await pilot.pause()
            self.assertFalse(screen.query_one("#launch-briefing").display)
            self.assertTrue(screen.query_one("#launch-detail").display)

            await pilot.press("escape")
            await pilot.pause()
            self.assertTrue(screen.query_one("#launch-briefing").display)
            self.assertFalse(screen.query_one("#launch-detail").display)

    async def test_dirty_worktree_and_adoptable_runs_reflect_in_hud_and_preflight(self):
        session = FakeSession(dirty=True)
        session.existing_runs = (
            RunDescriptor(
                run_id="cockpit-7a3e91c4f012",
                workflow_id="demo",
                workflow_name="Demo Workflow",
                status="paused",
                current_step_id="review",
                usable=True,
                is_default=True,
            ),
        )
        async with self.app.run_test(size=(138, 40)) as pilot:
            screen = LaunchScreen(session)
            self.app.push_screen(screen)
            await pilot.pause(0.1)
            self.assertIn("dirty worktree", str(screen.query_one("#launch-identity").render()))
            self.assertIn("adoptable 1", str(screen.query_one("#launch-meta").render()))
            preflight = str(screen.query_one("#briefing-preflight").render())
            self.assertIn("dirty", preflight)
            self.assertIn("1 adoptable run", preflight)

    async def test_header_sanitizes_control_characters(self):
        session = FakeSession()
        session.git.branch_value = "feat/one\nline\x1b[31m"
        session.project_root = Path("/tmp/proj\tname")
        async with self.app.run_test(size=(138, 40)) as pilot:
            screen = LaunchScreen(session)
            self.app.push_screen(screen)
            await pilot.pause()
            ident = str(screen.query_one("#launch-identity").render())
            meta = str(screen.query_one("#launch-meta").render())
            self.assertNotIn("\n", ident)
            self.assertNotIn("\x1b", ident)
            self.assertNotIn("\t", meta)

    async def test_compact_viewport_keeps_header_stable_and_hides_non_essential_chrome(self):
        session = _two_workflow_session()
        async with self.app.run_test(size=(96, 36)) as pilot:
            screen = LaunchScreen(session)
            self.app.push_screen(screen)
            await pilot.pause()
            self.assertTrue(screen.has_class("compact"))
            self.assertEqual(screen.query_one("#launch-header").region.height, 4)
            self.assertFalse(screen.query_one("#launch-brand").display)
            self.assertTrue(screen.query_one("#run-status").display)

    async def test_all_builtin_styles_mount_cleanly(self):
        for template in TemplateRepository.load().templates:
            with self.subTest(style=template.name):
                resolved = resolve_style(override=template.name)

                class _App(App):
                    CSS_PATH = str(STYLES)

                    def __init__(self, r) -> None:
                        super().__init__()
                        install_style(self, r)

                app = _App(resolved)
                async with app.run_test(size=(128, 40)) as pilot:
                    app.push_screen(LaunchScreen(FakeSession()))
                    await pilot.pause()
                    self.assertIn(resolved.display_name, str(app.screen.query_one("#style-note").render()))


if __name__ == "__main__":
    unittest.main()
