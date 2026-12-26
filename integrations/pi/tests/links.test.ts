import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";
import {
  getOsc8LinkAtColumn,
  stripTerminalSequences,
  truncateToWidth,
  visibleWidth,
} from "@earendil-works/pi-tui";
import { Value } from "typebox/value";
import { createWorkflowCockpitExtension, type CommandExecutionReport } from "../../../workflow_cockpit/integrations/pi/index.ts";
import {
  formatInlineReviewLine,
  formatMarkdownFileLink,
  formatOsc8Link,
  hasUnclosedOsc8,
  prioritizeReviewFiles,
  resolveFeatureFilePath,
  resolveProjectRoot,
  toFileUri,
  truncateWithOsc8,
} from "../../../workflow_cockpit/integrations/pi/links.ts";
import { createSessionLifecycleState } from "../../../workflow_cockpit/integrations/pi/session.ts";
import {
  createCockpitFeatureFilesTool,
  createCockpitGateTool,
  createCockpitReadFeatureFileTool,
} from "../../../workflow_cockpit/integrations/pi/tools.ts";
import {
  composedPausedGateEnvelope,
  createMockContext,
  createMockExtensionAPI,
  createStubRenderContext,
  createStubRunner,
  createStubTheme,
  fileReadEnvelope,
  liveFlatEnvelope,
} from "./fixtures.ts";

test("resolveProjectRoot finds nearest ancestor .specify/ and falls back to cwd", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "cockpit-links-root-"));
  try {
    const repo = path.join(tmp, "repo");
    const nested = path.join(repo, "src", "deep", "dir");
    const uninitialized = path.join(tmp, "no-specify", "sub");
    fs.mkdirSync(path.join(repo, ".specify"), { recursive: true });
    fs.mkdirSync(nested, { recursive: true });
    fs.mkdirSync(uninitialized, { recursive: true });

    assert.equal(resolveProjectRoot(nested), repo);
    assert.equal(resolveProjectRoot(repo), repo);
    assert.equal(resolveProjectRoot(uninitialized), uninitialized);

    // Relative Feature File path resolves against discovered repo root even from nested cwd.
    const specPath = resolveFeatureFilePath("specs/042-demo/spec.md", nested);
    assert.equal(specPath, path.join(repo, "specs", "042-demo", "spec.md"));
    assert.equal(
      toFileUri("specs/042-demo/spec.md", nested),
      pathToFileURL(path.join(repo, "specs", "042-demo", "spec.md")).href,
    );
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("toFileUri preserves external absolute paths and percent-encodes spaces and special characters", () => {
  const external = "/tmp/external specs/my feature (1)/spec #2 & 100%.md";
  const resolved = resolveFeatureFilePath(external, "/some/worktree");
  assert.equal(resolved, path.resolve(external));

  const uri = toFileUri(external, "/some/worktree");
  assert.equal(uri, pathToFileURL(path.resolve(external)).href);
  assert.ok(uri.startsWith("file:///"));
  assert.ok(uri.includes("external%20specs"));
  assert.ok(uri.includes("spec%20%232"));
  assert.ok(uri.includes("100%25.md"));

  // Markdown link escapes brackets in label and parentheses in URI cleanly.
  const md = formatMarkdownFileLink("spec [v1].md", uri);
  assert.equal(md, `[spec \\[v1\\].md](${uri.replace(/\(/g, "%28").replace(/\)/g, "%29")})`);
  assert.ok(!md.includes("(1)"));
});

test("OSC 8 hyperlinks match pi-tui visibleWidth, getOsc8LinkAtColumn, and safe truncation at every width", () => {
  const uri = toFileUri("specs/042-demo/spec.md", "/repo");
  const label = "specs/042-demo/spec.md";
  const linked = formatOsc8Link(label, uri);

  assert.ok(linked.startsWith(`\x1b]8;;${uri}\x07`));
  assert.ok(linked.endsWith("\x1b]8;;\x07"));
  assert.equal(visibleWidth(linked), visibleWidth(label));
  assert.equal(stripTerminalSequences(linked), label);
  assert.equal(hasUnclosedOsc8(linked), false);

  const prefixed = `Review: ${linked} · tail`;
  assert.equal(visibleWidth(prefixed), visibleWidth(`Review: ${label} · tail`));
  assert.equal(getOsc8LinkAtColumn(prefixed, 0), undefined);
  assert.equal(getOsc8LinkAtColumn(prefixed, 8), uri);
  assert.equal(getOsc8LinkAtColumn(prefixed, 8 + label.length - 1), uri);
  assert.equal(getOsc8LinkAtColumn(prefixed, 8 + label.length), undefined);

  // Verify EVERY truncation width from 1..fullWidth+5 keeps width bound and zero unclosed OSC 8.
  const totalWidth = visibleWidth(prefixed);
  for (let w = 1; w <= totalWidth + 5; w += 1) {
    const piClamped = truncateToWidth(prefixed, w, "…");
    assert.ok(visibleWidth(piClamped) <= w, `pi-tui truncateToWidth exceeded width ${w}`);
    assert.equal(hasUnclosedOsc8(piClamped), false, `pi-tui truncateToWidth left unclosed OSC 8 at width ${w}`);

    const safeClamped = truncateWithOsc8(prefixed, w, "…");
    assert.ok(visibleWidth(safeClamped) <= w, `truncateWithOsc8 exceeded width ${w}`);
    assert.equal(hasUnclosedOsc8(safeClamped), false, `truncateWithOsc8 left unclosed OSC 8 at width ${w}`);
  }
});

test("prioritizeReviewFiles and formatInlineReviewLine prioritize review docs and keep OSC 8 / plain modes safe", () => {
  const entries = [
    { path: "specs/042/notes.txt", display: "notes.txt", size: 100, truncated: false },
    { path: "specs/042/tasks.md", display: "tasks.md", size: 200, truncated: false },
    { path: "specs/042/design.md", display: "design.md", size: 300, truncated: false },
    { path: "specs/042/plan.md", display: "plan.md", size: 400, truncated: false },
    { path: "specs/042/spec.md", display: "spec.md", size: 500, truncated: false },
  ];
  const prioritized = prioritizeReviewFiles(entries);
  assert.deepEqual(
    prioritized.map((e) => e.display),
    ["spec.md", "plan.md", "tasks.md", "design.md", "notes.txt"],
  );

  const theme = createStubTheme();
  const tuiLine = formatInlineReviewLine(entries, "/repo", {
    maxWidth: 80,
    mode: "osc8",
    maxFiles: 3,
    theme,
  })!;
  assert.ok(visibleWidth(tuiLine) <= 80);
  assert.equal(hasUnclosedOsc8(tuiLine), false);
  assert.ok(tuiLine.includes("\x1b]8;;file:///repo/specs/042/spec.md\x07"));
  assert.ok(tuiLine.includes("\x1b]8;;file:///repo/specs/042/plan.md\x07"));
  assert.ok(tuiLine.includes("\x1b]8;;file:///repo/specs/042/tasks.md\x07"));
  assert.match(stripTerminalSequences(tuiLine), /\+2 more/);

  // Tight clamp must still keep visible width and balanced OSC 8.
  const tightTui = formatInlineReviewLine(entries, "/repo", {
    maxWidth: 24,
    mode: "osc8",
    maxFiles: 4,
    theme,
  })!;
  assert.ok(visibleWidth(tightTui) <= 24);
  assert.equal(hasUnclosedOsc8(tightTui), false);

  // Plain (RPC) mode emits clean paths with zero OSC 8 escapes.
  const plainLine = formatInlineReviewLine(entries, "/repo", {
    maxWidth: 100,
    mode: "plain",
    maxFiles: 3,
  })!;
  assert.ok(!plainLine.includes("\x1b]8;"));
  assert.match(plainLine, /specs\/042\/spec\.md/);
  assert.match(plainLine, /\+2 more/);
});

test("cockpit_feature_files, cockpit_read_feature_file, and cockpit_gate emit URIs, Markdown content, and OSC 8 TUI renderResult", async () => {
  const session = createSessionLifecycleState();
  const theme = createStubTheme();
  const gateEnv = composedPausedGateEnvelope();
  const { runner } = createStubRunner((call) => ({
    ok: true,
    stdout: JSON.stringify(call.args.includes("--file") ? fileReadEnvelope() : gateEnv),
    stderr: "",
  }));

  const { ctx } = createMockContext({ cwd: "/repo", mode: "tui", hasUI: true });

  // 1. cockpit_feature_files
  const filesTool = createCockpitFeatureFilesTool({ session, runner });
  const filesRes = await filesTool.execute("tc-f", {}, undefined, undefined, ctx);
  assert.equal(Value.Check(filesTool.outputSchema!, filesRes.structuredContent), true);
  const filesData = filesRes.structuredContent as Record<string, any>;
  assert.equal(filesData.entries[0].uri, "file:///repo/specs/037-pi-scaffold/spec.md");
  const filesText = (filesRes.content[0] as { text: string }).text;
  assert.ok(filesText.includes("[spec.md](file:///repo/specs/037-pi-scaffold/spec.md)"));
  assert.ok(!filesText.includes("\x1b]8;"), "agent-facing content must stay pure Markdown");

  const filesRendered = filesTool
    .renderResult!(filesRes, { expanded: true, isPartial: false }, theme, createStubRenderContext({}))
    .render(60);
  const filesJoined = filesRendered.join("\n");
  assert.ok(filesJoined.includes("\x1b]8;;file:///repo/specs/037-pi-scaffold/spec.md\x07"));
  for (const line of filesRendered) {
    assert.ok(visibleWidth(line) <= 60);
    assert.equal(hasUnclosedOsc8(line), false);
  }

  // 2. cockpit_read_feature_file
  const readTool = createCockpitReadFeatureFileTool({ session, runner });
  const readRes = await readTool.execute(
    "tc-r",
    { path: "specs/037-pi-scaffold/spec.md" },
    undefined,
    undefined,
    ctx,
  );
  assert.equal(Value.Check(readTool.outputSchema!, readRes.structuredContent), true);
  const readData = readRes.structuredContent as Record<string, any>;
  assert.equal(readData.file.uri, "file:///repo/specs/037-pi-scaffold/spec.md");
  const readText = (readRes.content[0] as { text: string }).text;
  assert.ok(readText.includes("[specs/037-pi-scaffold/spec.md](file:///repo/specs/037-pi-scaffold/spec.md)"));

  const readRendered = readTool
    .renderResult!(
      readRes,
      { expanded: false, isPartial: false },
      theme,
      createStubRenderContext({ path: "specs/037-pi-scaffold/spec.md" }),
    )
    .render(50);
  assert.ok(readRendered.join("\n").includes("\x1b]8;;file:///repo/specs/037-pi-scaffold/spec.md\x07"));
  for (const line of readRendered) {
    assert.ok(visibleWidth(line) <= 50);
    assert.equal(hasUnclosedOsc8(line), false);
  }

  // 3. cockpit_gate includes clickable review file links when gate is open
  const gateTool = createCockpitGateTool({ session, runner });
  const gateRes = await gateTool.execute("tc-g", {}, undefined, undefined, ctx);
  assert.equal(Value.Check(gateTool.outputSchema!, gateRes.structuredContent), true);
  const gateText = (gateRes.content[0] as { text: string }).text;
  assert.ok(gateText.includes("Review files:"));
  assert.ok(gateText.includes("[spec.md](file:///repo/specs/037-pi-scaffold/spec.md)"));
  const gateRendered = gateTool
    .renderResult!(gateRes, { expanded: true, isPartial: false }, theme, createStubRenderContext({}))
    .render(80);
  assert.ok(gateRendered.join("\n").includes("\x1b]8;;file:///repo/specs/037-pi-scaffold/spec.md\x07"));
});

test("/spec-kit-cockpit emits OSC 8 links in TUI mode and Markdown links in non-TUI modes", async () => {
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

  // TUI mode -> OSC 8 hyperlinks via /spec-kit-cockpit status
  const tuiMock = createMockContext({ cwd: "/repo", mode: "tui", hasUI: true });
  await handler("status", tuiMock.ctx);
  const tuiMsg = reports.at(-1)!.message;
  assert.ok(tuiMsg.includes("\x1b]8;;file:///repo/specs/037-pi-scaffold/spec.md\x07"));
  assert.equal(hasUnclosedOsc8(tuiMsg), false);

  // RPC / non-TUI mode -> Markdown links
  const rpcMock = createMockContext({ cwd: "/repo", mode: "rpc", hasUI: true });
  await handler("status", rpcMock.ctx);
  const rpcMsg = reports.at(-1)!.message;
  assert.ok(rpcMsg.includes("[spec.md](file:///repo/specs/037-pi-scaffold/spec.md)"));
  assert.ok(!rpcMsg.includes("\x1b]8;"));
});
