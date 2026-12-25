"""Opt-in real-``pi`` read-surface and status-widget contract tests.

Gated strictly on an executable binary in ``WORKFLOW_COCKPIT_REAL_PI`` (skips
cleanly when unset). Shared RPC/host helpers live in :mod:`tests.contract.pi_support`.
"""

from __future__ import annotations

import json
import unittest
from typing import Any

import workflow_cockpit
from tests.contract.pi_support import (
    EXPECTED_COMMAND,
    EXPECTED_READ_TOOLS,
    REAL_PI,
    WIDGET_KEY,
    PiRpcClient,
    RealPiTestCase,
    requires_real_pi,
)
from workflow_cockpit.services.integration_installer import SIDECAR_SUFFIX


@requires_real_pi
class RealPiTests(RealPiTestCase):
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
        client = PiRpcClient(REAL_PI, self.root, self.probe_path, self._pi_env())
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

            tool_names = self._read_probe_tools(client)
            self.assertTrue(
                EXPECTED_READ_TOOLS.issubset(tool_names),
                f"missing tools: {EXPECTED_READ_TOOLS - tool_names}; got {sorted(tool_names)}",
            )

            slash_resp = client.request(
                "slash-1",
                {"type": "prompt", "message": f"/{EXPECTED_COMMAND}"},
                auto_cancel_ui=True,
            )
            self.assertTrue(slash_resp.get("success"), slash_resp)
            state_resp = client.request("state-1", {"type": "get_state"})
            self.assertTrue(state_resp.get("success"), state_resp)
        finally:
            client.close()

    def test_pi_rpc_renders_status_widget_and_notifies_on_open_gate(self):
        self._seed_paused_gate_run()
        code, _out, err = self._run_install()
        self.assertEqual(code, 0, err)

        assert REAL_PI is not None
        client = PiRpcClient(REAL_PI, self.root, self.probe_path, self._pi_env())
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
