"""The execution walk reproduces the engine's own active node and scope paths.

The recorded ``status --json`` of every scenario is the engine's oracle: it
names the active node (``gate.step_id``) and the scope path the engine computed
from the same tree. These tests assert Cockpit's reading equals it, so the
re-implemented walk cannot drift silently without a live engine.
"""

import unittest

import yaml

from tests.fixtures import composition as fx
from workflow_cockpit.services import execution_tree as et
from workflow_cockpit.services import execution_walk as ew
from workflow_cockpit.services.graph import graph_from_execution_tree
from workflow_cockpit.services.projection import GraphProjector


class OracleParityTests(unittest.TestCase):
    def test_active_node_matches_the_engine_for_every_scenario(self):
        for scenario in fx.SCENARIOS:
            with self.subTest(scenario=scenario):
                tree = et.parse(fx.load_state(scenario))
                oracle = fx.load_status(scenario)
                node = tree.active
                if oracle["status"] in ("paused", "failed", "aborted"):
                    self.assertIsNotNone(node)
                    self.assertEqual(node.qualified_id, oracle["current_step_id"])
                    self.assertIs(tree.resolution.value, "ok")
                else:
                    # A settled run has no unfinished node; that is unresolved by
                    # contract, and no gate is projected for it.
                    self.assertIsNone(node)

    def test_gate_scope_path_matches_the_engine(self):
        for scenario in fx.SCENARIOS:
            oracle = fx.load_status(scenario)
            gate = oracle.get("gate") or {}
            if not gate.get("step_id"):
                continue
            with self.subTest(scenario=scenario):
                tree = et.parse(fx.load_state(scenario))
                node = tree.active
                self.assertIsNotNone(node)
                self.assertEqual(node.step_id, gate["step_id"])
                self.assertEqual(
                    fx.normalized_scope_path(node.scope_path),
                    fx.normalized_scope_path(gate.get("scope_path")),
                )

    def test_workflow_scopes_match_the_engine(self):
        for scenario in fx.SCENARIOS:
            oracle = fx.load_status(scenario)
            scopes = oracle.get("workflow_scopes") or []
            if not scopes:
                continue
            with self.subTest(scenario=scenario):
                tree = et.parse(fx.load_state(scenario))
                calls = [node for node in ew.iter_steps(tree) if node.is_call and node.is_bound]
                engine_paths = {fx.normalized_scope_path(entry["scope_path"]) for entry in scopes}
                cockpit_paths = {
                    fx.normalized_scope_path(node.scope_path) for node in calls
                }
                self.assertTrue(engine_paths.issubset(cockpit_paths), cockpit_paths)


class ActiveNodeTests(unittest.TestCase):
    def test_enclosing_calls_are_reported_for_every_depth(self):
        expected = {
            "reference": ("review-release",),
            "collision": ("review-release",),
            "depth2": ("middle-call", "inner-call"),
            "loop-paused": ("notes-call",),
            "fanout": ("notes",),
            "failed-child": ("broken-call",),
        }
        for scenario, calls in expected.items():
            with self.subTest(scenario=scenario):
                node = et.parse(fx.load_state(scenario)).active
                self.assertEqual(node.enclosing_calls, calls)

    def test_enclosing_calls_are_the_call_ancestors(self):
        tree = et.parse(fx.load_state("depth2"))
        node = tree.active
        self.assertEqual(node.step_id, "deep-review")
        self.assertEqual(node.workflow_id, "inner")

    def test_collision_prefers_the_child_gate(self):
        tree = et.parse(fx.load_state("collision"))
        node = tree.active
        self.assertEqual(node.step_id, "review")
        self.assertEqual(node.qualified_id, "review")
        self.assertEqual(node.scope_path, ("review-release",))
        # The root step of the same id is a different node with its own path.
        root = ew.find_node(tree, (), "review")
        self.assertIsNotNone(root)
        self.assertEqual(root.phase, "done")
        self.assertIsNotNone(root.result)

    def test_qualified_ids_follow_the_engine_forms(self):
        loop = et.parse(fx.load_state("loop-twice"))
        calls = [node for node in ew.iter_steps(loop) if node.is_call and node.is_bound]
        self.assertEqual(
            [node.qualified_id for node in calls],
            ["notes-call", "notes-loop:notes-call:1"],
        )
        fan = et.parse(fx.load_state("fanout"))
        notes = [node for node in ew.iter_steps(fan) if node.is_call]
        self.assertEqual([node.qualified_id for node in notes], ["fan:notes:0", "fan:notes:1"])

    def test_occurrence_paths_match_the_log_execution_paths(self):
        for scenario in ("reference", "depth2", "loop-twice", "fanout"):
            with self.subTest(scenario=scenario):
                tree = et.parse(fx.load_state(scenario))
                index = ew.step_index(tree)
                for event in fx.load_log(scenario):
                    path = event.get("execution_path")
                    if not path:
                        continue
                    key = (
                        event.get("workflow_id", ""),
                        tuple(path),
                        event.get("step_id", ""),
                    )
                    matches = [node for node in index.values() if ew.timing_key(node) == key]
                    self.assertEqual(len(matches), 1, key)

    def test_root_scope_events_key_on_the_qualified_id(self):
        tree = et.parse(fx.load_state("loop-twice"))
        index = ew.step_index(tree)
        iteration_two = index[("notes-loop", 1, "notes-call")]
        self.assertEqual(ew.timing_key(iteration_two), ("", (), "notes-loop:notes-call:1"))
        child_gate = index[("notes-loop", 1, "notes-call", "review")]
        self.assertEqual(
            ew.timing_key(child_gate),
            ("release-notes", (0, 1, 0, "workflow", 1), "review"),
        )

    def test_done_subtree_is_skipped_whole(self):
        tree = et.parse(fx.load_state("continue-on-error"))
        # boom stays ``blocked`` under a call node the engine already completed.
        boom = ew.find_node(tree, ("broken-call",), "boom")
        self.assertEqual(boom.phase, "blocked")
        self.assertIsNone(tree.active)

    def test_display_scope_path_joins_names(self):
        node = et.parse(fx.load_state("reference")).active
        self.assertEqual(ew.display_scope_path(node.display_scope_path), "review-release > review")


class ConditionalWalkAndGraphTests(unittest.TestCase):
    @staticmethod
    def _paused_gate(message: str = "Approve?") -> dict:
        return {
            "phase": "blocked",
            "result": {
                "type": "gate",
                "status": "paused",
                "output": {"message": message, "options": ["approve", "reject"], "choice": None},
            },
            "outcome": "paused",
        }

    def test_nested_if_walk_ancestors_branch_labels_and_next_node(self):
        gate = {"id": "route-gate", "type": "gate", "message": "Route?", "options": ["a", "b"]}
        inner = {"id": "check-confidence", "type": "if", "condition": "{{ true }}", "then": [gate]}
        outer = {"id": "auto-route", "type": "if", "condition": "{{ true }}", "then": [inner]}
        finish = {"id": "finish", "type": "shell", "run": "echo done"}
        state = {
            "workflow_id": "extended-flow",
            "status": "paused",
            "current_step_id": "route-gate",
            "execution": {
                "version": 2,
                "offset": 0,
                "sequence": {
                    "source": yaml.safe_dump([outer, finish], sort_keys=False),
                    "nodes": [
                        {
                            "phase": "children",
                            "result": {"type": "if", "status": "completed", "output": {"condition_result": True}},
                            "children": [
                                {
                                    "source": yaml.safe_dump([inner], sort_keys=False),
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
                                                    "source": yaml.safe_dump([gate], sort_keys=False),
                                                    "nodes": [self._paused_gate("Route?")],
                                                }
                                            ],
                                            "outcome": "paused",
                                        }
                                    ],
                                }
                            ],
                            "outcome": "paused",
                        },
                        {"phase": "pending"},
                    ],
                },
            },
        }
        tree = et.parse(state)
        active = tree.active
        self.assertEqual(active.scope_path, ("auto-route", "check-confidence"))
        self.assertEqual(active.enclosing_calls, ())
        gate_node = ew.find_node(tree, active.scope_path, active.step_id)
        self.assertEqual(
            [parent.step_id for parent in ew.ancestors(tree, gate_node)],
            ["auto-route", "check-confidence"],
        )
        self.assertEqual(ew.timing_key(gate_node), ("", (), "route-gate"))

        graph = graph_from_execution_tree(tree)
        self.assertEqual(graph.by_key[("auto-route", "check-confidence")].branch, "then")
        self.assertEqual(graph.by_key[("auto-route", "check-confidence", "route-gate")].branch, "then")

        projection = GraphProjector().project_tree(graph, tree, {})
        self.assertEqual(projection.next_node_id, "finish")

    def test_graph_branch_labels_for_if_else_and_switch(self):
        gate = {"id": "g", "type": "gate", "message": "Ok?", "options": ["yes", "no"]}
        cases = [
            (
                {"id": "c", "type": "if", "condition": "{{ false }}", "else": [gate]},
                {"type": "if", "status": "completed", "output": {"condition_result": False}},
                "else",
            ),
            (
                {"id": "c", "type": "switch", "expression": "{{ x }}", "cases": {"fast": [gate]}},
                {"type": "switch", "status": "completed", "output": {"matched_case": "fast"}},
                "fast",
            ),
            (
                {"id": "c", "type": "switch", "expression": "{{ x }}", "default": [gate]},
                {"type": "switch", "status": "completed", "output": {"matched_case": "__default__"}},
                "default",
            ),
        ]
        for step_cfg, result, expected_branch in cases:
            with self.subTest(expected_branch=expected_branch):
                state = {
                    "workflow_id": "wf",
                    "status": "paused",
                    "current_step_id": "g",
                    "execution": {
                        "version": 2,
                        "offset": 0,
                        "sequence": {
                            "source": yaml.safe_dump([step_cfg], sort_keys=False),
                            "nodes": [
                                {
                                    "phase": "children",
                                    "result": result,
                                    "children": [
                                        {
                                            "source": yaml.safe_dump([gate], sort_keys=False),
                                            "nodes": [self._paused_gate("Ok?")],
                                        }
                                    ],
                                    "outcome": "paused",
                                }
                            ],
                        },
                    },
                }
                graph = graph_from_execution_tree(et.parse(state))
                self.assertEqual(graph.by_key[("c", "g")].branch, expected_branch)

    def test_workflow_call_inside_if_reports_enclosing_call_and_timing_key(self):
        child_def = {
            "workflow": {"id": "child-wf", "name": "Child", "version": "1.0.0"},
            "steps": [
                {"id": "child-step", "type": "shell", "run": "echo hi"},
                {
                    "id": "child-gate",
                    "type": "gate",
                    "message": "Approve?",
                    "options": ["approve", "reject"],
                    "verdict_input": "approval",
                },
            ],
        }
        call_step = {
            "id": "call-child",
            "type": "workflow",
            "workflow": "child-wf",
            "input": {"approval": "{{ inputs.approval }}"},
        }
        if_step = {"id": "check-if", "type": "if", "condition": "{{ true }}", "then": [call_step]}
        state = {
            "workflow_id": "parent-wf",
            "status": "paused",
            "current_step_id": "child-gate",
            "execution": {
                "version": 2,
                "offset": 0,
                "sequence": {
                    "source": yaml.safe_dump([if_step], sort_keys=False),
                    "nodes": [
                        {
                            "phase": "children",
                            "result": {"type": "if", "status": "completed", "output": {"condition_result": True}},
                            "children": [
                                {
                                    "source": yaml.safe_dump([call_step], sort_keys=False),
                                    "nodes": [
                                        {
                                            "phase": "blocked",
                                            "binding": {
                                                "workflow": "child-wf",
                                                "definition": yaml.safe_dump(child_def, sort_keys=False),
                                                "inputs": {"approval": ""},
                                            },
                                            "children": [
                                                {
                                                    "nodes": [
                                                        {"phase": "done", "result": {"status": "completed"}},
                                                        self._paused_gate("Approve?"),
                                                    ]
                                                }
                                            ],
                                            "result": {"type": "workflow", "status": "paused"},
                                            "outcome": "paused",
                                        }
                                    ],
                                }
                            ],
                            "outcome": "paused",
                        }
                    ],
                },
            },
        }
        tree = et.parse(state)
        active = tree.active
        self.assertEqual(active.enclosing_calls, ("call-child",))
        gate_node = ew.find_node(tree, active.scope_path, active.step_id)
        self.assertEqual([c.step_id for c in ew.enclosing_calls(tree, gate_node)], ["call-child"])
        self.assertEqual(
            ew.timing_key(gate_node),
            ("child-wf", (0, 0, 0, "workflow", 1), "child-gate"),
        )

    def test_custom_next_steps_gate_projects_without_synthetic_branch(self):
        gate = {
            "id": "dyn-gate",
            "name": "Dynamic Gate",
            "type": "gate",
            "message": "Proceed?",
            "options": ["approve", "reject"],
            "verdict_input": "choice",
        }
        custom = {"id": "router", "type": "custom-router"}
        finish = {"id": "finish", "type": "shell", "run": "echo done"}
        state = {
            "workflow_id": "wf",
            "status": "paused",
            "current_step_id": "dyn-gate",
            "execution": {
                "version": 2,
                "offset": 0,
                "sequence": {
                    "source": yaml.safe_dump([custom, finish], sort_keys=False),
                    "nodes": [
                        {
                            "phase": "children",
                            "children": [
                                {
                                    "source": yaml.safe_dump([gate], sort_keys=False),
                                    "nodes": [self._paused_gate("Proceed?")],
                                }
                            ],
                            "outcome": "paused",
                        },
                        {"phase": "pending"},
                    ],
                },
            },
        }
        tree = et.parse(state)
        active = tree.active
        self.assertEqual(active.step_id, "dyn-gate")
        self.assertEqual(active.qualified_id, "dyn-gate")
        self.assertEqual(active.scope_path, ("router",))
        self.assertEqual(active.enclosing_calls, ())

        graph = graph_from_execution_tree(tree)
        self.assertIsNone(graph.by_key[("router", "dyn-gate")].branch)
        self.assertEqual(graph.by_key[("router", "dyn-gate")].depth, 1)
        projection = GraphProjector().project_tree(graph, tree, {})
        self.assertEqual(projection.next_node_id, "finish")

    def test_custom_next_steps_wrapping_workflow_call_reports_enclosing_call_and_timing(self):
        child_def = {
            "workflow": {"id": "child-wf", "name": "Child", "version": "1.0.0"},
            "steps": [
                {
                    "id": "child-gate",
                    "type": "gate",
                    "message": "Approve?",
                    "options": ["approve", "reject"],
                    "verdict_input": "approval",
                }
            ],
        }
        call_step = {
            "id": "call-child",
            "type": "workflow",
            "workflow": "child-wf",
            "input": {"approval": "{{ inputs.root_approval }}"},
        }
        custom = {"id": "router", "type": "custom-router"}
        state = {
            "workflow_id": "parent-wf",
            "status": "paused",
            "current_step_id": "child-gate",
            "execution": {
                "version": 2,
                "offset": 0,
                "sequence": {
                    "source": yaml.safe_dump([custom], sort_keys=False),
                    "nodes": [
                        {
                            "phase": "children",
                            "children": [
                                {
                                    "source": yaml.safe_dump([call_step], sort_keys=False),
                                    "nodes": [
                                        {
                                            "phase": "blocked",
                                            "binding": {
                                                "workflow": "child-wf",
                                                "definition": yaml.safe_dump(child_def, sort_keys=False),
                                                "inputs": {"approval": ""},
                                            },
                                            "children": [{"nodes": [self._paused_gate("Approve?")]}],
                                            "result": {"type": "workflow", "status": "paused"},
                                            "outcome": "paused",
                                        }
                                    ],
                                }
                            ],
                            "outcome": "paused",
                        }
                    ],
                },
            },
        }
        tree = et.parse(state)
        active = tree.active
        self.assertEqual(active.enclosing_calls, ("call-child",))
        gate_node = ew.find_node(tree, active.scope_path, active.step_id)
        self.assertEqual(
            ew.timing_key(gate_node),
            ("child-wf", (0, 0, 0, "workflow", 0), "child-gate"),
        )


if __name__ == "__main__":
    unittest.main()
