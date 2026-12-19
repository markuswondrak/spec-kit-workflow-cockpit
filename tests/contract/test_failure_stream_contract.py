"""Contract tests for bounded live-stream failure summaries over real PTY runs."""

from __future__ import annotations

import json
import os
import signal
import stat
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from tests.support import (
    FakeGit,
    compatibility_result,
    requires_posix,
    requires_pty,
    write_registry,
    write_workflow,
)
from workflow_cockpit.engine.command_output import STREAM_TAIL_LINES
from workflow_cockpit.engine.supervisor import EngineSupervisor
from workflow_cockpit.session.cockpit_session import CockpitSession
from workflow_cockpit.session.dependencies import (
    CockpitEnvironment,
    CockpitServices,
    EngineRuntime,
)
from workflow_cockpit.session.lifecycle import STREAM_DETAIL_LABEL


def wait_for(predicate, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


@requires_posix
@requires_pty
class FailureStreamContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        write_workflow(self.root)
        write_registry(self.root)
        self.fake = self.root / "fake-specify"

    def _start_failed_engine(
        self,
        step_type: str,
        output: dict[str, str],
        *,
        stdout_payload: str = "earlier engine line\n",
        stderr_payload: str | None = None,
        leak_pid_file: Path | None = None,
    ):
        diagnostic = (
            stderr_payload
            if stderr_payload is not None
            else f"final {step_type} diagnostic without newline"
        )
        self.fake.write_text(
            f"#!{sys.executable}\n"
            "import json, os, subprocess, sys\n"
            "from pathlib import Path\n"
            "run_id = os.environ['SPECKIT_WORKFLOW_RUN_ID']\n"
            "run_dir = Path(os.environ['SPECIFY_INIT_DIR']) / '.specify/workflows/runs' / run_id\n"
            "run_dir.mkdir(parents=True, exist_ok=True)\n"
            "state = {'run_id': run_id, 'workflow_id': 'demo', 'status': 'failed', "
            "'current_step_id': 'prepare', 'error': 'persisted run error', "
            "'step_results': {'prepare': {'type': os.environ['TEST_STEP_TYPE'], "
            "'status': 'failed', 'output': json.loads(os.environ['TEST_CAPTURE']), "
            "'error': 'persisted step error'}}}\n"
            "(run_dir / 'state.json').write_text(json.dumps(state), encoding='utf-8')\n"
            "leak_file = os.environ.get('TEST_LEAK_PID_FILE')\n"
            "if leak_file:\n"
            "    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(10)'])\n"
            "    Path(leak_file).write_text(str(child.pid), encoding='utf-8')\n"
            "sys.stdout.write(os.environ['TEST_STDOUT'])\n"
            "sys.stdout.flush()\n"
            "sys.stderr.write(os.environ['TEST_DIAGNOSTIC'])\n"
            "sys.stderr.flush()\n"
            "raise SystemExit(1)\n",
            encoding="utf-8",
        )
        self.fake.chmod(self.fake.stat().st_mode | stat.S_IEXEC)
        supervisor = EngineSupervisor(self.fake, self.root)
        environment = CockpitEnvironment(
            self.root, replace(compatibility_result(), executable=self.fake)
        )
        services = replace(CockpitServices.for_environment(environment), git=FakeGit())
        session = CockpitSession(
            environment, services=services, engine=EngineRuntime(supervisor=supervisor)
        )
        self.addCleanup(session.close)
        with mock.patch.dict(
            os.environ,
            {
                "TEST_STEP_TYPE": step_type,
                "TEST_CAPTURE": json.dumps(output),
                "TEST_STDOUT": stdout_payload,
                "TEST_DIAGNOSTIC": diagnostic,
                "TEST_LEAK_PID_FILE": str(leak_pid_file) if leak_pid_file else "",
            },
        ):
            session.select("demo")
            session.start({"spec": "indexed search"})
        return session, supervisor, diagnostic

    def test_owned_command_and_integration_final_partial_diagnostic(self):
        for step_type, output in (
            ("command", {}),
            ("integration", {"stderr": " \n", "stdout": ""}),
        ):
            with self.subTest(step_type=step_type):
                session, supervisor, diagnostic = self._start_failed_engine(step_type, output)
                self.assertTrue(wait_for(lambda s=supervisor: s.condition().reaped))
                condition = supervisor.condition()
                self.assertTrue(condition.output_drained)
                self.assertIn(diagnostic, condition.stream_tail)
                final = session.snapshot()
                self.assertEqual(final.engine_status, "failed")
                self.assertEqual(final.outcome.kind.value, "failure")
                self.assertEqual(final.outcome.detail_label, STREAM_DETAIL_LABEL)
                self.assertIn(diagnostic, final.outcome.detail)
                self.assertEqual(final.output_tail, tuple(supervisor.output_lines))

    def test_more_than_twenty_lines_emits_omission_marker_and_keeps_drawer_history(self):
        emitted = [f"engine line {index}" for index in range(STREAM_TAIL_LINES + 5)]
        stdout_payload = "\n".join(emitted) + "\n"
        session, supervisor, _diagnostic = self._start_failed_engine(
            "command", {}, stdout_payload=stdout_payload, stderr_payload=""
        )
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))
        condition = supervisor.condition()
        self.assertTrue(condition.output_drained)
        self.assertTrue(condition.stream_tail_truncated)
        final = session.snapshot()
        self.assertEqual(final.outcome.detail_label, STREAM_DETAIL_LABEL)
        self.assertTrue(final.outcome.detail.startswith("… "))
        self.assertNotIn("engine line 4", final.outcome.detail)
        self.assertTrue(final.outcome.detail.endswith(f"engine line {STREAM_TAIL_LINES + 4}"))
        self.assertEqual(len(final.outcome.detail.splitlines()), STREAM_TAIL_LINES)
        self.assertIn("engine line 0", final.output_tail)
        self.assertIn(f"engine line {STREAM_TAIL_LINES + 4}", final.output_tail)

    def test_trailing_blank_lines_do_not_hide_diagnostics_through_supervisor(self):
        real = [f"real cause {index}" for index in range(5)]
        trailing = ["", "   ", "\u200b"] * 10
        stdout_payload = "\n".join(real + trailing) + "\n"
        session, supervisor, _diagnostic = self._start_failed_engine(
            "command", {}, stdout_payload=stdout_payload, stderr_payload=""
        )
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))
        condition = supervisor.condition()
        self.assertTrue(condition.output_drained)
        self.assertFalse(condition.stream_tail_truncated)
        final = session.snapshot()
        self.assertEqual(final.outcome.detail_label, STREAM_DETAIL_LABEL)
        self.assertEqual(final.outcome.detail, "\n".join(real))

    def test_unconfirmed_reader_drain_uses_persisted_step_detail(self):
        pid_file = self.root / "leaked-grandchild.pid"
        started = time.monotonic()
        try:
            session, supervisor, diagnostic = self._start_failed_engine(
                "command", {}, leak_pid_file=pid_file
            )
            self.assertTrue(wait_for(lambda: supervisor.condition().reaped, timeout=3.0))
            self.assertLess(time.monotonic() - started, 2.0)
            condition = supervisor.condition()
            self.assertFalse(condition.output_drained)
            final = session.snapshot()
            self.assertEqual(final.engine_status, "failed")
            self.assertEqual(final.outcome.kind.value, "failure")
            self.assertEqual(final.outcome.detail, "persisted step error")
            self.assertEqual(final.outcome.detail_label, "")
            self.assertNotIn(diagnostic, final.outcome.detail)

            supervisor.resume(
                final.run_id,
                [sys.executable, "-c", "import sys; print('resumed after timeout'); sys.stdout.flush()"],
            )
            self.assertTrue(wait_for(lambda: supervisor.condition().reaped, timeout=3.0))
            resumed = supervisor.condition()
            self.assertTrue(resumed.output_drained)
            self.assertIn("resumed after timeout", resumed.stream_tail)
        finally:
            if pid_file.exists():
                try:
                    os.kill(int(pid_file.read_text(encoding="utf-8").strip()), signal.SIGKILL)
                except (OSError, ValueError):
                    pass

    def test_ineligible_failures_use_persisted_detail_without_stream_label(self):
        cases = (
            ("shell", {}, "persisted step error"),
            ("unknown", {}, "persisted step error"),
            ("command", {"stderr": "captured stderr"}, "captured stderr"),
            ("command", {"stdout": "captured stdout"}, "captured stdout"),
        )
        for step_type, output, expected in cases:
            with self.subTest(step_type=step_type, output=output):
                session, supervisor, diagnostic = self._start_failed_engine(step_type, output)
                self.assertTrue(wait_for(lambda s=supervisor: s.condition().reaped))
                snapshot = session.snapshot()
                self.assertTrue(snapshot.terminal)
                self.assertEqual(snapshot.outcome.detail, expected)
                self.assertEqual(snapshot.outcome.detail_label, "")
                self.assertNotIn(diagnostic, snapshot.outcome.detail)


if __name__ == "__main__":
    unittest.main()
