import assert from "node:assert/strict";
import test from "node:test";
import { Text } from "@earendil-works/pi-tui";
import { Value } from "typebox/value";
import { createCockpitAdoptTool } from "../../../workflow_cockpit/integrations/pi/handover.ts";
import { createCockpitHostClient } from "../../../workflow_cockpit/integrations/pi/host_client.ts";
import { createWorkflowCockpitExtension } from "../../../workflow_cockpit/integrations/pi/index.ts";
import { createCockpitDecideTool } from "../../../workflow_cockpit/integrations/pi/lifecycle_tools.ts";
import { createSessionLifecycleState } from "../../../workflow_cockpit/integrations/pi/session.ts";
import { startFakeHost } from "./fake_host.ts";
import {
  composedPausedGateEnvelope,
  createMockContext,
  createMockExtensionAPI,
  createStubRenderContext,
  createStubRunner,
  createStubTheme,
  noRunEnvelope,
} from "./fixtures.ts";

function pausedEnvelope(owner: "none" | "stale" | "live_foreign" = "none") {
  const env = composedPausedGateEnvelope();
  env.run!.owner = owner;
  return env;
}

function failedEnvelope(owner: "none" | "stale" | "live_foreign" = "none") {
  const env = composedPausedGateEnvelope();
  env.run!.status = "failed";
  env.run!.owner = owner;
  env.gate = null;
  env.step = {
    step_id: "implement",
    runtime_step_id: "implement",
    label: "Implement Changes",
    scope_path: [],
    status: "failed",
    active: true,
  };
  return env;
}

function hostRun(status: string, adopted = true) {
  return {
    run_id: "cockpit-20261225-001",
    workflow_id: "demo",
    workflow_name: "Demo Flow",
    status: status === "failed" ? "failure" : status,
    engine_status: status,
    current_step_id: status === "failed" ? "implement" : "review-release:approval",
    branch: "feat/40-handover",
    process_live: status === "running",
    adopted,
    read_only: false,
  };
}

test("extension registers exactly 8 tools (including cockpit_adopt) and ZERO resume tool", () => {
  const harness = createMockExtensionAPI();
  createWorkflowCockpitExtension({ disableAutoPoll: true })(harness.api);
  const names = [...harness.tools.keys()].sort();
  assert.deepEqual(names, [
    "cockpit_abort",
    "cockpit_adopt",
    "cockpit_decide",
    "cockpit_feature_files",
    "cockpit_gate",
    "cockpit_read_feature_file",
    "cockpit_start",
    "cockpit_status",
  ]);
  assert.equal(names.length, 8);
  assert.equal(names.some((n) => n.toLowerCase().includes("resume")), false);
});

test("cockpit_adopt enforces ui_required, confirm capability, run_missing, run_not_paused, and claim_live_foreign before dialog", async () => {
  const session = createSessionLifecycleState();
  let envToReturn = noRunEnvelope();
  const { runner } = createStubRunner(() => ({
    ok: true,
    stdout: JSON.stringify(envToReturn),
    stderr: "",
  }));
  const hostClient = createCockpitHostClient({ session, runner });
  const adoptTool = createCockpitAdoptTool({ session, hostClient, runner });

  assert.equal(adoptTool.annotations?.readOnlyHint, false);
  assert.ok(adoptTool.outputSchema);

  // Non-UI mode refuses immediately.
  for (const mode of ["json", "print"] as const) {
    const { ctx } = createMockContext({ mode, hasUI: false });
    const res = await adoptTool.execute("a1", { run_id: "cockpit-20261225-001" }, undefined, undefined, ctx);
    assert.equal(res.isError, true);
    assert.equal((res.structuredContent as Record<string, any>).error.code, "ui_required");
  }

  // Missing confirm capability refuses cleanly.
  const noConfirm = createMockContext({ mode: "tui", hasUI: true, ui: { notify() {} } });
  const capRes = await adoptTool.execute("a2", { run_id: "cockpit-20261225-001" }, undefined, undefined, noConfirm.ctx);
  assert.equal(capRes.isError, true);
  assert.equal((capRes.structuredContent as Record<string, any>).error.code, "capability_missing");
  assert.equal((capRes.structuredContent as Record<string, any>).error.message, "This Pi build lacks confirm");

  let confirmCalls = 0;
  const { ctx } = createMockContext({
    cwd: "/tmp/no-host-adopt-test",
    mode: "tui",
    hasUI: true,
    ui: {
      confirm: async () => {
        confirmCalls += 1;
        return true;
      },
    },
  });

  // Missing run -> run_missing.
  envToReturn = noRunEnvelope();
  const missing = await adoptTool.execute("a3", { run_id: "cockpit-20261225-001" }, undefined, undefined, ctx);
  assert.equal(missing.isError, true);
  assert.equal((missing.structuredContent as Record<string, any>).error.code, "run_missing");

  // Failed run -> run_not_paused AND points user to /spec-kit-cockpit resume!
  envToReturn = failedEnvelope("none");
  const notPaused = await adoptTool.execute("a4", { run_id: "cockpit-20261225-001" }, undefined, undefined, ctx);
  assert.equal(notPaused.isError, true);
  const notPausedErr = (notPaused.structuredContent as Record<string, any>).error;
  assert.equal(notPausedErr.code, "run_not_paused");
  assert.match(notPausedErr.action, /\/spec-kit-cockpit resume/);

  // Foreign live claim -> claim_live_foreign.
  envToReturn = pausedEnvelope("live_foreign");
  const foreign = await adoptTool.execute("a5", { run_id: "cockpit-20261225-001" }, undefined, undefined, ctx);
  assert.equal(foreign.isError, true);
  assert.equal((foreign.structuredContent as Record<string, any>).error.code, "claim_live_foreign");
  assert.equal(confirmCalls, 0);

  // Renderer check.
  const callComp = adoptTool.renderCall!(
    { run_id: "cockpit-20261225-001" },
    createStubTheme(),
    createStubRenderContext({ run_id: "cockpit-20261225-001" }),
  );
  assert.ok(callComp instanceof Text);
  assert.match(callComp.render(120).join("\n"), /cockpit_adopt.*cockpit-20261225-001/);
});

test("cockpit_adopt handles stale claim recovery, cancel without writes, confirm adopt, and post-adopt cockpit_decide", async () => {
  let adopted = false;
  let decidedOption: string | null = null;
  const host = await startFakeHost((op, args) => {
    if (op === "status") {
      return {
        ok: true,
        result: {
          host: { state: "serving" },
          claim: adopted ? "owned" : "none",
          run: adopted ? hostRun("paused", true) : null,
          resume: null,
          user_only: false,
        },
      };
    }
    if (op === "adopt") {
      assert.equal(args.run_id, "cockpit-20261225-001");
      adopted = true;
      return { ok: true, result: { run: hostRun("paused", true) } };
    }
    if (op === "gate") {
      return {
        ok: true,
        result: {
          gate: {
            id: "approval",
            runtime_step_id: "review-release:approval",
            message: "Approve?",
            options: ["approve", "reject"],
            on_reject: "retry",
            scope_path: ["review-release"],
            token: "tok-after-adopt",
            ledger: { state: "ready", acknowledged: "", reason: "", reason_kind: "" },
            selectable: true,
            blocked: false,
          },
        },
      };
    }
    if (op === "decide") {
      decidedOption = String(args.option);
      assert.equal(args.token, "tok-after-adopt");
      return { ok: true, result: { run: hostRun("running", true), option: args.option } };
    }
    return { ok: false, error: { code: "unknown_op", message: "unknown" } };
  });

  try {
    const session = createSessionLifecycleState();
    const { runner } = createStubRunner(() => ({
      ok: true,
      stdout: JSON.stringify(pausedEnvelope("stale")),
      stderr: "",
    }));
    const hostClient = createCockpitHostClient({ session, runner });
    const adoptTool = createCockpitAdoptTool({ session, hostClient, runner });
    const decideTool = createCockpitDecideTool({ session, hostClient, runner });

    const confirmMessages: Array<{ title: string; message: string }> = [];
    let confirmAnswer = false;
    const { ctx } = createMockContext({
      cwd: host.root,
      mode: "tui",
      hasUI: true,
      ui: {
        confirm: async (title: string, message: string) => {
          confirmMessages.push({ title, message });
          return confirmAnswer;
        },
      },
    });

    // Cancel performs zero adopt RPC.
    confirmAnswer = false;
    const cancelled = await adoptTool.execute("ad1", { run_id: "cockpit-20261225-001" }, undefined, undefined, ctx);
    assert.equal(cancelled.isError, undefined);
    assert.equal(Value.Check(adoptTool.outputSchema!, cancelled.structuredContent), true);
    assert.equal((cancelled.structuredContent as Record<string, any>).cancelled, true);
    assert.equal(adopted, false);
    assert.equal(confirmMessages[0]!.title, "Adopt paused run");
    assert.match(confirmMessages[0]!.message, /stale/i);

    // Confirm adopts the stale-claimed paused run without signalling any PID.
    confirmAnswer = true;
    const okAdopt = await adoptTool.execute("ad2", { run_id: "cockpit-20261225-001" }, undefined, undefined, ctx);
    assert.equal(okAdopt.isError, undefined);
    assert.equal(Value.Check(adoptTool.outputSchema!, okAdopt.structuredContent), true);
    assert.equal((okAdopt.structuredContent as Record<string, any>).ok, true);
    assert.equal(adopted, true);

    // Adopted run now proceeds directly through cockpit_decide!
    const decided = await decideTool.execute(
      "dec1",
      { run_id: "cockpit-20261225-001", option: "approve" },
      undefined,
      undefined,
      ctx,
    );
    assert.equal(decided.isError, undefined);
    assert.equal(decidedOption, "approve");
    hostClient.disconnect();
  } finally {
    await host.close();
  }
});

test("/spec-kit-cockpit resume is user-only, warns about discarding failure evidence, cancels cleanly, adopts+resumes with token, and handles refusals", async () => {
  let hostOwned = false;
  let resumeAvailable = true;
  let resumedWithToken: string | null = null;
  let adoptCount = 0;

  const host = await startFakeHost((op, args) => {
    if (op === "status") {
      return {
        ok: true,
        result: {
          host: { state: "serving" },
          claim: hostOwned ? "owned" : "none",
          run: hostOwned ? { ...hostRun(resumedWithToken ? "running" : "failed"), engine_status: "failed" } : null,
          resume: hostOwned
            ? {
                available: resumeAvailable,
                reason: resumeAvailable ? "" : "Workflow is disabled in registry.",
                step_id: "implement",
                step_label: "Implement Changes",
                token: resumeAvailable ? "tok-resume-42" : null,
              }
            : null,
          user_only: false,
        },
      };
    }
    if (op === "adopt") {
      adoptCount += 1;
      hostOwned = true;
      return { ok: true, result: { run: hostRun("failed", true) } };
    }
    if (op === "resume") {
      resumedWithToken = String(args.token);
      return {
        ok: true,
        result: { run: hostRun("running", true), user_only: true, reason: "user-only" },
      };
    }
    return { ok: false, error: { code: "unknown_op", message: "unknown" } };
  });

  try {
    let envToReturn = failedEnvelope("none");
    const { runner } = createStubRunner(() => ({
      ok: true,
      stdout: JSON.stringify(envToReturn),
      stderr: "",
    }));
    const harness = createMockExtensionAPI();
    createWorkflowCockpitExtension({ runner, disableAutoPoll: true })(harness.api);

    const confirmDialogs: Array<{ title: string; message: string }> = [];
    let actions: string[] = [];
    const notifications: Array<{ message: string; type?: string }> = [];
    let confirmAnswer = false;
    const { ctx } = createMockContext({
      cwd: host.root,
      mode: "rpc",
      hasUI: true,
      ui: {
        notify: (message: string, type?: string) => notifications.push({ message, type }),
        setWidget: () => {},
        select: async (_title: string, options: string[]) => {
          actions = options;
          return undefined;
        },
        confirm: async (title: string, message: string) => {
          confirmDialogs.push({ title, message });
          return confirmAnswer;
        },
      },
    });

    // Non-UI mode refuses adopt & resume cleanly with zero UI calls or mutations.
    const jsonMock = createMockContext({ cwd: host.root, mode: "json", hasUI: false });
    await harness.commands.get("spec-kit-cockpit")!.handler("adopt", jsonMock.ctx);
    await harness.commands.get("spec-kit-cockpit")!.handler("resume", jsonMock.ctx);
    assert.deepEqual(jsonMock.uiCalls, []);
    assert.equal(adoptCount, 0);

    // Resuming a non-failed (paused) run refuses BEFORE any confirm dialog.
    envToReturn = pausedEnvelope("none");
    await harness.commands.get("spec-kit-cockpit")!.handler("resume", ctx);
    assert.equal(confirmDialogs.length, 0);
    assert.match(notifications.at(-1)!.message, /run_not_failed/);

    // Cancel at resume confirm warns about discarding failure evidence and performs zero adopt/resume RPCs!
    envToReturn = failedEnvelope("none");
    confirmAnswer = false;
    await harness.commands.get("spec-kit-cockpit")!.handler("resume", ctx);
    assert.equal(confirmDialogs.length, 1);
    assert.equal(confirmDialogs[0]!.title, "Resume failed run");
    assert.match(confirmDialogs[0]!.message, /discards failure evidence/i);
    assert.equal(adoptCount, 0);
    assert.equal(resumedWithToken, null);

    // Unavailable resume token refuses cleanly with resume_unavailable and preserves reason.
    confirmAnswer = true;
    resumeAvailable = false;
    await harness.commands.get("spec-kit-cockpit")!.handler("resume", ctx);
    assert.equal(adoptCount, 1);
    assert.equal(resumedWithToken, null);
    assert.match(notifications.at(-1)!.message, /resume_unavailable/);
    assert.match(notifications.at(-1)!.message, /Workflow is disabled in registry/);
    envToReturn = failedEnvelope("live_foreign");
    await harness.commands.get("spec-kit-cockpit")!.handler("menu", ctx);
    assert.ok(!actions.includes("Resume failed run") && !actions.includes("Abort run"));

    // Available resume token on already-owned failed run skips redundant adopt and calls host op:"resume"!
    resumeAvailable = true;
    await harness.commands.get("spec-kit-cockpit")!.handler("menu", ctx);
    assert.ok(actions.includes("Resume failed run"));
    assert.ok(!actions.includes("Abort run"));
    await harness.commands.get("spec-kit-cockpit")!.handler("resume", ctx);
    assert.equal(adoptCount, 1);
    assert.equal(resumedWithToken, "tok-resume-42");
    assert.equal(host.requests.some((r) => r.op === "resume"), true);
    assert.equal(host.requests.some((r) => r.op === "resume_failed"), false);
    assert.match(notifications.at(-1)!.message, /Resumed failed run/);
    await harness.commands.get("spec-kit-cockpit")!.handler("menu", ctx);
    assert.ok(actions.includes("Abort run"));
    assert.ok(!actions.includes("Resume failed run"));

    await harness.handlers.get("session_shutdown")![0]!({ type: "session_shutdown", reason: "quit" }, ctx);
  } finally {
    await host.close();
  }
});

test("interactive /spec-kit-cockpit menu offers Adopt paused run and Resume failed run contextually", async () => {
  let envToReturn = pausedEnvelope("none");
  const { runner } = createStubRunner(() => ({
    ok: true,
    stdout: JSON.stringify(envToReturn),
    stderr: "",
  }));
  const harness = createMockExtensionAPI();
  createWorkflowCockpitExtension({ runner, disableAutoPoll: true })(harness.api);

  const offeredMenus: string[][] = [];
  const { ctx } = createMockContext({
    cwd: "/tmp/no-host-menu-handover",
    mode: "tui",
    hasUI: true,
    ui: {
      notify: () => {},
      setWidget: () => {},
      select: async (_title: string, options: string[]) => {
        offeredMenus.push(options);
        return undefined;
      },
      confirm: async () => false,
    },
  });

  // Paused unclaimed run -> offers "Adopt paused run".
  envToReturn = pausedEnvelope("none");
  await harness.commands.get("spec-kit-cockpit")!.handler("", ctx);
  assert.equal(offeredMenus[0]!.includes("Adopt paused run"), true);
  assert.equal(offeredMenus[0]!.includes("Resume failed run"), false);

  // Failed unclaimed run -> offers "Resume failed run".
  envToReturn = failedEnvelope("none");
  await harness.commands.get("spec-kit-cockpit")!.handler("", ctx);
  assert.equal(offeredMenus[1]!.includes("Resume failed run"), true);
  assert.equal(offeredMenus[1]!.includes("Adopt paused run"), false);
});

test("/spec-kit-cockpit adopt defaults to current pointer, cancels with zero writes, and confirms over live host", async () => {
  let adoptedRunId: string | null = null;
  const host = await startFakeHost((op, args) => {
    if (op === "status") {
      return {
        ok: true,
        result: {
          host: { state: "serving" },
          claim: adoptedRunId ? "owned" : "none",
          run: adoptedRunId ? hostRun("paused", true) : null,
          resume: null,
          user_only: false,
        },
      };
    }
    if (op === "adopt") {
      adoptedRunId = String(args.run_id);
      return { ok: true, result: { run: hostRun("paused", true) } };
    }
    return { ok: false, error: { code: "unknown_op", message: "unknown" } };
  });

  try {
    const { runner } = createStubRunner(() => ({
      ok: true,
      stdout: JSON.stringify(pausedEnvelope(adoptedRunId ? "live_foreign" : "none")),
      stderr: "",
    }));
    let controller: { readonly viewMode: string } | undefined;
    const harness = createMockExtensionAPI();
    createWorkflowCockpitExtension({
      runner,
      disableAutoPoll: true,
      onControllerCreated: (c) => {
        controller = c;
      },
    })(harness.api);

    let confirmAnswer = false;
    const notifications: Array<{ message: string; type?: string }> = [];
    const widgetLines: unknown[] = [];
    const { ctx } = createMockContext({
      cwd: host.root,
      mode: "rpc",
      hasUI: true,
      ui: {
        notify: (message: string, type?: string) => notifications.push({ message, type }),
        setWidget: (_key: string, content: unknown) => {
          widgetLines.push(content);
        },
        confirm: async () => confirmAnswer,
      },
    });

    await harness.commands.get("spec-kit-cockpit")!.handler("adopt", ctx);
    assert.equal(adoptedRunId, null);
    assert.match(notifications.at(-1)!.message, /cancelled/i);

    confirmAnswer = true;
    await harness.commands.get("spec-kit-cockpit")!.handler("adopt", ctx);
    assert.equal(adoptedRunId, "cockpit-20261225-001");
    assert.equal(controller?.viewMode, "owner");
    assert.match((widgetLines.at(-1) as string[])[0]!, /^\[owner view\]/);
    assert.match(notifications.at(-1)!.message, /Adopted paused run/);
    await harness.handlers.get("session_shutdown")![0]!({ type: "session_shutdown", reason: "quit" }, ctx);
  } finally {
    await host.close();
  }
});
