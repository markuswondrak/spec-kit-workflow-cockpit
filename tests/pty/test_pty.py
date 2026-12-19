import os
import signal
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.support import requires_pty
from workflow_cockpit.engine.pty_session import PtySession
from workflow_cockpit.engine.supervisor import EngineSupervisor


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


@requires_pty
class PtyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / ".specify" / "workflows" / "runs").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_output_is_normalized_through_pty(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        script = (
            "import sys;"
            "sys.stdout.write('\\x1b[31mred\\x1b[0m\\r\\nsecond\\n');"
            "sys.stdout.flush()"
        )
        supervisor.start("run-pty", [sys.executable, "-c", script])
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))
        self.assertIn("red", supervisor.output_lines)
        self.assertIn("second", supervisor.output_lines)

    def test_reap_waits_for_final_reader_drain_without_losing_partial(self):
        entered = threading.Event()
        release = threading.Event()
        diagnostic = "final PTY diagnostic without newline"

        class HeldPtySession(PtySession):
            def __init__(self, master_fd, on_chunk, *args, **kwargs):
                def gated(data):
                    entered.set()
                    if not release.wait(5):
                        raise TimeoutError("test reader barrier was not released")
                    on_chunk(data)

                super().__init__(master_fd, gated, *args, drain_timeout=2.0, **kwargs)

        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        script = f"import sys; sys.stdout.write({diagnostic!r}); sys.stdout.flush()"
        with mock.patch("workflow_cockpit.engine.supervisor.PtySession", HeldPtySession):
            try:
                supervisor.start("run-final-drain", [sys.executable, "-c", script])
                self.assertTrue(entered.wait(5))
                self.assertFalse(supervisor.condition().reaped)
            finally:
                release.set()
            self.assertTrue(wait_for(lambda: supervisor.condition().reaped))

        condition = supervisor.condition()
        self.assertTrue(condition.output_drained)
        self.assertIn(diagnostic, condition.stream_tail)
        self.assertIn(diagnostic, supervisor.output_lines)

    def test_final_attempt_evidence_cleans_sequences_split_across_reads(self):
        class BytewisePtySession(PtySession):
            def __init__(self, master_fd, on_chunk, *args, **kwargs):
                def split_chunks(data):
                    for byte in data:
                        on_chunk(bytes((byte,)))

                super().__init__(master_fd, split_chunks, *args, **kwargs)

        diagnostic = "final visible diagnostic"
        colored = "\x1b[31m" + diagnostic + "\x1b[0m"
        script = f"import sys; sys.stdout.write({colored!r}); sys.stdout.flush()"
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        with mock.patch("workflow_cockpit.engine.supervisor.PtySession", BytewisePtySession):
            supervisor.start("run-split-ansi", [sys.executable, "-c", script])
            self.assertTrue(wait_for(lambda: supervisor.condition().reaped))

        condition = supervisor.condition()
        self.assertTrue(condition.output_drained)
        self.assertIn(diagnostic, condition.stream_tail)
        self.assertFalse(any("\x1b" in line for line in condition.stream_tail))

    def test_descendant_holding_pty_slave_times_out_promptly_and_allows_resume(self):
        pid_file = self.root / "grandchild.pid"
        script = (
            "import subprocess, sys\n"
            "from pathlib import Path\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(10)'])\n"
            f"Path({str(pid_file)!r}).write_text(str(child.pid), encoding='utf-8')\n"
            "sys.stdout.write('parent exiting with leaked slave\\n')\n"
            "sys.stdout.flush()\n"
            "raise SystemExit(1)\n"
        )
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        started = time.monotonic()
        try:
            supervisor.start("run-descendant", [sys.executable, "-c", script])
            self.assertTrue(wait_for(lambda: supervisor.condition().reaped, timeout=3.0))
            elapsed = time.monotonic() - started
            condition = supervisor.condition()
            self.assertLess(elapsed, 2.0)
            self.assertEqual(condition.exit_code, 1)
            self.assertFalse(condition.output_drained)

            supervisor.resume(
                "run-descendant",
                [sys.executable, "-c", "import sys; print('resumed ok'); sys.stdout.flush()"],
            )
            self.assertTrue(wait_for(lambda: supervisor.condition().reaped, timeout=3.0))
            resumed = supervisor.condition()
            self.assertEqual(resumed.exit_code, 0)
            self.assertTrue(resumed.output_drained)
            self.assertIn("resumed ok", resumed.stream_tail)
        finally:
            supervisor.close()
            if pid_file.exists():
                try:
                    os.kill(int(pid_file.read_text(encoding="utf-8").strip()), signal.SIGKILL)
                except (OSError, ValueError):
                    pass

    def test_abort_reaps_child_and_descendants(self):
        supervisor = EngineSupervisor(
            Path(sys.executable), self.root, grace_interrupt=2.0, grace_term=2.0
        )
        script = "import time; print('up'); time.sleep(30)"
        supervisor.start("run-abort", [sys.executable, "-c", script])
        self.assertTrue(wait_for(lambda: supervisor.verify_live()))
        supervisor.abort()
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped, timeout=6))
        self.assertFalse(supervisor.verify_live())

    def test_writepath_is_confirmed_only(self):
        # The PTY write exists but is reachable only through the supervisor's
        # verified-live ``write_input``, which the session calls after
        # confirmation; there is no ordinary key-forwarding path.
        self.assertTrue(hasattr(PtySession, "write"))
        self.assertTrue(hasattr(EngineSupervisor, "write_input"))
        self.assertFalse(hasattr(EngineSupervisor, "send_keys"))
        self.assertFalse(hasattr(EngineSupervisor, "write_keys"))


if __name__ == "__main__":
    unittest.main()
