import assert from "node:assert/strict";
import test from "node:test";
import { Text } from "@earendil-works/pi-tui";
import { Value } from "typebox/value";
import { createCockpitHostClient } from "../../../workflow_cockpit/integrations/pi/host_client.ts";
import {
  createCockpitAbortTool,
  createCockpitDecideTool,
  createCockpitStartTool,
} from "../../../workflow_cockpit/integrations/pi/lifecycle_tools.ts";
import { createSessionLifecycleState } from "../../../workflow_cockpit/integrations/pi/session.ts";
import {
  composedPausedGateEnvelope,
  createMockContext,
  createStubRenderContext,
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

test("lifecycle tools refuse ui_required in non-UI modes and capability_missing without confirm before touching host", async () => {
  const session = createSessionLifecycleState();
  const { runner, calls } = createStubRunner(() => {
    throw new Error("should never spawn CLI or host in non-UI mode");
  });
  const hostClient = createCockpitHostClient({ session, runner });
  const tools = [
    createCockpitStartTool({ session, hostClient, runner }),
    createCockpitDecideTool({ session, hostClient, runner }),
    createCockpitAbortTool({ session, hostClient, runner }),
  ];

  for (const tool of tools) {
    assert.equal(tool.annotations?.readOnlyHint, false);
    assert.ok(tool.outputSchema);
    assert.equal(typeof tool.renderCall, "function");
    assert.equal(typeof tool.renderResult, "function");
  }

  for (const mode of ["json", "print"] as const) {
    const { ctx } = createMockContext({ mode, hasUI: false });
    const startRes = await tools[0]!.execute("t1", { workflow_id: "demo" } as any, undefined, undefined, ctx);
    const decideRes = await tools[1]!.execute("t2", { run_id: "r1", option: "approve" } as any, undefined, undefined, ctx);
    const abortRes = await tools[2]!.execute("t3", { run_id: "r1" } as any, undefined, undefined, ctx);
    for (const res of [startRes, decideRes, abortRes]) {
      assert.equal(res.isError, true);
      assert.equal((res.structuredContent as Record<string, any>).error.code, "ui_required");
    }
  }

  const noConfirm = createMockContext({ mode: "tui", hasUI: true, ui: { notify() {} } });
  const capRes = await tools[0]!.execute("t4", { workflow_id: "demo" } as any, undefined, undefined, noConfirm.ctx);
  assert.equal(capRes.isError, true);
  assert.equal((capRes.structuredContent as Record<string, any>).error.code, "capability_missing");
  assert.equal((capRes.structuredContent as Record<string, any>).error.message, "This Pi build lacks confirm");
  assert.equal(calls.length, 0);
});

test("cockpit_start validates, confirms, handles cancel without start, and submits on confirm", async () => {
  let startedCalls = 0;
  const host = await startFakeHost((op, args) => {
    if (op === "status") {
      return { ok: true, result: { host: { state: "serving" }, claim: "none", run: null, resume: null, user_only: false } };
    }
    if (op === "list") {
      return {
        ok: true,
        result: {
          workflows: [
            { id: "demo", name: "Demo Flow", version: "1.0.0", description: "d", enabled: true },
            { id: "disabled-wf", name: "Disabled", version: "1.0.0", description: "", enabled: false },
          ],
        },
      };
    }
    if (op === "validate") {
      const values = (args.values ?? {}) as Record<string, string>;
      if (!values.spec) {
        return { ok: true, result: { workflow_id: "demo", values, errors: { spec: "required" }, valid: false } };
      }
      return { ok: true, result: { workflow_id: "demo", values, errors: {}, valid: true } };
    }
    if (op === "start") {
      startedCalls += 1;
      return { ok: true, result: { run: hostRun("running") } };
    }
    return { ok: false, error: { code: "unknown_op", message: "unknown" } };
  });

  try {
    const session = createSessionLifecycleState();
    const { runner } = createStubRunner(() => ({
      ok: true,
      stdout: JSON.stringify(noRunEnvelope()),
      stderr: "",
    }));
    const hostClient = createCockpitHostClient({ session, runner });
    const startTool = createCockpitStartTool({ session, hostClient, runner });

    // Validation failure refuses before confirm dialog.
    let confirmCalls = 0;
    let confirmAnswer = false;
    const { ctx } = createMockContext({
      cwd: host.root,
      mode: "tui",
      hasUI: true,
      ui: {
        confirm: async () => {
          confirmCalls += 1;
          return confirmAnswer;
        },
      },
    });

    const invalid = await startTool.execute("s1", { workflow_id: "demo" }, undefined, undefined, ctx);
    assert.equal(invalid.isError, true);
    assert.equal((invalid.structuredContent as Record<string, any>).error.code, "validation_failed");
    assert.equal(confirmCalls, 0);

    // Cancel at confirm returns cancelled:true with zero start RPC.
    confirmAnswer = false;
    const cancelled = await startTool.execute(
      "s2",
      { workflow_id: "demo", values: { spec: "039" } },
      undefined,
      undefined,
      ctx,
    );
    assert.equal(cancelled.isError, undefined);
    assert.equal(Value.Check(startTool.outputSchema!, cancelled.structuredContent), true);
    assert.equal((cancelled.structuredContent as Record<string, any>).cancelled, true);
    assert.equal(startedCalls, 0);

    // Confirm submits host op:start.
    confirmAnswer = true;
    const started = await startTool.execute(
      "s3",
      { workflow_id: "demo", values: { spec: "039" } },
      undefined,
      undefined,
      ctx,
    );
    assert.equal(started.isError, undefined);
    assert.equal(Value.Check(startTool.outputSchema!, started.structuredContent), true);
    assert.equal((started.structuredContent as Record<string, any>).ok, true);
    assert.equal(startedCalls, 1);
    hostClient.disconnect();
  } finally {
    await host.close();
  }
});

test("cockpit_decide and cockpit_abort enforce run_id, declared options, confirmation, cancel, and renderers", async () => {
  let decideCalls = 0;
  let abortCalls = 0;
  const host = await startFakeHost((op, args) => {
    if (op === "status") {
      return { ok: true, result: { host: { state: "serving" }, claim: "owned", run: hostRun("paused"), resume: null, user_only: false } };
    }
    if (op === "gate") {
      return { ok: true, result: { gate: hostGate() } };
    }
    if (op === "decide") {
      decideCalls += 1;
      assert.equal(args.token, "tok-gate-1");
      return { ok: true, result: { run: hostRun("running"), option: args.option } };
    }
    if (op === "abort") {
      assert.equal(args.run_id, "cockpit-20261225-001");
      abortCalls += 1;
      return { ok: true, result: { run: hostRun("aborted"), abort: { signalled: true, reaped: true, escalation: null } } };
    }
    return { ok: false, error: { code: "unknown_op", message: "unknown" } };
  });

  try {
    const session = createSessionLifecycleState();
    const { runner } = createStubRunner(() => ({
      ok: true,
      stdout: JSON.stringify(composedPausedGateEnvelope()),
      stderr: "",
    }));
    const hostClient = createCockpitHostClient({ session, runner });
    const decideTool = createCockpitDecideTool({ session, hostClient, runner });
    const abortTool = createCockpitAbortTool({ session, hostClient, runner });

    let confirmCount = 0;
    let confirmAnswer = false;
    const { ctx } = createMockContext({
      cwd: host.root,
      mode: "tui",
      hasUI: true,
      ui: {
        confirm: async () => {
          confirmCount += 1;
          return confirmAnswer;
        },
      },
    });

    // Wrong run_id refuses before any confirm dialog.
    const wrongRun = await decideTool.execute(
      "d1",
      { run_id: "wrong-run", option: "approve" },
      undefined,
      undefined,
      ctx,
    );
    assert.equal(wrongRun.isError, true);
    assert.equal((wrongRun.structuredContent as Record<string, any>).error.code, "run_id_mismatch");
    assert.equal(confirmCount, 0);

    // Undeclared option refuses before any confirm dialog and lists exact declared options.
    const badOpt = await decideTool.execute(
      "d2",
      { run_id: "cockpit-20261225-001", option: "ship-anyway" },
      undefined,
      undefined,
      ctx,
    );
    assert.equal(badOpt.isError, true);
    assert.equal((badOpt.structuredContent as Record<string, any>).error.code, "undeclared_option");
    assert.match((badOpt.structuredContent as Record<string, any>).error.message, /approve \| revise \| reject/);
    assert.equal(confirmCount, 0);

    // Cancel on confirm sends zero decide RPC.
    confirmAnswer = false;
    const cancelledDecide = await decideTool.execute(
      "d3",
      { run_id: "cockpit-20261225-001", option: "approve" },
      undefined,
      undefined,
      ctx,
    );
    assert.equal(Value.Check(decideTool.outputSchema!, cancelledDecide.structuredContent), true);
    assert.equal((cancelledDecide.structuredContent as Record<string, any>).cancelled, true);
    assert.equal(decideCalls, 0);

    // Confirm submits exact declared option + fresh token.
    confirmAnswer = true;
    const okDecide = await decideTool.execute(
      "d4",
      { run_id: "cockpit-20261225-001", option: "approve" },
      undefined,
      undefined,
      ctx,
    );
    assert.equal(Value.Check(decideTool.outputSchema!, okDecide.structuredContent), true);
    assert.equal((okDecide.structuredContent as Record<string, any>).ok, true);
    assert.equal(decideCalls, 1);

    // Abort cancel -> 0 RPC, confirm -> 1 RPC.
    confirmAnswer = false;
    const cancelledAbort = await abortTool.execute("a1", { run_id: "cockpit-20261225-001" }, undefined, undefined, ctx);
    assert.equal(Value.Check(abortTool.outputSchema!, cancelledAbort.structuredContent), true);
    assert.equal(abortCalls, 0);

    confirmAnswer = true;
    const okAbort = await abortTool.execute("a2", { run_id: "cockpit-20261225-001" }, undefined, undefined, ctx);
    assert.equal(Value.Check(abortTool.outputSchema!, okAbort.structuredContent), true);
    assert.equal((okAbort.structuredContent as Record<string, any>).ok, true);
    assert.equal(abortCalls, 1);

    // Renderers return Text components cleanly.
    const theme = createStubTheme();
    const callComp = decideTool.renderCall!(
      { run_id: "cockpit-20261225-001", option: "approve" },
      theme,
      createStubRenderContext({ run_id: "cockpit-20261225-001", option: "approve" }),
    );
    assert.ok(callComp instanceof Text);
    assert.match(callComp.render(120).join("\n"), /cockpit_decide.*approve/);
    hostClient.disconnect();
  } finally {
    await host.close();
  }
});
