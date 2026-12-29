"""Shared helpers for opt-in real-``pi`` contract suites.

Split from :mod:`tests.contract.test_real_pi` so every contract test module
stays under 500 lines and avoids Textual imports. Real-Pi execution is gated
strictly on an executable path in ``WORKFLOW_COCKPIT_REAL_PI`` (never ambient
PATH, never hardcoded local paths).
"""

from __future__ import annotations

import io
import json
import os
import queue
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

import yaml

from workflow_cockpit.cli import main
from workflow_cockpit.services.current_run_pointer import CurrentRunPointerWriter
from workflow_cockpit.services.run_claim import RunClaimStore, current_claim

REPO_ROOT = Path(__file__).resolve().parents[2]
EXPECTED_COMMAND = "spec-kit-cockpit"
WIDGET_KEY = "workflow-cockpit-status"
EXPECTED_READ_TOOLS = frozenset(
    {"cockpit_status", "cockpit_gate", "cockpit_feature_files", "cockpit_read_feature_file"}
)
EXPECTED_LIFECYCLE_TOOLS = frozenset({"cockpit_start", "cockpit_decide", "cockpit_abort", "cockpit_adopt"})
FORBIDDEN_AGENT_TOOLS = frozenset({"cockpit_resume", "cockpit_resume_failed", "resume", "resume_failed"})
PI_BASE_FLAGS = ("--no-session", "--approve", "--offline", "--no-mcp")

_INTERACTIVE_UI_METHODS = frozenset({"select", "confirm", "input", "editor"})
_MAX_RPC_LINES = 2000
_MAX_STDERR_BYTES = 16 * 1024

_PROBE_EXTENSION_TS = """\
import fs from "node:fs";
import path from "node:path";

export default function cockpitContractProbe(pi: any) {
  const dump = () => {
    const out = process.env.COCKPIT_PI_PROBE_OUT;
    if (!out) return;
    const payload = {
      tools: typeof pi.getAllTools === "function" ? pi.getAllTools() : [],
      commands: typeof pi.getCommands === "function" ? pi.getCommands() : [],
    };
    const tmp = path.join(path.dirname(out), `.probe-${process.pid}.tmp`);
    fs.writeFileSync(tmp, JSON.stringify(payload), "utf-8");
    fs.renameSync(tmp, out);
  };
  pi.on("session_start", async () => dump());
  pi.registerCommand("cockpit-test-probe", {
    description: "Write registered Pi tools and commands for contract tests",
    handler: async () => dump(),
  });
}
"""


def _resolve_real_pi() -> Path | None:
    raw = os.environ.get("WORKFLOW_COCKPIT_REAL_PI")
    candidate = Path(raw) if raw else None
    return candidate if candidate is not None and candidate.is_file() and os.access(candidate, os.X_OK) else None


REAL_PI = _resolve_real_pi()


def requires_real_pi(test):
    """Skip a test unless ``WORKFLOW_COCKPIT_REAL_PI`` points to an executable ``pi`` binary."""
    return unittest.skipUnless(
        REAL_PI is not None,
        "WORKFLOW_COCKPIT_REAL_PI is not set to an executable pi binary",
    )(test)


def write_cockpit_shim(bin_dir: Path) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    shim = bin_dir / "workflow-cockpit"
    shim.write_text(f"#!/bin/sh\nexec {sys.executable!r} -m workflow_cockpit \"$@\"\n", encoding="utf-8")
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return shim


class PiRpcClient:
    """Bounded JSONL RPC client for a headless ``pi --mode rpc`` subprocess."""

    def __init__(self, executable: Path, cwd: Path, probe_path: Path, env: dict[str, str]) -> None:
        cmd = [str(executable), "--mode", "rpc", *PI_BASE_FLAGS, "-e", str(probe_path)]
        self._proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self._lines: queue.Queue[str | None] = queue.Queue(maxsize=_MAX_RPC_LINES)
        self.events: list[dict[str, Any]] = []
        self._eof = False
        self._stderr_chunks: list[str] = []
        self._stderr_bytes = 0
        self._stdout_thread = threading.Thread(target=self._pump_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._pump_stderr, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    def _pump_stdout(self) -> None:
        assert self._proc.stdout is not None
        try:
            for line in self._proc.stdout:
                try:
                    self._lines.put_nowait(line)
                except queue.Full:
                    break
        finally:
            try:
                self._lines.put_nowait(None)
            except queue.Full:
                pass

    def _pump_stderr(self) -> None:
        assert self._proc.stderr is not None
        for chunk in iter(lambda: self._proc.stderr.read(1024), ""):
            if self._stderr_bytes < _MAX_STDERR_BYTES:
                self._stderr_chunks.append(chunk[: _MAX_STDERR_BYTES - self._stderr_bytes])
                self._stderr_bytes += len(chunk)

    @property
    def stderr_text(self) -> str:
        return "".join(self._stderr_chunks)

    def _write_frame(self, frame: dict[str, Any]) -> None:
        assert self._proc.stdin is not None
        self._proc.stdin.write(json.dumps(frame) + "\n")
        self._proc.stdin.flush()

    def _record_event(self, message: dict[str, Any]) -> None:
        if message.get("type") != "response" and len(self.events) < _MAX_RPC_LINES:
            self.events.append(message)

    def _read_message(self, timeout: float) -> dict[str, Any] | None:
        if self._eof:
            return None
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty:
                return None
            if line is None:
                self._eof = True
                return None
            if not (stripped := line.strip()):
                continue
            try:
                message = json.loads(stripped)
            except ValueError:
                continue
            if isinstance(message, dict):
                return message
        return None

    def send_ui_response(
        self,
        request_id: str,
        *,
        value: str | None = None,
        confirmed: bool | None = None,
        cancelled: bool = False,
    ) -> None:
        payload: dict[str, Any] = {"type": "extension_ui_response", "id": request_id}
        if cancelled:
            payload["cancelled"] = True
        elif confirmed is not None:
            payload["confirmed"] = confirmed
        elif value is not None:
            payload["value"] = value
        else:
            payload["cancelled"] = True
        self._write_frame(payload)

    def start_request(self, req_id: str, payload: dict[str, Any]) -> None:
        self._write_frame({"id": req_id, **payload})

    def wait_for_response(
        self, req_id: str, *, timeout: float = 20.0, auto_cancel_ui: bool = False
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            message = self._read_message(remaining)
            if message is None:
                if self._eof:
                    raise RuntimeError(
                        f"Pi exited (code={self._proc.poll()}) before answering {req_id!r}. stderr={self.stderr_text!r}"
                    )
                continue
            if message.get("type") == "response" and message.get("id") == req_id:
                return message
            self._record_event(message)
            if (
                auto_cancel_ui
                and message.get("type") == "extension_ui_request"
                and message.get("method") in _INTERACTIVE_UI_METHODS
                and isinstance(message.get("id"), str)
            ):
                self.send_ui_response(message["id"], cancelled=True)
        raise TimeoutError(f"Timed out waiting for Pi RPC response {req_id!r}. stderr={self.stderr_text!r}")

    def request(
        self, req_id: str, payload: dict[str, Any], *, timeout: float = 20.0, auto_cancel_ui: bool = False
    ) -> dict[str, Any]:
        self.start_request(req_id, payload)
        return self.wait_for_response(req_id, timeout=timeout, auto_cancel_ui=auto_cancel_ui)

    def drain_events(self, *, duration: float = 0.0) -> list[dict[str, Any]]:
        deadline = time.monotonic() + duration
        while True:
            remaining = max(0.0, deadline - time.monotonic())
            message = self._read_message(remaining if remaining > 0 else 0.02)
            if message is None:
                if time.monotonic() >= deadline:
                    return list(self.events)
                continue
            self._record_event(message)

    def wait_for_event(
        self,
        predicate: Callable[[dict[str, Any]], bool],
        *,
        timeout: float = 15.0,
        description: str = "matching event",
        start_index: int = 0,
    ) -> dict[str, Any]:
        for existing in self.events[start_index:]:
            if predicate(existing):
                return existing
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            message = self._read_message(remaining)
            if message is None:
                if self._eof:
                    raise RuntimeError(
                        f"Pi exited (code={self._proc.poll()}) before {description}. "
                        f"events={self.events!r} stderr={self.stderr_text!r}"
                    )
                continue
            self._record_event(message)
            if message.get("type") != "response" and predicate(message):
                return message
        raise TimeoutError(
            f"Timed out waiting for Pi RPC {description}. events={self.events!r} stderr={self.stderr_text!r}"
        )

    def close(self) -> None:
        try:
            if self._proc.stdin is not None:
                self._proc.stdin.close()
        except OSError:
            pass
        try:
            self._proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait(timeout=5.0)
        self._stdout_thread.join(timeout=1.0)
        self._stderr_thread.join(timeout=1.0)


class RealPiTestCase(unittest.TestCase):
    """Shared temp Spec Kit project + Pi harness setup for real-Pi contract tests."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root = base / "project"
        self.harness = base / "harness"
        (self.root / ".specify").mkdir(parents=True)
        (self.root / ".specify" / "integration.json").write_text(
            json.dumps({"default_integration": "pi"}), encoding="utf-8"
        )
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(
            ["git", "-c", "user.email=t@example.com", "-c", "user.name=Test", "commit", "--allow-empty", "-qm", "init"],
            cwd=self.root,
            check=True,
        )
        self.agent_dir = self.harness / "agent"
        self.agent_dir.mkdir(parents=True)
        self.probe_path = self.harness / "probe.ts"
        self.probe_out = self.harness / "probe-out.json"
        self.bin_dir = self.harness / "bin"
        self.probe_path.write_text(_PROBE_EXTENSION_TS, encoding="utf-8")
        write_cockpit_shim(self.bin_dir)

    def tearDown(self):
        self.tmp.cleanup()

    def _run_install(self) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--project", str(self.root), "install"])
        return code, out.getvalue(), err.getvalue()

    def _pi_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["PATH"] = f"{self.bin_dir}{os.pathsep}{env['PATH']}" if env.get("PATH") else str(self.bin_dir)
        env["PYTHONPATH"] = f"{REPO_ROOT}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else str(REPO_ROOT)
        env.update(PI_CODING_AGENT_DIR=str(self.agent_dir), PI_OFFLINE="1", COCKPIT_PI_PROBE_OUT=str(self.probe_out))
        return env

    def _run_pi_print(self, *extra_args: str) -> subprocess.CompletedProcess[str]:
        assert REAL_PI is not None
        return subprocess.run(
            [str(REAL_PI), *PI_BASE_FLAGS, *extra_args],
            cwd=self.root,
            env=self._pi_env(),
            capture_output=True,
            text=True,
            timeout=20.0,
            check=False,
        )

    def _read_probe_tools(self, client: PiRpcClient) -> set[str]:
        if not self.probe_out.is_file():
            resp = client.request("probe-1", {"type": "prompt", "message": "/cockpit-test-probe"})
            self.assertTrue(resp.get("success"), resp)
        deadline = time.monotonic() + 5.0
        while not self.probe_out.is_file() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(self.probe_out.is_file(), f"probe wrote no output; stderr={client.stderr_text!r}")
        probe_data = json.loads(self.probe_out.read_text(encoding="utf-8"))
        return {(item["name"] if isinstance(item, dict) else str(item)) for item in probe_data.get("tools", [])}

    def _seed_paused_gate_run(self, run_id: str = "cockpit-pi-widget") -> None:
        workflow = {
            "schema_version": "1.0",
            "workflow": {"id": "demo", "name": "Demo Workflow", "version": "1.0.0", "description": "demo"},
            "inputs": {"spec": {"type": "string", "required": True}, "verdict": {"type": "string"}},
            "steps": [
                {"id": "prepare", "type": "shell", "run": "echo prep"},
                {
                    "id": "review",
                    "type": "gate",
                    "message": "Review specification before implementing",
                    "options": ["approve", "reject"],
                    "verdict_input": "verdict",
                    "on_reject": "retry",
                },
                {"id": "finish", "type": "shell", "run": "echo done"},
            ],
        }
        workflows_dir = self.root / ".specify" / "workflows"
        (workflows_dir / "demo").mkdir(parents=True, exist_ok=True)
        wf_yaml = yaml.safe_dump(workflow, sort_keys=False)
        (workflows_dir / "demo" / "workflow.yml").write_text(wf_yaml, encoding="utf-8")
        registry = {"schema_version": "1.0", "workflows": {"demo": {"name": "Demo", "enabled": True}}}
        (workflows_dir / "workflow-registry.json").write_text(json.dumps(registry), encoding="utf-8")
        run_dir = workflows_dir / "runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "workflow.yml").write_text(wf_yaml, encoding="utf-8")
        (self.root / "specs" / "demo").mkdir(parents=True, exist_ok=True)
        (self.root / ".specify" / "feature.json").write_text(
            json.dumps({"feature_directory": "specs/demo"}), encoding="utf-8"
        )
        review_result = {
            "type": "gate",
            "status": "paused",
            "output": {"message": "Review specification before implementing", "options": ["approve", "reject"]},
        }
        state = {
            "run_id": run_id,
            "workflow_id": "demo",
            "status": "paused",
            "current_step_index": 1,
            "current_step_id": "review",
            "step_results": {"prepare": {"status": "completed"}, "review": review_result},
            "error": None,
            "updated_at": "2026-09-13T00:00:00+00:00",
        }
        (run_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
        (run_dir / "inputs.json").write_text(json.dumps({"inputs": {"spec": "pi widget"}}), encoding="utf-8")
        log_entries = (
            {"event": "step_started", "step_id": "prepare", "timestamp": "2026-09-13T00:00:01+00:00"},
            {"event": "step_completed", "step_id": "prepare", "timestamp": "2026-09-13T00:00:02+00:00"},
            {"event": "step_started", "step_id": "review", "timestamp": "2026-09-13T00:00:03+00:00"},
        )
        (run_dir / "log.jsonl").write_text("\n".join(json.dumps(e) for e in log_entries) + "\n", encoding="utf-8")
        CurrentRunPointerWriter(self.root).write(run_id=run_id, workflow_id="demo")

    def _seed_foreign_live_claim(self, run_id: str, *, owner_id: str = "foreign-tui-owner") -> None:
        store = RunClaimStore(self.root)
        store.acquire(run_id, current_claim(run_id, owner_id, pid=os.getpid(), branch="master"))

    def _seed_stale_claim(self, run_id: str, *, owner_id: str = "crashed-tui-owner") -> None:
        from workflow_cockpit.services.run_claim import ClaimState, OwnershipClaim

        dead = subprocess.run([sys.executable, "-c", "pass"], check=True)
        claim = OwnershipClaim(
            run_id=run_id,
            owner_id=owner_id,
            host=os.uname().nodename if hasattr(os, "uname") else "localhost",
            pid=dead.pid if hasattr(dead, "pid") else 999999999,
            pgid=999999999,
            process_start="0",
            created_at="2026-09-13T00:00:00+00:00",
            branch="master",
        )
        store = RunClaimStore(self.root)
        store.acquire(run_id, claim)
        self.assertEqual(store.claim_state(run_id, None), ClaimState.STALE)

    def _seed_failed_run(self, run_id: str = "cockpit-pi-failed") -> None:
        self._seed_paused_gate_run(run_id)
        run_dir = self.root / ".specify" / "workflows" / "runs" / run_id
        state = {
            "run_id": run_id,
            "workflow_id": "demo",
            "status": "failed",
            "current_step_index": 0,
            "current_step_id": "prepare",
            "step_results": {"prepare": {"status": "failed", "error": "prepare exited with status 1"}},
            "error": "step prepare failed",
            "updated_at": "2026-09-13T00:00:05+00:00",
        }
        (run_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def _seed_completed_run(self, run_id: str = "cockpit-pi-done") -> None:
        self._seed_paused_gate_run(run_id)
        run_dir = self.root / ".specify" / "workflows" / "runs" / run_id
        state = {
            "run_id": run_id,
            "workflow_id": "demo",
            "status": "completed",
            "current_step_index": 2,
            "current_step_id": "finish",
            "step_results": {
                "prepare": {"status": "completed"},
                "review": {"status": "completed"},
                "finish": {"status": "completed"},
            },
            "error": None,
            "updated_at": "2026-09-13T00:00:06+00:00",
        }
        (run_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
