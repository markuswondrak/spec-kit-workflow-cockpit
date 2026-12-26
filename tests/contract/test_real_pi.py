"""Opt-in real-``pi`` integration tests (skipped when unavailable).

These never use ambient PATH and never hardcode a local path: they require an
explicit executable ``pi`` binary supplied via ``WORKFLOW_COCKPIT_REAL_PI``.
When enabled, they run ``workflow-cockpit install`` in an isolated Spec Kit
project configured for ``"pi"``, verify the managed extension and user-editable
skill are installed, and start real Pi in headless RPC mode to verify the
extension loads cleanly and registers the 4 read tools plus
``/spec-kit-cockpit``.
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
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

import workflow_cockpit
from workflow_cockpit.cli import main
from workflow_cockpit.services.integration_installer import SIDECAR_SUFFIX

REPO_ROOT = Path(__file__).resolve().parents[2]

EXPECTED_COMMAND = "spec-kit-cockpit"
EXPECTED_READ_TOOLS = frozenset(
    {
        "cockpit_status",
        "cockpit_gate",
        "cockpit_feature_files",
        "cockpit_read_feature_file",
    }
)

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
  pi.on("session_start", async () => {
    dump();
  });
  pi.registerCommand("cockpit-test-probe", {
    description: "Write registered Pi tools and commands for contract tests",
    handler: async () => {
      dump();
    },
  });
}
"""


def _resolve_real_pi() -> Path | None:
    raw = os.environ.get("WORKFLOW_COCKPIT_REAL_PI")
    if not raw:
        return None
    candidate = Path(raw)
    if candidate.is_file() and os.access(candidate, os.X_OK):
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
    """Create a ``workflow-cockpit`` shim targeting this checkout's Python package."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    shim = bin_dir / "workflow-cockpit"
    shim.write_text(
        f"#!/bin/sh\nexec {sys.executable!r} -m workflow_cockpit \"$@\"\n",
        encoding="utf-8",
    )
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return shim


class _PiRpcClient:
    """Bounded JSONL RPC client for a headless ``pi --mode rpc`` subprocess."""

    def __init__(self, executable: Path, cwd: Path, probe_path: Path, env: dict[str, str]) -> None:
        self._proc = subprocess.Popen(
            [
                str(executable),
                "--mode",
                "rpc",
                "--no-session",
                "--approve",
                "--offline",
                "--no-mcp",
                "-e",
                str(probe_path),
            ],
            cwd=str(cwd),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self._lines: queue.Queue[str | None] = queue.Queue(maxsize=_MAX_RPC_LINES)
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

    def request(self, req_id: str, payload: dict[str, Any], *, timeout: float = 20.0) -> dict[str, Any]:
        assert self._proc.stdin is not None
        frame = {"id": req_id, **payload}
        self._proc.stdin.write(json.dumps(frame) + "\n")
        self._proc.stdin.flush()
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timed out waiting for Pi RPC response {req_id!r}. stderr={self.stderr_text!r}"
                )
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty as exc:
                raise TimeoutError(
                    f"Timed out waiting for Pi RPC response {req_id!r}. stderr={self.stderr_text!r}"
                ) from exc
            if line is None:
                raise RuntimeError(
                    f"Pi exited (code={self._proc.poll()}) before answering {req_id!r}. "
                    f"stderr={self.stderr_text!r}"
                )
            stripped = line.strip()
            if not stripped:
                continue
            try:
                message = json.loads(stripped)
            except ValueError:
                continue
            if isinstance(message, dict) and message.get("type") == "response" and message.get("id") == req_id:
                return message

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
            [
                "git",
                "-c",
                "user.email=t@example.com",
                "-c",
                "user.name=Test",
                "commit",
                "--allow-empty",
                "-qm",
                "init",
            ],
            cwd=self.root,
            check=True,
        )
        self.harness.mkdir(parents=True)
        self.agent_dir = self.harness / "agent"
        self.agent_dir.mkdir()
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


if __name__ == "__main__":
    unittest.main()
