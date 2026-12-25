"""Own at most one engine process group and abort only a verified live group."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .command_output import CommandOutput, CommandOutputResult
from .normalizer import OutputNormalizer
from .pty_session import DrainResult, PtySession, WriteOutcome
from .spawn import SpawnPreparer, SpawnProfile


class SupervisorError(Exception):
    """Raised for invalid supervisor lifecycle calls."""


class StdinPolicy(str, Enum):
    """The stdin transport chosen for one spawned child.

    ``DEVNULL`` keeps ``sys.stdin.isatty()`` false so a declared gate pauses
    instead of prompting (structured resume owns it). ``PTY`` attaches the
    child's stdin to the managed PTY so a non-verdict gate prompts in-process
    and can be decided by one guarded write.
    """

    DEVNULL = "devnull"
    PTY = "pty"


@dataclass(frozen=True)
class ProcessCondition:
    live: bool
    exit_code: int | None
    reaped: bool
    aborting: bool
    stdin_pty: bool = False
    command: str | None = None
    stream_tail: tuple[str, ...] = ()
    stream_tail_truncated: bool = False
    output_drained: bool = True
    failure_detail: str = ""


@dataclass(frozen=True)
class AbortResult:
    """Explicit outcome of one bounded Abort attempt.

    ``signalled`` records whether a verified live group received a signal;
    ``reaped`` whether the owned child was reaped before the bounds elapsed;
    ``escalation`` the highest signal used, if any. ``ok`` is false only when a
    live group was signalled but the child was not reaped within the bounds, so
    a caller can report an unsuccessful best-effort cleanup and exit.
    """

    signalled: bool = False
    reaped: bool = False
    escalation: str | None = None

    @property
    def ok(self) -> bool:
        return self.reaped or not self.signalled


def build_run_argv(
    executable: Path, workflow_id: str, input_argv: Sequence[str]
) -> list[str]:
    return [str(executable), "workflow", "run", workflow_id, *input_argv]


def build_resume_argv(
    executable: Path, run_id: str, verdict_input: str, choice: str
) -> list[str]:
    """Structured resume: one verdict input and a JSON reply on stdout."""
    return [
        str(executable),
        "workflow",
        "resume",
        run_id,
        "-i",
        f"{verdict_input}={choice}",
        "--json",
    ]


def build_interactive_resume_argv(executable: Path, run_id: str) -> list[str]:
    """Interactive resume: no verdict input; the choice is written over the PTY."""
    return [str(executable), "workflow", "resume", run_id]


class EngineSupervisor:
    """Own one engine child under a PTY and its own process group."""

    def __init__(
        self,
        executable: Path,
        project_root: Path,
        *,
        grace_interrupt: float = 5.0,
        grace_term: float = 3.0,
        normalizer: OutputNormalizer | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        spawner: Callable[..., subprocess.Popen] | None = None,
        stdin: StdinPolicy = StdinPolicy.DEVNULL,
        prepare_spawn: SpawnPreparer | None = None,
    ) -> None:
        self.executable = Path(executable)
        self.project_root = Path(project_root)
        self.grace_interrupt = grace_interrupt
        self.grace_term = grace_term
        self.normalizer = normalizer or OutputNormalizer()
        self._clock = clock
        self._sleep = sleeper
        self._spawner = spawner or subprocess.Popen
        self._prepare_spawn = prepare_spawn
        #: Default stdin policy for spawns that do not override it. The active
        #: policy is also recorded on each spawn and surfaced in the condition.
        self._default_stdin = StdinPolicy(stdin)

        self._lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._pgid: int | None = None
        self._pty: PtySession | None = None
        self._output: CommandOutput | None = None
        self._stream_tail: tuple[str, ...] = ()
        self._stream_tail_truncated = False
        self._output_drained = False
        self._failure_detail = ""
        self._run_id: str | None = None
        self._reaped_event = threading.Event()
        self._exit_code: int | None = None
        self._abort_requested = False
        self._started_at: float | None = None
        self._command_kind: str | None = None
        self._stdin_policy = self._default_stdin

    @property
    def run_id(self) -> str | None:
        return self._run_id

    @property
    def started_at(self) -> float | None:
        return self._started_at

    @property
    def exit_code(self) -> int | None:
        return self._exit_code

    @property
    def abort_requested(self) -> bool:
        return self._abort_requested

    @property
    def output_lines(self) -> list[str]:
        return self.normalizer.lines

    @property
    def partial_line(self) -> str:
        output = self._output
        return output.partial if output is not None else ""

    @property
    def output_emitted(self) -> int:
        return self.normalizer.emitted

    def _run_dir(self, run_id: str) -> Path:
        return self.project_root / ".specify" / "workflows" / "runs" / run_id

    def start(
        self,
        run_id: str,
        argv: Sequence[str],
        *,
        stdin: StdinPolicy | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        with self._lock:
            if self._proc is not None and not self._reaped_event.is_set():
                raise SupervisorError("An engine process is already active.")
            if self._run_id is not None:
                raise SupervisorError("This supervisor has already owned a process.")
            if self._run_dir(run_id).exists():
                raise SupervisorError(
                    f"Run directory already exists for {run_id!r}; refusing to reuse it."
                )
            self._spawn(run_id, argv, env, command_kind="run", stdin=stdin)

    def bind_existing(self, run_id: str) -> None:
        """Claim an existing run ID without spawning, enabling a later resume.

        Refuses when this supervisor already owns or owned a process, or when
        the run directory does not exist. No process is spawned and no run file
        is written here (FR-007, FR-009).
        """
        with self._lock:
            if self._run_id is not None or self._proc is not None or self._reaped_event.is_set():
                raise SupervisorError("This supervisor has already owned a run.")
            if not self._run_dir(run_id).is_dir():
                raise SupervisorError(f"Run directory does not exist for {run_id!r}.")
            self._run_id = run_id
            # No process is owned, so a later resume is legal immediately.
            self._reaped_event.set()

    def resume(
        self,
        run_id: str,
        argv: Sequence[str],
        *,
        stdin: StdinPolicy | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        """Spawn a resume for the already-owned run.

        Only one child may be owned at a time; the previous child must have
        been reaped. The normalizer's output history is preserved.
        """
        with self._lock:
            if self._run_id is None:
                raise SupervisorError("No run has been started to resume.")
            if self._abort_requested:
                raise SupervisorError("This supervisor aborted the run and cannot resume it.")
            if run_id != self._run_id:
                raise SupervisorError("Refusing to resume a run this supervisor does not own.")
            if self._proc is not None and not self._reaped_event.is_set():
                raise SupervisorError("An engine process is already active.")
            if not self._reaped_event.is_set():
                raise SupervisorError("The previous engine process has not exited.")
            self._spawn(run_id, argv, env, command_kind="resume", stdin=stdin)

    def _spawn(
        self,
        run_id: str,
        argv: Sequence[str],
        env: Mapping[str, str] | None,
        *,
        command_kind: str,
        stdin: StdinPolicy | None = None,
    ) -> None:
        policy = self._default_stdin if stdin is None else StdinPolicy(stdin)
        structured = command_kind == "resume" and "--json" in argv
        master_fd, slave_fd = os.openpty()
        # Default stdin is deliberately not a TTY so a declared gate pauses
        # instead of prompting (S03). With ``PTY`` the slave is the child's
        # stdin so a non-verdict gate prompts and stays alive.
        stdin_fd = slave_fd if policy is StdinPolicy.PTY else os.open(os.devnull, os.O_RDONLY)
        child_env = dict(os.environ if env is None else env)
        child_env["SPECIFY_INIT_DIR"] = str(self.project_root)
        child_env["SPECKIT_WORKFLOW_RUN_ID"] = run_id
        profile = (
            self._prepare_spawn(child_env, self.project_root)
            if self._prepare_spawn is not None
            else SpawnProfile(env=child_env)
        )
        child_env = dict(profile.env)
        try:
            proc = self._spawner(
                list(argv),
                cwd=str(self.project_root),
                env=child_env,
                stdin=stdin_fd,
                stdout=subprocess.PIPE if structured else slave_fd,
                stderr=slave_fd,
                start_new_session=True,
                close_fds=True,
            )
        except BaseException:
            os.close(master_fd)
            os.close(slave_fd)
            if stdin_fd != slave_fd:
                os.close(stdin_fd)
            raise
        os.close(slave_fd)
        if stdin_fd != slave_fd:
            os.close(stdin_fd)
        self._reaped_event = threading.Event()
        self._exit_code = None
        self._stream_tail = ()
        self._stream_tail_truncated = False
        self._output_drained = False
        self._failure_detail = ""
        self._proc = proc
        self._run_id = run_id
        self._pgid = os.getpgid(proc.pid)
        self._command_kind = command_kind
        self._stdin_policy = policy
        if self._started_at is None:
            self._started_at = self._clock()
        self._output = CommandOutput(
            self.normalizer,
            structured=structured,
            line_formatter=profile.line_formatter,
        )
        self._pty = PtySession(master_fd, self._output.terminal, stdout=proc.stdout, on_stdout=self._output.stdout)
        self._pty.start()
        threading.Thread(target=self._reap, name="cockpit-reap", daemon=True).start()

    def _reap(self) -> None:
        proc = self._proc
        if proc is None:
            return
        code = proc.wait()
        with self._lock:
            # Stop signalling immediately; wait for output outside the ownership lock.
            self._proc = None
            self._pgid = None
            pty, self._pty = self._pty, None
            output = self._output
        drain = pty.finish() if pty is not None else DrainResult(drained=False, stdout_complete=False)
        result = (
            output.finish(stdout_complete=drain.stdout_complete, failed=code != 0)
            if output is not None
            else CommandOutputResult()
        )
        with self._lock:
            self._exit_code = code
            self._stream_tail = result.stream_tail
            self._stream_tail_truncated = result.truncated
            self._output_drained = drain.drained
            self._failure_detail = result.failure_detail
            self._reaped_event.set()

    def verify_live(self) -> bool:
        with self._lock:
            proc = self._proc
            if proc is None or self._reaped_event.is_set():
                return False
            if proc.poll() is not None:
                return False
            try:
                return os.getpgid(proc.pid) == self._pgid
            except (ProcessLookupError, OSError):
                return False

    def is_live(self) -> bool:
        return self.verify_live()

    def write_input(self, data: bytes) -> WriteOutcome:
        """Write to the PTY of the current live owned process, else refuse.

        This is the only write seam, and it shares the supervisor lock with
        Abort. It rejects a write once Abort has been claimed, verifies
        liveness, and requires that the active child was spawned with PTY
        stdin, so it can never address a reaped, foreign, or non-interactive
        process. The returned classification reports complete, absent, or
        uncertain delivery.
        """
        with self._lock:
            if self._abort_requested:
                return WriteOutcome.NOT_WRITTEN
            if not self.verify_live():
                return WriteOutcome.NOT_WRITTEN
            if self._stdin_policy is not StdinPolicy.PTY:
                return WriteOutcome.NOT_WRITTEN
            pty = self._pty
            if pty is None:
                return WriteOutcome.NOT_WRITTEN
            return pty.write(data)

    def condition(self) -> ProcessCondition:
        with self._lock:
            reaped = self._reaped_event.is_set()
            return ProcessCondition(
                live=self.verify_live(),
                exit_code=self._exit_code,
                reaped=reaped,
                aborting=self._abort_requested and not reaped,
                stdin_pty=self._stdin_policy is StdinPolicy.PTY,
                command=self._command_kind if reaped else None,
                stream_tail=self._stream_tail,
                stream_tail_truncated=self._stream_tail_truncated,
                output_drained=self._output_drained,
                failure_detail=self._failure_detail,
            )

    def _wait_until_reaped(self, timeout: float) -> bool:
        return self._reaped_event.wait(timeout=timeout)

    def _signal_group(self, sig: signal.Signals) -> bool:
        with self._lock:
            if not self.verify_live():
                return False
            pgid = self._pgid
        try:
            os.killpg(pgid, sig)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return False

    def abort(self) -> AbortResult:
        """SIGINT then TERM/KILL a verified live group; otherwise record locally.

        The method stays bounded by the configured grace periods and returns an
        explicit result instead of raising, so a signal-driven shutdown can
        report an exhausted escalation as best-effort cleanup before exiting.
        """
        with self._lock:
            self._abort_requested = True
        if not self.verify_live():
            return AbortResult(signalled=False, reaped=self._reaped_event.is_set())

        signalled = self._signal_group(signal.SIGINT)
        escalation = "SIGINT" if signalled else None
        if self._wait_until_reaped(self.grace_interrupt):
            return AbortResult(signalled=signalled, reaped=True, escalation=escalation)
        if self._signal_group(signal.SIGTERM):
            signalled = True
            escalation = "SIGTERM"
            if self._wait_until_reaped(self.grace_term):
                return AbortResult(signalled=True, reaped=True, escalation=escalation)
        if self.verify_live() and self._signal_group(signal.SIGKILL):
            signalled = True
            escalation = "SIGKILL"
            self._wait_until_reaped(self.grace_term)
        return AbortResult(
            signalled=signalled,
            reaped=self._reaped_event.is_set(),
            escalation=escalation,
        )

    def close(self) -> None:
        if self.is_live():
            self.abort()
        with self._lock:
            if self._pty is not None:
                self._pty.stop_reading()
