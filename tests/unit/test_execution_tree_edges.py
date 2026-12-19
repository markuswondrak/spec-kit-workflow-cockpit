"""Edge-case parsing, malformed shapes, recursion bounds, and nested containers."""

import unittest

import yaml

from workflow_cockpit.services import execution_parse as ep
from workflow_cockpit.services import execution_tree as et
from workflow_cockpit.services.execution_tree import Resolution
from workflow_cockpit.services.graph import graph_from_execution_tree
from workflow_cockpit.services.projection import GraphProjector


def _state(
    root_steps: list[dict],
    root_nodes: list[dict],
    *,
    status: str = "paused",
    current_step_id: str | None = None,
    workflow_id: str = "wf",
) -> dict:
    return {
        "run_id": "edge-1",
        "workflow_id": workflow_id,
        "status": status,
        "current_step_id": current_step_id,
        "execution": {
            "version": 2,
            "offset": 0,
            "sequence": {
                "source": yaml.safe_dump(root_steps, sort_keys=False),
                "nodes": root_nodes,
            },
        },
    }


class MalformedTreeSafetyTests(unittest.TestCase):
    def test_malformed_workflow_children_return_unresolved_without_crashing(self):
        child_def = {
            "workflow": {"id": "child", "name": "Child", "version": "1.0.0"},
            "steps": [{"id": "s", "type": "shell"}],
        }
        call = {"id": "call", "type": "workflow", "workflow": "child"}
        good_child = {"nodes": [{"phase": "done", "result": {"status": "completed"}}]}
        for bad_children in (
            "not-a-list",
            ["not-a-mapping"],
            [good_child, good_child],
        ):
            with self.subTest(bad_children=bad_children):
                state = _state(
                    [call],
                    [
                        {
                            "phase": "blocked",
                            "binding": {
                                "workflow": "child",
                                "definition": yaml.safe_dump(child_def, sort_keys=False),
                                "inputs": {},
                            },
                            "children": bad_children,
                        }
                    ],
                    current_step_id="s",
                )
                tree = et.parse(state)
                self.assertFalse(tree.structurally_valid)
                self.assertIs(tree.resolution, Resolution.UNRESOLVED)

    def test_malformed_fanout_and_loop_children_return_unresolved(self):
        fan = {"id": "fan", "type": "fan-out", "items": ["a"]}
        loop = {"id": "loop", "type": "do-while", "condition": "{{ false }}"}
        template = yaml.safe_dump({"id": "item", "type": "shell"}, sort_keys=False)
        for step, extra in ((fan, {"template": template}), (loop, {})):
            for bad_children in ("not-a-list", ["not-a-mapping"]):
                with self.subTest(step_type=step["type"], bad_children=bad_children):
                    state = _state(
                        [step],
                        [{"phase": "children", "children": bad_children, **extra}],
                        current_step_id="item",
                    )
                    tree = et.parse(state)
                    self.assertFalse(tree.structurally_valid)
                    self.assertIs(tree.resolution, Resolution.UNRESOLVED)

    def test_yaml_cache_aliasing_between_mapping_and_steps_is_unresolved(self):
        shared_mapping = "workflow: c\nsteps:\n- id: s\n  type: shell\n"
        steps = [
            {"id": "call", "type": "workflow", "workflow": "c"},
            {"id": "router", "type": "custom-router"},
        ]
        state_map_then_steps = _state(
            steps,
            [
                {
                    "phase": "done",
                    "binding": {"workflow": "c", "definition": shared_mapping, "inputs": {}},
                    "children": [{"nodes": [{"phase": "done"}]}],
                },
                {
                    "phase": "children",
                    "children": [{"source": shared_mapping, "nodes": [{"phase": "ready"}, {"phase": "ready"}]}],
                },
            ],
            status="running",
            current_step_id="s",
        )
        tree = et.parse(state_map_then_steps)
        self.assertFalse(tree.structurally_valid)
        self.assertIs(tree.resolution, Resolution.UNRESOLVED)

        shared_list = "- id: call\n  type: workflow\n  workflow: c\n"
        state_steps_then_map = {
            "workflow_id": "wf",
            "status": "running",
            "current_step_id": "call",
            "execution": {
                "version": 2,
                "offset": 0,
                "sequence": {
                    "source": shared_list,
                    "nodes": [
                        {
                            "phase": "blocked",
                            "binding": {"workflow": "c", "definition": shared_list, "inputs": {}},
                            "children": [{"nodes": [{"phase": "done"}]}],
                        }
                    ],
                },
            },
        }
        tree2 = et.parse(state_steps_then_map)
        self.assertFalse(tree2.structurally_valid)
        self.assertIs(tree2.resolution, Resolution.UNRESOLVED)

    def test_deeply_nested_children_beyond_bound_return_unresolved(self):
        leaf_src = yaml.safe_dump([{"id": "leaf", "type": "shell"}], sort_keys=False)
        wrap_src = yaml.safe_dump([{"id": "r", "type": "if"}], sort_keys=False)
        for depth in (ep.MAX_TREE_DEPTH + 1, 400):
            with self.subTest(depth=depth):
                seq: dict = {"source": leaf_src, "nodes": [{"phase": "ready"}]}
                for _ in range(depth):
                    seq = {"source": wrap_src, "nodes": [{"phase": "children", "children": [seq]}]}
                state = {
                    "workflow_id": "wf",
                    "status": "running",
                    "current_step_id": "leaf",
                    "execution": {"version": 2, "offset": 0, "sequence": seq},
                }
                tree = et.parse(state)
                self.assertFalse(tree.structurally_valid)
                self.assertIs(tree.resolution, Resolution.UNRESOLVED)

    def test_empty_child_sequence_while_paused_is_unresolved(self):
        state = _state(
            [{"id": "router", "type": "custom-router"}],
            [{"phase": "children", "children": [{"source": "[]", "nodes": []}], "outcome": "paused"}],
            status="paused",
            current_step_id="router",
        )
        tree = et.parse(state)
        self.assertTrue(tree.structurally_valid)
        self.assertIs(tree.resolution, Resolution.UNRESOLVED)


class NestedContainerEdgeTests(unittest.TestCase):
    def test_if_inside_second_loop_iteration_matches_engine_identity_and_graph(self):
        inner_step = {"id": "inner-step", "type": "shell", "run": "exit 1"}
        branch = {"id": "branch", "type": "if", "condition": "{{ true }}", "then": [inner_step]}
        loop = {"id": "outer-loop", "type": "do-while", "condition": "{{ true }}", "steps": [branch]}
        after = {"id": "after", "type": "shell", "run": "echo done"}
        iter0 = {
            "source": yaml.safe_dump([branch], sort_keys=False),
            "nodes": [
                {
                    "phase": "done",
                    "result": {"type": "if", "status": "completed", "output": {"condition_result": True}},
                    "children": [
                        {
                            "source": yaml.safe_dump([inner_step], sort_keys=False),
                            "nodes": [{"phase": "done", "result": {"type": "shell", "status": "completed"}}],
                        }
                    ],
                    "outcome": "completed",
                }
            ],
        }
        iter1 = {
            "nodes": [
                {
                    "phase": "children",
                    "result": {"type": "if", "status": "completed", "output": {"condition_result": True}},
                    "children": [
                        {
                            "source": yaml.safe_dump([inner_step], sort_keys=False),
                            "nodes": [
                                {
                                    "phase": "blocked",
                                    "result": {"type": "shell", "status": "failed", "error": "boom"},
                                    "outcome": "failed",
                                    "error": "boom",
                                }
                            ],
                        }
                    ],
                    "outcome": "failed",
                }
            ]
        }
        state = _state(
            [loop, after],
            [{"phase": "children", "children": [iter0, iter1], "outcome": "failed"}, {"phase": "ready"}],
            status="failed",
            current_step_id="inner-step",
        )
        tree = et.parse(state)
        self.assertTrue(tree.structurally_valid)
        self.assertIs(tree.resolution, Resolution.OK)
        self.assertEqual(tree.active.step_id, "inner-step")
        self.assertEqual(tree.active.qualified_id, "inner-step")
        self.assertEqual(tree.active.scope_path, ("outer-loop", 1, "branch"))
        self.assertEqual(tree.active.occurrence_path, (0, 1, 0, 0, 0))

        graph = graph_from_execution_tree(tree)
        self.assertIn(("outer-loop", 1, "branch", "inner-step"), graph.by_key)
        self.assertEqual(graph.by_key[("outer-loop", 1, "branch", "inner-step")].branch, "then")
        projection = GraphProjector().project_tree(graph, tree, {})
        self.assertEqual(projection.by_key[("outer-loop", 1, "branch", "inner-step")].status, "failed")
        self.assertEqual(projection.next_node_id, "after")

    def test_if_inside_fanout_failed_child_resolves_with_bare_qualified_id(self):
        boom = {"id": "boom", "type": "shell", "run": "exit 1"}
        branch = {"id": "branch", "type": "if", "condition": "{{ true }}", "then": [boom]}
        fan = {"id": "fan", "type": "fan-out", "items": ["a", "b"], "step": branch}
        state = _state(
            [fan],
            [
                {
                    "phase": "children",
                    "template": yaml.safe_dump(branch, sort_keys=False),
                    "children": [
                        {
                            "nodes": [
                                {
                                    "phase": "children",
                                    "result": {
                                        "type": "if",
                                        "status": "completed",
                                        "output": {"condition_result": True},
                                    },
                                    "children": [
                                        {
                                            "source": yaml.safe_dump([boom], sort_keys=False),
                                            "nodes": [
                                                {
                                                    "phase": "blocked",
                                                    "result": {"type": "shell", "status": "failed"},
                                                    "outcome": "failed",
                                                }
                                            ],
                                        }
                                    ],
                                    "outcome": "failed",
                                }
                            ]
                        },
                        {"nodes": [{"phase": "ready"}]},
                    ],
                    "outcome": "failed",
                }
            ],
            status="failed",
            current_step_id="boom",
        )
        tree = et.parse(state)
        self.assertTrue(tree.structurally_valid)
        self.assertIs(tree.resolution, Resolution.OK)
        self.assertEqual(tree.active.step_id, "boom")
        self.assertEqual(tree.active.qualified_id, "boom")
        self.assertEqual(tree.active.scope_path, ("fan", 0, "branch"))

    def test_untaken_if_and_switch_without_children_parse_and_project_completed(self):
        steps = [
            {"id": "false-if", "type": "if", "condition": "{{ false }}", "then": [{"id": "n", "type": "shell"}]},
            {"id": "no-match", "type": "switch", "expression": "{{ x }}", "cases": {"a": []}},
            {"id": "after", "type": "shell", "run": "echo ok"},
        ]
        state = _state(
            steps,
            [
                {
                    "phase": "done",
                    "result": {"type": "if", "status": "completed", "output": {"condition_result": False}},
                },
                {
                    "phase": "done",
                    "result": {"type": "switch", "status": "completed", "output": {"matched_case": "__default__"}},
                },
                {"phase": "done", "result": {"type": "shell", "status": "completed"}},
            ],
            status="completed",
            current_step_id="after",
        )
        tree = et.parse(state)
        self.assertTrue(tree.structurally_valid)
        self.assertIsNone(tree.active)
        proj = GraphProjector().project_tree(graph_from_execution_tree(tree), tree, {})
        self.assertEqual(proj.by_key[("false-if",)].status, "completed")
        self.assertEqual(proj.by_key[("no-match",)].status, "completed")
        self.assertEqual(proj.by_key[("after",)].status, "completed")


if __name__ == "__main__":
    unittest.main()
