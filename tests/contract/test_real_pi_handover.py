"""Opt-in real-``pi`` run handover contract tests (#40: adopt, user-only resume).

Gated strictly on an executable binary in ``WORKFLOW_COCKPIT_REAL_PI`` (skips
cleanly when unset). Exercises Pi 1.3.x RPC and non-UI modes against a real
Unix-socket :class:`HostServer` covering paused adoption (unclaimed and stale
dead-PID recovery), post-adopt gate decision, user-only failed-run resume, and
refusals.
"""

from __future__ import annotations

import json
import unittest
from typing import Any

from tests.contract.pi_support import (
    EXPECTED_COMMAND,
    FORBIDDEN_AGENT_TOOLS,
    REAL_PI,
    PiRpcClient,
    RealPiTestCase,
    requires_real_pi,
)
from tests.contract.test_real_pi_lifecycle import PersistingFakeSession, ThreadedHostServer
from workflow_cockpit.services.run_claim import ClaimState, RunClaimStore


def _is_ui_method(method: str):
    return lambda ev: ev.get("type") == "extension_ui_request" and ev.get("method") == method


def _is_error_notify(ev: dict[str, Any]) -> bool:
    return (
        ev.get("type") == "extension_ui_request"
        and ev.get("method") == "notify"
        and ev.get("notifyType") == "error"
    )


@requires_real_pi
class RealPiHandoverTests(RealPiTestCase):
    def _start_idle_host(self) -> tuple[PersistingFakeSession, ThreadedHostServer]:
        session = PersistingFakeSession(self.root, "", status="idle", gate=None)
        host = ThreadedHostServer(self.root, session)
        host.start()
        self.addCleanup(host.stop)
        return session, host

    def _persisted_state(self, run_id: str) -> dict[str, Any]:
        path = self.root / ".specify" / "workflows" / "runs" / run_id / "state.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_adopt_unclaimed_paused_run_cancel_confirm_then_decide(self):
        run_id = "cockpit-pi-adopt"
        self._seed_paused_gate_run(run_id)
        session, host = self._start_idle_host()
        code, _out, err = self._run_install()
        self.assertEqual(code, 0, err)

        assert REAL_PI is not None
        client = PiRpcClient(REAL_PI, self.root, self.probe_path, self._pi_env())
        try:
            self.assertTrue(client.request("cmd-1", {"type": "get_commands"}).get("success"))

            # 1) Cancel adoption confirmation -> zero claim or writes.
            idx = len(client.events)
            client.start_request("adopt-cancel", {"type": "prompt", "message": f"/{EXPECTED_COMMAND} adopt"})
            conf = client.wait_for_event(
                _is_ui_method("confirm"), start_index=idx, description="adopt confirm (cancel)"
            )
            client.send_ui_response(conf["id"], confirmed=False)
            self.assertTrue(client.wait_for_response("adopt-cancel").get("success"))
            self.assertIsNone(session.adopted_run)
            self.assertIsNone(RunClaimStore(self.root).read(run_id))

            # 2) Confirm adoption -> host owns run and writes claim.
            idx = len(client.events)
            client.start_request("adopt-ok", {"type": "prompt", "message": f"/{EXPECTED_COMMAND} adopt"})
            conf2 = client.wait_for_event(_is_ui_method("confirm"), start_index=idx, description="adopt confirm")
            client.send_ui_response(conf2["id"], confirmed=True)
            self.assertTrue(client.wait_for_response("adopt-ok").get("success"))
            self.assertEqual(session.adopted_run, run_id)
            self.assertEqual(RunClaimStore(self.root).claim_state(run_id, host.owner_id), ClaimState.OWNED)

            # 3) Adopted run continues through normal decide lifecycle.
            idx = len(client.events)
            client.start_request("decide-ok", {"type": "prompt", "message": f"/{EXPECTED_COMMAND} decide"})
            sel = client.wait_for_event(
                _is_ui_method("select"), start_index=idx, description="post-adopt decide select"
            )
            self.assertEqual(sel.get("options"), ["approve", "reject"])
            idx = len(client.events)
            client.send_ui_response(sel["id"], value="approve")
            dconf = client.wait_for_event(
                _is_ui_method("confirm"), start_index=idx, description="post-adopt decide confirm"
            )
            client.send_ui_response(dconf["id"], confirmed=True)
            self.assertTrue(client.wait_for_response("decide-ok").get("success"))
            self.assertEqual(session.decisions, ["approve"])
            self.assertEqual(self._persisted_state(run_id)["status"], "running")
        finally:
            client.close()

    def test_adopt_recovers_stale_dead_pid_claim_without_signalling(self):
        run_id = "cockpit-pi-stale"
        self._seed_paused_gate_run(run_id)
        self._seed_stale_claim(run_id)
        session, host = self._start_idle_host()
        code, _out, err = self._run_install()
        self.assertEqual(code, 0, err)

        assert REAL_PI is not None
        client = PiRpcClient(REAL_PI, self.root, self.probe_path, self._pi_env())
        try:
            self.assertTrue(client.request("cmd-1", {"type": "get_commands"}).get("success"))
            idx = len(client.events)
            client.start_request("adopt-stale", {"type": "prompt", "message": f"/{EXPECTED_COMMAND} adopt"})
            conf = client.wait_for_event(_is_ui_method("confirm"), start_index=idx, description="stale adopt confirm")
            self.assertIn("stale", f"{conf.get('title', '')} {conf.get('message', '')}".lower(), conf)
            client.send_ui_response(conf["id"], confirmed=True)
            self.assertTrue(client.wait_for_response("adopt-stale").get("success"))
            self.assertEqual(session.adopted_run, run_id)
            self.assertFalse(session.aborted)
            self.assertEqual(RunClaimStore(self.root).claim_state(run_id, host.owner_id), ClaimState.OWNED)
        finally:
            client.close()

    def test_user_only_resume_failed_run_cancel_confirm_and_no_agent_tool(self):
        run_id = "cockpit-pi-failed"
        self._seed_failed_run(run_id)
        session, _host = self._start_idle_host()
        code, _out, err = self._run_install()
        self.assertEqual(code, 0, err)

        assert REAL_PI is not None
        client = PiRpcClient(REAL_PI, self.root, self.probe_path, self._pi_env())
        try:
            self.assertTrue(client.request("cmd-1", {"type": "get_commands"}).get("success"))
            tools = self._read_probe_tools(client)
            for forbidden in FORBIDDEN_AGENT_TOOLS:
                self.assertNotIn(forbidden, tools)
            self.assertFalse(any("resume" in name.lower() for name in tools if name.startswith("cockpit_")))

            # 1) Cancel resume confirmation -> zero adopt, zero resume, zero writes.
            idx = len(client.events)
            client.start_request("resume-cancel", {"type": "prompt", "message": f"/{EXPECTED_COMMAND} resume"})
            conf = client.wait_for_event(
                _is_ui_method("confirm"), start_index=idx, description="resume confirm (cancel)"
            )
            self.assertIn("discard", f"{conf.get('title', '')} {conf.get('message', '')}".lower(), conf)
            client.send_ui_response(conf["id"], confirmed=False)
            self.assertTrue(client.wait_for_response("resume-cancel").get("success"))
            self.assertIsNone(session.adopted_run)
            self.assertEqual(session.resumed_tokens, [])
            self.assertEqual(self._persisted_state(run_id)["status"], "failed")

            # 2) Confirm resume -> adopts failed run and calls host op "resume" with fresh token.
            idx = len(client.events)
            client.start_request("resume-ok", {"type": "prompt", "message": f"/{EXPECTED_COMMAND} resume"})
            conf2 = client.wait_for_event(_is_ui_method("confirm"), start_index=idx, description="resume confirm")
            client.send_ui_response(conf2["id"], confirmed=True)
            self.assertTrue(client.wait_for_response("resume-ok").get("success"))
            self.assertEqual(session.adopted_run, run_id)
            self.assertEqual(len(session.resumed_tokens), 1)
            self.assertEqual(session.status, "running")
            self.assertEqual(self._persisted_state(run_id)["status"], "running")
        finally:
            client.close()

    def test_handover_refusals_foreign_claim_and_invalid_states(self):
        code, _out, err = self._run_install()
        self.assertEqual(code, 0, err)

        assert REAL_PI is not None

        # A) Adopt foreign live claim -> error notify, zero writes.
        foreign_id = "cockpit-pi-foreign-adopt"
        self._seed_paused_gate_run(foreign_id)
        self._seed_foreign_live_claim(foreign_id)
        client = PiRpcClient(REAL_PI, self.root, self.probe_path, self._pi_env())
        try:
            self.assertTrue(client.request("cmd-1", {"type": "get_commands"}).get("success"))
            idx = len(client.events)
            self.assertTrue(
                client.request(
                    "adopt-foreign", {"type": "prompt", "message": f"/{EXPECTED_COMMAND} adopt"}, auto_cancel_ui=True
                ).get("success")
            )
            err_ev = client.wait_for_event(_is_error_notify, start_index=idx, description="foreign adopt error notify")
            self.assertIn(foreign_id, str(err_ev.get("message", "")), err_ev)
        finally:
            client.close()

        # B) Adopt non-paused (failed & completed) and resume non-failed (paused) -> error notifies, zero writes.
        cases = (
            ("adopt-failed", lambda: self._seed_failed_run("cockpit-pi-f1"), "adopt", "resume"),
            ("adopt-done", lambda: self._seed_completed_run("cockpit-pi-c1"), "adopt", "paused"),
            ("resume-paused", lambda: self._seed_paused_gate_run("cockpit-pi-p1"), "resume", "failed"),
        )
        for label, seeder, action, expected_hint in cases:
            with self.subTest(case=label):
                seeder()
                client = PiRpcClient(REAL_PI, self.root, self.probe_path, self._pi_env())
                try:
                    self.assertTrue(client.request("cmd-1", {"type": "get_commands"}).get("success"))
                    idx = len(client.events)
                    self.assertTrue(
                        client.request(
                            f"req-{label}",
                            {"type": "prompt", "message": f"/{EXPECTED_COMMAND} {action}"},
                            auto_cancel_ui=True,
                        ).get("success")
                    )
                    err_ev = client.wait_for_event(_is_error_notify, start_index=idx, description=f"{label} error")
                    self.assertIn(expected_hint, str(err_ev.get("message", "")).lower(), err_ev)
                finally:
                    client.close()

    def test_non_ui_modes_refuse_adopt_and_resume_without_ui_or_mutation(self):
        run_id = "cockpit-pi-nonui-handover"
        self._seed_failed_run(run_id)
        session, _host = self._start_idle_host()
        code, _out, err = self._run_install()
        self.assertEqual(code, 0, err)

        for action in ("adopt", "resume"):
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

        self.assertIsNone(session.adopted_run)
        self.assertEqual(session.resumed_tokens, [])
        self.assertEqual(self._persisted_state(run_id)["status"], "failed")


if __name__ == "__main__":
    unittest.main()
