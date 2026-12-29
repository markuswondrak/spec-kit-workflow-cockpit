import assert from "node:assert/strict";
import test from "node:test";
import { stripTerminalSequences, visibleWidth, type TUI } from "@earendil-works/pi-tui";
import type { ReadEnvelope } from "../../../workflow_cockpit/integrations/pi/envelope.ts";
import { hasUnclosedOsc8 } from "../../../workflow_cockpit/integrations/pi/links.ts";
import { formatCommandSummary } from "../../../workflow_cockpit/integrations/pi/renderers.ts";
import {
  MEDIUM_MIN_WIDTH,
  WIDE_MIN_WIDTH,
  createStatusWidgetFactory,
  formatProcessGraphLines,
  renderWidgetLines,
  shouldClearWidget,
} from "../../../workflow_cockpit/integrations/pi/widget.ts";
import {
  blockedGateEnvelope,
  composedPausedGateEnvelope,
  createStubTheme,
  liveFlatEnvelope,
  missingStateEnvelope,
  noRunEnvelope,
} from "./fixtures.ts";

function richComposedEnvelope(): ReadEnvelope {
  const base = composedPausedGateEnvelope();
  return {
    ...base,
    projection: {
      nodes: [
        {
          id: "prepare",
          label: "Prepare Spec",
          key: ["prepare"],
          parent_key: null,
          depth: 0,
          branch: null,
          gate: false,
          is_call: false,
          workflow_id: "root-flow",
          order: 0,
        },
        {
          id: "review-release",
          label: "Review Release",
          key: ["review-release"],
          parent_key: null,
          depth: 0,
          branch: "if-ready",
          gate: false,
          is_call: true,
          workflow_id: "release-subflow",
          order: 1,
        },
        {
          id: "prepare",
          label: "Inner Prepare",
          key: ["review-release", "prepare"],
          parent_key: ["review-release"],
          depth: 1,
          branch: null,
          gate: false,
          is_call: false,
          workflow_id: "release-subflow",
          order: 2,
        },
        {
          id: "approval",
          label: "Release Approval Gate",
          key: ["review-release", "approval"],
          parent_key: ["review-release"],
          depth: 1,
          branch: null,
          gate: true,
          is_call: false,
          workflow_id: "release-subflow",
          order: 3,
        },
        {
          id: "optional-lint",
          label: "Optional Lint",
          key: ["optional-lint"],
          parent_key: null,
          depth: 0,
          branch: "else",
          gate: false,
          is_call: false,
          workflow_id: "root-flow",
          order: 4,
        },
        {
          id: "cleanup",
          label: "Cleanup",
          key: ["cleanup"],
          parent_key: null,
          depth: 0,
          branch: null,
          gate: false,
          is_call: false,
          workflow_id: "root-flow",
          order: 5,
        },
      ],
      states: [
        {
          id: "prepare",
          key: ["prepare"],
          status: "completed",
          active: false,
          attempts: 1,
          duration_seconds: 5,
          handled: false,
        },
        {
          id: "review-release",
          key: ["review-release"],
          status: "running",
          active: false,
          attempts: 1,
          duration_seconds: null,
          handled: true,
        },
        {
          id: "prepare",
          key: ["review-release", "prepare"],
          status: "failed",
          active: false,
          attempts: 3,
          duration_seconds: 8,
          handled: false,
        },
        {
          id: "approval",
          key: ["review-release", "approval"],
          status: "paused",
          active: true,
          attempts: 2,
          duration_seconds: null,
          handled: false,
        },
        {
          id: "optional-lint",
          key: ["optional-lint"],
          status: "skipped",
          active: false,
          attempts: 0,
          duration_seconds: null,
          handled: false,
        },
        {
          id: "cleanup",
          key: ["cleanup"],
          status: "pending",
          active: false,
          attempts: 0,
          duration_seconds: null,
          handled: false,
        },
      ],
      current_node_id: "approval",
      current_node_key: ["review-release", "approval"],
      next_node_id: "cleanup",
    },
  };
}

test("formatProcessGraphLines renders statuses, attempts, branches, and composed hierarchy by scope key", () => {
  const env = richComposedEnvelope();
  const lines = formatProcessGraphLines(env.projection!);

  assert.equal(lines.length, 6);
  // Root prepare is completed (attempts=1 -> no ×1), nested prepare is failed with ×3!
  assert.match(lines[0]!, /^✓ Prepare Spec$/);
  assert.match(lines[1]!, /^▶ ↳ Review Release \[if-ready\] \(release-subflow\) \(handled\)$/);
  assert.match(lines[2]!, /^  ✗ Inner Prepare ×3$/);
  assert.match(lines[3]!, /^  ⏸ Release Approval Gate \[gate\] ×2 ←$/);
  assert.match(lines[4]!, /^↷ Optional Lint \[else\]$/);
  assert.match(lines[5]!, /^○ Cleanup \(next\)$/);

  // Aborted and unknown statuses render verbatim without guessing.
  const abortedLines = formatProcessGraphLines({
    nodes: [
      {
        id: "stop",
        label: "Stop",
        key: ["stop"],
        parent_key: null,
        depth: 0,
        branch: null,
        gate: false,
        is_call: false,
        workflow_id: "root",
        order: 0,
      },
      {
        id: "mystery",
        label: "Custom",
        key: ["mystery"],
        parent_key: null,
        depth: 0,
        branch: null,
        gate: false,
        is_call: false,
        workflow_id: "root",
        order: 1,
      },
    ],
    states: [
      {
        id: "stop",
        key: ["stop"],
        status: "aborted",
        active: false,
        attempts: 1,
        duration_seconds: null,
        handled: false,
      },
      {
        id: "mystery",
        key: ["mystery"],
        status: "waiting_external",
        active: false,
        attempts: 1,
        duration_seconds: null,
        handled: false,
      },
    ],
    current_node_id: null,
    current_node_key: null,
    next_node_id: null,
  });
  assert.match(abortedLines[0]!, /^⊘ Stop$/);
  assert.match(abortedLines[1]!, /^• Custom \[waiting_external\]$/);
});

test("renderWidgetLines degrades cleanly across wide, medium, and narrow widths without overflowing", () => {
  const env = richComposedEnvelope();
  const theme = createStubTheme();

  // Wide (>= 72): header + full graph + gate line.
  const wide = renderWidgetLines(env, 96, theme);
  assert.ok(wide.length >= 8);
  assert.match(wide[0]!, /\[file view\].*spec-kit-extended-flow.*feat\/37-pi-scaffold.*paused/);
  assert.match(wide.join("\n"), /Release Approval Gate.*×2/);
  assert.match(wide.join("\n"), /Options: approve \| revise \| reject/);
  for (const line of wide) {
    assert.ok(visibleWidth(line) <= 96, `wide overflow (${visibleWidth(line)}): ${line}`);
  }

  // Medium (44–71): compact multi-line graph preserving attempts/branch/gate with truncated labels.
  const medium = renderWidgetLines(env, MEDIUM_MIN_WIDTH + 10, theme);
  assert.ok(medium.length >= 7);
  assert.match(medium[0]!, /spec-kit-extended-flow \[paused\]/);
  assert.match(medium.join("\n"), /×3/);
  assert.match(medium.join("\n"), /\[gate\] ×2/);
  for (const line of medium) {
    assert.ok(
      visibleWidth(line) <= MEDIUM_MIN_WIDTH + 10,
      `medium overflow (${visibleWidth(line)}): ${line}`,
    );
  }

  // Narrow (< 44): compact 2-line summary with progress + gate + /spec-kit-cockpit hint.
  for (const narrowWidth of [43, 36, 24]) {
    const narrow = renderWidgetLines(env, narrowWidth, theme);
    assert.equal(narrow.length, 2);
    assert.match(narrow[0]!, /paused 1\/6/);
    assert.match(narrow[1]!, /GATE:/);
    for (const line of narrow) {
      assert.ok(
        visibleWidth(line) <= narrowWidth,
        `narrow(${narrowWidth}) overflow (${visibleWidth(line)}): ${line}`,
      );
    }
  }

  // Boundary check at WIDE_MIN_WIDTH vs MEDIUM_MIN_WIDTH.
  assert.match(renderWidgetLines(env, WIDE_MIN_WIDTH)[0]!, /\[file view\]/);
  assert.doesNotMatch(renderWidgetLines(env, WIDE_MIN_WIDTH - 1)[0]!, /^\[file view\]/);

  // Real ANSI-styled theme must also obey visibleWidth <= width across every breakpoint.
  const ansiTheme = {
    fg: (_c: string, t: string) => `\x1b[36m${t}\x1b[0m`,
    bg: (_c: string, t: string) => t,
    bold: (t: string) => `\x1b[1m${t}\x1b[22m`,
  } as unknown as ReturnType<typeof createStubTheme>;
  for (const w of [80, 52, 32]) {
    for (const line of renderWidgetLines(env, w, ansiTheme)) {
      assert.ok(visibleWidth(line) <= w, `ANSI width ${w} overflow (${visibleWidth(line)}): ${line}`);
    }
  }
});

test("multiline gate messages occupy one width-clamped terminal row", () => {
  const env = composedPausedGateEnvelope();
  const gate = { ...env.gate!, message: `Review files\r\nProceed?\n${"x".repeat(100)}` };
  const lines = renderWidgetLines({ ...env, gate }, WIDE_MIN_WIDTH);
  assert.ok(lines.some((line) => line.includes("Review files Proceed?")));
  assert.ok(lines.every((line) => !/[\r\n]/.test(line) && visibleWidth(line) <= WIDE_MIN_WIDTH));
});

test("shouldClearWidget clears clean no-run state but surfaces pointer disagreement and conditions", () => {
  const empty = noRunEnvelope();
  assert.equal(shouldClearWidget(empty), true);
  assert.deepEqual(renderWidgetLines(empty, 80), []);

  const disagreement: ReadEnvelope = {
    ...empty,
    pointer: {
      state: "disagreement",
      run_id: null,
      detail: "current_run disagrees with current_run.json",
    },
    conditions: [
      { source: "current_run", kind: "partial", detail: "pointer disagreement" },
    ],
  };
  assert.equal(shouldClearWidget(disagreement), false);
  const diagLines = renderWidgetLines(disagreement, 80);
  assert.ok(diagLines.length >= 1);
  assert.match(diagLines.join("\n"), /pointer disagreement/);

  // Missing state keeps null projection without inventing nodes and surfaces condition.
  const missing = missingStateEnvelope();
  const missingLines = renderWidgetLines(missing, 80);
  assert.match(missingLines.join("\n"), /Step: none/);
  assert.match(missingLines.join("\n"), /\[missing\] state\.json/);

  // Blocked gate renders explicit blocked notice.
  const blockedLines = renderWidgetLines(blockedGateEnvelope(), 80);
  assert.match(blockedLines.join("\n"), /GATE BLOCKED/);
  assert.match(blockedLines.join("\n"), /Gate blocked:/);
});

test("large graphs keep the active node visible in the bounded widget while /spec-kit-cockpit shows all nodes", () => {
  const base = liveFlatEnvelope();
  const nodes = Array.from({ length: 22 }, (_, i) => ({
    id: `step-${i + 1}`,
    label: `Step ${i + 1}`,
    key: [`step-${i + 1}`],
    parent_key: null,
    depth: 0,
    branch: null,
    gate: false,
    is_call: false,
    workflow_id: "big-flow",
    order: i,
  }));
  const states = nodes.map((n, i) => ({
    id: n.id,
    key: n.key,
    status: i < 19 ? "completed" : i === 19 ? "running" : "pending",
    active: i === 19,
    attempts: 1,
    duration_seconds: null,
    handled: false,
  }));
  const bigEnv: ReadEnvelope = {
    ...base,
    projection: {
      nodes,
      states,
      current_node_id: "step-20",
      current_node_key: ["step-20"],
      next_node_id: "step-21",
    },
  };

  const widgetText = renderWidgetLines(bigEnv, 80).join("\n");
  assert.match(widgetText, /earlier nodes/);
  assert.match(widgetText, /▶ Step 20 ←/);

  // /spec-kit-cockpit renders the full unclipped process graph for narrow terminals.
  const summary = formatCommandSummary(bigEnv);
  assert.match(summary, /Process graph:/);
  assert.match(summary, /✓ Step 1\n/);
  assert.match(summary, /▶ Step 20 ←/);
  assert.match(summary, /○ Step 22/);
});

test("createStatusWidgetFactory adapts dynamically on resize, invalidate, and dispose", () => {
  let current: ReadEnvelope | null = richComposedEnvelope();
  const factory = createStatusWidgetFactory(() => current);
  const component = factory({} as TUI, createStubTheme());

  const wide = component.render(90);
  assert.ok(wide.length >= 7);
  // Same envelope & width returns cached array instance.
  assert.equal(component.render(90), wide);

  // Resize to narrow returns 2-line summary.
  const narrow = component.render(35);
  assert.equal(narrow.length, 2);

  // Invalidate clears cache and re-renders cleanly.
  component.invalidate();
  const wideAgain = component.render(90);
  assert.notEqual(wideAgain, wide);
  assert.deepEqual(wideAgain, wide);

  // Clearing envelope yields empty render; dispose cleans up without throwing.
  current = null;
  assert.deepEqual(component.render(90), []);
  component.dispose?.();
});

test("Bug 1 regression: flat-run completed steps with active=true never get current arrow or accent highlight", () => {
  const nodes = [
    { id: "spec", label: "Write Spec", key: ["spec"], parent_key: null, depth: 0, branch: null, gate: false, is_call: false, workflow_id: "demo", order: 0 },
    { id: "plan", label: "Draft Plan", key: ["plan"], parent_key: null, depth: 0, branch: null, gate: false, is_call: false, workflow_id: "demo", order: 1 },
    { id: "review", label: "Review Gate", key: ["review"], parent_key: null, depth: 0, branch: null, gate: true, is_call: false, workflow_id: "demo", order: 2 },
  ];
  const states = [
    { id: "spec", key: ["spec"], status: "completed", active: true, attempts: 1, duration_seconds: 2, handled: false },
    { id: "plan", key: ["plan"], status: "completed", active: true, attempts: 1, duration_seconds: 3, handled: false },
    { id: "review", key: ["review"], status: "paused", active: true, attempts: 1, duration_seconds: null, handled: false },
  ];
  const tagTheme = {
    fg: (c: string, t: string) => `<${c}>${t}</${c}>`,
    bg: (_c: string, t: string) => t,
    bold: (t: string) => `<b>${t}</b>`,
    underline: (t: string) => `<u>${t}</u>`,
  } as unknown as ReturnType<typeof createStubTheme>;

  const lines = formatProcessGraphLines(
    { nodes, states, current_node_id: "review", current_node_key: ["review"], next_node_id: null },
    { theme: tagTheme },
  );
  assert.equal(lines[0], "<success>✓</success> Write Spec");
  assert.equal(lines[1], "<success>✓</success> Draft Plan");
  assert.match(lines[2]!, /<b><accent>Review Gate<\/accent><\/b>.*<accent> ←<\/accent>/);

  // Windowing (>16 nodes) with active=true on all completed steps still scrolls to real current step.
  const manyNodes = Array.from({ length: 20 }, (_, i) => ({
    id: `s${i}`, label: `Step ${i}`, key: [`s${i}`], parent_key: null, depth: 0, branch: null, gate: false, is_call: false, workflow_id: "demo", order: i,
  }));
  const manyStates = manyNodes.map((n, i) => ({
    id: n.id, key: n.key, status: i < 18 ? "completed" : i === 18 ? "running" : "pending", active: i <= 18, attempts: 1, duration_seconds: null, handled: false,
  }));
  const windowed = formatProcessGraphLines(
    { nodes: manyNodes, states: manyStates, current_node_id: "s18", current_node_key: ["s18"], next_node_id: "s19" },
    { maxNodes: 8 },
  ).join("\n");
  assert.match(windowed, /▶ Step 18 ←/);
  assert.doesNotMatch(windowed, /✓ Step 17.*←/);
});

test("Bug 2 & 3 + clickable widget review files: child workflow label, [owner view], OSC 8 TUI vs plain RPC", () => {
  const env = composedPausedGateEnvelope();
  env.run!.workflow_id = "feature-delivery";
  env.projection = {
    nodes: [
      { id: "verify", label: "Verify", key: ["verify"], parent_key: null, depth: 0, branch: null, gate: false, is_call: true, workflow_id: "feature-delivery", order: 0 },
      { id: "lint", label: "Lint", key: ["verify", "lint"], parent_key: ["verify"], depth: 1, branch: null, gate: false, is_call: false, workflow_id: "quality-checks", order: 1 },
      { id: "unexpanded", label: "Unexpanded", key: ["unexpanded"], parent_key: null, depth: 0, branch: null, gate: false, is_call: true, workflow_id: "feature-delivery", order: 2 },
    ],
    states: [
      { id: "verify", key: ["verify"], status: "running", active: true, attempts: 1, duration_seconds: null, handled: false },
      { id: "lint", key: ["verify", "lint"], status: "paused", active: true, attempts: 1, duration_seconds: null, handled: false },
      { id: "unexpanded", key: ["unexpanded"], status: "pending", active: false, attempts: 0, duration_seconds: null, handled: false },
    ],
    current_node_id: "lint",
    current_node_key: ["verify", "lint"],
    next_node_id: "unexpanded",
  };
  env.feature_files = {
    entries: [
      { path: "specs/042-demo/notes.txt", display: "notes.txt", size: 50, truncated: false },
      { path: "specs/042-demo/tasks.md", display: "tasks.md", size: 200, truncated: false },
      { path: "specs/042-demo/plan.md", display: "plan.md", size: 300, truncated: false },
      { path: "specs/042-demo/spec.md", display: "spec.md", size: 400, truncated: false },
      { path: "specs/042-demo/extra.md", display: "extra.md", size: 100, truncated: false },
    ],
    truncated: false,
  };

  const tuiWide = renderWidgetLines(env, 96, createStubTheme(), { viewMode: "owner", cwd: "/repo", hyperlinks: true });
  assert.match(tuiWide[0]!, /^\[owner view\] feature-delivery/);
  const joinedTui = tuiWide.join("\n");
  assert.match(joinedTui, /↳ Verify \(quality-checks\)/);
  assert.doesNotMatch(joinedTui, /↳ Verify \(feature-delivery\)/);
  assert.doesNotMatch(joinedTui, /↳ Unexpanded \(feature-delivery\)/);
  assert.ok(joinedTui.includes("\x1b]8;;file:///repo/specs/042-demo/spec.md\x07"));
  assert.match(stripTerminalSequences(joinedTui), /Review: spec\.md · plan\.md · tasks\.md · extra\.md \+1 more/);
  for (const line of tuiWide) {
    assert.ok(visibleWidth(line) <= 96);
    assert.equal(hasUnclosedOsc8(line), false);
  }

  // Medium width truncates safely with zero unclosed OSC 8; RPC emits clean plain paths.
  for (const line of renderWidgetLines(env, 46, createStubTheme(), { viewMode: "owner", cwd: "/repo", hyperlinks: true })) {
    assert.ok(visibleWidth(line) <= 46);
    assert.equal(hasUnclosedOsc8(line), false);
  }
  const rpcJoined = renderWidgetLines(env, 96, undefined, { viewMode: "file", cwd: "/repo", hyperlinks: false }).join("\n");
  assert.match(rpcJoined, /^\[file view\] feature-delivery/);
  assert.ok(!rpcJoined.includes("\x1b]8;"));
  assert.match(rpcJoined, /Review: specs\/042-demo\/spec\.md/);
});
