"""Opt-in real-``pi`` core lifecycle contract tests (#39: start, decide, abort).

Gated strictly on an executable binary in ``WORKFLOW_COCKPIT_REAL_PI`` (skips
cleanly when unset). Exercises Pi 1.3.x RPC and non-UI modes against a real
Unix-socket :class:`HostServer` without requiring a live ``specify`` CLI.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from tests.contract.pi_support import (
    EXPECTED_COMMAND,
    EXPECTED_LIFECYCLE_TOOLS,
    EXPECTED_READ_TOOLS,
    FORBIDDEN_AGENT_TOOLS,
    REAL_PI,
    PiRpcClient,
    RealPiTestCase,
    requires_real_pi,
)
from tests.fakes import FakeSession
from workflow_cockpit.host import protocol as p
from workflow_cockpit.host.lifetime import HostLifetime
from workflow_cockpit.host.operations import HostOperations
from workflow_cockpit.host.server import HostServer, probe_socket
from workflow_cockpit.services.run_claim import ClaimState, RunClaimStore, current_claim
from workflow_cockpit.services.snapshot import GateSnapshot, GateState


class PersistingFakeSession(FakeSession):
    """FakeSession mirroring adopt, gate decisions, abort, and resume onto ``state.json``."""

    def __init__(
        self,
        project_root: Path,
        run_id: str,
        *,
        status: str = "paused",
        gate: GateSnapshot | None = None,
        owner_id: str = "host-contract-owner",
    ):
        super().__init__(status=status)
        self.project_root = Path(project_root)
        self.run_id = run_id
        self.owner_id = owner_id
        self.branch = "master"
        self.gate = gate
        self.current_step_id = "review" if gate is not None else "prepare"

    def _state_path(self) -> Path:
        return Path(self.project_root) / ".specify" / "workflows" / "runs" / self.run_id / "state.json"

    def adopt(self, run_id: str):
        store = RunClaimStore(Path(self.project_root))
        if store.claim_state(run_id, self.owner_id) is ClaimState.LIVE_FOREIGN:
            raise RuntimeError(f"Another live Cockpit owns {run_id!r}; refusing to adopt it.")
        state_path = Path(self.project_root) / ".specify" / "workflows" / "runs" / run_id / "state.json"
        persisted = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
        status = str(persisted.get("status") or "paused")
        self.adopted_run = run_id
        self.run_id = run_id
        self.started = True
        self.status = status
        self.current_step_id = persisted.get("current_step_id") or ("review" if status == "paused" else "prepare")
        self.gate = ready_gate(f"tok-adopted-{run_id}") if status == "paused" else None
        store.acquire(run_id, current_claim(run_id, self.owner_id, pid=os.getpid(), branch=self.branch))
        return self.snapshot()

    def resume_run(self, token: str):
        snapshot = super().resume_run(token)
        path = self._state_path()
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            data.update(status="running", error=None)
            path.write_text(json.dumps(data), encoding="utf-8")
        return snapshot

    def submit_decision(self, choice: str, token: str):
        super().submit_decision(choice, token)
        self.status, self.current_step_id, self.gate = "running", "finish", None
        path = self._state_path()
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            data.update(status="running", current_step_id="finish", current_step_index=2)
            data.setdefault("step_results", {})["review"] = {
                "type": "gate",
                "status": "completed",
                "output": {"decision": choice},
            }
            path.write_text(json.dumps(data), encoding="utf-8")
        return self.snapshot()

    def abort(self):
        snapshot = super().abort()
        self.gate = None
        path = self._state_path()
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            data["status"] = "aborted"
            path.write_text(json.dumps(data), encoding="utf-8")
        return snapshot


class ThreadedHostServer:
    """Run a real Unix-socket :class:`HostServer` in a background event-loop thread."""

    def __init__(
        self,
        project_root: Path,
        session: FakeSession,
        *,
        owner_id: str = "host-contract-owner",
        grace_seconds: float = 30.0,
    ) -> None:
        self.project_root = Path(project_root)
        self.session = session
        self.owner_id = owner_id
        self.lifetime = HostLifetime(grace_seconds=grace_seconds)
        self.operations = HostOperations(
            session, project_root=self.project_root, lifetime=self.lifetime, owner_id=owner_id
        )
        self.server = HostServer(
            project_root=self.project_root,
            operations=self.operations,
            session=session,
            lifetime=self.lifetime,
            poll_seconds=0.05,
        )
        self.socket_path = self.server.socket_path
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._serve())
        except BaseException as exc:  # noqa: BLE001 - surface thread failure to test
            self._error = exc
        finally:
            self._ready.set()
            loop.close()

    async def _serve(self) -> None:
        task = asyncio.create_task(self.server.serve())
        for _ in range(200):
            if probe_socket(self.socket_path):
                self._ready.set()
                break
            await asyncio.sleep(0.01)
        await task

    def start(self, *, timeout: float = 5.0) -> None:
        self._thread.start()
        if not self._ready.wait(timeout=timeout):
            raise TimeoutError(f"HostServer did not become ready at {self.socket_path}")
        if self._error is not None:
            raise RuntimeError(f"HostServer failed to start: {self._error}") from self._error

    def call(self, op: str, args: dict[str, Any] | None = None, *, req_id: str = "host-1") -> dict[str, Any]:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(5.0)
        try:
            sock.connect(str(self.socket_path))
            sock.sendall(p.encode(p.request(op, args, id=req_id)))
            data = b""
            while b"\n" not in data:
                if not (chunk := sock.recv(65536)):
                    break
                data += chunk
        finally:
            sock.close()
        return p.decode(data.split(b"\n", 1)[0])

    def stop(self) -> None:
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self.server.request_stop)
        self._thread.join(timeout=5.0)


def ready_gate(token: str = "gate-tok-1") -> GateSnapshot:
    return GateSnapshot(
        runtime_step_id="review",
        step_id="review",
        message="Review specification before implementing",
        options=("approve", "reject"),
        on_reject="retry",
        state=GateState.READY,
        token=token,
    )


@requires_real_pi
class RealPiLifecycleTests(RealPiTestCase):
    def _start_host(self, session: PersistingFakeSession) -> ThreadedHostServer:
        host = ThreadedHostServer(self.root, session)
        host.start()
        self.addCleanup(host.stop)
        return host

    def _persisted_state(self, run_id: str) -> dict:
        path = self.root / ".specify" / "workflows" / "runs" / run_id / "state.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_pi_discovers_all_eight_tools_without_resume_tool(self):
        code, _out, err = self._run_install()
        self.assertEqual(code, 0, err)

        assert REAL_PI is not None
        client = PiRpcClient(REAL_PI, self.root, self.probe_path, self._pi_env())
        try:
            self.assertTrue(client.request("cmd-1", {"type": "get_commands"}).get("success"))
            tools = self._read_probe_tools(client)
            expected = EXPECTED_READ_TOOLS | EXPECTED_LIFECYCLE_TOOLS
            self.assertEqual(len(expected), 8)
            self.assertTrue(expected.issubset(tools), f"missing tools: {expected - tools}; got {sorted(tools)}")
            cockpit_tools = {name for name in tools if name.startswith("cockpit_")}
            self.assertEqual(cockpit_tools, expected, f"unexpected cockpit tools: {sorted(cockpit_tools)}")
            for forbidden in FORBIDDEN_AGENT_TOOLS:
                self.assertNotIn(forbidden, tools, f"user-only resume must never be an agent tool: {forbidden!r}")
            self.assertFalse(
                any("resume" in name.lower() for name in cockpit_tools),
                f"user-only resume exposed as cockpit tool: {sorted(cockpit_tools)}",
            )
        finally:
            client.close()

    def test_direct_decide_cancel_writes_nothing_and_confirm_advances_state(self):
        run_id = "cockpit-pi-decide"
        self._seed_paused_gate_run(run_id)
        session = PersistingFakeSession(self.root, run_id, status="paused", gate=ready_gate("tok-decide"))
        self._start_host(session)
        code, _out, err = self._run_install()
        self.assertEqual(code, 0, err)

        assert REAL_PI is not None
        client = PiRpcClient(REAL_PI, self.root, self.probe_path, self._pi_env())
        try:
            self.assertTrue(client.request("cmd-1", {"type": "get_commands"}).get("success"))

            # 1) Select a declared option then cancel confirmation -> zero writes.
            idx = len(client.events)
            client.start_request("dec-cancel", {"type": "prompt", "message": f"/{EXPECTED_COMMAND} decide"})
            sel = client.wait_for_event(
                lambda ev: ev.get("type") == "extension_ui_request" and ev.get("method") == "select",
                start_index=idx,
                description="decide option select",
            )
            self.assertEqual(sel.get("options"), ["approve", "reject"])
            idx = len(client.events)
            client.send_ui_response(sel["id"], value="approve")
            conf = client.wait_for_event(
                lambda ev: ev.get("type") == "extension_ui_request" and ev.get("method") == "confirm",
                start_index=idx,
                description="decide confirmation",
            )
            client.send_ui_response(conf["id"], confirmed=False)
            self.assertTrue(client.wait_for_response("dec-cancel").get("success"))
            self.assertEqual(session.decisions, [])
            self.assertEqual(self._persisted_state(run_id)["status"], "paused")

            # 2) Confirm declared option -> host applies decision and updates persisted state.
            idx = len(client.events)
            client.start_request("dec-confirm", {"type": "prompt", "message": f"/{EXPECTED_COMMAND} decide"})
            sel2 = client.wait_for_event(
                lambda ev: ev.get("type") == "extension_ui_request" and ev.get("method") == "select",
                start_index=idx,
                description="decide option select (confirm)",
            )
            idx = len(client.events)
            client.send_ui_response(sel2["id"], value="approve")
            conf2 = client.wait_for_event(
                lambda ev: ev.get("type") == "extension_ui_request" and ev.get("method") == "confirm",
                start_index=idx,
                description="decide confirmation (confirm)",
            )
            client.send_ui_response(conf2["id"], confirmed=True)
            self.assertTrue(client.wait_for_response("dec-confirm").get("success"))
            self.assertEqual(session.decisions, ["approve"])
            persisted = self._persisted_state(run_id)
            self.assertEqual(persisted["status"], "running")
            self.assertEqual(persisted["current_step_id"], "finish")
        finally:
            client.close()

    def test_direct_abort_cancel_and_confirm_over_live_host(self):
        run_id = "cockpit-pi-abort"
        self._seed_paused_gate_run(run_id)
        session = PersistingFakeSession(self.root, run_id, status="paused", gate=ready_gate("tok-abort"))
        self._start_host(session)
        code, _out, err = self._run_install()
        self.assertEqual(code, 0, err)

        assert REAL_PI is not None
        client = PiRpcClient(REAL_PI, self.root, self.probe_path, self._pi_env())
        try:
            self.assertTrue(client.request("cmd-1", {"type": "get_commands"}).get("success"))

            idx = len(client.events)
            client.start_request("abort-cancel", {"type": "prompt", "message": f"/{EXPECTED_COMMAND} abort"})
            conf = client.wait_for_event(
                lambda ev: ev.get("type") == "extension_ui_request" and ev.get("method") == "confirm",
                start_index=idx,
                description="abort confirmation (cancel)",
            )
            client.send_ui_response(conf["id"], confirmed=False)
            self.assertTrue(client.wait_for_response("abort-cancel").get("success"))
            self.assertFalse(session.aborted)
            self.assertEqual(self._persisted_state(run_id)["status"], "paused")

            idx = len(client.events)
            client.start_request("abort-confirm", {"type": "prompt", "message": f"/{EXPECTED_COMMAND} abort"})
            conf2 = client.wait_for_event(
                lambda ev: ev.get("type") == "extension_ui_request" and ev.get("method") == "confirm",
                start_index=idx,
                description="abort confirmation (confirm)",
            )
            client.send_ui_response(conf2["id"], confirmed=True)
            self.assertTrue(client.wait_for_response("abort-confirm").get("success"))
            self.assertTrue(session.aborted)
            self.assertEqual(self._persisted_state(run_id)["status"], "aborted")
        finally:
            client.close()

    def test_foreign_live_claim_refuses_lifecycle_with_actionable_guidance(self):
        run_id = "cockpit-pi-foreign"
        self._seed_paused_gate_run(run_id)
        self._seed_foreign_live_claim(run_id)
        code, _out, err = self._run_install()
        self.assertEqual(code, 0, err)

        assert REAL_PI is not None
        client = PiRpcClient(REAL_PI, self.root, self.probe_path, self._pi_env())
        try:
            self.assertTrue(client.request("cmd-1", {"type": "get_commands"}).get("success"))
            idx = len(client.events)
            resp = client.request(
                "foreign-1",
                {"type": "prompt", "message": f"/{EXPECTED_COMMAND} decide"},
                auto_cancel_ui=True,
            )
            self.assertTrue(resp.get("success"), resp)
            err_notify = client.wait_for_event(
                lambda ev: (
                    ev.get("type") == "extension_ui_request"
                    and ev.get("method") == "notify"
                    and ev.get("notifyType") == "error"
                ),
                start_index=idx,
                description="foreign live claim error notify",
            )
            message = str(err_notify.get("message", ""))
            self.assertIn(run_id, message, f"notify={err_notify!r}")
            self.assertTrue(
                any(word in message.lower() for word in ("tui", "owner", "cockpit", "foreign", "claim")),
                f"expected actionable foreign-owner guidance: {message!r}",
            )
            self.assertEqual(self._persisted_state(run_id)["status"], "paused")
        finally:
            client.close()

    def test_non_ui_modes_refuse_lifecycle_without_terminal_ui_or_mutation(self):
        run_id = "cockpit-pi-nonui"
        self._seed_paused_gate_run(run_id)
        session = PersistingFakeSession(self.root, run_id, status="paused", gate=ready_gate("tok-nonui"))
        self._start_host(session)
        code, _out, err = self._run_install()
        self.assertEqual(code, 0, err)

        for action in ("decide", "abort"):
            json_run = self._run_pi_print("--mode", "json", "-p", f"/{EXPECTED_COMMAND} {action}")
            self.assertEqual(json_run.returncode, 0, f"action={action} stderr={json_run.stderr!r}")
            ui_requests = [
                parsed
                for raw in json_run.stdout.splitlines()
                if raw.strip()
                and isinstance(parsed := json.loads(raw), dict)
                and parsed.get("type") == "extension_ui_request"
            ]
            self.assertEqual(ui_requests, [], f"unexpected UI requests for {action}: {ui_requests!r}")

            print_run = self._run_pi_print("-p", f"/{EXPECTED_COMMAND} {action}")
            self.assertEqual(print_run.returncode, 0, f"action={action} stderr={print_run.stderr!r}")

        self.assertEqual(session.decisions, [])
        self.assertFalse(session.aborted)
        self.assertEqual(self._persisted_state(run_id)["status"], "paused")

    def test_closing_pi_mid_run_leaves_live_host_socket_alive(self):
        run_id = "cockpit-pi-midrun"
        self._seed_paused_gate_run(run_id)
        session = PersistingFakeSession(self.root, run_id, status="running", gate=None)
        session.process_live_override = True
        host = self._start_host(session)
        code, _out, err = self._run_install()
        self.assertEqual(code, 0, err)

        assert REAL_PI is not None
        client = PiRpcClient(REAL_PI, self.root, self.probe_path, self._pi_env())
        try:
            self.assertTrue(client.request("cmd-1", {"type": "get_commands"}).get("success"))
            self.assertTrue(
                client.request("status-1", {"type": "prompt", "message": f"/{EXPECTED_COMMAND} status"}).get("success")
            )
            self.assertTrue(client.request("state-1", {"type": "get_state"}).get("success"))
        finally:
            client.close()

        time.sleep(0.3)
        self.assertTrue(probe_socket(host.socket_path), "session_shutdown must not stop the live host")
        self.assertFalse(session.aborted)
        self.assertFalse(session.closed)
        status = host.call("status")
        self.assertTrue(status.get("ok"), status)
        self.assertEqual(status["result"]["run"]["run_id"], run_id)
        self.assertEqual(status["result"]["run"]["status"], "running")


if __name__ == "__main__":
    unittest.main()
