import assert from "node:assert/strict";
import test from "node:test";
import { Text } from "@earendil-works/pi-tui";
import { Value } from "typebox/value";
import { createSessionLifecycleState } from "../../../workflow_cockpit/integrations/pi/session.ts";
import {
  createCockpitFeatureFilesTool,
  createCockpitGateTool,
  createCockpitReadFeatureFileTool,
  createCockpitStatusTool,
  createReadTools,
} from "../../../workflow_cockpit/integrations/pi/tools.ts";
import {
  blockedGateEnvelope,
  composedPausedGateEnvelope,
  createMockContext,
  createStubRenderContext,
  createStubRunner,
  createStubTheme,
  fileReadEnvelope,
  liveFlatEnvelope,
  missingStateEnvelope,
  noRunEnvelope,
} from "./fixtures.ts";

test("all four read tools declare readOnlyHint, outputSchema, and renderCall/renderResult", () => {
  const session = createSessionLifecycleState();
  const { runner } = createStubRunner(() => ({
    ok: true,
    stdout: JSON.stringify(liveFlatEnvelope()),
    stderr: "",
  }));
  const tools = createReadTools({ session, runner });
  assert.deepEqual(
    tools.map((t) => t.name),
    [
      "cockpit_status",
      "cockpit_gate",
      "cockpit_feature_files",
      "cockpit_read_feature_file",
    ],
  );
  for (const tool of tools) {
    assert.equal(tool.annotations?.readOnlyHint, true, `${tool.name} must set readOnlyHint`);
    assert.ok(tool.outputSchema, `${tool.name} must declare outputSchema`);
    assert.equal(typeof tool.renderCall, "function", `${tool.name} must define renderCall`);
    assert.equal(typeof tool.renderResult, "function", `${tool.name} must define renderResult`);
  }
});

test("cockpit_status returns view:file structuredContent matching outputSchema and never infers missing state", async () => {
  const session = createSessionLifecycleState();
  const envelope = missingStateEnvelope();
  const { runner } = createStubRunner(() => ({
    ok: true,
    stdout: JSON.stringify(envelope),
    stderr: "",
  }));
  const tool = createCockpitStatusTool({ session, runner });
  const { ctx } = createMockContext({ cwd: "/repo" });

  const result = await tool.execute("tc-1", {}, undefined, undefined, ctx);
  assert.equal(result.isError, undefined);
  assert.equal(Value.Check(tool.outputSchema!, result.structuredContent), true);

  const data = result.structuredContent as Record<string, unknown>;
  assert.equal(data.view, "file");
  assert.equal((data.run as Record<string, unknown>).status, null);
  assert.equal(data.step, null);
  assert.equal(data.projection, null);
  assert.deepEqual(data.conditions, envelope.conditions);
  assert.equal(session.bound, true);
});

test("cockpit_status surfaces composed step and projection summary", async () => {
  const session = createSessionLifecycleState();
  const envelope = composedPausedGateEnvelope();
  const { runner } = createStubRunner(() => ({
    ok: true,
    stdout: JSON.stringify(envelope),
    stderr: "",
  }));
  const tool = createCockpitStatusTool({ session, runner });
  const { ctx } = createMockContext();

  const result = await tool.execute("tc-2", {}, undefined, undefined, ctx);
  assert.equal(Value.Check(tool.outputSchema!, result.structuredContent), true);
  const data = result.structuredContent as Record<string, any>;
  assert.equal(data.view, "file");
  assert.deepEqual(data.step.scope_path, ["review-release"]);
  assert.equal(data.step.runtime_step_id, "review-release:approval");
  assert.equal(data.projection.total_nodes, 2);
});

test("cockpit_gate returns exact declared options, blocked gates, and null when no gate is open", async () => {
  const session = createSessionLifecycleState();

  for (const [label, envelope] of [
    ["open", composedPausedGateEnvelope()],
    ["blocked", blockedGateEnvelope()],
    ["none", noRunEnvelope()],
  ] as const) {
    const { runner } = createStubRunner(() => ({
      ok: true,
      stdout: JSON.stringify(envelope),
      stderr: "",
    }));
    const tool = createCockpitGateTool({ session, runner });
    const { ctx } = createMockContext();

    const result = await tool.execute(`tc-gate-${label}`, {}, undefined, undefined, ctx);
    assert.equal(result.isError, undefined);
    assert.equal(Value.Check(tool.outputSchema!, result.structuredContent), true);
    const data = result.structuredContent as Record<string, any>;
    assert.equal(data.view, "file");
    assert.deepEqual(data.gate, envelope.gate);
    assert.deepEqual(data.conditions, envelope.conditions);
  }
});

test("cockpit_feature_files returns bounded index entries and truncation metadata", async () => {
  const session = createSessionLifecycleState();
  const envelope = {
    ...liveFlatEnvelope(),
    feature_files: {
      entries: liveFlatEnvelope().feature_files.entries,
      truncated: true,
    },
    conditions: [
      {
        source: "feature_files",
        kind: "partial",
        detail: "only the first entries are reported.",
      },
    ],
  };
  const { runner } = createStubRunner(() => ({
    ok: true,
    stdout: JSON.stringify(envelope),
    stderr: "",
  }));
  const tool = createCockpitFeatureFilesTool({ session, runner });
  const { ctx } = createMockContext();

  const result = await tool.execute("tc-files", {}, undefined, undefined, ctx);
  assert.equal(Value.Check(tool.outputSchema!, result.structuredContent), true);
  const data = result.structuredContent as Record<string, any>;
  assert.equal(data.view, "file");
  assert.equal(data.truncated, true);
  assert.equal(data.entries.length, 2);
  assert.deepEqual(data.conditions, envelope.conditions);
});

test("cockpit_read_feature_file passes --file and returns bounded payload or structured error", async () => {
  const session = createSessionLifecycleState();
  const envelope = fileReadEnvelope({ truncated: true, total_bytes: 120_000 });
  const { runner, calls } = createStubRunner(() => ({
    ok: true,
    stdout: JSON.stringify(envelope),
    stderr: "",
  }));
  const tool = createCockpitReadFeatureFileTool({ session, runner });
  const { ctx } = createMockContext({ cwd: "/repo/app" });

  const result = await tool.execute(
    "tc-read",
    { path: "specs/037-pi-scaffold/spec.md" },
    undefined,
    undefined,
    ctx,
  );
  assert.equal(result.isError, undefined);
  assert.equal(Value.Check(tool.outputSchema!, result.structuredContent), true);
  assert.deepEqual(calls[0]!.args, [
    "context",
    "--json",
    "--file",
    "specs/037-pi-scaffold/spec.md",
  ]);
  const data = result.structuredContent as Record<string, any>;
  assert.equal(data.view, "file");
  assert.equal(data.file.truncated, true);
  assert.equal(data.file.total_bytes, 120_000);

  // Outside-index exit 2 returns structured isError:true labeled view:file.
  const { runner: errRunner } = createStubRunner(() => ({
    ok: false,
    kind: "exit_error",
    exitCode: 2,
    stdout: "",
    stderr: "workflow-cockpit: --file must be inside the declared Feature Files index\n",
    message: "workflow-cockpit: --file must be inside the declared Feature Files index",
  }));
  const errTool = createCockpitReadFeatureFileTool({ session, runner: errRunner });
  const errRes = await errTool.execute("tc-read-err", { path: "/etc/passwd" }, undefined, undefined, ctx);
  assert.equal(errRes.isError, true);
  assert.equal((errRes.structuredContent as Record<string, any>).view, "file");
  assert.equal((errRes.structuredContent as Record<string, any>).error.code, "cli_error");
  assert.equal((errRes.structuredContent as Record<string, any>).error.exit_code, 2);

  // Binary file payload validates cleanly against outputSchema.
  const binaryEnv = fileReadEnvelope({
    path: "specs/037-pi-scaffold/diagram.png",
    content: "",
    binary: true,
    note: "Binary file; preview omitted.",
    total_bytes: 2048,
  });
  const { runner: binRunner } = createStubRunner(() => ({
    ok: true,
    stdout: JSON.stringify(binaryEnv),
    stderr: "",
  }));
  const binTool = createCockpitReadFeatureFileTool({ session, runner: binRunner });
  const binRes = await binTool.execute(
    "tc-read-bin",
    { path: "specs/037-pi-scaffold/diagram.png" },
    undefined,
    undefined,
    ctx,
  );
  assert.equal(binRes.isError, undefined);
  assert.equal(Value.Check(binTool.outputSchema!, binRes.structuredContent), true);

  // Unexpectedly null file payload becomes a structured error rather than crashing.
  const { runner: nullFileRunner } = createStubRunner(() => ({
    ok: true,
    stdout: JSON.stringify(liveFlatEnvelope()),
    stderr: "",
  }));
  const nullFileTool = createCockpitReadFeatureFileTool({ session, runner: nullFileRunner });
  const nullFileRes = await nullFileTool.execute(
    "tc-read-null",
    { path: "specs/037-pi-scaffold/spec.md" },
    undefined,
    undefined,
    ctx,
  );
  assert.equal(nullFileRes.isError, true);
  assert.equal((nullFileRes.structuredContent as Record<string, any>).error.code, "malformed_envelope");
});

test("all four read tools work in TUI, RPC, JSON, and print modes without calling UI methods", async () => {
  const session = createSessionLifecycleState();
  const { runner } = createStubRunner((call) => ({
    ok: true,
    stdout: JSON.stringify(call.args.includes("--file") ? fileReadEnvelope() : liveFlatEnvelope()),
    stderr: "",
  }));
  const tools = createReadTools({ session, runner });

  for (const mode of ["tui", "rpc", "json", "print"] as const) {
    const { ctx, uiCalls } = createMockContext({
      mode,
      hasUI: mode === "tui" || mode === "rpc",
    });
    for (const tool of tools) {
      const params =
        tool.name === "cockpit_read_feature_file"
          ? { path: "specs/037-pi-scaffold/spec.md" }
          : {};
      const res = await tool.execute(`tc-${mode}-${tool.name}`, params, undefined, undefined, ctx);
      assert.equal(res.isError, undefined, `${tool.name} failed in ${mode} mode`);
      assert.equal((res.structuredContent as Record<string, any>).view, "file");
    }
    assert.deepEqual(uiCalls, [], `read tools must not invoke UI in ${mode} mode`);
  }
});

test("renderCall and renderResult return reusable Text components for compact, expanded, partial, and error states", async () => {
  const session = createSessionLifecycleState();
  const longContent = Array.from({ length: 20 }, (_, i) => `line ${i + 1}`).join("\n");
  const { runner } = createStubRunner((call) => ({
    ok: true,
    stdout: JSON.stringify(
      call.args.includes("--file") ? fileReadEnvelope({ content: longContent }) : liveFlatEnvelope(),
    ),
    stderr: "",
  }));
  const theme = createStubTheme();
  const { ctx } = createMockContext();

  const statusTool = createCockpitStatusTool({ session, runner });
  const callComp = statusTool.renderCall!({}, theme, createStubRenderContext({}));
  assert.ok(callComp instanceof Text);
  assert.match(callComp.render(100).join("\n"), /cockpit_status/);

  const reused = statusTool.renderCall!(
    {},
    theme,
    createStubRenderContext({}, { lastComponent: callComp }),
  );
  assert.equal(reused, callComp);

  const readTool = createCockpitReadFeatureFileTool({ session, runner });
  const readCall = readTool.renderCall!(
    { path: "specs/037-pi-scaffold/spec.md" },
    theme,
    createStubRenderContext({ path: "specs/037-pi-scaffold/spec.md" }),
  );
  assert.match(readCall.render(120).join("\n"), /specs\/037-pi-scaffold\/spec\.md/);

  const readRes = await readTool.execute(
    "tc-render",
    { path: "specs/037-pi-scaffold/spec.md" },
    undefined,
    undefined,
    ctx,
  );
  const compact = readTool.renderResult!(
    readRes,
    { expanded: false, isPartial: false },
    theme,
    createStubRenderContext({ path: "specs/037-pi-scaffold/spec.md" }),
  );
  assert.match(compact.render(120).join("\n"), /more lines/);

  const expanded = readTool.renderResult!(
    readRes,
    { expanded: true, isPartial: false },
    theme,
    createStubRenderContext({ path: "specs/037-pi-scaffold/spec.md" }),
  );
  assert.match(expanded.render(120).join("\n"), /line 20/);

  const partial = readTool.renderResult!(
    readRes,
    { expanded: false, isPartial: true },
    theme,
    createStubRenderContext({ path: "specs/037-pi-scaffold/spec.md" }),
  );
  assert.match(partial.render(120).join("\n"), /Reading Cockpit file view/);

  const errorRendered = readTool.renderResult!(
    {
      isError: true,
      content: [{ type: "text", text: "[file view] Cockpit error (cli_error): denied" }],
      details: {
        view: "file",
        ok: false,
        tool: "cockpit_read_feature_file",
        error: {
          code: "cli_error",
          message: "denied",
          exit_code: 2,
          stderr: null,
          reported_schema_version: null,
          supported_schema_version: null,
          self_update: null,
        },
      },
    },
    { expanded: false, isPartial: false },
    theme,
    createStubRenderContext({ path: "/etc/passwd" }, { isError: true }),
  );
  assert.match(errorRendered.render(120).join("\n"), /Cockpit error \(cli_error\): denied/);
});

test("parallel cockpit_status and cockpit_gate hitting schema_mismatch run install only once", async () => {
  const session = createSessionLifecycleState();
  session.start();

  let releaseInstall: (() => void) | undefined;
  const installBarrier = new Promise<void>((resolve) => {
    releaseInstall = resolve;
  });

  const { runner, calls } = createStubRunner(async (call) => {
    if (call.args[0] === "context") {
      return { ok: true, stdout: JSON.stringify({ schema_version: 2 }), stderr: "" };
    }
    await installBarrier;
    return {
      ok: true,
      stdout: "updated .pi/extensions/workflow-cockpit/index.ts\n",
      stderr: "",
    };
  });

  const statusTool = createCockpitStatusTool({ session, runner });
  const gateTool = createCockpitGateTool({ session, runner });
  const { ctx } = createMockContext({ cwd: "/repo" });

  const statusPromise = statusTool.execute("tc-par-1", {}, undefined, undefined, ctx);
  const gatePromise = gateTool.execute("tc-par-2", {}, undefined, undefined, ctx);
  await new Promise((resolve) => setTimeout(resolve, 15));
  releaseInstall!();

  const [statusRes, gateRes] = await Promise.all([statusPromise, gatePromise]);
  assert.equal(calls.filter((c) => c.args[0] === "install").length, 1);
  assert.equal(statusRes.isError, true);
  assert.equal(gateRes.isError, true);
  assert.equal((statusRes.structuredContent as Record<string, any>).error.code, "schema_mismatch");
  assert.equal((gateRes.structuredContent as Record<string, any>).error.code, "schema_mismatch");
});
