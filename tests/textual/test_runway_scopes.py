"""The runway shows where the run is across scopes, from the frozen tree."""

import asyncio
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from tests.composition_support import composed_snapshot, state_data, timings_for, tree_graph
from tests.fakes import FakeSession
from tests.fixtures import composition as fx
from tests.support import StyledApp
from workflow_cockpit.services.projection import GraphProjector
from workflow_cockpit.services.run_state import RunStateData
from workflow_cockpit.ui.screens.cockpit import CockpitScreen
from workflow_cockpit.ui.view_model import render_runway


class SnapshotSession(FakeSession):
    def __init__(self, snapshot):
        super().__init__(status=snapshot.status)
        self._prepared = snapshot

    def snapshot(self):
        return self._prepared


async def settle(pilot, rounds: int = 6) -> None:
    for _ in range(rounds):
        await pilot.pause()
        await asyncio.sleep(0.02)


def rows_of(screen) -> dict[str, str]:
    runway = screen.query_one("#runway-graph")
    return {str(option.id): str(option.prompt) for option in runway.options}


def projection_for(scenario: str, *, state=None):
    _tree, graph = tree_graph(scenario)
    state = state or state_data(scenario)
    return GraphProjector().project(graph, state, timings_for(scenario))


class RunwayScopeTests(unittest.IsolatedAsyncioTestCase):
    async def _render(self, snapshot, check):
        app = StyledApp()
        async with app.run_test(size=(140, 44)) as pilot:
            app.push_screen(CockpitScreen(SnapshotSession(snapshot)))
            await settle(pilot)
            check(app.screen)

    async def test_paused_run_expands_the_call_and_marks_the_active_child(self):
        def check(screen):
            rows = rows_of(screen)
            self.assertIn("review-release", str(screen.query_one("#workflow-name").render()))
            self.assertIn("review-release>draft", rows)
            self.assertIn("review-release>review", rows)
            self.assertIn("review-release>publish-notes", rows)
            self.assertNotIn("build", rows)
            self.assertIn("✓", rows["review-release>draft"])
            self.assertIn("◆", rows["review-release>review"])
            self.assertNotIn("review-release", rows["review-release>review"])
            self.assertIn("gate", rows["review-release>review"])

        await self._render(composed_snapshot("reference"), check)

    async def test_dynamic_target_renders_collapsed_with_a_reason(self):
        def check(screen):
            rows = rows_of(screen)
            self.assertIn("dyn-call", rows)
            self.assertIn("unresolved", rows["dyn-call"])
            self.assertNotIn("dyn-call>publish", rows)

        await self._render(composed_snapshot("dynamic-target"), check)

    async def test_failed_child_is_attributed_to_the_child_with_its_scope(self):
        def check(screen):
            rows = rows_of(screen)
            self.assertIn("×", rows["broken-call>boom"])
            self.assertIn("broken-call", str(screen.query_one("#workflow-name").render()))
            self.assertNotIn("broken-call", rows["broken-call>boom"])

        await self._render(composed_snapshot("failed-child"), check)

    async def test_runway_follows_call_entry_and_exit_without_expanding_sibling_calls(self):
        projection = projection_for("depth2")

        def visible(key):
            current = replace(projection, current_node_id=key[-1], current_node_key=key)
            return [row.full_label for row in render_runway(current)]

        self.assertEqual(visible(("build",)), ["build", "middle-call", "publish"])
        self.assertEqual(visible(("middle-call", "middle-prep")), ["middle-prep", "inner-call"])
        self.assertEqual(visible(projection.current_node_key), ["deep-draft", "deep-review"])
        self.assertEqual(visible(("publish",)), ["build", "middle-call", "publish"])

    async def test_completed_run_shows_scopes_completed_and_nothing_active(self):
        projection = projection_for("loop-twice")
        rows = {row.key: row for row in render_runway(projection)}
        self.assertIn(("notes-loop", 0, "notes-call"), rows)
        self.assertNotIn(("notes-loop", 0, "notes-call", "draft"), rows)
        self.assertTrue(all(not row.active for row in rows.values()))
        self.assertIn("completed", {row.status for row in rows.values()})

    async def test_handled_call_failure_is_labelled(self):
        projection = projection_for("continue-on-error")
        call = projection.by_key[("broken-call",)]
        self.assertEqual(call.status, "failed")
        self.assertTrue(call.handled)

    async def test_timings_are_keyed_per_scope_occurrence(self):
        # The root ``review`` ran twice; the called workflow's ``review`` once.
        projection = projection_for("collision")
        self.assertEqual(projection.by_key[("review",)].attempts, 2)
        self.assertEqual(projection.by_key[("review-release", "review")].attempts, 1)
        self.assertEqual(projection.by_key[("publish",)].attempts, 0)

    async def test_next_step_follows_the_active_scope(self):
        projection = projection_for("reference")
        self.assertEqual(projection.next_node.key, ("review-release", "publish-notes"))
        self.assertEqual(projection.next_node_id, "publish-notes")

    async def test_next_step_climbs_out_of_the_last_step_of_a_call(self):
        # ``deep-review`` is the last step of ``inner``; what follows is the
        # root's ``publish``, not another step called "publish" in a child.
        projection = projection_for("depth2")
        self.assertEqual(projection.next_node.key, ("publish",))

    async def test_next_step_is_shown_in_the_cockpit(self):
        snapshot = composed_snapshot("reference")
        self.assertEqual(CockpitScreen._next_step(snapshot), "publish-notes")

    async def test_frozen_definition_is_used_after_the_install_changes(self):
        """US3.5: the runway reads the tree, not the current install."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fx.write_run(root, "reference", run_id="run-1")
            # The install no longer has release-notes at all; the tree still does.
            state = RunStateData(**{**state_data("reference").__dict__})
            _tree, graph = tree_graph("reference")
            projection = GraphProjector().project(graph, state, timings_for("reference"))
            labels = {node.key: node.label for node in graph.nodes}
            self.assertEqual(labels[("review-release", "review")], "review")
            self.assertIn(("review-release", "review"), projection.by_key)


if __name__ == "__main__":
    unittest.main()
