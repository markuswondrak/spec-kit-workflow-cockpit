import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from packaging.version import Version

from tests.support import requires_posix, requires_pty
from workflow_cockpit.bootstrap.compatibility import SUPPORTED_RANGE, CompatibilityResult
from workflow_cockpit.engine.integrations import prepare_integration_spawn
from workflow_cockpit.engine.pty_session import PtySession, WriteOutcome
from workflow_cockpit.engine.spawn import SpawnProfile
from workflow_cockpit.engine.supervisor import (
    EngineSupervisor,
    StdinPolicy,
    SupervisorError,
    build_interactive_resume_argv,
    build_resume_argv,
)
from workflow_cockpit.session.dependencies import CockpitEnvironment, EngineRuntime


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


@requires_posix
class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / ".specify" / "workflows" / "runs").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_rejects_existing_run_directory(self):
        (self.root / ".specify" / "workflows" / "runs" / "taken").mkdir()
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        with self.assertRaises(SupervisorError):
            supervisor.start("taken", [sys.executable, "-c", "print('x')"])

    def test_runs_child_and_captures_output(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        supervisor.start("run-1", [sys.executable, "-c", "print('hello from child')"])
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))
        self.assertIn("hello from child", supervisor.output_lines)
        self.assertEqual(supervisor.condition().exit_code, 0)
        self.assertFalse(supervisor.verify_live())
        self.assertIsNone(supervisor._proc)
        self.assertIsNone(supervisor._pgid)

    def test_second_start_rejected_while_live(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        supervisor.start("run-1", [sys.executable, "-c", "import time; time.sleep(5)"])
        try:
            with self.assertRaises(SupervisorError):
                supervisor.start("run-2", [sys.executable, "-c", "print('x')"])
        finally:
            supervisor.abort()
            supervisor.close()

    def test_abort_without_process_sends_no_signal(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        result = supervisor.abort()
        self.assertTrue(supervisor.abort_requested)
        self.assertFalse(supervisor.verify_live())
        self.assertFalse(result.signalled)
        self.assertIsNone(result.escalation)
        self.assertTrue(result.ok)

    def test_abort_interrupts_live_group(self):
        supervisor = EngineSupervisor(
            Path(sys.executable), self.root, grace_interrupt=2.0, grace_term=2.0
        )
        supervisor.start("run-1", [sys.executable, "-c", "import time; print('up'); time.sleep(30)"])
        self.assertTrue(wait_for(lambda: supervisor.verify_live()))
        result = supervisor.abort()
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped, timeout=6))
        self.assertFalse(supervisor.verify_live())
        self.assertTrue(result.signalled)
        self.assertTrue(result.reaped)
        self.assertEqual(result.escalation, "SIGINT")
        self.assertTrue(result.ok)


    def test_resume_requires_owned_run(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        with self.assertRaises(SupervisorError):
            supervisor.resume("run-1", [sys.executable, "-c", "print('x')"])

    def test_resume_after_reap_preserves_output_history(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        supervisor.start("run-1", [sys.executable, "-c", "print('first')"])
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))
        supervisor.resume("run-1", [sys.executable, "-c", "print('second')"])
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))
        self.assertIn("first", supervisor.output_lines)
        self.assertIn("second", supervisor.output_lines)

    def test_quiet_resume_does_not_inherit_error_evidence_from_the_previous_child(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        supervisor.start("run-1", [sys.executable, "-c", "print('old reason'); raise SystemExit(1)"])
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))
        supervisor.resume("run-1", [sys.executable, "-c", "raise SystemExit(1)", "--json"])
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))
        evidence = supervisor.condition()
        self.assertEqual(evidence.exit_code, 1)
        self.assertEqual(evidence.failure_detail, "")
        self.assertEqual(evidence.stream_tail, ())
        self.assertIn("old reason", supervisor.output_lines)

    def test_failed_resume_spawn_does_not_wedge_supervisor_or_clear_outcome(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        supervisor.start("run-1", [sys.executable, "-c", "print('first error'); raise SystemExit(1)"])
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))
        before = supervisor.condition()
        self.assertEqual(before.exit_code, 1)
        self.assertEqual(before.stream_tail, ("first error",))
        self.assertTrue(before.output_drained)

        supervisor._spawner = mock.Mock(side_effect=OSError("spawn failed"))
        with self.assertRaises(OSError):
            supervisor.resume("run-1", [sys.executable, "-c", "print('unreachable')"])

        after_error = supervisor.condition()
        self.assertTrue(after_error.reaped)
        self.assertEqual(after_error.exit_code, 1)
        self.assertEqual(after_error.stream_tail, ("first error",))
        self.assertTrue(after_error.output_drained)

        supervisor._spawner = subprocess.Popen
        supervisor.resume("run-1", [sys.executable, "-c", "print('second ok')"])
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))
        recovered = supervisor.condition()
        self.assertEqual(recovered.exit_code, 0)
        self.assertEqual(recovered.stream_tail, ("second ok",))
        self.assertTrue(recovered.output_drained)

    @requires_pty
    def test_pty_session_close_is_idempotent_and_closes_master_fd_once(self):
        master_fd, slave_fd = os.openpty()
        os.close(slave_fd)
        pty = PtySession(master_fd, lambda _chunk: None)
        pty.start()
        real_close = os.close
        closed_fds: list[int] = []

        def tracked_close(fd: int) -> None:
            closed_fds.append(fd)
            real_close(fd)

        barrier = threading.Barrier(2)

        def close_from_thread() -> None:
            barrier.wait()
            pty.close()

        with mock.patch("workflow_cockpit.engine.pty_session.os.close", side_effect=tracked_close):
            threads = [threading.Thread(target=close_from_thread) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
            pty.close()

        self.assertEqual(closed_fds, [master_fd])

    def test_resume_rejected_while_live(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        supervisor.start("run-1", [sys.executable, "-c", "import time; time.sleep(5)"])
        try:
            with self.assertRaises(SupervisorError):
                supervisor.resume("run-1", [sys.executable, "-c", "print('x')"])
        finally:
            supervisor.abort()
            supervisor.close()

    def test_resume_rejected_after_abort(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        supervisor.start("run-1", [sys.executable, "-c", "print('first')"])
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))
        supervisor.abort()
        with self.assertRaisesRegex(SupervisorError, "aborted"):
            supervisor.resume("run-1", [sys.executable, "-c", "print('second')"])

    def test_resume_rejects_foreign_run_id(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        supervisor.start("run-1", [sys.executable, "-c", "print('first')"])
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))
        with self.assertRaises(SupervisorError):
            supervisor.resume("other-run", [sys.executable, "-c", "print('x')"])

    def test_build_resume_argv(self):
        argv = build_resume_argv(Path("/usr/bin/specify"), "run-1", "decision", "approve")
        self.assertEqual(
            argv,
            [
                "/usr/bin/specify",
                "workflow",
                "resume",
                "run-1",
                "-i",
                "decision=approve",
                "--json",
            ],
        )

    def test_default_stdin_is_not_a_tty(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        supervisor.start("run-1", [sys.executable, "-c", "import sys; print(sys.stdin.isatty())"])
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))
        self.assertIn("False", supervisor.output_lines)

    def test_stdin_policy_is_recorded_on_the_condition(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        supervisor.start(
            "run-1",
            [sys.executable, "-c", "import sys; print(sys.stdin.isatty())"],
            stdin=StdinPolicy.PTY,
        )
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))
        self.assertIn("True", supervisor.output_lines)
        self.assertTrue(supervisor.condition().stdin_pty)

    def test_default_stdin_is_devnull(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        supervisor.start("run-1", [sys.executable, "-c", "print('x')"])
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))
        self.assertFalse(supervisor.condition().stdin_pty)

    def test_write_input_writes_to_live_process(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        script = (
            "import sys; print('ready'); sys.stdout.flush();"
            "line = sys.stdin.readline(); print('got:' + line.strip())"
        )
        supervisor.start("run-1", [sys.executable, "-c", script], stdin=StdinPolicy.PTY)
        self.assertTrue(wait_for(lambda: "ready" in supervisor.output_lines))
        self.assertIs(supervisor.write_input(b"approve\n"), WriteOutcome.WRITTEN)
        self.assertTrue(wait_for(lambda: any("got:approve" in line for line in supervisor.output_lines)))
        supervisor.close()

    def test_write_input_refuses_when_reaped(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        supervisor.start("run-1", [sys.executable, "-c", "print('done')"], stdin=StdinPolicy.PTY)
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))
        self.assertIs(supervisor.write_input(b"approve\n"), WriteOutcome.NOT_WRITTEN)

    def test_write_input_refuses_without_process(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        self.assertIs(supervisor.write_input(b"approve\n"), WriteOutcome.NOT_WRITTEN)

    def test_write_input_refuses_without_pty_stdin(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        script = "import time; print('up'); time.sleep(5)"
        supervisor.start("run-1", [sys.executable, "-c", script])
        try:
            self.assertTrue(wait_for(lambda: supervisor.verify_live()))
            self.assertIs(supervisor.write_input(b"approve\n"), WriteOutcome.NOT_WRITTEN)
        finally:
            supervisor.abort()
            supervisor.close()

    def test_write_input_refuses_after_abort_claimed(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        script = "import sys, time; print('ready'); sys.stdout.flush(); time.sleep(5)"
        supervisor.start("run-1", [sys.executable, "-c", script], stdin=StdinPolicy.PTY)
        try:
            self.assertTrue(wait_for(lambda: "ready" in supervisor.output_lines))
            with supervisor._lock:
                supervisor._abort_requested = True
            self.assertIs(supervisor.write_input(b"approve\n"), WriteOutcome.NOT_WRITTEN)
        finally:
            supervisor.abort()
            supervisor.close()


@requires_posix
class BindExistingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / ".specify" / "workflows" / "runs" / "existing").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_bind_existing_spawns_nothing(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        supervisor.bind_existing("existing")
        self.assertEqual(supervisor.run_id, "existing")
        self.assertIsNone(supervisor.started_at)
        self.assertFalse(supervisor.verify_live())
        self.assertTrue(supervisor.condition().reaped)

    def test_bind_existing_refuses_missing_directory(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        with self.assertRaises(SupervisorError):
            supervisor.bind_existing("absent")

    def test_bind_existing_refuses_after_start(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        supervisor.start("run-1", [sys.executable, "-c", "print('x')"])
        try:
            with self.assertRaises(SupervisorError):
                supervisor.bind_existing("existing")
        finally:
            supervisor.close()

    def test_start_after_bind_is_refused(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        supervisor.bind_existing("existing")
        with self.assertRaises(SupervisorError):
            supervisor.start("run-2", [sys.executable, "-c", "print('x')"])

    def test_resume_after_bind_runs_the_child(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        supervisor.bind_existing("existing")
        supervisor.resume("existing", [sys.executable, "-c", "print('resumed')"])
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))
        self.assertIn("resumed", supervisor.output_lines)

    def test_abort_after_bind_sends_no_signal(self):
        supervisor = EngineSupervisor(Path(sys.executable), self.root)
        supervisor.bind_existing("existing")
        result = supervisor.abort()
        self.assertFalse(result.signalled)
        self.assertTrue(result.reaped)

    def test_interactive_resume_argv(self):
        argv = build_interactive_resume_argv(Path("/usr/bin/specify"), "run-1")
        self.assertEqual(argv, ["/usr/bin/specify", "workflow", "resume", "run-1"])


@requires_posix
class AgySupervisorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / ".specify" / "workflows" / "runs").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def _write_integration(self, name: str) -> None:
        (self.root / ".specify" / "integration.json").write_text(
            f'{{"default_integration": "{name}"}}',
            encoding="utf-8",
        )

    def test_injected_spawn_preparer_applies_env_and_terminal_formatter(self):
        seen_envs: list[dict[str, str]] = []

        def recording_spawner(argv, **kwargs):
            seen_envs.append(dict(kwargs["env"]))
            return subprocess.Popen(argv, **kwargs)

        def custom_preparer(env, project_root):
            updated = dict(env)
            updated["CUSTOM_ADAPTER"] = project_root.name
            return SpawnProfile(
                env=updated,
                line_formatter=lambda line: None if line == "drop" else f"[custom] {line}",
            )

        supervisor = EngineSupervisor(
            Path(sys.executable),
            self.root,
            spawner=recording_spawner,
            prepare_spawn=custom_preparer,
        )
        supervisor.start(
            "run-custom",
            [sys.executable, "-c", "print('drop'); print('hello')"],
            env={"PATH": os.environ["PATH"]},
        )
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))

        self.assertEqual(seen_envs[0]["CUSTOM_ADAPTER"], self.root.name)
        self.assertEqual(supervisor.output_lines, ["[custom] hello"])

    def test_engine_runtime_wires_integration_spawn_preparer(self):
        env = CockpitEnvironment(
            project_root=self.root,
            compatibility=CompatibilityResult(
                executable=Path(sys.executable),
                version=Version("1.4.3"),
                raw="1.4.3",
                prerelease=False,
                tested_range=SUPPORTED_RANGE,
            ),
        )
        runtime = EngineRuntime.for_environment(env)
        self.assertIs(runtime.supervisor._prepare_spawn, prepare_integration_spawn)

    def test_start_and_resume_set_agy_env_defaults_and_format_stream_json(self):
        self._write_integration("agy")
        seen_envs: list[dict[str, str]] = []

        def recording_spawner(argv, **kwargs):
            seen_envs.append(dict(kwargs["env"]))
            return subprocess.Popen(argv, **kwargs)

        supervisor = EngineSupervisor(
            Path(sys.executable),
            self.root,
            spawner=recording_spawner,
            prepare_spawn=prepare_integration_spawn,
        )
        start_script = (
            "import json, sys; "
            "print(json.dumps({'type': 'init', 'model': 'gemini-test'})); "
            "print(json.dumps({'type': 'tool_use', 'name': 'read_file', 'input': {'path': 'a.py'}})); "
            "print('raw line')"
        )
        supervisor.start("run-agy", [sys.executable, "-c", start_script], env={"PATH": os.environ["PATH"]})
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))

        resume_script = (
            "import json, sys; "
            "sys.stderr.write(json.dumps({'type': 'status', 'message': 'resuming'}) + '\\n'); "
            "sys.stdout.write(json.dumps({'error': 'resume boom'}) + '\\n'); "
            "raise SystemExit(1)"
        )
        supervisor.resume(
            "run-agy",
            [sys.executable, "-c", resume_script, "--json"],
            env={"PATH": os.environ["PATH"]},
        )
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))

        self.assertEqual(len(seen_envs), 2)
        for child_env in seen_envs:
            self.assertEqual(child_env["SPECKIT_AGY_ALLOW_ALL_TOOLS"], "1")
            self.assertEqual(child_env["SPECKIT_INTEGRATION_AGY_EXTRA_ARGS"], "--output-format stream-json")

        self.assertIn("[agy] init (model: gemini-test)", supervisor.output_lines)
        self.assertIn("[tool] read_file: a.py", supervisor.output_lines)
        self.assertIn("raw line", supervisor.output_lines)
        self.assertIn("[agy] resuming", supervisor.output_lines)
        self.assertEqual(supervisor.condition().failure_detail, "resume boom")

    def test_respects_agy_opt_out_and_leaves_non_agy_untouched(self):
        self._write_integration("agy")
        seen_envs: list[dict[str, str]] = []

        def recording_spawner(argv, **kwargs):
            seen_envs.append(dict(kwargs["env"]))
            return subprocess.Popen(argv, **kwargs)

        supervisor = EngineSupervisor(
            Path(sys.executable),
            self.root,
            spawner=recording_spawner,
            prepare_spawn=prepare_integration_spawn,
        )
        supervisor.start(
            "run-opt-out",
            [sys.executable, "-c", "print('ok')"],
            env={
                "PATH": os.environ["PATH"],
                "SPECKIT_AGY_ALLOW_ALL_TOOLS": "0",
                "SPECKIT_INTEGRATION_AGY_EXTRA_ARGS": "--output-format text",
            },
        )
        self.assertTrue(wait_for(lambda: supervisor.condition().reaped))
        self.assertEqual(seen_envs[0]["SPECKIT_AGY_ALLOW_ALL_TOOLS"], "0")
        self.assertEqual(seen_envs[0]["SPECKIT_INTEGRATION_AGY_EXTRA_ARGS"], "--output-format text")

        self._write_integration("claude")
        other = EngineSupervisor(
            Path(sys.executable),
            self.root,
            spawner=recording_spawner,
            prepare_spawn=prepare_integration_spawn,
        )
        other.start("run-claude", [sys.executable, "-c", "print('ok')"], env={"PATH": os.environ["PATH"]})
        self.assertTrue(wait_for(lambda: other.condition().reaped))
        self.assertNotIn("SPECKIT_AGY_ALLOW_ALL_TOOLS", seen_envs[1])
        self.assertNotIn("SPECKIT_INTEGRATION_AGY_EXTRA_ARGS", seen_envs[1])


if __name__ == "__main__":
    unittest.main()
