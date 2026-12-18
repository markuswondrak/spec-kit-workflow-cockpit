import unittest
from datetime import datetime, timedelta, timezone

from workflow_cockpit.services.graph import ControlFlowGraph, GraphNode, WorkflowDefinitionParser
from workflow_cockpit.services.log_aggregator import StepTiming
from workflow_cockpit.services.projection import GraphProjection, GraphProjector, NodeState
from workflow_cockpit.services.run_state import RunStateData
from workflow_cockpit.services.snapshot import GateSnapshot, GateState, Outcome, OutcomeKind, RunSnapshot
from workflow_cockpit.ui.screens.summary import outcome_summary
from workflow_cockpit.ui.view_model import (
    GATE_BUTTON_LIMIT,
    gate_affordance,
    gate_decision,
    header_fields,
    header_status,
    render_runway,
    resume_decision,
)

WORKFLOW = (
    {"id": "prepare", "command": "demo.prepare"},
    {"id": "verify", "command": "demo.verify"},
    {"id": "review", "type": "gate", "message": "Review", "options": ["approve", "reject"]},
)

NOW = datetime(2026, 9, 14, 12, 0, tzinfo=timezone.utc)
START = NOW - timedelta(seconds=7)


def projection(status="paused", current="review"):
    timings = {
        "prepare": StepTiming(1, START, START + timedelta(seconds=3), "completed"),
        "verify": StepTiming(1, START, START + timedelta(seconds=5), "completed"),
    }
    return GraphProjector().project(
        WorkflowDefinitionParser().parse(WORKFLOW),
        RunStateData(
            status=status,
            current_step_id=current,
            step_results={
                "prepare": {"status": "completed"},
                "verify": {"status": "completed"},
            },
        ),
        timings,
        now=NOW,
    )


class RenderRunwayTests(unittest.TestCase):
    def setUp(self):
        self.rows = {row.id: row for row in render_runway(projection())}

    def test_gate_row_carries_no_duration(self):
        self.assertIn("gate", self.rows["review"].text)
        self.assertNotIn("00:0", self.rows["review"].text)

    def test_completed_rows_carry_inline_duration(self):
        self.assertIn("(00:03)", self.rows["prepare"].text)
        self.assertIn("(00:05)", self.rows["verify"].text)
        # Inline means on the label line, not a detached trailing column.
        self.assertTrue(self.rows["prepare"].text.rstrip().endswith("(00:03)"))

    def test_zero_duration_row_shows_a_lone_dash(self):
        zero = GraphProjector().project(
            WorkflowDefinitionParser().parse(WORKFLOW),
            RunStateData(
                status="paused",
                current_step_id="review",
                step_results={
                    "prepare": {"status": "completed"},
                    "verify": {"status": "completed"},
                },
            ),
            {
                "prepare": StepTiming(1, START, START, "completed"),
                "verify": StepTiming(1, START, START + timedelta(seconds=5), "completed"),
            },
            now=NOW,
        )
        rows = {row.id: row for row in render_runway(zero)}
        self.assertTrue(rows["prepare"].text.rstrip().endswith("-"))
        self.assertNotIn("00:00", rows["prepare"].text)
        self.assertIn("(00:05)", rows["verify"].text)

    def test_duration_is_right_aligned_to_the_row_edge(self):
        for run_id, expected in (("prepare", "(00:03)"), ("verify", "(00:05)")):
            row = self.rows[run_id].text
            self.assertTrue(row.endswith(expected))
            self.assertEqual(len(row), 36)

    def test_active_row_carries_inline_duration(self):
        graph = WorkflowDefinitionParser().parse(
            (
                {"id": "prepare", "command": "demo.prepare"},
                {"id": "verify", "command": "demo.verify"},
            )
        )
        start = NOW - timedelta(seconds=135)
        active = GraphProjector().project(
            graph,
            RunStateData(
                status="running",
                current_step_id="verify",
                step_results={"prepare": {"status": "completed"}},
            ),
            {
                "prepare": StepTiming(1, start, start + timedelta(seconds=10), "completed"),
                "verify": StepTiming(1, start, None, "running"),
            },
            now=NOW,
        )
        rows = {row.id: row for row in render_runway(active)}
        self.assertIn("(00:10)", rows["prepare"].text)
        self.assertIn("(02:15)", rows["verify"].text)

    def test_pending_and_skipped_rows_carry_no_duration(self):
        graph = WorkflowDefinitionParser().parse(
            (
                {"id": "prepare", "command": "demo.prepare"},
                {"id": "verify", "command": "demo.verify"},
                {"id": "tail", "command": "demo.tail"},
            )
        )
        pending = GraphProjector().project(
            graph,
            RunStateData(
                status="running",
                current_step_id="prepare",
                step_results={"verify": {"status": "skipped"}},
            ),
            {
                "prepare": StepTiming(1, START, None, "running"),
                "verify": StepTiming(1, START, NOW, "skipped"),
                "tail": StepTiming(1, START, NOW, "pending"),
            },
            now=NOW,
        )
        rows = {row.id: row for row in render_runway(pending)}
        self.assertNotIn("(", rows["verify"].text)
        self.assertNotIn("(", rows["tail"].text)


LONG_WORKFLOW = (
    {"id": "bug-assess", "command": "demo.assess"},
    {
        "id": "assessment-gate",
        "type": "gate",
        "message": "Assess",
        "options": ["approve", "reject"],
    },
    {"id": "bug-verification", "command": "demo.verify"},
)

NARROW_WIDTH = 33


def long_projection(status="running", current="bug-assess"):
    return GraphProjector().project(
        WorkflowDefinitionParser().parse(LONG_WORKFLOW),
        RunStateData(status=status, current_step_id=current, step_results={}),
    )


class NarrowRunwayTests(unittest.TestCase):
    """Long declared names stay recoverable in the narrow cockpit sidebar."""

    def setUp(self):
        self.rows = {row.id: row for row in render_runway(long_projection(), width=NARROW_WIDTH)}

    def test_full_label_is_kept_as_data_when_visible_text_is_clipped(self):
        self.assertEqual(self.rows["assessment-gate"].full_label, "assessment-gate")
        self.assertEqual(self.rows["bug-verification"].full_label, "bug-verification")

    def test_gate_row_does_not_reserve_the_unused_duration_column(self):
        # A gate renders a tail but never a duration; reclaiming the duration
        # column is what keeps "assessment-gate" whole at sidebar width.
        self.assertIn("assessment-gate", self.rows["assessment-gate"].text)
        self.assertNotIn("00:0", self.rows["assessment-gate"].text)

    def test_flow_only_row_reclaims_tail_and_duration_columns(self):
        self.assertIn("bug-verification", self.rows["bug-verification"].text)

    def test_visible_text_preserves_the_leading_identifier(self):
        graph = WorkflowDefinitionParser().parse(
            ({"id": "assessment-gate-with-a-very-long-name", "command": "demo.assess"},)
        )
        projection = GraphProjector().project(
            graph,
            RunStateData(status="running", current_step_id=None, step_results={}),
        )
        (row,) = render_runway(projection, width=NARROW_WIDTH)
        self.assertTrue(row.text.startswith("· assessment-gate"))
        self.assertIn("...", row.text)
        self.assertNotIn("long-name", row.text)

    def test_inline_duration_stays_within_row_width(self):
        graph = WorkflowDefinitionParser().parse(
            (
                {"id": "with-duration", "name": "x" * 40, "command": "demo.a"},
                {"id": "no-duration", "name": "x" * 40, "command": "demo.b"},
            )
        )
        projection = GraphProjector().project(
            graph,
            RunStateData(
                status="running",
                current_step_id=None,
                step_results={
                    "with-duration": {"status": "completed"},
                    "no-duration": {"status": "completed"},
                },
            ),
            {"with-duration": StepTiming(1, NOW - timedelta(seconds=9), NOW, "completed")},
            now=NOW,
        )
        rows = {row.id: row for row in render_runway(projection, width=NARROW_WIDTH)}
        with_duration = rows["with-duration"].text
        self.assertTrue(with_duration.endswith("(00:09)"))
        self.assertEqual(len(with_duration), NARROW_WIDTH)
        self.assertNotIn("(", rows["no-duration"].text)
        for row in rows.values():
            self.assertLessEqual(len(row.text), NARROW_WIDTH)


class SnapshotDefaultsTests(unittest.TestCase):
    def test_adopted_defaults_to_false(self):
        self.assertFalse(RunSnapshot(run_id="cockpit-1").adopted)

    def test_read_only_defaults_to_false(self):
        self.assertFalse(RunSnapshot(run_id="cockpit-1").read_only)


def gate(options=("approve", "reject"), *, state=GateState.READY, token="token-1") -> GateSnapshot:
    return GateSnapshot(
        runtime_step_id="review",
        step_id="review",
        message="Approve?",
        options=tuple(options),
        state=state,
        token=token,
    )


class GateAffordanceTests(unittest.TestCase):
    """The threshold rule is pure and inclusive at three (contract C1)."""

    def test_button_limit_is_three(self):
        self.assertEqual(GATE_BUTTON_LIMIT, 3)

    def test_none_for_zero_choices(self):
        self.assertEqual(gate_affordance(()), "none")

    def test_buttons_for_one_to_three_choices(self):
        for count in (1, 2, 3):
            with self.subTest(count=count):
                options = tuple(f"choice-{index}" for index in range(count))
                self.assertEqual(gate_affordance(options), "buttons")

    def test_select_for_four_or_more_choices(self):
        for count in (4, 5, 9):
            with self.subTest(count=count):
                options = tuple(f"choice-{index}" for index in range(count))
                self.assertEqual(gate_affordance(options), "select")

    def test_decision_affordance_tracks_option_count(self):
        snapshot = RunSnapshot(run_id="r", gate=gate())
        self.assertEqual(gate_decision(snapshot).affordance, "buttons")

        snapshot = RunSnapshot(run_id="r", gate=gate(("a", "b", "c", "d")))
        self.assertEqual(gate_decision(snapshot).affordance, "select")

        snapshot = RunSnapshot(run_id="r", gate=gate(()))
        self.assertEqual(gate_decision(snapshot).affordance, "none")

    def test_decision_affordance_tracks_option_count_for_every_state(self):
        for state in (GateState.READY, GateState.SUBMITTED, GateState.UNVERIFIED, GateState.BLOCKED):
            with self.subTest(state=state):
                snapshot = RunSnapshot(run_id="r", gate=gate(state=state, token="token-1"))
                self.assertEqual(gate_decision(snapshot).affordance, "buttons")

    def test_no_gate_reports_no_affordance(self):
        self.assertEqual(gate_decision(RunSnapshot(run_id="r")).affordance, "none")


NESTED_WORKFLOW = (
    {"id": "prepare", "command": "demo.prepare"},
    {
        "id": "loop",
        "type": "while",
        "steps": [
            {"id": "review", "type": "gate", "message": "Review", "options": ["approve"]}
        ],
    },
)


def resume_snapshot(step_id, graph=WORKFLOW, *, adopted=True, read_only=False, engine_status="failed"):
    projection = GraphProjector().project(
        WorkflowDefinitionParser().parse(graph),
        RunStateData(status=engine_status, current_step_id=step_id),
    )
    return RunSnapshot(
        run_id="r",
        adopted=adopted,
        read_only=read_only,
        engine_status=engine_status,
        current_step_id=step_id,
        graph_projection=projection,
    )


class ResumeDecisionTests(unittest.TestCase):
    def test_names_top_level_step_without_parent(self):
        decision = resume_decision(resume_snapshot("verify"))
        self.assertTrue(decision.available)
        self.assertEqual(decision.step_id, "verify")
        self.assertEqual(decision.step_label, "verify")
        self.assertFalse(decision.nested)
        self.assertEqual(decision.parent_label, "")
        self.assertIsNone(decision.token)

    def test_marks_nested_step_and_names_immediate_parent(self):
        decision = resume_decision(resume_snapshot("review", NESTED_WORKFLOW))
        self.assertTrue(decision.available)
        self.assertEqual(decision.step_id, "review")
        self.assertTrue(decision.nested)
        self.assertEqual(decision.parent_label, "loop")

    def test_unavailable_for_read_only_non_adopted_and_non_failed(self):
        cases = (
            {"read_only": True},
            {"adopted": False},
            {"engine_status": "paused"},
        )
        for overrides in cases:
            with self.subTest(**overrides):
                decision = resume_decision(resume_snapshot("verify", **overrides))
                self.assertFalse(decision.available)
                self.assertTrue(decision.reason)
                self.assertIsNone(decision.token)

    def test_missing_graph_degrades_to_raw_step_id(self):
        snapshot = RunSnapshot(
            run_id="r",
            adopted=True,
            engine_status="failed",
            current_step_id="review",
        )
        decision = resume_decision(snapshot)
        self.assertTrue(decision.available)
        self.assertEqual(decision.step_id, "review")
        self.assertEqual(decision.step_label, "review")
        self.assertFalse(decision.nested)


class HeaderAndNarrowTagTests(unittest.TestCase):
    def test_abbreviated_run_id_uses_unique_suffix(self):
        snapshot = RunSnapshot(run_id="cockpit-abcdef123456")
        self.assertEqual(snapshot.abbreviated_run_id, "ef123456")
        self.assertEqual(header_fields(snapshot)["run"], "ef123456")

    def test_header_status_keeps_awaiting_for_unverified_and_blocked_gates(self):
        for state in (GateState.READY, GateState.UNVERIFIED, GateState.BLOCKED):
            with self.subTest(state=state):
                snapshot = RunSnapshot(run_id="cockpit-1", status="running", gate=gate(state=state, token=None))
                self.assertEqual(header_status(snapshot), "awaiting")
                self.assertEqual(header_fields(snapshot)["word"], "AWAITING DECISION")
        submitted = RunSnapshot(
            run_id="cockpit-1", status="running", gate=gate(state=GateState.SUBMITTED, token=None)
        )
        self.assertEqual(header_status(submitted), "running")
        self.assertEqual(header_fields(submitted)["word"], "RUNNING")

    def test_narrow_runway_drops_whole_meta_tags_instead_of_mid_word_clipping(self):
        nodes = (
            GraphNode(
                "dyn", "dyn", "workflow", None, None, 0, 0,
                scope_path=("dyn",), is_call=True, target_resolved=False,
            ),
            GraphNode("sub", "sub", "workflow", None, None, 0, 1, scope_path=("sub",), is_call=True, target="child"),
            GraphNode("rev", "rev", "gate", None, None, 0, 2, gate=True, scope_path=("rev",)),
        )
        proj = GraphProjection(
            graph=ControlFlowGraph(nodes=nodes, edges=()),
            nodes=(
                NodeState(id="dyn", key=("dyn",), status="pending"),
                NodeState(id="sub", key=("sub",), status="failed", handled=True, attempts=2),
                NodeState(id="rev", key=("rev",), status="paused", attempts=2),
            ),
        )
        for width in (12, 14, 16):
            with self.subTest(width=width):
                rows = {row.id: row.text for row in render_runway(proj, width=width)}
                for text in rows.values():
                    self.assertLessEqual(len(text), width)
                self.assertNotIn("unre", rows["dyn"].replace("unresolved", ""))
                self.assertNotIn("han", rows["sub"].replace("handled", ""))
                self.assertNotIn("ga", rows["rev"].replace("gate", ""))


class OutcomeSummaryTests(unittest.TestCase):
    def test_success_outcome_reports_counts_and_top_three_non_call_steps(self):
        nodes = (
            GraphNode(
                "parent-call", "parent-call", "workflow", None, None, 0, 0,
                scope_path=("parent-call",), is_call=True, target="child",
            ),
            GraphNode("fast", "fast", "command", None, None, 0, 1, scope_path=("fast",)),
            GraphNode(
                "slowest", "slowest", "command", "parent-call", None, 1, 2,
                scope_path=("parent-call", "slowest"), parent_key=("parent-call",),
            ),
            GraphNode("second", "second", "command", None, None, 0, 3, scope_path=("second",)),
            GraphNode("third", "third", "command", None, None, 0, 4, scope_path=("third",)),
            GraphNode("skipped", "skipped", "command", None, None, 0, 5, scope_path=("skipped",)),
        )
        proj = GraphProjection(
            graph=ControlFlowGraph(nodes=nodes, edges=()),
            nodes=(
                NodeState(id="parent-call", key=("parent-call",), status="completed", duration_seconds=120.0),
                NodeState(id="fast", key=("fast",), status="completed", duration_seconds=5.0),
                NodeState(id="slowest", key=("parent-call", "slowest"), status="completed", duration_seconds=45.0),
                NodeState(id="second", key=("second",), status="completed", duration_seconds=30.0),
                NodeState(id="third", key=("third",), status="completed", duration_seconds=15.0),
                NodeState(id="skipped", key=("skipped",), status="skipped"),
            ),
        )
        snapshot = RunSnapshot(
            run_id="cockpit-1",
            status="completed",
            engine_status="completed",
            outcome=Outcome(kind=OutcomeKind.SUCCESS, step_id="third", engine_status="completed"),
            graph_projection=proj,
        )
        heading, content = outcome_summary(snapshot, "Press Enter to close.")
        rendered = content.plain
        self.assertEqual(heading.plain, "✓ RUN COMPLETE")
        self.assertIn("5 completed   1 skipped", rendered)
        self.assertIn("Longest steps", rendered)
        self.assertIn("00:45   parent-call > slowest", rendered)
        self.assertIn("00:30   second", rendered)
        self.assertIn("00:15   third", rendered)
        self.assertNotIn("02:00", rendered)
        self.assertNotIn("00:05", rendered)
        self.assertLess(rendered.index("00:45"), rendered.index("00:30"))
        self.assertLess(rendered.index("00:30"), rendered.index("00:15"))
        self.assertIn("Press Enter to close.", rendered)

    def test_abort_outcome_renders_heading_detail_and_closing(self):
        snapshot = RunSnapshot(
            run_id="cockpit-1",
            status="aborted",
            engine_status="aborted",
            outcome=Outcome(
                kind=OutcomeKind.ABORT,
                step_id="review",
                engine_status="aborted",
                detail="Interrupted by operator.",
            ),
        )
        heading, content = outcome_summary(snapshot, "Press Enter to exit.")
        self.assertEqual(heading.plain, "/ RUN ABORTED")
        self.assertIn("review", content.plain)
        self.assertIn("engine aborted", content.plain)
        self.assertIn("Interrupted by operator.", content.plain)
        self.assertNotIn("Longest steps", content.plain)
        self.assertIn("Press Enter to exit.", content.plain)


if __name__ == "__main__":
    unittest.main()
