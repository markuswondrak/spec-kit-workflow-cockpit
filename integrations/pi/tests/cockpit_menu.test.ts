import assert from "node:assert/strict";
import test from "node:test";
import type { TUI } from "@earendil-works/pi-tui";
import {
  SHORTCUT_KEY,
  createWorkflowCockpitExtension,
} from "../../../workflow_cockpit/integrations/pi/index.ts";
import { hasUnclosedOsc8 } from "../../../workflow_cockpit/integrations/pi/links.ts";
import {
  composedPausedGateEnvelope,
  createMockContext,
  createMockExtensionAPI,
  createStubRunner,
  createStubTheme,
  noRunEnvelope,
} from "./fixtures.ts";
import { startFakeHost } from "./fake_host.ts";

function hostRun(status = "paused") {
  return {
    run_id: "cockpit-20261225-001",
    workflow_id: "demo",
    workflow_name: "Demo Flow",
    status,
    engine_status: status,
    current_step_id: "review-release:approval",
    branch: "feat/39-lifecycle",
    process_live: status === "running",
    adopted: false,
    read_only: false,
  };
}

function hostGate(overrides: Record<string, unknown> = {}) {
  return {
    id: "approval",
    runtime_step_id: "review-release:approval",
    message: "Approve the release plan before implementation?",
    options: ["approve", "revise", "reject"],
    on_reject: "retry",
    scope_path: ["review-release"],
    token: "tok-gate-1",
    ledger: { state: "ready", acknowledged: "", reason: "", reason_kind: "" },
    selectable: true,
    blocked: false,
    ...overrides,
  };
}

test("direct /spec-kit-cockpit actions, alt+c shortcut, foreign live claim refusal, and agent gate wake", async () => {
  let decidedOption: string | null = null;
  let hostClaim: "owned" | "live_foreign" = "owned";
  let hostRunId = "cockpit-20261225-001";
  const host = await startFakeHost((op, args) => {
    if (op === "status") {
      return {
        ok: true,
        result: {
          host: { state: "serving" },
          claim: hostClaim,
          run: { ...hostRun("paused"), run_id: hostRunId },
          resume: null,
          user_only: false,
        },
      };
    }
    if (op === "gate") {
      return { ok: true, result: { gate: hostGate() } };
    }
    if (op === "decide") {
      decidedOption = String(args.option);
      return { ok: true, result: { run: hostRun("running"), option: args.option } };
    }
    return { ok: false, error: { code: "unknown_op", message: "unknown" } };
  });

  try {
    // Mirror real file_view.py: stateless RunClaimStore always reports owner="live_foreign" for any live claim!
    const envWithLiveClaim = composedPausedGateEnvelope();
    envWithLiveClaim.run!.owner = "live_foreign";
    const { runner } = createStubRunner(() => ({
      ok: true,
      stdout: JSON.stringify(envWithLiveClaim),
      stderr: "",
    }));
    const harness = createMockExtensionAPI();
    createWorkflowCockpitExtension({ runner, disableAutoPoll: true })(harness.api);
    assert.equal(harness.shortcuts.has(SHORTCUT_KEY), true);

    const selectCalls: Array<{ title: string; options: string[] }> = [];
    const notifications: Array<{ message: string; type?: string }> = [];
    const widgetContents: unknown[] = [];
    const { ctx } = createMockContext({
      cwd: host.root,
      mode: "tui",
      hasUI: true,
      ui: {
        notify: (message: string, type?: string) => notifications.push({ message, type }),
        setWidget: (_key: string, content: unknown) => {
          widgetContents.push(content);
        },
        select: async (title: string, options: string[]) => {
          selectCalls.push({ title, options });
          if (title === "Workflow Cockpit") return "Decide gate";
          if (title === "Select gate option") return "revise";
          return undefined;
        },
        confirm: async () => true,
      },
    });

    // Session start silently attaches to live host and switches widget to [owner view] with OSC 8 review links.
    await harness.handlers.get("session_start")![0]!({ type: "session_start", reason: "startup" }, ctx);
    await new Promise((resolve) => setTimeout(resolve, 40));

    const widgetFactory = widgetContents.at(-1) as (t: TUI, th: ReturnType<typeof createStubTheme>) => {
      render(w: number): string[];
    };
    const renderedWidget = widgetFactory({} as TUI, createStubTheme()).render(96);
    assert.match(renderedWidget[0]!, /^\[owner view\]/);
    const joinedWidget = renderedWidget.join("\n");
    assert.ok(joinedWidget.includes("\x1b]8;;file://"));
    assert.ok(joinedWidget.includes("/specs/037-pi-scaffold/spec.md\x07"));
    assert.equal(hasUnclosedOsc8(joinedWidget), false);

    // /spec-kit-cockpit status in TUI shows [owner view] and clickable OSC 8 review file links even when file_view reports owner="live_foreign".
    await harness.commands.get("spec-kit-cockpit")!.handler("status", ctx);
    const statusMsg = notifications.at(-1)!.message;
    assert.match(statusMsg, /^\[owner view\] Workflow Cockpit/);
    assert.ok(statusMsg.includes("\x1b]8;;file://"));
    assert.ok(statusMsg.includes("/specs/037-pi-scaffold/spec.md\x07"));
    assert.equal(hasUnclosedOsc8(statusMsg), false);

    // Host reporting claim="live_foreign" or a mismatched run_id drops both status and widget back to [file view].
    hostClaim = "live_foreign";
    await harness.commands.get("spec-kit-cockpit")!.handler("status", ctx);
    assert.match(notifications.at(-1)!.message, /^\[file view\] Workflow Cockpit/);
    assert.match(
      (widgetContents.at(-1) as (t: TUI, th: ReturnType<typeof createStubTheme>) => { render(w: number): string[] })(
        {} as TUI,
        createStubTheme(),
      ).render(96)[0]!,
      /^\[file view\]/,
    );
    hostClaim = "owned";
    hostRunId = "different-run-id";
    await harness.commands.get("spec-kit-cockpit")!.handler("status", ctx);
    assert.match(notifications.at(-1)!.message, /^\[file view\] Workflow Cockpit/);
    hostRunId = "cockpit-20261225-001";
    await harness.commands.get("spec-kit-cockpit")!.handler("status", ctx);
    assert.match(notifications.at(-1)!.message, /^\[owner view\] Workflow Cockpit/);

    // Pushed selectable gate_open wakes agent once per (run_id, runtime_step_id, token) with followUp delivery!
    host.pushEvent({
      event: "gate_open",
      seq: 1,
      data: { run_id: "cockpit-20261225-001", gate: hostGate({ token: "tok-wake-1" }) },
    });
    host.pushEvent({
      event: "gate_open",
      seq: 2,
      data: { run_id: "cockpit-20261225-001", gate: hostGate({ token: "tok-wake-1" }) },
    });
    // Blocked gate must NOT wake the agent.
    host.pushEvent({
      event: "gate_open",
      seq: 3,
      data: {
        run_id: "cockpit-20261225-001",
        gate: hostGate({ token: "tok-blocked", blocked: true, selectable: false }),
      },
    });
    // New token DOES wake the agent again.
    host.pushEvent({
      event: "gate_open",
      seq: 4,
      data: { run_id: "cockpit-20261225-001", gate: hostGate({ token: "tok-wake-2" }) },
    });
    await new Promise((resolve) => setTimeout(resolve, 60));

    assert.equal(harness.sentMessages.length, 2);
    assert.deepEqual(harness.sentMessages[0]!.options, { triggerTurn: true, deliverAs: "followUp" });
    const wakeText = String(harness.sentMessages[0]!.message.content);
    assert.match(wakeText, /cockpit-20261225-001/);
    assert.match(wakeText, /approve \| revise \| reject/);
    assert.match(wakeText, /Review files:/);
    assert.match(wakeText, /\[spec\.md\]\(file:\/\/.*\/specs\/037-pi-scaffold\/spec\.md\)/);
    assert.match(wakeText, /Never decide a gate autonomously/i);

    // Invoking alt+c runs direct /spec-kit-cockpit menu -> Decide gate -> select exact options -> confirm -> decide.
    await harness.shortcuts.get(SHORTCUT_KEY)!.handler(ctx);
    assert.equal(decidedOption, "revise");
    const optionSelect = selectCalls.find((c) => c.title === "Select gate option");
    assert.deepEqual(optionSelect?.options, ["approve", "revise", "reject"]);

    await harness.handlers.get("session_shutdown")![0]!({ type: "session_shutdown", reason: "quit" }, ctx);
  } finally {
    await host.close();
  }

  // Foreign live claim with no host socket refuses directly with TUI/foreign guidance.
  const foreignEnv = composedPausedGateEnvelope();
  foreignEnv.run!.owner = "live_foreign";
  const { runner: foreignRunner } = createStubRunner(() => ({
    ok: true,
    stdout: JSON.stringify(foreignEnv),
    stderr: "",
  }));
  const foreignHarness = createMockExtensionAPI();
  createWorkflowCockpitExtension({ runner: foreignRunner, disableAutoPoll: true })(foreignHarness.api);
  const foreignMock = createMockContext({ cwd: "/tmp/no-host-here", mode: "rpc", hasUI: true });
  await foreignHarness.commands.get("spec-kit-cockpit")!.handler("decide", foreignMock.ctx);
  assert.equal(foreignMock.notifications.length, 1);
  assert.equal(foreignMock.notifications[0]!.type, "error");
  assert.match(foreignMock.notifications[0]!.message, /claim_live_foreign/);
  assert.match(foreignMock.notifications[0]!.message, /cockpit-20261225-001/);
  assert.match(foreignMock.notifications[0]!.message, /TUI/);
});

test("/spec-kit-cockpit start prompts missing inputs, abort confirms/cancels, stale_token maps cleanly, and non-UI refuses", async () => {
  let startedValues: Record<string, unknown> | null = null;
  let aborted = false;
  let staleMode = false;
  const host = await startFakeHost((op, args) => {
    if (op === "list") {
      return {
        ok: true,
        result: {
          workflows: [
            { id: "demo", name: "Demo", version: "1.0.0", description: "", enabled: true },
            { id: "disabled", name: "Other", version: "1.0.0", description: "", enabled: false },
          ],
        },
      };
    }
    if (op === "validate") {
      const values = (args.values ?? {}) as Record<string, string>;
      return values.spec
        ? { ok: true, result: { workflow_id: "demo", values, errors: {}, valid: true } }
        : { ok: true, result: { workflow_id: "demo", values, errors: { spec: "Enter spec name" }, valid: false } };
    }
    if (op === "start") {
      startedValues = (args.values ?? {}) as Record<string, unknown>;
      return { ok: true, result: { run: hostRun("running") } };
    }
    if (op === "status") {
      return {
        ok: true,
        result: { host: { state: "serving" }, claim: "owned", run: startedValues ? hostRun("paused") : null, resume: null, user_only: false },
      };
    }
    if (op === "gate") {
      return { ok: true, result: { gate: hostGate() } };
    }
    if (op === "decide" && staleMode) {
      return { ok: false, error: { code: "stale_token", message: "The gate changed." } };
    }
    if (op === "abort") {
      assert.equal(args.run_id, "cockpit-20261225-001");
      aborted = true;
      return {
        ok: true,
        result: { run: hostRun("aborted"), abort: { signalled: true, reaped: true, escalation: null } },
      };
    }
    return { ok: false, error: { code: "unknown_op", message: "unknown" } };
  });

  try {
    const { runner } = createStubRunner(() => ({
      ok: true,
      stdout: JSON.stringify(noRunEnvelope()),
      stderr: "",
    }));
    const harness = createMockExtensionAPI();
    createWorkflowCockpitExtension({ runner, disableAutoPoll: true })(harness.api);

    const notifications: Array<{ message: string; type?: string }> = [];
    let confirmAnswer = true;
    const { ctx } = createMockContext({
      cwd: host.root,
      mode: "rpc",
      hasUI: true,
      ui: {
        notify: (message: string, type?: string) => notifications.push({ message, type }),
        setWidget: () => {},
        select: async (title: string) => (title === "Select workflow" ? "demo" : "approve"),
        input: async () => "feature-39",
        confirm: async () => confirmAnswer,
      },
    });

    await harness.commands.get("spec-kit-cockpit")!.handler("start disabled", ctx);
    assert.match(notifications.at(-1)!.message, /not enabled/);
    assert.ok(!host.requests.some((request) => request.op === "validate" || request.op === "start"));

    await harness.commands.get("spec-kit-cockpit")!.handler("start", ctx);
    assert.deepEqual(startedValues, { spec: "feature-39" });
    const validations = host.requests.filter((request) => request.op === "validate").length;
    await harness.commands.get("spec-kit-cockpit")!.handler("start demo", ctx);
    assert.match(notifications.at(-1)!.message, /run_in_progress/);
    assert.equal(host.requests.filter((request) => request.op === "validate").length, validations);

    // stale_token refusal maps cleanly via /spec-kit-cockpit decide.
    staleMode = true;
    await harness.commands.get("spec-kit-cockpit")!.handler("decide", ctx);
    assert.match(notifications.at(-1)!.message, /stale_token/);

    // /spec-kit-cockpit abort cancel -> no abort, confirm -> aborts.
    confirmAnswer = false;
    await harness.commands.get("spec-kit-cockpit")!.handler("abort", ctx);
    assert.equal(aborted, false);
    confirmAnswer = true;
    await harness.commands.get("spec-kit-cockpit")!.handler("abort", ctx);
    assert.equal(aborted, true);

    // Non-UI modes refuse lifecycle subcommands cleanly without touching UI.
    const printMock = createMockContext({ cwd: host.root, mode: "print", hasUI: false });
    for (const sub of ["start", "decide", "abort"]) {
      await harness.commands.get("spec-kit-cockpit")!.handler(sub, printMock.ctx);
    }
    assert.deepEqual(printMock.uiCalls, []);
  } finally {
    await host.close();
  }
});
