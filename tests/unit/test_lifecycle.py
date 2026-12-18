import unittest

from workflow_cockpit.services.run_state import RunStateData
from workflow_cockpit.services.snapshot import OutcomeKind
from workflow_cockpit.session.lifecycle import (
    FAILURE_DETAIL_LIMIT,
    STREAM_DETAIL_LABEL,
    STREAM_TAIL_LINES,
    _failure_detail,
    classify_outcome,
    requires_final_stream,
)


def classify(state, **kwargs):
    return classify_outcome(
        contract_error=None,
        abort_requested=False,
        reaped=True,
        state=state,
        **kwargs,
    )


class FailureDetailTests(unittest.TestCase):
    def test_prefers_step_stderr_over_stdout(self):
        state = RunStateData(
            status="failed",
            current_step_id="init-quick",
            step_results={
                "init-quick": {
                    "type": "shell",
                    "output": {"stdout": "stdout text", "stderr": "stderr text"},
                }
            },
            error="Shell command exited with code 1.",
        )
        outcome = classify(state)
        self.assertIs(outcome.kind, OutcomeKind.FAILURE)
        self.assertEqual(outcome.detail, "stderr text")
        self.assertEqual(outcome.step_id, "init-quick")

    def test_falls_back_to_stdout_when_stderr_blank(self):
        state = RunStateData(
            status="failed",
            current_step_id="init-quick",
            step_results={"init-quick": {"output": {"stdout": "stdout text", "stderr": "   "}}},
        )
        self.assertEqual(classify(state).detail, "stdout text")

    def test_trims_captured_output(self):
        state = RunStateData(
            status="failed",
            current_step_id="init-quick",
            step_results={"init-quick": {"output": {"stderr": "\n  real cause  \n"}}},
        )
        self.assertEqual(classify(state).detail, "real cause")

    def test_prefers_step_error_over_top_level_error(self):
        state = RunStateData(
            status="failed",
            current_step_id="init-quick",
            step_results={"init-quick": {"output": {}, "error": "step boom"}},
            error="top boom",
        )
        self.assertEqual(classify(state).detail, "step boom")

    def test_falls_back_to_top_level_error_without_step_output(self):
        state = RunStateData(
            status="failed",
            current_step_id="init-quick",
            step_results={},
            error="top boom",
        )
        self.assertEqual(classify(state).detail, "top boom")

    def test_falls_back_to_generic_without_any_error(self):
        state = RunStateData(status="failed", current_step_id="init-quick", step_results={})
        self.assertEqual(classify(state).detail, "Engine status: failed")

    def test_missing_state_falls_back_to_generic(self):
        self.assertEqual(_failure_detail(None, "failed"), "Engine status: failed")

    def test_read_only_failure_uses_step_output(self):
        state = RunStateData(
            status="failed",
            current_step_id="init-quick",
            step_results={"init-quick": {"output": {"stderr": "read-only cause"}}},
        )
        self.assertEqual(classify(state, read_only=True).detail, "read-only cause")

    def test_oversized_output_is_bounded(self):
        huge = "x" * (FAILURE_DETAIL_LIMIT + 500)
        state = RunStateData(
            status="failed",
            current_step_id="init-quick",
            step_results={"init-quick": {"output": {"stderr": huge}}},
        )
        detail = classify(state).detail
        self.assertLessEqual(len(detail), FAILURE_DETAIL_LIMIT + 1)
        self.assertTrue(detail.endswith("…"))


class StreamFallbackTests(unittest.TestCase):
    def test_no_readable_state_shows_only_a_bounded_normalized_diagnostic(self):
        for state in (None, RunStateData()):
            with self.subTest(state=state):
                lines = ["obsolete"] + [""] * (STREAM_TAIL_LINES - 2)
                lines.extend(("x" * 3000, "\x1b[31mInvalid project input\x1b[0m"))
                outcome = classify(state, stream_tail=lines)
                self.assertIs(outcome.kind, OutcomeKind.FAILURE)
                self.assertEqual(outcome.engine_status, "initializing")
                self.assertEqual(outcome.detail_label, STREAM_DETAIL_LABEL)
                self.assertTrue(outcome.detail.startswith("… "))
                self.assertTrue(outcome.detail.endswith("\nInvalid project input"))
                self.assertNotIn("obsolete", outcome.detail)
                self.assertLessEqual(len(outcome.detail), FAILURE_DETAIL_LIMIT)
                self.assertNotIn("\x1b", outcome.detail)

    def test_no_state_without_output_keeps_the_generic_outcome(self):
        outcome = classify(None, stream_tail=("", "  "))
        self.assertEqual(outcome.detail, "The engine process exited without a terminal run state.")
        self.assertEqual(outcome.detail_label, "")
        self.assertIsNone(classify(None, read_only=True, stream_tail=("not owned",)))

    def _failed_command_state(self, **result):
        return RunStateData(
            status="failed",
            current_step_id="finish",
            step_results={"finish": {"type": "command", **result}},
        )

    def test_uses_stream_when_step_output_blank(self):
        state = self._failed_command_state(output={"stdout": "", "stderr": ""})
        outcome = classify(state, stream_tail=["PR creation failed", "exit 1"])
        self.assertIs(outcome.kind, OutcomeKind.FAILURE)
        self.assertEqual(outcome.detail, "PR creation failed\nexit 1")
        self.assertEqual(outcome.detail_label, STREAM_DETAIL_LABEL)

    def test_captured_output_wins_over_stream(self):
        state = RunStateData(
            status="failed",
            current_step_id="init-quick",
            step_results={
                "init-quick": {
                    "type": "command",
                    "output": {"stderr": "captured stderr", "stdout": "captured stdout"},
                }
            },
        )
        outcome = classify(state, stream_tail=["stream noise"])
        self.assertEqual(outcome.detail, "captured stderr")
        self.assertEqual(outcome.detail_label, "")

    def test_captured_stdout_wins_when_stderr_is_blank(self):
        state = self._failed_command_state(
            output={"stderr": " \n ", "stdout": "  captured stdout  "}
        )
        outcome = classify(state, stream_tail=["stream noise"])
        self.assertEqual(outcome.detail, "captured stdout")
        self.assertEqual(outcome.detail_label, "")

    def test_integration_uses_stream_when_capture_is_missing(self):
        state = RunStateData(
            status="failed",
            current_step_id="integrate",
            step_results={"integrate": {"type": "integration", "error": "persisted error"}},
        )
        outcome = classify(state, stream_tail=["integration diagnostic"])
        self.assertIs(outcome.kind, OutcomeKind.FAILURE)
        self.assertEqual(outcome.detail, "integration diagnostic")
        self.assertEqual(outcome.detail_label, STREAM_DETAIL_LABEL)

    def test_whitespace_capture_allows_command_stream(self):
        state = self._failed_command_state(
            output={"stderr": "\n ", "stdout": "\t"}, error="persisted error"
        )
        outcome = classify(state, stream_tail=["command diagnostic"])
        self.assertEqual(outcome.detail, "command diagnostic")
        self.assertEqual(outcome.detail_label, STREAM_DETAIL_LABEL)

    def test_stream_wins_over_generic_step_error(self):
        state = self._failed_command_state(error="Command exited with code 1")
        outcome = classify(state, stream_tail=["real cause"])
        self.assertEqual(outcome.detail, "real cause")
        self.assertEqual(outcome.detail_label, STREAM_DETAIL_LABEL)

    def test_no_stream_falls_back_to_step_error(self):
        state = self._failed_command_state(error="Command exited with code 1")
        outcome = classify(state, stream_tail=[])
        self.assertEqual(outcome.detail, "Command exited with code 1")
        self.assertEqual(outcome.detail_label, "")

    def test_top_level_error_kept_without_step_result(self):
        state = RunStateData(status="failed", current_step_id="finish", step_results={}, error="boom")
        outcome = classify(state, stream_tail=["stream noise"])
        self.assertEqual(outcome.detail, "boom")
        self.assertEqual(outcome.detail_label, "")

    def test_blank_stream_lines_are_ignored(self):
        state = self._failed_command_state(
            output={"stdout": "  ", "stderr": ""}, error="persisted diagnostic"
        )
        outcome = classify(state, stream_tail=["  ", "\t", "\n", ""])
        self.assertEqual(outcome.detail, "persisted diagnostic")
        self.assertEqual(outcome.detail_label, "")

    def test_invisible_stream_content_uses_persisted_fallback(self):
        state = self._failed_command_state(error="persisted diagnostic")
        for invisible in ("\u200b", "\u200d", "\ufeff", "\u0301"):
            with self.subTest(invisible=invisible):
                outcome = classify(state, stream_tail=[invisible])
                self.assertEqual(outcome.detail, "persisted diagnostic")
                self.assertEqual(outcome.detail_label, "")

    def test_final_stream_is_required_only_when_it_can_change_failure_detail(self):
        eligible = self._failed_command_state(output={"stderr": " ", "stdout": ""})
        self.assertTrue(requires_final_stream(eligible, "failed"))

        cases = (
            (self._failed_command_state(output={"stderr": "captured", "stdout": ""}), "failed"),
            (
                RunStateData(
                    status="failed",
                    current_step_id="finish",
                    step_results={"finish": {"type": "shell", "output": {}}},
                ),
                "failed",
            ),
            (self._failed_command_state(output={}), "aborted"),
            (None, "failed"),
        )
        for state, persisted in cases:
            with self.subTest(state=state, persisted=persisted):
                self.assertFalse(requires_final_stream(state, persisted))

    def test_ineligible_step_types_keep_persisted_error(self):
        for step_type in ("shell", "other", None):
            with self.subTest(step_type=step_type):
                result = {"error": "persisted diagnostic"}
                if step_type is not None:
                    result["type"] = step_type
                state = RunStateData(
                    status="failed",
                    current_step_id="finish",
                    step_results={"finish": result},
                )
                outcome = classify(state, stream_tail=["stream diagnostic"])
                self.assertIs(outcome.kind, OutcomeKind.FAILURE)
                self.assertEqual(outcome.detail, "persisted diagnostic")
                self.assertEqual(outcome.detail_label, "")

    def test_aborted_persisted_status_ignores_command_stream(self):
        state = RunStateData(
            status="aborted",
            current_step_id="finish",
            step_results={"finish": {"type": "command", "error": "persisted abort"}},
        )
        outcome = classify(state, stream_tail=["stream diagnostic"])
        self.assertIs(outcome.kind, OutcomeKind.FAILURE)
        self.assertEqual(outcome.detail, "persisted abort")
        self.assertEqual(outcome.detail_label, "")

    def test_completed_and_user_aborted_outcomes_ignore_stream(self):
        completed = RunStateData(
            status="completed",
            current_step_id="finish",
            step_results={"finish": {"type": "command", "error": "persisted error"}},
        )
        success = classify(completed, stream_tail=["stream diagnostic"])
        self.assertIs(success.kind, OutcomeKind.SUCCESS)
        self.assertEqual(success.detail_label, "")

        failed = self._failed_command_state(error="persisted error")
        aborted = classify_outcome(
            contract_error=None,
            abort_requested=True,
            reaped=True,
            state=failed,
            stream_tail=["stream diagnostic"],
        )
        self.assertIs(aborted.kind, OutcomeKind.ABORT)
        self.assertEqual(aborted.detail, "Aborted by you. The engine is no longer running.")
        self.assertEqual(aborted.detail_label, "")

    def test_unconfirmed_output_drain_falls_back_to_persisted_detail(self):
        state = self._failed_command_state(error="persisted diagnostic")
        outcome = classify(state, stream_tail=["partial diagnostic"], output_drained=False)
        self.assertEqual(outcome.detail, "persisted diagnostic")
        self.assertEqual(outcome.detail_label, "")

    def test_read_only_ignores_stream(self):
        state = self._failed_command_state(output={"stdout": "", "stderr": ""})
        outcome = classify(state, read_only=True, stream_tail=["live cause"])
        self.assertEqual(outcome.detail, "Engine status: failed")
        self.assertEqual(outcome.detail_label, "")

    def test_stream_tail_is_line_bounded(self):
        lines = [f"line {index}" for index in range(STREAM_TAIL_LINES + 10)]
        state = self._failed_command_state(output={"stdout": "", "stderr": ""})
        detail = classify(state, stream_tail=lines).detail
        self.assertTrue(detail.startswith("… "))
        self.assertLessEqual(len(detail.splitlines()), STREAM_TAIL_LINES)
        self.assertNotIn("line 9", detail)
        self.assertTrue(detail.endswith(f"line {STREAM_TAIL_LINES + 9}"))

    def test_stream_tail_truncated_flag_emits_omission_marker_for_twenty_lines(self):
        lines = [f"line {index}" for index in range(STREAM_TAIL_LINES)]
        state = self._failed_command_state()
        outcome = classify(state, stream_tail=lines, stream_tail_truncated=True)
        self.assertTrue(outcome.detail.startswith("… line 0\n"))
        self.assertEqual(outcome.detail_label, STREAM_DETAIL_LABEL)

    def test_exactly_twenty_lines_need_no_omission_marker(self):
        lines = [f"line {index}" for index in range(STREAM_TAIL_LINES)]
        state = self._failed_command_state()
        outcome = classify(state, stream_tail=lines)
        self.assertEqual(outcome.detail, "\n".join(lines))
        self.assertEqual(outcome.detail_label, STREAM_DETAIL_LABEL)

    def test_trailing_blank_and_invisible_lines_do_not_hide_diagnostics(self):
        real = [f"real error {index}" for index in range(5)]
        trailing = ["", "   ", "\u200b", "\ufeff"] * 7
        state = self._failed_command_state(error="persisted error")
        outcome = classify(state, stream_tail=real + trailing)
        self.assertEqual(outcome.detail, "\n".join(real))
        self.assertEqual(outcome.detail_label, STREAM_DETAIL_LABEL)

    def test_stream_excerpt_is_char_bounded(self):
        newest = "NEWEST DIAGNOSTIC"
        huge = "old head " + "x" * (FAILURE_DETAIL_LIMIT + 500) + newest
        state = self._failed_command_state(output={"stdout": "", "stderr": ""})
        detail = classify(state, stream_tail=[huge]).detail
        self.assertLessEqual(len(detail), FAILURE_DETAIL_LIMIT)
        self.assertTrue(detail.startswith("… "))
        self.assertTrue(detail.endswith(newest))
        self.assertNotIn("old head", detail)

    def test_combined_line_and_character_caps_keep_newest_suffix(self):
        lines = [f"old {index}: " + "x" * 150 for index in range(STREAM_TAIL_LINES + 10)]
        lines[-1] += " NEWEST DIAGNOSTIC"
        state = self._failed_command_state()
        detail = classify(state, stream_tail=lines).detail
        self.assertLessEqual(len(detail), FAILURE_DETAIL_LIMIT)
        self.assertLessEqual(len(detail.splitlines()), STREAM_TAIL_LINES)
        self.assertTrue(detail.startswith("… "))
        self.assertTrue(detail.endswith("NEWEST DIAGNOSTIC"))
        self.assertNotIn("old 0:", detail)

    def test_failure_detail_helper_accepts_stream(self):
        state = self._failed_command_state(output={"stdout": "", "stderr": ""})
        self.assertEqual(_failure_detail(state, "failed", ["stream cause"]), "stream cause")


if __name__ == "__main__":
    unittest.main()
