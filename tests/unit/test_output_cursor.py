import unittest

from workflow_cockpit.services.snapshot import (
    GateSnapshot,
    GateState,
    Outcome,
    OutcomeKind,
    RunSnapshot,
)
from workflow_cockpit.ui.view_model import OutputCursor

MARK = "<truncated>"


def snap(lines, emitted=None, *, gate=None, status="running", outcome=None):
    return RunSnapshot(
        run_id="r",
        status=status,
        output_tail=tuple(lines),
        output_emitted=len(lines) if emitted is None else emitted,
        gate=gate,
        outcome=outcome,
    )


def gate(state=GateState.READY, step="review", scope=()):
    return GateSnapshot(
        runtime_step_id=step,
        step_id=step,
        message="m",
        options=("approve",),
        state=state,
        token="t" if state is GateState.READY else None,
        scope_path=scope,
    )


class OutputCursorTests(unittest.TestCase):
    def setUp(self):
        self.cursor = OutputCursor()

    def adv(self, snapshot):
        return self.cursor.advance(snapshot, MARK)

    def test_appends_incrementally_within_a_phase(self):
        self.assertEqual(self.adv(snap(["a", "b"])).lines, ("a", "b"))
        update = self.adv(snap(["a", "b", "c"]))
        self.assertEqual((update.lines, update.reset), (("c",), False))
        self.assertIsNone(self.adv(snap(["a", "b", "c"])))

    def test_entering_and_waiting_at_a_gate_keeps_output(self):
        self.adv(snap(["a"]))
        update = self.adv(snap(["a", "b"], gate=gate()))
        self.assertFalse(update.reset)
        for state in (GateState.SUBMITTED, GateState.UNVERIFIED):
            self.assertIsNone(self.adv(snap(["a", "b"], gate=gate(state))))

    def test_leaving_gate_resets_and_shows_only_new_phase(self):
        self.adv(snap(["a", "b"], gate=gate()))
        update = self.adv(snap(["a", "b", "c"]))
        self.assertEqual((update.lines, update.reset), (("c",), True))
        later = self.adv(snap(["a", "b", "c", "d"]))
        self.assertEqual((later.lines, later.reset), (("d",), False))

    def test_leaving_gate_without_new_output_clears_panel(self):
        self.adv(snap(["a", "b"], gate=gate()))
        update = self.adv(snap(["a", "b"]))
        self.assertEqual((update.lines, update.reset), ((), True))

    def test_lines_emitted_while_submitted_survive_the_reset(self):
        self.adv(snap(["a"], gate=gate()))
        self.adv(snap(["a", "b"], gate=gate(GateState.SUBMITTED)))
        update = self.adv(snap(["a", "b", "c"]))
        self.assertEqual((update.lines, update.reset), (("b", "c"), True))

    def test_burst_beyond_tail_shows_truncation_marker(self):
        self.adv(snap(["a"], gate=gate()))
        update = self.adv(snap(["x", "y"], emitted=9))
        self.assertEqual((update.lines, update.reset), ((MARK, "x", "y"), True))

    def test_gate_to_other_gate_resets(self):
        self.adv(snap(["a"], gate=gate(step="one")))
        update = self.adv(snap(["a", "b"], gate=gate(step="two")))
        self.assertEqual((update.lines, update.reset), (("b",), True))

    def test_same_step_id_in_another_scope_is_a_different_gate(self):
        self.adv(snap(["a"], gate=gate(scope=("call",))))
        update = self.adv(snap(["a", "b"], gate=gate(scope=())))
        self.assertTrue(update.reset)

    def test_abort_at_gate_does_not_reset(self):
        self.adv(snap(["a"], gate=gate()))
        update = self.adv(snap(["a", "b"], status="aborting"))
        self.assertFalse(update.reset)

    def test_abort_outcome_does_not_reset(self):
        self.adv(snap(["a"], gate=gate()))
        outcome = Outcome(kind=OutcomeKind.ABORT)
        update = self.adv(snap(["a", "b"], status="abort", outcome=outcome))
        self.assertFalse(update.reset)

    def test_terminal_after_gate_resets_to_last_phase(self):
        self.adv(snap(["a"], gate=gate()))
        outcome = Outcome(kind=OutcomeKind.SUCCESS)
        update = self.adv(snap(["a", "b"], status="success", outcome=outcome))
        self.assertEqual((update.lines, update.reset), (("b",), True))


    def test_blocked_after_submission_keeps_the_frozen_watermark(self):
        self.adv(snap(["a"], gate=gate()))
        self.adv(snap(["a", "b"], gate=gate(GateState.SUBMITTED)))
        self.adv(snap(["a", "b", "c"], gate=gate(GateState.BLOCKED)))
        update = self.adv(snap(["a", "b", "c", "d"]))
        self.assertEqual((update.lines, update.reset), (("b", "c", "d"), True))

    def test_retry_returning_to_ready_moves_the_watermark(self):
        self.adv(snap(["a"], gate=gate()))
        self.adv(snap(["a", "b"], gate=gate(GateState.SUBMITTED)))
        self.adv(snap(["a", "b", "c"], gate=gate()))
        update = self.adv(snap(["a", "b", "c", "d"]))
        self.assertEqual((update.lines, update.reset), (("d",), True))

    def test_truncation_marker_fits_the_bounded_panel(self):
        cursor = OutputCursor(max_lines=3)
        cursor.advance(snap(["a"], gate=gate()), MARK)
        update = cursor.advance(snap(["x", "y", "z"], emitted=50), MARK)
        self.assertEqual(update.lines, (MARK, "y", "z"))

    def test_engine_side_abort_keeps_output(self):
        self.adv(snap(["a"], gate=gate()))
        outcome = Outcome(kind=OutcomeKind.FAILURE, engine_status="aborted")
        update = self.adv(snap(["a", "b"], status="failure", outcome=outcome))
        self.assertFalse(update.reset)

    def test_silent_failure_after_gate_keeps_output(self):
        self.adv(snap(["a"], gate=gate()))
        outcome = Outcome(kind=OutcomeKind.FAILURE)
        self.assertIsNone(self.adv(snap(["a"], status="failure", outcome=outcome)))

    def test_stale_snapshot_never_clears(self):
        self.adv(snap(["a"], gate=gate()))
        stale = snap(["a", "b"])
        stale = RunSnapshot(**{**stale.__dict__, "stale": True})
        self.assertFalse(self.adv(stale).reset)


if __name__ == "__main__":
    unittest.main()
