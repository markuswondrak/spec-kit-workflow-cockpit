import assert from "node:assert/strict";
import test from "node:test";
import {
  SUPPORTED_SCHEMA_VERSION,
  parseReadEnvelope,
  summarizeProjection,
} from "../../../workflow_cockpit/integrations/pi/envelope.ts";
import {
  defaultCommandRunner,
  readFileView,
} from "../../../workflow_cockpit/integrations/pi/reader.ts";
import { createSessionLifecycleState } from "../../../workflow_cockpit/integrations/pi/session.ts";
import {
  composedPausedGateEnvelope,
  createStubRunner,
  fileReadEnvelope,
  liveFlatEnvelope,
  missingStateEnvelope,
  noRunEnvelope,
} from "./fixtures.ts";

test("parseReadEnvelope accepts valid envelopes field-for-field", () => {
  for (const fixture of [
    liveFlatEnvelope(),
    composedPausedGateEnvelope(),
    missingStateEnvelope(),
    noRunEnvelope(),
    fileReadEnvelope(),
  ]) {
    const parsed = parseReadEnvelope(fixture);
    assert.equal(parsed.ok, true);
    if (parsed.ok) {
      assert.deepEqual(parsed.envelope, fixture);
    }
  }
});

test("parseReadEnvelope detects schema_version mismatch before payload shape errors", () => {
  const futurePayload = {
    schema_version: 2,
    completely_different_shape: true,
  };
  const parsed = parseReadEnvelope(futurePayload);
  assert.equal(parsed.ok, false);
  if (!parsed.ok) {
    assert.equal(parsed.kind, "schema_mismatch");
    if (parsed.kind === "schema_mismatch") {
      assert.equal(parsed.reportedVersion, 2);
      assert.equal(parsed.supportedVersion, SUPPORTED_SCHEMA_VERSION);
    }
  }
});

test("parseReadEnvelope rejects malformed envelopes cleanly", () => {
  const badCases: unknown[] = [
    null,
    "not-an-object",
    {},
    { schema_version: "1" },
    { ...liveFlatEnvelope(), pointer: "bad" },
    { ...liveFlatEnvelope(), run: { run_id: 123 } },
    { ...liveFlatEnvelope(), conditions: [{ source: "state.json" }] },
    { ...liveFlatEnvelope(), feature_files: { entries: "nope", truncated: false } },
  ];
  for (const candidate of badCases) {
    const parsed = parseReadEnvelope(candidate);
    assert.equal(parsed.ok, false);
    if (!parsed.ok) {
      assert.equal(parsed.kind, "malformed");
    }
  }
});

test("summarizeProjection produces non-inferring counts and preserves null", () => {
  assert.equal(summarizeProjection(null), null);
  const summary = summarizeProjection(liveFlatEnvelope().projection);
  assert.deepEqual(summary, {
    current_node_id: "prepare",
    current_node_key: ["prepare"],
    next_node_id: "review-gate",
    total_nodes: 2,
    status_counts: { running: 1, pending: 1 },
  });
});

test("readFileView invokes workflow-cockpit context --json without shell interpolation", async () => {
  const expected = fileReadEnvelope();
  const { runner, calls } = createStubRunner(() => ({
    ok: true,
    stdout: JSON.stringify(expected),
    stderr: "",
  }));

  const res = await readFileView("/repo/worktree", {
    filePath: "specs/my feature/spec $(echo nope).md",
    runner,
  });
  assert.equal(res.ok, true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0]!.executable, "workflow-cockpit");
  assert.deepEqual(calls[0]!.args, [
    "context",
    "--json",
    "--file",
    "specs/my feature/spec $(echo nope).md",
  ]);
  assert.equal(calls[0]!.options.cwd, "/repo/worktree");
});

test("readFileView rejects empty or NUL filePath before spawning", async () => {
  const { runner, calls } = createStubRunner(() => {
    throw new Error("should not be called");
  });
  for (const bad of ["", "specs/a\0b.md"]) {
    const res = await readFileView("/repo", { filePath: bad, runner });
    assert.equal(res.ok, false);
    if (!res.ok) {
      assert.equal(res.error.code, "invalid_argument");
    }
  }
  assert.equal(calls.length, 0);
});

test("readFileView surfaces CLI exit 2, missing binary, timeout, maxBuffer, abort, and bad JSON as structured errors", async () => {
  const cases: Array<{
    outcome: Parameters<Parameters<typeof createStubRunner>[0]>[0] extends never
      ? never
      : ReturnType<Parameters<typeof createStubRunner>[0]>;
    expectedCode: string;
  }> = [
    {
      outcome: {
        ok: false,
        kind: "binary_not_found",
        exitCode: null,
        stdout: "",
        stderr: "",
        message: "Could not find 'workflow-cockpit' on PATH.",
      },
      expectedCode: "binary_not_found",
    },
    {
      outcome: {
        ok: false,
        kind: "exit_error",
        exitCode: 2,
        stdout: "",
        stderr: "workflow-cockpit: not an initialized Spec Kit project\n",
        message: "workflow-cockpit: not an initialized Spec Kit project",
      },
      expectedCode: "cli_error",
    },
    {
      outcome: {
        ok: false,
        kind: "timeout",
        exitCode: null,
        stdout: "",
        stderr: "",
        message: "Cockpit command timed out after 5000 ms.",
      },
      expectedCode: "timeout",
    },
    {
      outcome: {
        ok: false,
        kind: "output_too_large",
        exitCode: null,
        stdout: "",
        stderr: "",
        message: "Output exceeded read bound.",
      },
      expectedCode: "output_too_large",
    },
    {
      outcome: {
        ok: false,
        kind: "aborted",
        exitCode: null,
        stdout: "",
        stderr: "",
        message: "Cockpit command cancelled.",
      },
      expectedCode: "aborted",
    },
    {
      outcome: { ok: true, stdout: "{not valid json", stderr: "" },
      expectedCode: "malformed_json",
    },
  ];

  for (const item of cases) {
    const { runner } = createStubRunner(() => item.outcome);
    const res = await readFileView("/repo", { runner });
    assert.equal(res.ok, false);
    if (!res.ok) {
      assert.equal(res.error.code, item.expectedCode);
    }
  }
});

test("schema mismatch runs workflow-cockpit install once per session and prompts /reload", async () => {
  const session = createSessionLifecycleState();
  session.start();

  const { runner, calls } = createStubRunner((call) => {
    if (call.args[0] === "context") {
      return { ok: true, stdout: JSON.stringify({ schema_version: 2 }), stderr: "" };
    }
    return {
      ok: true,
      stdout: [
        "skipped_present .agents/skills/cockpit-run-context/SKILL.md already present",
        "updated .pi/extensions/workflow-cockpit/index.ts",
      ].join("\n"),
      stderr: "",
    };
  });

  const first = await readFileView("/repo", { runner, session });
  assert.equal(first.ok, false);
  assert.equal(calls.length, 2);
  assert.deepEqual(calls[0]!.args, ["context", "--json"]);
  assert.deepEqual(calls[1]!.args, ["install"]);
  if (!first.ok) {
    assert.equal(first.error.code, "schema_mismatch");
    assert.equal(first.error.reported_schema_version, 2);
    assert.equal(first.error.supported_schema_version, 1);
    assert.equal(first.error.self_update?.attempted, true);
    assert.equal(first.error.self_update?.updated, true);
    assert.equal(first.error.self_update?.reload_required, true);
    assert.equal(first.error.self_update?.residual_incompatibility, false);
    assert.match(first.error.message, /\/reload/);
  }

  // Second read in the same session must NOT run install again.
  const second = await readFileView("/repo", { runner, session });
  assert.equal(second.ok, false);
  assert.equal(calls.length, 3);
  assert.deepEqual(calls[2]!.args, ["context", "--json"]);
  if (!second.ok) {
    assert.equal(second.error.self_update?.skipped_already_attempted, true);
    assert.match(second.error.message, /\/reload/);
  }

  // After session release + fresh session_start, self-update is permitted once in the new session.
  session.release();
  session.start();
  const third = await readFileView("/repo", { runner, session });
  assert.equal(third.ok, false);
  assert.equal(calls.length, 5);
  assert.deepEqual(calls[4]!.args, ["install"]);
});

test("schema mismatch reports residual incompatibility when managed artifacts are unchanged or install fails", async () => {
  const unchangedSession = createSessionLifecycleState();
  unchangedSession.start();
  const { runner: unchangedRunner } = createStubRunner((call) => {
    if (call.args[0] === "context") {
      return { ok: true, stdout: JSON.stringify({ schema_version: 3 }), stderr: "" };
    }
    return {
      ok: true,
      stdout: [
        "installed .agents/skills/cockpit-run-context/SKILL.md",
        "skipped_current .pi/extensions/workflow-cockpit/index.ts",
      ].join("\n"),
      stderr: "",
    };
  });

  const unchanged = await readFileView("/repo", {
    runner: unchangedRunner,
    session: unchangedSession,
  });
  assert.equal(unchanged.ok, false);
  if (!unchanged.ok) {
    assert.equal(unchanged.error.code, "schema_mismatch");
    assert.equal(unchanged.error.self_update?.updated, false);
    assert.equal(unchanged.error.self_update?.residual_incompatibility, true);
    assert.match(unchanged.error.message, /residual incompatibility/i);
  }

  const failingSession = createSessionLifecycleState();
  failingSession.start();
  const { runner: failingRunner } = createStubRunner((call) => {
    if (call.args[0] === "context") {
      return { ok: true, stdout: JSON.stringify({ schema_version: 3 }), stderr: "" };
    }
    return {
      ok: false,
      kind: "exit_error",
      exitCode: 2,
      stdout: "",
      stderr: "permission denied",
      message: "permission denied",
    };
  });

  const failed = await readFileView("/repo", {
    runner: failingRunner,
    session: failingSession,
  });
  assert.equal(failed.ok, false);
  if (!failed.ok) {
    assert.equal(failed.error.code, "schema_mismatch");
    assert.equal(failed.error.self_update?.ok, false);
    assert.equal(failed.error.self_update?.residual_incompatibility, true);
    assert.match(failed.error.message, /residual incompatibility/i);
  }

  // Skill-only install (no .pi/extensions/ lines emitted) must NOT count as updated.
  const skillOnlySession = createSessionLifecycleState();
  skillOnlySession.start();
  const { runner: skillOnlyRunner } = createStubRunner((call) => {
    if (call.args[0] === "context") {
      return { ok: true, stdout: JSON.stringify({ schema_version: 3 }), stderr: "" };
    }
    return {
      ok: true,
      stdout: "installed .agents/skills/cockpit-run-context/SKILL.md\n",
      stderr: "",
    };
  });

  const skillOnly = await readFileView("/repo", {
    runner: skillOnlyRunner,
    session: skillOnlySession,
  });
  assert.equal(skillOnly.ok, false);
  if (!skillOnly.ok) {
    assert.equal(skillOnly.error.code, "schema_mismatch");
    assert.equal(skillOnly.error.self_update?.ok, true);
    assert.equal(skillOnly.error.self_update?.updated, false);
    assert.equal(skillOnly.error.self_update?.residual_incompatibility, true);
    assert.match(skillOnly.error.message, /residual incompatibility/i);
  }
});

test("concurrent schema_mismatch reads deduplicate workflow-cockpit install to once per session", async () => {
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

  const p1 = readFileView("/repo", { runner, session });
  const p2 = readFileView("/repo", { runner, session });
  // Yield so both context reads finish and hit the install guard concurrently.
  await new Promise((resolve) => setTimeout(resolve, 15));
  releaseInstall!();

  const [r1, r2] = await Promise.all([p1, p2]);
  const installCalls = calls.filter((c) => c.args[0] === "install");
  assert.equal(installCalls.length, 1);

  assert.equal(r1.ok, false);
  assert.equal(r2.ok, false);
  if (!r1.ok && !r2.ok) {
    assert.equal(r1.error.code, "schema_mismatch");
    assert.equal(r2.error.code, "schema_mismatch");
    assert.equal(r1.error.self_update?.updated, true);
    assert.equal(r2.error.self_update?.updated, true);
    assert.deepEqual(
      [r1.error.self_update?.skipped_already_attempted, r2.error.self_update?.skipped_already_attempted].sort(),
      [false, true],
    );
  }
});

test("defaultCommandRunner handles missing binary, exit code 2, timeout, and maxBuffer cleanly", async () => {
  const missing = await defaultCommandRunner("workflow-cockpit-does-not-exist-xyz", ["--version"], {
    cwd: process.cwd(),
    timeoutMs: 2_000,
    maxBufferBytes: 16_384,
  });
  assert.equal(missing.ok, false);
  if (!missing.ok) assert.equal(missing.kind, "binary_not_found");

  const exitTwo = await defaultCommandRunner(
    process.execPath,
    ["-e", "process.stderr.write('bad arg'); process.exit(2);"],
    { cwd: process.cwd(), timeoutMs: 5_000, maxBufferBytes: 16_384 },
  );
  assert.equal(exitTwo.ok, false);
  if (!exitTwo.ok) {
    assert.equal(exitTwo.kind, "exit_error");
    assert.equal(exitTwo.exitCode, 2);
    assert.match(exitTwo.stderr, /bad arg/);
  }

  const timedOut = await defaultCommandRunner(
    process.execPath,
    ["-e", "setTimeout(() => {}, 5000);"],
    { cwd: process.cwd(), timeoutMs: 80, maxBufferBytes: 16_384 },
  );
  assert.equal(timedOut.ok, false);
  if (!timedOut.ok) assert.equal(timedOut.kind, "timeout");

  const oversized = await defaultCommandRunner(
    process.execPath,
    ["-e", "process.stdout.write('x'.repeat(2048));"],
    { cwd: process.cwd(), timeoutMs: 5_000, maxBufferBytes: 256 },
  );
  assert.equal(oversized.ok, false);
  if (!oversized.ok) assert.equal(oversized.kind, "output_too_large");
});
