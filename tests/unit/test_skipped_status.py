"""Skipped leaf steps in execution tree v2 project and render as ``skipped``."""

import unittest

import yaml

from workflow_cockpit.services import execution_tree as et
from workflow_cockpit.services.graph import graph_from_execution_tree
from workflow_cockpit.services.projection import GraphProjector, tree_node_status
from workflow_cockpit.services.snapshot import Outcome, OutcomeKind, RunSnapshot
from workflow_cockpit.ui.screens.summary import outcome_summary
from workflow_cockpit.ui.view_model import STEP_MARKERS, render_runway


class SkippedStatusTests(unittest.TestCase):
    def _state_with_skipped_slot(self) -> dict:
        steps = [
            {"id": "before", "type": "shell", "run": "echo before"},
            {"id": "optional-slot", "type": "slot"},
            {"id": "after", "type": "shell", "run": "echo after"},
        ]
        return {
            "workflow_id": "slot-wf",
            "status": "completed",
            "current_step_id": "after",
            "execution": {
                "version": 2,
                "offset": 0,
                "sequence": {
                    "source": yaml.safe_dump(steps, sort_keys=False),
                    "nodes": [
                        {"phase": "done", "result": {"type": "shell", "status": "completed"}},
                        {"phase": "done", "result": {"type": "slot", "status": "skipped"}},
                        {"phase": "done", "result": {"type": "shell", "status": "completed"}},
                    ],
                },
            },
        }

    def test_tree_node_status_preserves_skipped(self):
        tree = et.parse(self._state_with_skipped_slot())
        by_id = {step.step_id: step for step in tree.root.steps}
        self.assertEqual(tree_node_status(by_id["before"]), "completed")
        self.assertEqual(tree_node_status(by_id["optional-slot"]), "skipped")
        self.assertEqual(tree_node_status(by_id["after"]), "completed")

    def test_projection_runway_and_summary_render_skipped(self):
        tree = et.parse(self._state_with_skipped_slot())
        graph = graph_from_execution_tree(tree)
        proj = GraphProjector().project_tree(graph, tree, {})
        self.assertEqual(proj.by_key[("optional-slot",)].status, "skipped")

        rows = {row.id: row for row in render_runway(proj)}
        self.assertEqual(STEP_MARKERS["skipped"], "-")
        self.assertEqual(rows["optional-slot"].status, "skipped")
        self.assertIn("-", rows["optional-slot"].text)

        snapshot = RunSnapshot(
            run_id="cockpit-slot",
            status="completed",
            engine_status="completed",
            outcome=Outcome(kind=OutcomeKind.SUCCESS, step_id="after", engine_status="completed"),
            graph_projection=proj,
        )
        _heading, content = outcome_summary(snapshot, "Press Enter to close.")
        self.assertIn("2 completed   1 skipped", content.plain)

    def test_skipped_slot_inside_completed_if_and_blocked_aborted_status(self):
        inner = [
            {"id": "s1", "type": "shell"},
            {"id": "s2", "type": "slot", "name": "Optional"},
        ]
        branch = {"id": "branch", "type": "if", "condition": "{{ true }}", "then": inner}
        aborted = {"id": "stopped", "type": "gate"}
        pending = {"id": "later", "type": "shell"}
        state = {
            "workflow_id": "wf",
            "status": "aborted",
            "current_step_id": "stopped",
            "execution": {
                "version": 2,
                "offset": 0,
                "sequence": {
                    "source": yaml.safe_dump([branch, aborted, pending], sort_keys=False),
                    "nodes": [
                        {
                            "phase": "done",
                            "result": {"type": "if", "status": "completed", "output": {"condition_result": True}},
                            "children": [
                                {
                                    "source": yaml.safe_dump(inner, sort_keys=False),
                                    "nodes": [
                                        {"phase": "done", "result": {"type": "shell", "status": "completed"}},
                                        {"phase": "done", "result": {"type": "slot", "status": "skipped"}},
                                    ],
                                }
                            ],
                        },
                        {"phase": "blocked", "result": {"type": "gate", "status": "aborted"}, "outcome": "aborted"},
                        {"phase": "ready"},
                    ],
                },
            },
        }
        tree = et.parse(state)
        graph = graph_from_execution_tree(tree)
        proj = GraphProjector().project_tree(graph, tree, {})
        self.assertEqual(proj.by_key[("branch", "s1")].status, "completed")
        self.assertEqual(proj.by_key[("branch", "s2")].status, "skipped")
        self.assertEqual(proj.by_key[("stopped",)].status, "aborted")
        self.assertEqual(proj.by_key[("later",)].status, "pending")


if __name__ == "__main__":
    unittest.main()
