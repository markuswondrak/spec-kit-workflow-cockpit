"""Opt-in real-``pi`` integration tests (skipped when unavailable).

These never use ambient PATH and never hardcode a local path: they require an
explicit executable ``pi`` binary supplied via ``WORKFLOW_COCKPIT_REAL_PI``.
When enabled, they run ``workflow-cockpit install`` in an isolated Spec Kit
project configured for ``"pi"``, verify the managed extension and user-editable
skill are installed, and exercise real Pi across RPC, JSON, and print modes:
read-tool and ``/spec-kit-cockpit`` discovery, inline status widget rendering
(``workflow-cockpit-status``), deduplicated gate-open notifications, and silent
non-UI mode operation.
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

import workflow_cockpit
from workflow_cockpit.cli import main
from workflow_cockpit.services.current_run_pointer import CurrentRunPointerWriter
from workflow_cockpit.services.integration_installer import SIDECAR_SUFFIX

REPO_ROOT = Path(__file__).resolve().parents[2]

EXPECTED_COMMAND = "spec-kit-cockpit"
WIDGET_KEY = "workflow-cockpit-status"
EXPECTED_READ_TOOLS = frozenset(
    {"cockpit_status", "cockpit_gate", "cockpit_feature_files", "cockpit_read_feature_file"}
)
_PI_BASE_FLAGS = ("--no-session", "--approve", "--offline", "--no-mcp")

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
    if candidate is not None and candidate.is_file() and os.access(candidate, os.X_OK):
        return candidate
    return None


REAL_PI = _resolve_real_pi()


def requires_real_pi(test):
    """Skip a test unless ``WORKFLOW_COCKPIT_REAL_PI`` points to an executable ``pi`` binary."""
    return unittest.skipUnless(
        REAL_PI is not None,
        "WORKFLOW_COCKPIT_REAL_PI is not set to an executable pi binary",
    )(test)


def _write_cockpit_shim(bin_dir: Path) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    shim = bin_dir / "workflow-cockpit"
    shim.write_text(f"#!/bin/sh\nexec {sys.executable!r} -m workflow_cockpit \"$@\"\n", encoding="utf-8")
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return shim


class _PiRpcClient:
    """Bounded JSONL RPC client for a headless ``pi --mode rpc`` subprocess."""

    def __init__(self, executable: Path, cwd: Path, probe_path: Path, env: dict[str, str]) -> None:
        cmd = [str(executable), "--mode", "rpc", *_PI_BASE_FLAGS, "-e", str(probe_path)]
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
            stripped = line.strip()
            if not stripped:
                continue
            try:
                message = json.loads(stripped)
            except ValueError:
                continue
            if isinstance(message, dict):
                return message
        return None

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
    ) -> dict[str, Any]:
        for existing in self.events:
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

    def request(self, req_id: str, payload: dict[str, Any], *, timeout: float = 20.0) -> dict[str, Any]:
        assert self._proc.stdin is not None
        self._proc.stdin.write(json.dumps({"id": req_id, **payload}) + "\n")
        self._proc.stdin.flush()
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            message = self._read_message(remaining)
            if message is None:
                if self._eof:
                    raise RuntimeError(
                        f"Pi exited (code={self._proc.poll()}) before answering {req_id!r}. "
                        f"stderr={self.stderr_text!r}"
                    )
                continue
            if message.get("type") == "response" and message.get("id") == req_id:
                return message
            self._record_event(message)
        raise TimeoutError(f"Timed out waiting for Pi RPC response {req_id!r}. stderr={self.stderr_text!r}")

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


@requires_real_pi
class RealPiTests(unittest.TestCase):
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
        self.probe_path.write_text(_PROBE_EXTENSION_TS, encoding="utf-8")
        self.probe_out = self.harness / "probe-out.json"
        self.bin_dir = self.harness / "bin"
        _write_cockpit_shim(self.bin_dir)

    def tearDown(self):
        self.tmp.cleanup()

    def _run_install(self) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--project", str(self.root), "install"])
        return code, out.getvalue(), err.getvalue()

    def _pi_env(self) -> dict[str, str]:
        env = dict(os.environ)
        existing_path = env.get("PATH", "")
        env["PATH"] = f"{self.bin_dir}{os.pathsep}{existing_path}" if existing_path else str(self.bin_dir)
        existing_py = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{REPO_ROOT}{os.pathsep}{existing_py}" if existing_py else str(REPO_ROOT)
        env["PI_CODING_AGENT_DIR"] = str(self.agent_dir)
        env["PI_OFFLINE"] = "1"
        env["COCKPIT_PI_PROBE_OUT"] = str(self.probe_out)
        return env

    def test_install_scaffolds_pi_extension_and_skill(self):
        code, out, err = self._run_install()
        self.assertEqual(code, 0, err)
        self.assertIn(".agents/skills/cockpit-run-context/SKILL.md", out)
        self.assertIn(".pi/extensions/workflow-cockpit/index.ts", out)

        skill = self.root / ".agents" / "skills" / "cockpit-run-context" / "SKILL.md"
        ext_dir = self.root / ".pi" / "extensions" / "workflow-cockpit"
        index = ext_dir / "index.ts"
        sidecar = ext_dir / f"index.ts{SIDECAR_SUFFIX}"

        self.assertTrue(skill.is_file())
        self.assertTrue(index.is_file())
        self.assertTrue(sidecar.is_file())
        self.assertIn(workflow_cockpit.__version__, sidecar.read_text(encoding="utf-8"))
        self.assertFalse((ext_dir / "node_modules").exists())

    def test_pi_loads_extension_and_discovers_read_tools_and_command(self):
        code, _out, err = self._run_install()
        self.assertEqual(code, 0, err)
        self.assertTrue((self.root / ".pi" / "extensions" / "workflow-cockpit" / "index.ts").is_file())

        assert REAL_PI is not None
        client = _PiRpcClient(REAL_PI, self.root, self.probe_path, self._pi_env())
        try:
            commands_resp = client.request("cmd-1", {"type": "get_commands"})
            self.assertTrue(commands_resp.get("success"), commands_resp)
            raw_commands = commands_resp.get("data", {}).get("commands", [])
            command_names = {
                str(item.get("name", "")).lstrip("/")
                for item in raw_commands
                if isinstance(item, dict)
            }
            self.assertIn(EXPECTED_COMMAND, command_names, f"commands={raw_commands!r}")

            if not self.probe_out.is_file():
                probe_resp = client.request("probe-1", {"type": "prompt", "message": "/cockpit-test-probe"})
                self.assertTrue(probe_resp.get("success"), probe_resp)
            deadline = time.monotonic() + 5.0
            while not self.probe_out.is_file() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(
                self.probe_out.is_file(),
                f"probe extension did not write output; stderr={client.stderr_text!r}",
            )
            probe_data = json.loads(self.probe_out.read_text(encoding="utf-8"))
            tool_names = {
                (item["name"] if isinstance(item, dict) else str(item))
                for item in probe_data.get("tools", [])
            }
            self.assertTrue(
                EXPECTED_READ_TOOLS.issubset(tool_names),
                f"missing tools: {EXPECTED_READ_TOOLS - tool_names}; got {sorted(tool_names)}",
            )

            slash_resp = client.request("slash-1", {"type": "prompt", "message": f"/{EXPECTED_COMMAND}"})
            self.assertTrue(slash_resp.get("success"), slash_resp)
            state_resp = client.request("state-1", {"type": "get_state"})
            self.assertTrue(state_resp.get("success"), state_resp)
        finally:
            client.close()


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

    def test_pi_rpc_renders_status_widget_and_notifies_on_open_gate(self):
        self._seed_paused_gate_run()
        code, _out, err = self._run_install()
        self.assertEqual(code, 0, err)

        assert REAL_PI is not None
        client = _PiRpcClient(REAL_PI, self.root, self.probe_path, self._pi_env())
        try:
            self.assertTrue(client.request("cmd-1", {"type": "get_commands"}).get("success"))
            widget_ev = client.wait_for_event(
                lambda ev: (
                    ev.get("type") == "extension_ui_request"
                    and ev.get("method") == "setWidget"
                    and ev.get("widgetKey") == WIDGET_KEY
                    and isinstance(ev.get("widgetLines"), list)
                    and len(ev["widgetLines"]) > 0
                ),
                description=f"setWidget({WIDGET_KEY!r})",
            )
            rendered = "\n".join(str(line) for line in widget_ev["widgetLines"])
            for token in ("demo", "paused", "prepare", "review", "finish"):
                self.assertIn(token, rendered.lower(), f"widget={rendered!r}")

            def _is_gate_warning(ev: dict[str, Any]) -> bool:
                return (
                    ev.get("type") == "extension_ui_request"
                    and ev.get("method") == "notify"
                    and ev.get("notifyType") == "warning"
                )

            notify_ev = client.wait_for_event(_is_gate_warning, description="gate-open warning notify")
            notice = str(notify_ev.get("message", ""))
            self.assertIn("review", notice.lower(), f"notify={notify_ev!r}")
            self.assertIn(f"/{EXPECTED_COMMAND}", notice, f"notify={notify_ev!r}")

            client.drain_events(duration=1.2)
            self.assertTrue(client.request("state-1", {"type": "get_state"}).get("success"))
            gate_warnings = [ev for ev in client.events if _is_gate_warning(ev)]
            self.assertEqual(len(gate_warnings), 1, f"duplicate gate warnings: {gate_warnings!r}")
        finally:
            client.close()

    def _run_pi_print(self, *extra_args: str) -> subprocess.CompletedProcess[str]:
        assert REAL_PI is not None
        return subprocess.run(
            [str(REAL_PI), *_PI_BASE_FLAGS, *extra_args],
            cwd=self.root,
            env=self._pi_env(),
            capture_output=True,
            text=True,
            timeout=20.0,
            check=False,
        )

    def test_pi_non_ui_modes_load_without_terminal_ui_or_crash(self):
        self._seed_paused_gate_run()
        code, _out, err = self._run_install()
        self.assertEqual(code, 0, err)

        json_run = self._run_pi_print("--mode", "json", "-p", f"/{EXPECTED_COMMAND}")
        self.assertEqual(json_run.returncode, 0, f"stderr={json_run.stderr!r}")
        ui_requests = [
            parsed
            for raw in json_run.stdout.splitlines()
            if raw.strip()
            and isinstance(parsed := json.loads(raw), dict)
            and parsed.get("type") == "extension_ui_request"
        ]
        self.assertEqual(ui_requests, [], f"unexpected UI requests in json mode: {ui_requests!r}")

        print_run = self._run_pi_print("-p", f"/{EXPECTED_COMMAND}")
        self.assertEqual(print_run.returncode, 0, f"stderr={print_run.stderr!r}")


if __name__ == "__main__":
    unittest.main()
