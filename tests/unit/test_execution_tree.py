"""The persisted execution tree is read as a structure, version-guarded."""

import unittest

import yaml

from tests.fixtures import composition as fx
from workflow_cockpit.services import execution_tree as et
from workflow_cockpit.services.execution_tree import (
    ExecutionTree,
    Resolution,
    UnsupportedExecution,
)


class VersionGuardTests(unittest.TestCase):
    def test_absent_execution_is_a_legacy_run(self):
        self.assertIsNone(et.parse({"status": "paused"}))

    def test_unsupported_versions_are_not_interpreted(self):
        state = fx.load_state("reference")
        for version in (1, 3, 0, None, "2"):
            with self.subTest(version=version):
                parsed = et.parse(fx.with_version(state, version))
                self.assertIsInstance(parsed, UnsupportedExecution)
                self.assertEqual(parsed.version, version)

    def test_non_mapping_execution_is_unsupported(self):
        state = fx.load_state("reference")
        state["execution"] = ["not", "a", "mapping"]
        parsed = et.parse(state)
        self.assertIsInstance(parsed, UnsupportedExecution)
        self.assertIsNone(parsed.version)

    def test_corrupt_tree_is_unresolved_not_an_exception(self):
        parsed = et.parse(fx.corrupt_tree(fx.load_state("reference")))
        self.assertIsInstance(parsed, ExecutionTree)
        self.assertFalse(parsed.structurally_valid)
        self.assertIs(parsed.resolution, Resolution.UNRESOLVED)
        self.assertIsNone(parsed.active)

    def test_sequence_length_mismatch_is_invalid(self):
        parsed = et.parse(fx.with_sequence_length_mismatch(fx.load_state("reference")))
        self.assertIsInstance(parsed, ExecutionTree)
        self.assertFalse(parsed.structurally_valid)

    def test_absent_unfinished_node_is_unresolved(self):
        parsed = et.parse(fx.without_unfinished_node(fx.load_state("reference")))
        self.assertTrue(parsed.structurally_valid)
        self.assertIsNone(parsed.active)
        self.assertIs(parsed.resolution, Resolution.UNRESOLVED)

    def test_mismatched_current_step_id_is_unresolved(self):
        state = fx.with_current_step_id(fx.load_state("reference"), "publish")
        parsed = et.parse(state)
        self.assertIsNotNone(parsed.active)
        self.assertIs(parsed.resolution, Resolution.UNRESOLVED)


class StructureTests(unittest.TestCase):
    def test_root_steps_are_zipped_with_nodes(self):
        tree = et.parse(fx.load_state("reference"))
        self.assertEqual([step.step_id for step in tree.root.steps], ["build", "review-release", "publish"])
        self.assertEqual(tree.root.workflow_id, "release")
        self.assertEqual(tree.version, 2)
        self.assertEqual(tree.offset, 0)

    def test_missing_step_id_defaults_to_index(self):
        state = fx.load_state("reference")
        sequence = state["execution"]["sequence"]
        steps = yaml.safe_load(sequence["source"])
        steps[0].pop("id")
        sequence["source"] = yaml.safe_dump(steps, sort_keys=False)
        tree = et.parse(state)
        self.assertEqual(tree.root.steps[0].step_id, "step-0")

    def test_call_children_come_from_the_frozen_binding(self):
        tree = et.parse(fx.load_state("reference"))
        call = tree.root.steps[1]
        self.assertTrue(call.is_call)
        self.assertTrue(call.is_bound)
        self.assertEqual(call.binding.workflow, "release-notes")
        child = call.children[0]
        self.assertEqual(child.workflow_id, "release-notes")
        self.assertEqual([step.step_id for step in child.steps], ["draft", "review", "publish-notes"])
        self.assertEqual(child.steps[1].verdict_input, "approval")

    def test_loop_iterations_after_the_first_share_child_zero_steps(self):
        tree = et.parse(fx.load_state("loop-twice"))
        loop = tree.root.steps[0]
        self.assertEqual(loop.kind, "do-while")
        self.assertEqual(len(loop.children), 2)
        self.assertEqual(
            [step.step_id for step in loop.children[1].steps],
            [step.step_id for step in loop.children[0].steps],
        )

    def test_fanout_items_come_from_the_template(self):
        tree = et.parse(fx.load_state("fanout"))
        fan = tree.root.steps[1]
        self.assertEqual(fan.kind, "fan-out")
        self.assertEqual(len(fan.children), 2)
        self.assertEqual([step.step_id for step in fan.children[0].steps], ["notes"])
        self.assertEqual(fan.children[0].steps[0].kind, "workflow")

    def test_dynamic_target_is_visible_and_unbound(self):
        tree = et.parse(fx.load_state("dynamic-target"))
        call = tree.root.steps[1]
        self.assertTrue(call.is_call)
        self.assertFalse(call.is_bound)
        self.assertTrue(call.dynamic_target)
        self.assertEqual(call.target, "{{ inputs.target }}")

    def test_yaml_strings_are_decoded_once_per_parse(self):
        import workflow_cockpit.services.execution_parse as module

        calls = {"count": 0}
        original = module.yaml.safe_load

        def counting(text):
            calls["count"] += 1
            return original(text)

        module.yaml.safe_load = counting
        try:
            tree = et.parse(fx.load_state("loop-twice"))
        finally:
            module.yaml.safe_load = original
        # root source + loop body source + one frozen definition = 3 distinct
        # strings, however many loop iterations and nodes reference them.
        self.assertEqual(calls["count"], 3)
        self.assertEqual(len(tree.root.steps[0].children), 2)

    def test_handled_failure_is_derived(self):
        tree = et.parse(fx.load_state("continue-on-error"))
        call = tree.root.steps[1]
        self.assertEqual(call.outcome, "completed")
        self.assertEqual(call.result["status"], "failed")
        self.assertTrue(call.continue_on_error)
        self.assertTrue(call.handled_failure)


def _gate_step(step_id: str, message: str = "Approve?", verdict_input: str = "approval") -> dict:
    return {
        "id": step_id,
        "type": "gate",
        "message": message,
        "options": ["approve", "reject"],
        "verdict_input": verdict_input,
    }


def _paused_gate_node(message: str = "Approve?") -> dict:
    return {
        "phase": "blocked",
        "active": False,
        "result": {
            "type": "gate",
            "status": "paused",
            "output": {"message": message, "options": ["approve", "reject"], "choice": None},
        },
        "outcome": "paused",
        "error": None,
    }


def _conditional_state(
    root_steps: list[dict],
    root_nodes: list[dict],
    *,
    current_step_id: str,
    workflow_id: str = "routing",
) -> dict:
    return {
        "run_id": "cond-1",
        "workflow_id": workflow_id,
        "status": "paused",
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


class ConditionalStructureTests(unittest.TestCase):
    def test_nested_if_then_gate_parses_as_valid_tree(self):
        gate = _gate_step("route-gate", "Confirm route?", "route_choice")
        inner_if = {"id": "check-confidence", "type": "if", "condition": "{{ true }}", "then": [gate]}
        outer_if = {"id": "auto-route", "type": "if", "condition": "{{ true }}", "then": [inner_if]}
        state = _conditional_state(
            [outer_if],
            [
                {
                    "phase": "children",
                    "result": {"type": "if", "status": "completed", "output": {"condition_result": True}},
                    "children": [
                        {
                            "source": yaml.safe_dump([inner_if], sort_keys=False),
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
                                            "nodes": [_paused_gate_node("Confirm route?")],
                                        }
                                    ],
                                    "outcome": "paused",
                                }
                            ],
                        }
                    ],
                    "outcome": "paused",
                }
            ],
            current_step_id="route-gate",
        )
        tree = et.parse(state)
        self.assertTrue(tree.structurally_valid)
        self.assertIs(tree.resolution, Resolution.OK)
        self.assertIsNotNone(tree.active)
        self.assertEqual(tree.active.step_id, "route-gate")
        self.assertEqual(tree.active.scope_path, ("auto-route", "check-confidence"))
        self.assertEqual(tree.active.occurrence_path, (0, 0, 0, 0, 0))
        self.assertTrue(tree.active.root_scope)

    def test_if_else_branch_parses_as_valid_tree(self):
        gate = _gate_step("else-gate", "Approve else?")
        outer_if = {"id": "outer-if", "type": "if", "condition": "{{ false }}", "else": [gate]}
        state = _conditional_state(
            [outer_if],
            [
                {
                    "phase": "children",
                    "result": {"type": "if", "status": "completed", "output": {"condition_result": False}},
                    "children": [
                        {
                            "source": yaml.safe_dump([gate], sort_keys=False),
                            "nodes": [_paused_gate_node("Approve else?")],
                        }
                    ],
                    "outcome": "paused",
                }
            ],
            current_step_id="else-gate",
        )
        tree = et.parse(state)
        self.assertTrue(tree.structurally_valid)
        self.assertIs(tree.resolution, Resolution.OK)
        self.assertEqual(tree.active.step_id, "else-gate")
        self.assertEqual(tree.active.scope_path, ("outer-if",))

    def test_switch_case_and_default_parse_as_valid_trees(self):
        for matched_case, gate_id in (("fast", "case-gate"), ("__default__", "default-gate")):
            with self.subTest(matched_case=matched_case):
                gate = _gate_step(gate_id, f"Approve {matched_case}?")
                sw = {
                    "id": "route-switch",
                    "type": "switch",
                    "expression": "{{ inputs.mode }}",
                    "cases": {"fast": [_gate_step("case-gate")]},
                    "default": [_gate_step("default-gate")],
                }
                state = _conditional_state(
                    [sw],
                    [
                        {
                            "phase": "children",
                            "result": {
                                "type": "switch",
                                "status": "completed",
                                "output": {"matched_case": matched_case, "expression_value": "x"},
                            },
                            "children": [
                                {
                                    "source": yaml.safe_dump([gate], sort_keys=False),
                                    "nodes": [_paused_gate_node(f"Approve {matched_case}?")],
                                }
                            ],
                            "outcome": "paused",
                        }
                    ],
                    current_step_id=gate_id,
                )
                tree = et.parse(state)
                self.assertTrue(tree.structurally_valid)
                self.assertIs(tree.resolution, Resolution.OK)
                self.assertEqual(tree.active.step_id, gate_id)
                self.assertEqual(tree.active.scope_path, ("route-switch",))

    def test_if_containing_bound_workflow_call_parses_child_scope(self):
        child_def = {
            "workflow": {"id": "child-wf", "name": "Child", "version": "1.0.0"},
            "steps": [
                {"id": "child-step", "type": "shell", "run": "echo hi"},
                _gate_step("child-gate", "Approve child?", "approval"),
            ],
        }
        call_step = {
            "id": "call-child",
            "type": "workflow",
            "workflow": "child-wf",
            "input": {"approval": "{{ inputs.approval }}"},
        }
        if_step = {"id": "check-if", "type": "if", "condition": "{{ true }}", "then": [call_step]}
        state = _conditional_state(
            [if_step],
            [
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
                                                _paused_gate_node("Approve child?"),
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
            current_step_id="child-gate",
        )
        tree = et.parse(state)
        self.assertTrue(tree.structurally_valid)
        self.assertIs(tree.resolution, Resolution.OK)
        self.assertEqual(tree.active.step_id, "child-gate")
        self.assertEqual(tree.active.workflow_id, "child-wf")
        self.assertEqual(tree.active.scope_path, ("check-if", "call-child"))
        self.assertEqual(tree.active.occurrence_path, (0, 0, 0, "workflow", 1))
        self.assertFalse(tree.active.root_scope)

    def test_malformed_conditional_children_are_invalid(self):
        gate = _gate_step("g")
        if_step = {"id": "check", "type": "if", "condition": "{{ true }}", "then": [gate]}
        child_seq = {"source": yaml.safe_dump([gate], sort_keys=False), "nodes": [_paused_gate_node()]}
        for bad_children in ([child_seq, child_seq], ["not-a-mapping"], [{"nodes": []}]):
            with self.subTest(bad_children=bad_children):
                state = _conditional_state(
                    [if_step],
                    [{"phase": "children", "children": bad_children}],
                    current_step_id="g",
                )
                tree = et.parse(state)
                self.assertFalse(tree.structurally_valid)
                self.assertIs(tree.resolution, Resolution.UNRESOLVED)

    def test_custom_next_steps_and_slot_children_parse_as_valid_trees(self):
        gate = _gate_step("dyn-gate", "Confirm dynamic step?", "choice")
        for step_type in ("custom-router", "slot"):
            with self.subTest(step_type=step_type):
                step = {"id": "router", "type": step_type}
                child = {
                    "source": yaml.safe_dump([gate], sort_keys=False),
                    "nodes": [_paused_gate_node("Confirm dynamic step?")],
                }
                state = _conditional_state(
                    [step],
                    [{"phase": "children", "children": [child], "outcome": "paused"}],
                    current_step_id="dyn-gate",
                )
                tree = et.parse(state)
                self.assertTrue(tree.structurally_valid)
                self.assertIs(tree.resolution, Resolution.OK)
                self.assertIsNotNone(tree.active)
                self.assertEqual(tree.active.step_id, "dyn-gate")
                self.assertEqual(tree.active.qualified_id, "dyn-gate")
                self.assertEqual(tree.active.scope_path, ("router",))
                self.assertEqual(tree.active.occurrence_path, (0, 0, 0))
                self.assertTrue(tree.active.root_scope)

    def test_malformed_generic_children_are_invalid(self):
        step = {"id": "router", "type": "custom-router"}
        gate = _gate_step("dyn-gate")
        good_child = {"source": yaml.safe_dump([gate], sort_keys=False), "nodes": [_paused_gate_node()]}
        mismatched_child = {"source": yaml.safe_dump([gate], sort_keys=False), "nodes": []}
        for bad_children in (
            "not-a-list",
            {"not": "a-list"},
            [good_child, good_child],
            ["not-a-mapping"],
            [{"nodes": []}],
            [mismatched_child],
        ):
            with self.subTest(bad_children=bad_children):
                state = _conditional_state(
                    [step],
                    [{"phase": "children", "children": bad_children}],
                    current_step_id="dyn-gate",
                )
                tree = et.parse(state)
                self.assertFalse(tree.structurally_valid)
                self.assertIs(tree.resolution, Resolution.UNRESOLVED)


if __name__ == "__main__":
    unittest.main()
