import assert from "node:assert/strict";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { Value } from "typebox/value";
import {
  FrameDecoder,
  SOCKET_NAME,
  createCockpitHostClient,
  type HostEvent,
} from "../../../workflow_cockpit/integrations/pi/host_client.ts";
import { createWorkflowCockpitExtension } from "../../../workflow_cockpit/integrations/pi/index.ts";
import { createSessionLifecycleState } from "../../../workflow_cockpit/integrations/pi/session.ts";
import {
  createCockpitGateTool,
  createCockpitStatusTool,
} from "../../../workflow_cockpit/integrations/pi/tools.ts";
import {
  composedPausedGateEnvelope,
  createMockContext,
  createMockExtensionAPI,
  createStubRunner,
} from "./fixtures.ts";
import { startFakeHost } from "./fake_host.ts";

test("FrameDecoder handles split chunks and enforces the 1 MiB line bound without dropping later frames", () => {
  const decoder = new FrameDecoder(32);
  assert.deepEqual(decoder.feed('{"id":"1",'), []);
  assert.deepEqual(decoder.feed('"ok":true}\n'), [{ line: '{"id":"1","ok":true}' }]);

  // Oversized line emits one oversized marker and discards the remainder until newline.
  const over1 = decoder.feed("x".repeat(40));
  assert.deepEqual(over1, [{ oversized: true }]);
  assert.deepEqual(decoder.feed("y".repeat(20)), []);
  const after = decoder.feed('z\n{"ok":true}\n');
  assert.deepEqual(after, [{ line: '{"ok":true}' }]);
});

test("host client correlates requests, receives pushed events, and disconnects without stopping host", async () => {
  const receivedEvents: HostEvent[] = [];
  const host = await startFakeHost((op) => {
    if (op === "status") {
      return {
        ok: true,
        result: {
          host: { state: "serving", run: "paused", pid: 4242 },
          claim: "owned",
          run: {
            run_id: "cockpit-20261225-001",
            workflow_id: "demo",
            workflow_name: "Demo",
            status: "paused",
            engine_status: "paused",
            current_step_id: "approval",
            branch: "main",
            process_live: false,
            adopted: false,
            read_only: false,
          },
          resume: null,
          user_only: false,
        },
      };
    }
    return { ok: false, error: { code: "unknown_op", message: "unknown" } };
  });

  try {
    const session = createSessionLifecycleState();
    const client = createCockpitHostClient({
      session,
      onEvent: (ev) => receivedEvents.push(ev),
    });

    assert.equal(await client.probeAndConnect(host.root), true);
    assert.equal(client.connected, true);

    const status = await client.status(host.root);
    assert.equal(status.ok, true);
    if (status.ok) {
      assert.equal(status.value.claim, "owned");
      assert.equal(status.value.run?.run_id, "cockpit-20261225-001");
    }

    host.pushEvent({
      event: "status_changed",
      seq: 1,
      data: { run_id: "cockpit-20261225-001", status: "paused", current_step_id: "approval" },
    });
    await new Promise((resolve) => setTimeout(resolve, 25));
    assert.equal(receivedEvents.length, 1);
    assert.equal(receivedEvents[0]!.event, "status_changed");

    // Disconnecting closes ONLY client socket; host remains live for a new client!
    client.disconnect();
    assert.equal(client.connected, false);
    assert.equal(await client.probeAndConnect(host.root), true);
    assert.equal(host.connectionCount(), 2);
    client.disconnect();
  } finally {
    await host.close();
  }
});

test("concurrent probes share a socket and disconnect cancels pending connections and stale aborts", async () => {
  const host = await startFakeHost(() => ({ ok: true, result: {} }));
  const client = createCockpitHostClient({ session: createSessionLifecycleState() });
  try {
    const probe = () => client.probeAndConnect(host.root);
    assert.deepEqual(await Promise.all([probe(), probe()]), [true, true]);
    await client.status(host.root);
    assert.equal(host.connectionCount(), 1);
    client.disconnect();
    assert.equal((await client.abort(host.root, "old-run")).ok, false);
    assert.equal(host.connectionCount(), 1);
    const pending = probe();
    client.disconnect();
    assert.equal(await pending, false);
    assert.equal(client.connected, false);
  } finally {
    client.disconnect();
    await host.close();
  }
});

test("ensureConnected maps socket_path_too_long refusal from workflow-cockpit serve", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ck-l-"));
  fs.mkdirSync(path.join(root, ".specify"), { recursive: true });
  try {
    const session = createSessionLifecycleState();
    const { runner } = createStubRunner(() => ({
      ok: false,
      kind: "exit_error",
      exitCode: 2,
      stdout: "",
      stderr: JSON.stringify({
        ok: false,
        error: {
          code: "socket_path_too_long",
          message: "The worktree path is too long for a Unix socket.",
          action: "move the worktree to a shorter path",
        },
      }),
      message: "socket_path_too_long",
    }));
    const client = createCockpitHostClient({ session, runner });
    const res = await client.ensureConnected(root);
    assert.equal(res.ok, false);
    if (!res.ok) {
      assert.equal(res.error.code, "socket_path_too_long");
      assert.match(res.error.action, /shorter/i);
    }
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("protocol_version mismatch triggers ADR-0017 once-per-session install and /reload guidance", async () => {
  const host = await startFakeHost(() => ({
    ok: true,
    result: {},
    protocol_version: 1,
  }));

  try {
    const session = createSessionLifecycleState();
    session.start();
    const { runner, calls } = createStubRunner(() => ({
      ok: true,
      stdout: "updated .pi/extensions/workflow-cockpit/index.ts\n",
      stderr: "",
    }));
    const client = createCockpitHostClient({ session, runner });

    assert.equal(await client.probeAndConnect(host.root), true);
    const res = await client.status(host.root);
    assert.equal(res.ok, false);
    if (!res.ok) {
      assert.equal(res.error.code, "protocol_mismatch");
      assert.match(res.error.message, /\/reload/);
      assert.equal(res.error.self_update?.updated, true);
    }
    assert.equal(calls.filter((c) => c.args[0] === "install").length, 1);

    // Reconnecting in the same session does NOT re-run install.
    assert.equal(await client.probeAndConnect(host.root), true);
    const second = await client.status(host.root);
    assert.equal(second.ok, false);
    if (!second.ok) {
      assert.equal(second.error.code, "protocol_mismatch");
      assert.equal(second.error.self_update?.skipped_already_attempted, true);
    }
    assert.equal(calls.filter((c) => c.args[0] === "install").length, 1);
  } finally {
    await host.close();
  }
});

test("ensureConnected launches workflow-cockpit serve and recovers cleanly on host_already_running", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ck-s-"));
  fs.mkdirSync(path.join(root, ".specify"), { recursive: true });
  let spawnedServer: net.Server | null = null;

  try {
    const session = createSessionLifecycleState();
    const { runner, calls } = createStubRunner(async (call) => {
      assert.deepEqual(call.args, ["serve"]);
      // Simulate race: another host already bound the socket right before serve ran!
      const sockPath = path.join(root, SOCKET_NAME);
      spawnedServer = net.createServer();
      await new Promise<void>((resolve) => spawnedServer!.listen(sockPath, resolve));
      return {
        ok: false,
        kind: "exit_error",
        exitCode: 1,
        stdout: "",
        stderr: JSON.stringify({
          ok: false,
          error: {
            code: "host_already_running",
            message: "A host is already serving this worktree.",
            action: "connect to the running host",
          },
        }),
        message: "host_already_running",
      };
    });

    const client = createCockpitHostClient({ session, runner });
    const connected = await client.ensureConnected(root);
    assert.equal(connected.ok, true);
    assert.equal(client.connected, true);
    assert.equal(calls.length, 1);
    client.disconnect();
  } finally {
    if (spawnedServer) {
      await new Promise<void>((resolve) => spawnedServer!.close(() => resolve()));
    }
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("cockpit_status and cockpit_gate label view:owner when backed by a live host owning the run", async () => {
  let initializing = false;
  const host = await startFakeHost((op) => {
    if (op === "status") {
      return {
        ok: true,
        result: {
          host: { state: "serving", run: "paused", pid: 999 },
          claim: "owned",
          run: {
            run_id: initializing ? "new-run" : "cockpit-20261225-001",
            workflow_id: "spec-kit-extended-flow",
            workflow_name: "Extended Flow",
            status: initializing ? "initializing" : "paused",
            engine_status: initializing ? null : "paused",
            current_step_id: initializing ? null : "review-release:approval",
            branch: initializing ? null : "feat/39-lifecycle",
            process_live: true,
            adopted: false,
            read_only: false,
          },
          resume: null,
          user_only: false,
        },
      };
    }
    if (op === "gate") {
      return {
        ok: true,
        result: {
          gate: {
            id: "approval",
            runtime_step_id: "review-release:approval",
            message: "Approve the release plan before implementation?",
            options: ["approve", "revise", "reject"],
            on_reject: "retry",
            scope_path: ["review-release"],
            token: "tok-live-123",
            ledger: { state: "ready", acknowledged: "", reason: "", reason_kind: "" },
            selectable: true,
            blocked: false,
          },
        },
      };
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
    const statusTool = createCockpitStatusTool({ session, runner, hostClient });
    const gateTool = createCockpitGateTool({ session, runner, hostClient });
    const { ctx } = createMockContext({ cwd: host.root, mode: "tui", hasUI: true });

    const statusRes = await statusTool.execute("tc-own-1", {}, undefined, undefined, ctx);
    assert.equal(statusRes.isError, undefined);
    assert.equal(Value.Check(statusTool.outputSchema!, statusRes.structuredContent), true);
    const statusData = statusRes.structuredContent as Record<string, any>;
    assert.equal(statusData.view, "owner");
    assert.equal(statusData.owner_view.claim, "owned");
    assert.equal(statusData.owner_view.host.pid, 999);

    const gateRes = await gateTool.execute("tc-own-2", {}, undefined, undefined, ctx);
    assert.equal(gateRes.isError, undefined);
    assert.equal(Value.Check(gateTool.outputSchema!, gateRes.structuredContent), true);
    const gateData = gateRes.structuredContent as Record<string, any>;
    assert.equal(gateData.view, "owner");
    assert.equal(gateData.gate.token, "tok-live-123");
    assert.equal(gateData.gate.selectable, true);
    assert.deepEqual(gateData.gate.options, ["approve", "revise", "reject"]);

    initializing = true;
    const next = await statusTool.execute("tc-own-3", {}, undefined, undefined, ctx);
    assert.equal(Value.Check(statusTool.outputSchema!, next.structuredContent), true);
    const data = next.structuredContent as Record<string, any>;
    assert.equal(data.run.run_id, "new-run");
    assert.equal(data.run.status, "initializing");
    assert.equal(data.run.branch, null);
    assert.equal(data.step, null);
    assert.equal(data.projection, null);

    // session_shutdown leaves the host socket alive while disconnecting the extension client.
    const harness = createMockExtensionAPI();
    createWorkflowCockpitExtension({ runner, disableAutoPoll: true })(harness.api);
    await harness.handlers.get("session_start")![0]!({ type: "session_start", reason: "startup" }, ctx);
    await new Promise((resolve) => setTimeout(resolve, 25));
    await harness.handlers.get("session_shutdown")![0]!({ type: "session_shutdown", reason: "quit" }, ctx);
    assert.equal(await hostClient.probeAndConnect(host.root), true);
    hostClient.disconnect();
  } finally {
    await host.close();
  }
});
