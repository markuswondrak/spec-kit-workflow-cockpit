import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { discoverAndLoadExtensions } from "@earendil-works/pi-coding-agent";
import {
  hasDialogUI,
  isTuiMode,
  probeCapabilities,
  requireCapability,
  safeNotify,
} from "../../../workflow_cockpit/integrations/pi/capabilities.ts";
import {
  COMMAND_NAME,
  createWorkflowCockpitExtension,
  type CommandExecutionReport,
} from "../../../workflow_cockpit/integrations/pi/index.ts";
import {
  blockedGateEnvelope,
  composedPausedGateEnvelope,
  createMockContext,
  createMockExtensionAPI,
  createStubRunner,
  liveFlatEnvelope,
  noRunEnvelope,
} from "./fixtures.ts";

test("feature detection probes UI touchpoints and returns structured errors without Pi version refusal", () => {
  const partialCtx = {
    mode: "tui" as const,
    hasUI: true,
    ui: {
      notify() {},
    },
  };
  const caps = probeCapabilities(partialCtx);
  assert.equal(caps.hasUI, true);
  assert.equal(caps.mode, "tui");
  assert.equal(caps.notify, true);
  assert.equal(caps.setWidget, false);
  assert.equal(caps.confirm, false);
  assert.equal(caps.select, false);

  for (const missing of ["setWidget", "confirm", "select", "input", "setStatus", "custom"] as const) {
    const check = requireCapability(partialCtx, missing);
    assert.equal(check.ok, false);
    if (!check.ok) {
      assert.equal(check.code, "capability_missing");
      assert.equal(check.error, `This Pi build lacks ${missing}`);
    }
  }

  assert.equal(isTuiMode({ mode: "tui", hasUI: true }), true);
  assert.equal(isTuiMode({ mode: "rpc", hasUI: true }), false);
  assert.equal(isTuiMode({ mode: "json", hasUI: false }), false);
  assert.equal(hasDialogUI({ mode: "rpc", hasUI: true }), true);
  assert.equal(hasDialogUI({ mode: "print", hasUI: false }), false);
});

test("/spec-kit-cockpit shows run status, composed step, gate options, and conditions read-only", async () => {
  const envelope = {
    ...composedPausedGateEnvelope(),
    conditions: [
      { source: "log.jsonl", kind: "stale", detail: "log.jsonl could not be re-read." },
    ],
  };
  const { runner, calls } = createStubRunner(() => ({
    ok: true,
    stdout: JSON.stringify(envelope),
    stderr: "",
  }));
  const reports: CommandExecutionReport[] = [];
  const harness = createMockExtensionAPI();
  createWorkflowCockpitExtension({
    runner,
    onCommandReport: (report) => reports.push(report),
  })(harness.api);

  assert.equal(COMMAND_NAME, "spec-kit-cockpit");
  assert.equal(harness.commands.has("spec-kit-cockpit"), true);
  assert.equal(harness.commands.has("cockpit"), false);

  const { ctx, notifications } = createMockContext({ mode: "tui", hasUI: true });
  await harness.commands.get("spec-kit-cockpit")!.handler("status", ctx);

  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0]!.args, ["context", "--json"]);
  assert.equal(notifications.length, 1);
  assert.equal(notifications[0]!.type, "warning");
  const text = notifications[0]!.message;
  assert.match(text, /\[file view\]/);
  assert.match(text, /cockpit-20261225-001/);
  assert.match(text, /review-release > approval/);
  assert.match(text, /Approve the release plan before implementation\?/);
  assert.match(text, /approve \| revise \| reject/);
  assert.match(text, /\[stale\] log\.jsonl/);
  assert.equal(reports.length, 1);
  assert.equal(reports[0]!.delivery.delivered, true);
});

test("/spec-kit-cockpit degrades gracefully in print/json modes and when notify capability is missing", async () => {
  const { runner } = createStubRunner(() => ({
    ok: true,
    stdout: JSON.stringify(liveFlatEnvelope()),
    stderr: "",
  }));
  const reports: CommandExecutionReport[] = [];
  const harness = createMockExtensionAPI();
  createWorkflowCockpitExtension({
    runner,
    onCommandReport: (report) => reports.push(report),
  })(harness.api);

  const handler = harness.commands.get("spec-kit-cockpit")!.handler;

  // Print mode: no UI attempted, never crashes.
  const printMock = createMockContext({ mode: "print", hasUI: false });
  await handler("", printMock.ctx);
  assert.deepEqual(printMock.uiCalls, []);
  assert.deepEqual(reports.at(-1)!.delivery, { delivered: false, reason: "no_ui" });

  // JSON mode: no UI attempted, never crashes.
  const jsonMock = createMockContext({ mode: "json", hasUI: false });
  await handler("", jsonMock.ctx);
  assert.deepEqual(jsonMock.uiCalls, []);
  assert.deepEqual(reports.at(-1)!.delivery, { delivered: false, reason: "no_ui" });

  // TUI mode on a Pi build lacking ctx.ui.notify: structured capability error, no crash.
  const strippedUiMock = createMockContext({ mode: "tui", hasUI: true, ui: {} });
  await handler("", strippedUiMock.ctx);
  assert.deepEqual(reports.at(-1)!.delivery, {
    delivered: false,
    reason: "capability_missing",
    error: "This Pi build lacks notify",
  });

  // Direct safeNotify test on throwing notify never throws uncaught.
  const throwingNotify = safeNotify(
    {
      mode: "tui",
      hasUI: true,
      ui: {
        notify() {
          throw new Error("stale ctx");
        },
      },
    },
    "hello",
  );
  assert.equal(throwingNotify.delivered, false);
  if (!throwingNotify.delivered) {
    assert.equal(throwingNotify.reason, "notify_failed");
  }
});

test("session lifecycle binds cleanly, releases idempotently, and never captures ctx across events", async () => {
  const { runner, calls } = createStubRunner(() => ({
    ok: true,
    stdout: JSON.stringify(liveFlatEnvelope()),
    stderr: "",
  }));
  const harness = createMockExtensionAPI();
  createWorkflowCockpitExtension({ runner })(harness.api);

  const startHandlers = harness.handlers.get("session_start") ?? [];
  const shutdownHandlers = harness.handlers.get("session_shutdown") ?? [];
  assert.equal(startHandlers.length, 1);
  assert.equal(shutdownHandlers.length, 1);

  // Create a session_start ctx that becomes poisoned (throws on any read) immediately after start.
  let poisoned = false;
  const staleStartCtx = new Proxy(
    {},
    {
      get(_target, prop) {
        if (poisoned) {
          throw new Error(`Stale captured ctx accessed property: ${String(prop)}`);
        }
        return prop === "cwd" ? "/stale/cwd" : undefined;
      },
    },
  );

  await startHandlers[0]!({ type: "session_start", reason: "startup" }, staleStartCtx as any);
  poisoned = true;

  // Tool execution and command execution must use only their active ctx, never staleStartCtx.
  const activeTool = createMockContext({ cwd: "/fresh/tool-cwd" });
  const statusRes = await harness.tools
    .get("cockpit_status")!
    .execute("tc-active", {}, undefined, undefined, activeTool.ctx);
  assert.equal(statusRes.isError, undefined);
  assert.equal(calls[0]!.options.cwd, "/fresh/tool-cwd");

  const activeCmd = createMockContext({ cwd: "/fresh/cmd-cwd", mode: "tui", hasUI: true });
  await harness.commands.get("spec-kit-cockpit")!.handler("status", activeCmd.ctx);
  assert.equal(calls[1]!.options.cwd, "/fresh/cmd-cwd");
  assert.equal(activeCmd.notifications.length, 1);

  // Idempotent session_shutdown (multiple calls do not throw).
  await shutdownHandlers[0]!({ type: "session_shutdown", reason: "quit" }, activeCmd.ctx);
  await shutdownHandlers[0]!({ type: "session_shutdown", reason: "quit" }, activeCmd.ctx);
});

test("/spec-kit-cockpit handles no-run, blocked gate, schema mismatch, CLI error, and usage warning", async () => {
  const scenarios = [
    {
      label: "no-run",
      args: "status",
      response: () => ({ ok: true as const, stdout: JSON.stringify(noRunEnvelope()), stderr: "" }),
      expectedLevel: "info",
      expectedPattern: /Run: none \(pointer: empty\)/,
    },
    {
      label: "blocked-gate",
      args: "status",
      response: () => ({ ok: true as const, stdout: JSON.stringify(blockedGateEnvelope()), stderr: "" }),
      expectedLevel: "warning",
      expectedPattern: /Blocked: Undecidable gate/,
    },
    {
      label: "cli-error",
      args: "status",
      response: () => ({
        ok: false as const,
        kind: "exit_error" as const,
        exitCode: 2,
        stdout: "",
        stderr: "not a Spec Kit project",
        message: "not a Spec Kit project",
      }),
      expectedLevel: "error",
      expectedPattern: /Cockpit error \(cli_error\)/,
    },
    {
      label: "unexpected-args",
      args: "invalid-subcommand",
      response: () => ({ ok: true as const, stdout: JSON.stringify(liveFlatEnvelope()), stderr: "" }),
      expectedLevel: "warning",
      expectedPattern: /Usage: \/spec-kit-cockpit/,
    },
  ];

  for (const scenario of scenarios) {
    const { runner } = createStubRunner(scenario.response);
    const harness = createMockExtensionAPI();
    createWorkflowCockpitExtension({ runner })(harness.api);
    const { ctx, notifications } = createMockContext({ mode: "tui", hasUI: true });
    await harness.commands.get("spec-kit-cockpit")!.handler(scenario.args, ctx);
    assert.equal(notifications.length, 1, scenario.label);
    assert.equal(notifications[0]!.type, scenario.expectedLevel, scenario.label);
    assert.match(notifications[0]!.message, scenario.expectedPattern, scenario.label);
  }

  // Schema mismatch in /spec-kit-cockpit triggers install once and warns with /reload.
  const { runner: mismatchRunner, calls: mismatchCalls } = createStubRunner((call) => {
    if (call.args[0] === "context") {
      return { ok: true, stdout: JSON.stringify({ schema_version: 99 }), stderr: "" };
    }
    return {
      ok: true,
      stdout: "updated .pi/extensions/workflow-cockpit/index.ts\n",
      stderr: "",
    };
  });
  const mismatchHarness = createMockExtensionAPI();
  createWorkflowCockpitExtension({ runner: mismatchRunner })(mismatchHarness.api);
  const { ctx, notifications } = createMockContext({ mode: "tui", hasUI: true });
  await mismatchHarness.commands.get("spec-kit-cockpit")!.handler("status", ctx);
  assert.equal(mismatchCalls.length, 2);
  assert.equal(notifications[0]!.type, "warning");
  assert.match(notifications[0]!.message, /\/reload/);
});

test("Pi 1.3.x discovers and loads installed plain .ts extension from .pi/extensions/workflow-cockpit without node_modules", async () => {
  const thisDir = path.dirname(fileURLToPath(import.meta.url));
  const sourceDir = path.resolve(thisDir, "../../../workflow_cockpit/integrations/pi");
  const tmpProject = fs.mkdtempSync(path.join(os.tmpdir(), "cockpit-pi-ext-"));
  const tmpAgentDir = fs.mkdtempSync(path.join(os.tmpdir(), "cockpit-pi-agent-"));

  try {
    const targetDir = path.join(tmpProject, ".pi", "extensions", "workflow-cockpit");
    fs.mkdirSync(targetDir, { recursive: true });
    for (const entry of fs.readdirSync(sourceDir)) {
      if (entry.endsWith(".ts")) {
        fs.copyFileSync(path.join(sourceDir, entry), path.join(targetDir, entry));
      }
    }

    const loaded = await discoverAndLoadExtensions([], tmpProject, tmpAgentDir);
    assert.deepEqual(loaded.errors, []);
    assert.equal(loaded.extensions.length, 1);

    const ext = loaded.extensions[0]!;
    assert.deepEqual(
      [...ext.tools.keys()].sort(),
      [
        "cockpit_abort",
        "cockpit_adopt",
        "cockpit_decide",
        "cockpit_feature_files",
        "cockpit_gate",
        "cockpit_read_feature_file",
        "cockpit_start",
        "cockpit_status",
      ],
    );
    assert.equal(ext.tools.size, 8);
    assert.equal(
      [...ext.tools.keys()].some((name) => name.includes("resume")),
      false,
      "resume must remain strictly user-only (no agent tool)",
    );
    assert.deepEqual([...ext.commands.keys()], ["spec-kit-cockpit"]);
    assert.equal(ext.shortcuts.has("alt+c"), true);
    assert.equal(ext.handlers.has("session_start"), true);
    assert.equal(ext.handlers.has("session_shutdown"), true);
  } finally {
    fs.rmSync(tmpProject, { recursive: true, force: true });
    fs.rmSync(tmpAgentDir, { recursive: true, force: true });
  }
});
