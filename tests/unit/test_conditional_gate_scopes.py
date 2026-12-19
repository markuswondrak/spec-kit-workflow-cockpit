"""Gate snapshots for conditional (if/switch) and custom next_steps scopes."""

import unittest

import yaml

from tests.composition_support import coordinator
from workflow_cockpit.engine.supervisor import ProcessCondition
from workflow_cockpit.services.execution_tree import parse as parse_execution
from workflow_cockpit.services.run_state import RunStateData
from workflow_cockpit.services.snapshot import GateState


def condition(*, live=False, stdin_pty=False, reaped=True, aborting=False) -> ProcessCondition:
    return ProcessCondition(
        live=live,
        exit_code=None if live else 0,
        reaped=reaped,
        aborting=aborting,
        stdin_pty=stdin_pty,
    )


class ConditionalGateTests(unittest.TestCase):
    @staticmethod
    def _run_state(raw: dict) -> RunStateData:
        return RunStateData(
            status=raw["status"],
            current_step_id=raw.get("current_step_id"),
            execution=parse_execution(raw),
        )

    def test_nested_if_gate_is_ready_and_not_abort_only(self):
        gate_step = {
            "id": "route-gate",
            "type": "gate",
            "message": "Select route?",
            "options": ["fast", "full"],
            "verdict_input": "route_choice",
        }
        inner_if = {"id": "check-confidence", "type": "if", "condition": "{{ true }}", "then": [gate_step]}
        outer_if = {"id": "auto-route", "type": "if", "condition": "{{ true }}", "then": [inner_if]}
        raw = {
            "run_id": "run-if",
            "workflow_id": "extended-flow",
            "status": "paused",
            "current_step_id": "route-gate",
            "execution": {
                "version": 2,
                "offset": 0,
                "sequence": {
                    "source": yaml.safe_dump([outer_if], sort_keys=False),
                    "nodes": [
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
                                                    "source": yaml.safe_dump([gate_step], sort_keys=False),
                                                    "nodes": [
                                                        {
                                                            "phase": "blocked",
                                                            "result": {
                                                                "type": "gate",
                                                                "status": "paused",
                                                                "output": {
                                                                    "message": "Select route?",
                                                                    "options": ["fast", "full"],
                                                                    "choice": None,
                                                                },
                                                            },
                                                            "outcome": "paused",
                                                        }
                                                    ],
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
                },
            },
        }
        gate, supervisor = coordinator()
        state = self._run_state(raw)
        snapshot = gate.project(state=state, run_id="run-if", condition=condition(), gate_attempt=1)
        self.assertEqual(snapshot.state, GateState.READY)
        self.assertTrue(snapshot.selectable)
        self.assertEqual(snapshot.display_scope_path, "auto-route > check-confidence > route-gate")
        self.assertEqual(snapshot.root_input, "route_choice")
        gate.submit(
            choice="fast",
            token=snapshot.token,
            state=state,
            run_id="run-if",
            condition=condition(),
            gate_attempt=1,
        )
        self.assertIn("route_choice=fast", supervisor.resume_calls[-1][1])

    def test_if_wrapping_bound_workflow_call_traces_verdict_input(self):
        child_def = {
            "workflow": {"id": "child-wf", "name": "Child", "version": "1.0.0"},
            "steps": [
                {
                    "id": "child-gate",
                    "type": "gate",
                    "message": "Approve child?",
                    "options": ["approve", "reject"],
                    "verdict_input": "child_verdict",
                }
            ],
        }
        call_step = {
            "id": "call-child",
            "type": "workflow",
            "workflow": "child-wf",
            "input": {"child_verdict": "{{ inputs.root_verdict }}"},
        }
        if_step = {"id": "check-if", "type": "if", "condition": "{{ true }}", "then": [call_step]}
        raw = {
            "run_id": "run-if-call",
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
                                                "inputs": {"child_verdict": ""},
                                            },
                                            "children": [
                                                {
                                                    "nodes": [
                                                        {
                                                            "phase": "blocked",
                                                            "result": {
                                                                "type": "gate",
                                                                "status": "paused",
                                                                "output": {
                                                                    "message": "Approve child?",
                                                                    "options": ["approve", "reject"],
                                                                    "choice": None,
                                                                },
                                                            },
                                                            "outcome": "paused",
                                                        }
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
        gate, supervisor = coordinator()
        state = self._run_state(raw)
        snapshot = gate.project(state=state, run_id="run-if-call", condition=condition(), gate_attempt=1)
        self.assertEqual(snapshot.state, GateState.READY)
        self.assertEqual(snapshot.display_scope_path, "check-if > call-child > child-gate")
        self.assertEqual(snapshot.root_input, "root_verdict")
        gate.submit(
            choice="approve",
            token=snapshot.token,
            state=state,
            run_id="run-if-call",
            condition=condition(),
            gate_attempt=1,
        )
        self.assertIn("root_verdict=approve", supervisor.resume_calls[-1][1])

    def test_custom_next_steps_gate_at_root_is_ready(self):
        gate_step = {
            "id": "dyn-gate",
            "type": "gate",
            "message": "Continue?",
            "options": ["yes", "no"],
            "verdict_input": "dyn_choice",
        }
        custom = {"id": "router", "type": "custom-router"}
        raw = {
            "run_id": "run-dyn",
            "workflow_id": "parent-wf",
            "status": "paused",
            "current_step_id": "dyn-gate",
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
                                    "source": yaml.safe_dump([gate_step], sort_keys=False),
                                    "nodes": [
                                        {
                                            "phase": "blocked",
                                            "result": {
                                                "type": "gate",
                                                "status": "paused",
                                                "output": {
                                                    "message": "Continue?",
                                                    "options": ["yes", "no"],
                                                    "choice": None,
                                                },
                                            },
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
        gate, supervisor = coordinator()
        state = self._run_state(raw)
        snapshot = gate.project(state=state, run_id="run-dyn", condition=condition(), gate_attempt=1)
        self.assertEqual(snapshot.state, GateState.READY)
        self.assertTrue(snapshot.selectable)
        self.assertEqual(snapshot.display_scope_path, "router > dyn-gate")
        self.assertEqual(snapshot.root_input, "dyn_choice")
        gate.submit(
            choice="yes",
            token=snapshot.token,
            state=state,
            run_id="run-dyn",
            condition=condition(),
            gate_attempt=1,
        )
        self.assertIn("dyn_choice=yes", supervisor.resume_calls[-1][1])

    def test_custom_next_steps_inside_workflow_call_traces_root_input(self):
        gate_step = {
            "id": "dyn-child-gate",
            "type": "gate",
            "message": "Approve?",
            "options": ["approve", "reject"],
            "verdict_input": "child_verdict",
        }
        custom = {"id": "router", "type": "custom-router"}
        child_def = {
            "workflow": {"id": "child-wf", "name": "Child", "version": "1.0.0"},
            "steps": [custom],
        }
        call_step = {
            "id": "call-child",
            "type": "workflow",
            "workflow": "child-wf",
            "input": {"child_verdict": "{{ inputs.root_verdict }}"},
        }
        raw = {
            "run_id": "run-call-dyn",
            "workflow_id": "parent-wf",
            "status": "paused",
            "current_step_id": "dyn-child-gate",
            "execution": {
                "version": 2,
                "offset": 0,
                "sequence": {
                    "source": yaml.safe_dump([call_step], sort_keys=False),
                    "nodes": [
                        {
                            "phase": "blocked",
                            "binding": {
                                "workflow": "child-wf",
                                "definition": yaml.safe_dump(child_def, sort_keys=False),
                                "inputs": {"child_verdict": ""},
                            },
                            "children": [
                                {
                                    "nodes": [
                                        {
                                            "phase": "children",
                                            "children": [
                                                {
                                                    "source": yaml.safe_dump([gate_step], sort_keys=False),
                                                    "nodes": [
                                                        {
                                                            "phase": "blocked",
                                                            "result": {
                                                                "type": "gate",
                                                                "status": "paused",
                                                                "output": {
                                                                    "message": "Approve?",
                                                                    "options": ["approve", "reject"],
                                                                    "choice": None,
                                                                },
                                                            },
                                                            "outcome": "paused",
                                                        }
                                                    ],
                                                }
                                            ],
                                            "outcome": "paused",
                                        }
                                    ]
                                }
                            ],
                            "result": {"type": "workflow", "status": "paused"},
                            "outcome": "paused",
                        }
                    ],
                },
            },
        }
        gate, supervisor = coordinator()
        state = self._run_state(raw)
        snapshot = gate.project(state=state, run_id="run-call-dyn", condition=condition(), gate_attempt=1)
        self.assertEqual(snapshot.state, GateState.READY)
        self.assertEqual(snapshot.display_scope_path, "call-child > router > dyn-child-gate")
        self.assertEqual(snapshot.root_input, "root_verdict")
        gate.submit(
            choice="approve",
            token=snapshot.token,
            state=state,
            run_id="run-call-dyn",
            condition=condition(),
            gate_attempt=1,
        )
        self.assertIn("root_verdict=approve", supervisor.resume_calls[-1][1])


if __name__ == "__main__":
    unittest.main()
