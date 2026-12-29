import assert from "node:assert/strict";
import test from "node:test";
import type { TUI } from "@earendil-works/pi-tui";
import { safeSetWidget } from "../../../workflow_cockpit/integrations/pi/capabilities.ts";
import {
  WIDGET_KEY,
  createWorkflowCockpitExtension,
} from "../../../workflow_cockpit/integrations/pi/index.ts";
import { hasUnclosedOsc8 } from "../../../workflow_cockpit/integrations/pi/links.ts";
import {
  createCockpitStatusController,
  formatGateNotification,
  gateOccurrenceKey,
  type CockpitStatusController,
} from "../../../workflow_cockpit/integrations/pi/poller.ts";
import { createSessionLifecycleState } from "../../../workflow_cockpit/integrations/pi/session.ts";
import {
  blockedGateEnvelope,
  composedPausedGateEnvelope,
  createMockContext,
  createMockExtensionAPI,
  createStubRunner,
  createStubTheme,
  liveFlatEnvelope,
  noRunEnvelope,
} from "./fixtures.ts";

type WidgetCall = {
  key: string;
  content: unknown;
  options: unknown;
};

function createWidgetTrackingContext(options: {
  cwd?: string;
  mode?: "tui" | "rpc" | "json" | "print";
  hasUI?: boolean;
  omitSetWidget?: boolean;
  omitNotify?: boolean;
} = {}) {
  const widgetCalls: WidgetCall[] = [];
  const notifications: Array<{ message: string; type?: string }> = [];
  const mode = options.mode ?? "tui";
  const hasUI = options.hasUI ?? (mode === "tui" || mode === "rpc");
  const ui: Record<string, unknown> = {};

  if (!options.omitSetWidget) {
    ui.setWidget = (key: string, content: unknown, widgetOpts?: unknown) => {
      widgetCalls.push({ key, content, options: widgetOpts });
    };
  }
  if (!options.omitNotify) {
    ui.notify = (message: string, type?: string) => {
      notifications.push({ message, type });
    };
  }

  const base = createMockContext({
    cwd: options.cwd ?? "/repo",
    mode,
    hasUI,
    ui,
  });

  return { ctx: base.ctx, widgetCalls, notifications };
}

test("gateOccurrenceKey and formatGateNotification identify (run_id, runtime_step_id, attempts)", () => {
  assert.equal(gateOccurrenceKey(liveFlatEnvelope()), null);
  assert.equal(formatGateNotification(liveFlatEnvelope()), null);

  const open = composedPausedGateEnvelope();
  assert.equal(gateOccurrenceKey(open), "cockpit-20261225-001\u0000review-release:approval\u00001");
  const text = formatGateNotification(open)!;
  assert.match(text, /review-release > approval/);
  assert.match(text, /Approve the release plan before implementation\?/);
  assert.match(text, /approve \| revise \| reject/);
  assert.match(text, /\/spec-kit-cockpit/);

  const blockedText = formatGateNotification(blockedGateEnvelope())!;
  assert.match(blockedText, /gate blocked/i);
  assert.match(blockedText, /\/spec-kit-cockpit/);
});

test("TUI mode passes Component factory to setWidget while RPC mode passes string[] lines", () => {
  const session = createSessionLifecycleState();
  const controller = createCockpitStatusController({ session, disableAutoPoll: true });
  const env = composedPausedGateEnvelope();

  // TUI mode: passes a width-aware Component factory.
  const tui = createWidgetTrackingContext({ mode: "tui", hasUI: true });
  controller.bindSession(tui.ctx);
  controller.applyEnvelope(env, tui.ctx);
  assert.equal(tui.widgetCalls.length, 1);
  assert.equal(tui.widgetCalls[0]!.key, WIDGET_KEY);
  assert.equal(typeof tui.widgetCalls[0]!.content, "function");
  const factory = tui.widgetCalls[0]!.content as (t: TUI, th: ReturnType<typeof createStubTheme>) => {
    render(w: number): string[];
  };
  const rendered = factory({} as TUI, createStubTheme()).render(84);
  assert.match(rendered.join("\n"), /spec-kit-extended-flow.*GATE OPEN/);
  assert.match(rendered.join("\n"), /Options: approve \| revise \| reject/);

  // Same envelope does not re-emit redundant setWidget calls.
  controller.applyEnvelope(env, tui.ctx);
  assert.equal(tui.widgetCalls.length, 1);

  // Transition to no-run clears the widget with undefined.
  controller.applyEnvelope(noRunEnvelope(), tui.ctx);
  assert.equal(tui.widgetCalls.length, 2);
  assert.equal(tui.widgetCalls[1]!.key, WIDGET_KEY);
  assert.equal(tui.widgetCalls[1]!.content, undefined);

  // RPC mode: passes string[] lines (never a component factory, which Pi 1.3.0 RPC ignores).
  const rpc = createWidgetTrackingContext({ mode: "rpc", hasUI: true });
  controller.bindSession(rpc.ctx);
  controller.applyEnvelope(env, rpc.ctx);
  assert.equal(rpc.widgetCalls.length, 1);
  assert.equal(rpc.widgetCalls[0]!.key, WIDGET_KEY);
  assert.equal(Array.isArray(rpc.widgetCalls[0]!.content), true);
  assert.match((rpc.widgetCalls[0]!.content as string[]).join("\n"), /spec-kit-extended-flow/);
  controller.shutdown(rpc.ctx);
  assert.equal(rpc.widgetCalls.length, 2);
  assert.equal(rpc.widgetCalls[1]!.content, undefined);
});

test("gate notification deduplicates per (run_id, runtime_step_id, attempts) and re-notifies on new attempt or gate", () => {
  const session = createSessionLifecycleState();
  const controller = createCockpitStatusController({ session, disableAutoPoll: true });
  const rpc = createWidgetTrackingContext({ mode: "rpc", hasUI: true });
  controller.bindSession(rpc.ctx);

  const attempt1 = composedPausedGateEnvelope();
  controller.applyEnvelope(attempt1, rpc.ctx);
  controller.applyEnvelope(attempt1, rpc.ctx);
  controller.applyEnvelope(attempt1, rpc.ctx);
  assert.equal(rpc.notifications.length, 1);
  assert.equal(rpc.notifications[0]!.type, "warning");
  assert.match(rpc.notifications[0]!.message, /approve \| revise \| reject/);

  // New attempt of the same gate step notifies again.
  const attempt2 = {
    ...attempt1,
    gate: {
      ...attempt1.gate!,
      ledger: { state: "open", attempts: 2 },
    },
  };
  controller.applyEnvelope(attempt2, rpc.ctx);
  controller.applyEnvelope(attempt2, rpc.ctx);
  assert.equal(rpc.notifications.length, 2);

  // Different gate step notifies again.
  const nextGate = {
    ...attempt2,
    gate: {
      ...attempt2.gate!,
      id: "final-signoff",
      runtime_step_id: "final-signoff",
      scope_path: [],
      ledger: { state: "open", attempts: 1 },
    },
  };
  controller.applyEnvelope(nextGate, rpc.ctx);
  assert.equal(rpc.notifications.length, 3);

  controller.shutdown(rpc.ctx);
});

test("poller is strictly non-overlapping, cleans up idempotently on shutdown, and supports host-connected seam", async () => {
  const session = createSessionLifecycleState();
  let inFlightCount = 0;
  let maxConcurrent = 0;
  let releaseFirst: (() => void) | undefined;
  const firstBarrier = new Promise<void>((resolve) => {
    releaseFirst = resolve;
  });
  let pollNumber = 0;

  const { runner, calls } = createStubRunner(async () => {
    pollNumber += 1;
    inFlightCount += 1;
    maxConcurrent = Math.max(maxConcurrent, inFlightCount);
    try {
      if (pollNumber === 1) {
        await firstBarrier;
      }
      return {
        ok: true,
        stdout: JSON.stringify(composedPausedGateEnvelope()),
        stderr: "",
      };
    } finally {
      inFlightCount -= 1;
    }
  });

  const controller = createCockpitStatusController({
    session,
    runner,
    pollIntervalMs: 50,
  });
  const tui = createWidgetTrackingContext({ mode: "tui", hasUI: true });

  // bindSession triggers the first poll immediately.
  controller.bindSession(tui.ctx);
  // Concurrent pollOnce while the first poll is still in-flight must not overlap.
  await controller.pollOnce();
  await controller.pollOnce();
  assert.equal(calls.length, 1);
  assert.equal(maxConcurrent, 1);

  // Release the first poll and let it settle.
  releaseFirst!();
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(tui.widgetCalls.length, 1);
  assert.equal(tui.notifications.length, 1);
  assert.equal(controller.isPolling, true);

  // Only events for the displayed run can replace polling.
  controller.setHostConnected(true);
  assert.equal(controller.isHostConnected, true);
  assert.equal(controller.isPolling, true);
  await controller.pollOnce();
  assert.equal(calls.length, 2);
  controller.setHostConnected(true, tui.ctx, { ownsRun: true, ownedRunId: "other" });
  assert.equal(controller.isPolling, true);
  controller.setHostConnected(true, tui.ctx, { ownsRun: true, ownedRunId: controller.currentEnvelope!.run!.run_id });
  assert.equal(controller.isPolling, false);
  const callsBeforeHost = calls.length;
  await new Promise((resolve) => setTimeout(resolve, 90));
  assert.equal(calls.length, callsBeforeHost);

  // Host pushes a new envelope directly without invoking the CLI.
  controller.applyEnvelope(liveFlatEnvelope(), tui.ctx);
  assert.equal(calls.length, callsBeforeHost);
  assert.equal(tui.widgetCalls.length, 3);

  // Disconnecting host resumes polling; shutdown cancels timers and clears widget idempotently.
  controller.setHostConnected(false);
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.ok(calls.length > callsBeforeHost);

  controller.shutdown(tui.ctx);
  controller.shutdown(tui.ctx);
  assert.equal(controller.isPolling, false);
  assert.equal(tui.widgetCalls.at(-1)!.content, undefined);
  const callsAfterShutdown = calls.length;
  await new Promise((resolve) => setTimeout(resolve, 90));
  assert.equal(calls.length, callsAfterShutdown);
});

test("JSON and print modes skip widget and gate notifications silently with zero polling", async () => {
  for (const mode of ["json", "print"] as const) {
    const { runner, calls } = createStubRunner(() => ({
      ok: true,
      stdout: JSON.stringify(composedPausedGateEnvelope()),
      stderr: "",
    }));
    let controller: CockpitStatusController | undefined;
    const harness = createMockExtensionAPI();
    createWorkflowCockpitExtension({
      runner,
      pollIntervalMs: 50,
      onControllerCreated: (c) => {
        controller = c;
      },
    })(harness.api);

    const mock = createWidgetTrackingContext({ mode, hasUI: false });
    await harness.handlers.get("session_start")![0]!({ type: "session_start", reason: "startup" }, mock.ctx);
    assert.equal(controller!.isPolling, false);
    assert.equal(calls.length, 0);

    // Executing a read tool still works and never calls setWidget or notify.
    await harness.tools.get("cockpit_status")!.execute("tc-nonui", {}, undefined, undefined, mock.ctx);
    assert.equal(mock.widgetCalls.length, 0);
    assert.equal(mock.notifications.length, 0);

    await harness.handlers.get("session_shutdown")![0]!({ type: "session_shutdown", reason: "quit" }, mock.ctx);
  }
});

test("missing setWidget or notify capabilities record structured errors without crashing", () => {
  const session = createSessionLifecycleState();
  const controller = createCockpitStatusController({ session, disableAutoPoll: true });
  const env = composedPausedGateEnvelope();

  const noWidget = createWidgetTrackingContext({ mode: "tui", hasUI: true, omitSetWidget: true });
  const direct = safeSetWidget(noWidget.ctx, WIDGET_KEY, ["line"]);
  assert.deepEqual(direct, {
    applied: false,
    reason: "capability_missing",
    error: "This Pi build lacks setWidget",
  });

  controller.bindSession(noWidget.ctx);
  controller.applyEnvelope(env, noWidget.ctx);
  assert.equal(controller.lastCapabilityError, "This Pi build lacks setWidget");
  // Notify still worked even though setWidget was absent!
  assert.equal(noWidget.notifications.length, 1);

  const noNotify = createWidgetTrackingContext({ mode: "rpc", hasUI: true, omitNotify: true });
  controller.bindSession(noNotify.ctx);
  controller.applyEnvelope(env, noNotify.ctx);
  assert.equal(controller.lastCapabilityError, "This Pi build lacks notify");
  assert.equal(noNotify.widgetCalls.length, 1);
  controller.shutdown(noNotify.ctx);
});

test("read tools refresh widget immediately and never call pi.sendMessage in #38", async () => {
  const env = composedPausedGateEnvelope();
  const { runner } = createStubRunner(() => ({
    ok: true,
    stdout: JSON.stringify(env),
    stderr: "",
  }));

  let sendMessageCalls = 0;
  const harness = createMockExtensionAPI();
  (harness.api as unknown as Record<string, unknown>).sendMessage = () => {
    sendMessageCalls += 1;
  };
  createWorkflowCockpitExtension({ runner, disableAutoPoll: true })(harness.api);

  const tui = createWidgetTrackingContext({ mode: "tui", hasUI: true });
  await harness.tools.get("cockpit_gate")!.execute("tc-refresh", {}, undefined, undefined, tui.ctx);

  assert.equal(tui.widgetCalls.length, 1);
  assert.equal(tui.widgetCalls[0]!.key, WIDGET_KEY);
  assert.equal(tui.notifications.length, 1);
  assert.equal(sendMessageCalls, 0);

  // Subsequent /spec-kit-cockpit status shows full summary (including process graph) with only 1 toast.
  await harness.commands.get("spec-kit-cockpit")!.handler("status", tui.ctx);
  assert.equal(tui.notifications.length, 2);
  assert.match(tui.notifications[1]!.message, /Process graph:/);
  assert.equal(sendMessageCalls, 0);

  await harness.handlers.get("session_shutdown")![0]!({ type: "session_shutdown", reason: "quit" }, tui.ctx);
  assert.equal(tui.widgetCalls.at(-1)!.content, undefined);
});

test("stale or poisoned session context stops polling safely and never leaks across session_start", async () => {
  const session = createSessionLifecycleState();
  const { runner } = createStubRunner(() => ({
    ok: true,
    stdout: JSON.stringify(composedPausedGateEnvelope()),
    stderr: "",
  }));
  const controller = createCockpitStatusController({
    session,
    runner,
    disableAutoPoll: true,
  });

  let poisoned = false;
  const staleCtx = new Proxy(
    {},
    {
      get(_target, prop) {
        if (poisoned) throw new Error(`stale ctx accessed: ${String(prop)}`);
        if (prop === "hasUI") return true;
        if (prop === "mode") return "rpc";
        if (prop === "cwd") return "/old/cwd";
        if (prop === "ui") return { setWidget() {}, notify() {} };
        return undefined;
      },
    },
  );

  controller.bindSession(staleCtx as any);
  poisoned = true;
  // Polling on a poisoned context must not throw and must stop cleanly.
  await controller.pollOnce();
  assert.equal(controller.isPolling, false);

  // Rebinding a new session replaces the stale context completely.
  const fresh = createWidgetTrackingContext({ mode: "rpc", hasUI: true, cwd: "/new/cwd" });
  controller.bindSession(fresh.ctx);
  await controller.pollOnce();
  assert.equal(fresh.widgetCalls.length, 1);
  assert.equal(fresh.notifications.length, 1);
  controller.shutdown(fresh.ctx);
});

test("throwing ui.setWidget or ui.notify on stale context stops background polling immediately", async () => {
  for (const failingMethod of ["setWidget", "notify"] as const) {
    const session = createSessionLifecycleState();
    const { runner, calls } = createStubRunner(() => ({
      ok: true,
      stdout: JSON.stringify(composedPausedGateEnvelope()),
      stderr: "",
    }));
    const controller = createCockpitStatusController({
      session,
      runner,
      pollIntervalMs: 50,
    });

    const throwingUi: Record<string, unknown> = {
      setWidget() {
        if (failingMethod === "setWidget") {
          throw new Error("This extension ctx is stale after reload.");
        }
      },
      notify() {
        if (failingMethod === "notify") {
          throw new Error("This extension ctx is stale after reload.");
        }
      },
    };
    const { ctx } = createMockContext({
      cwd: "/repo",
      mode: "rpc",
      hasUI: true,
      ui: throwingUi,
    });

    controller.bindSession(ctx);
    await new Promise((resolve) => setTimeout(resolve, 25));
    assert.equal(controller.isPolling, false, `${failingMethod} failure must stop polling`);
    const callsAfterFailure = calls.length;
    await new Promise((resolve) => setTimeout(resolve, 100));
    assert.equal(calls.length, callsAfterFailure, `${failingMethod} failure must not reschedule polls`);
  }
});

test("controller switches widget header between [file view] and [owner view] and emits OSC 8 only in TUI mode", () => {
  const session = createSessionLifecycleState();
  const controller = createCockpitStatusController({ session, disableAutoPoll: true });
  const env = composedPausedGateEnvelope();

  const tui = createWidgetTrackingContext({ cwd: "/repo", mode: "tui", hasUI: true });
  controller.bindSession(tui.ctx);
  controller.applyEnvelope(env, tui.ctx);
  assert.equal(controller.viewMode, "file");
  const renderTui = () =>
    (tui.widgetCalls.at(-1)!.content as (t: TUI, th: ReturnType<typeof createStubTheme>) => { render(w: number): string[] })(
      {} as TUI,
      createStubTheme(),
    ).render(96);

  assert.match(renderTui()[0]!, /^\[file view\]/);
  const tuiJoined = renderTui().join("\n");
  assert.ok(tuiJoined.includes("\x1b]8;;file:///repo/specs/037-pi-scaffold/spec.md\x07"));
  assert.equal(hasUnclosedOsc8(tuiJoined), false);

  // Stateless file_view.py always reports owner="live_foreign" for any live claimed run (including our own host!).
  const liveClaimed = composedPausedGateEnvelope();
  liveClaimed.run!.owner = "live_foreign";
  controller.applyEnvelope(liveClaimed, tui.ctx);
  assert.equal(controller.viewMode, "file");
  assert.match(renderTui()[0]!, /^\[file view\]/);

  // Live host confirming ownership of that run_id switches widget immediately to [owner view].
  controller.setHostConnected(true, tui.ctx, { ownsRun: true, ownedRunId: liveClaimed.run!.run_id });
  assert.equal(controller.viewMode, "owner");
  assert.match(renderTui()[0]!, /^\[owner view\]/);

  // Mismatched ownedRunId or host claim="live_foreign" (ownsRun: false) stays [file view].
  controller.setHostConnected(true, tui.ctx, { ownsRun: true, ownedRunId: "other-run-id" });
  assert.equal(controller.viewMode, "file");
  assert.match(renderTui()[0]!, /^\[file view\]/);
  controller.setHostConnected(true, tui.ctx, { ownsRun: false, ownedRunId: null });
  assert.equal(controller.viewMode, "file");

  // Re-owning then disconnecting reverts to [file view]; RPC widget lines carry plain paths without OSC 8.
  controller.setHostConnected(true, tui.ctx, { ownsRun: true, ownedRunId: liveClaimed.run!.run_id });
  assert.equal(controller.viewMode, "owner");
  controller.setHostConnected(false, tui.ctx);
  assert.equal(controller.viewMode, "file");
  assert.match(renderTui()[0]!, /^\[file view\]/);

  const rpc = createWidgetTrackingContext({ cwd: "/repo", mode: "rpc", hasUI: true });
  controller.bindSession(rpc.ctx);
  controller.applyEnvelope(env, rpc.ctx);
  const rpcLines = (rpc.widgetCalls.at(-1)!.content as string[]).join("\n");
  assert.ok(!rpcLines.includes("\x1b]8;"));
  assert.match(rpcLines, /Review: specs\/037-pi-scaffold\/spec\.md/);
  controller.shutdown(rpc.ctx);
});
