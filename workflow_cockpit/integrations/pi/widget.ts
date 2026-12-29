/**
 * Width-aware process-graph status widget rendering Python ``GraphProjector``
 * output verbatim (never recomputing projection state in TypeScript).
 *
 * Breakpoints (ADR-0018 / #38):
 * - Wide (>= 72 cols): header + full process graph (status, attempts, branch,
 *   composed hierarchy) + gate & condition cues.
 * - Medium (44–71 cols): compact multi-line graph with truncated labels so
 *   status, attempts, branch, and gate remain readable.
 * - Narrow (< 44 cols): 1–2 line summary + ``/spec-kit-cockpit`` full-graph hint.
 */

import type { Theme, ThemeColor } from "@earendil-works/pi-coding-agent";
import { truncateToWidth, type Component, type TUI } from "@earendil-works/pi-tui";
import type { WidgetComponentFactory } from "./capabilities.ts";
import {
  formatStepDisplay,
  type GatePayload,
  type ProjectionNodePayload,
  type ProjectionNodeStatePayload,
  type ProjectionPayload,
  type ReadEnvelope,
} from "./envelope.ts";
import { formatInlineReviewLine, truncateWithOsc8 } from "./links.ts";

export type WidgetViewMode = "file" | "owner";

export type RenderWidgetOptions = {
  viewMode?: WidgetViewMode;
  cwd?: string;
  hyperlinks?: boolean;
};

export const WIDGET_KEY = "workflow-cockpit-status" as const;
export const WIDE_MIN_WIDTH = 72;
export const MEDIUM_MIN_WIDTH = 44;
export const DEFAULT_RPC_WIDTH = 80;
export const MAX_WIDGET_GRAPH_NODES = 16;

const MAX_INDENT_DEPTH = 8;

type StyledToken = {
  symbol: string;
  color: ThemeColor;
  known: boolean;
};

const STATUS_STYLES: Record<string, StyledToken> = {
  completed: { symbol: "✓", color: "success", known: true },
  done: { symbol: "✓", color: "success", known: true },
  running: { symbol: "▶", color: "accent", known: true },
  active: { symbol: "▶", color: "accent", known: true },
  paused: { symbol: "⏸", color: "warning", known: true },
  failed: { symbol: "✗", color: "error", known: true },
  aborted: { symbol: "⊘", color: "error", known: true },
  skipped: { symbol: "↷", color: "muted", known: true },
  pending: { symbol: "○", color: "dim", known: true },
};

function statusStyle(status: string): StyledToken {
  return STATUS_STYLES[status] ?? { symbol: "•", color: "muted", known: false };
}

function keyString(key: readonly string[] | null): string | null {
  return key && key.length > 0 ? key.join("\0") : null;
}

function indexStates(
  states: readonly ProjectionNodeStatePayload[],
): { byKey: Map<string, ProjectionNodeStatePayload>; byId: Map<string, ProjectionNodeStatePayload> } {
  const byKey = new Map<string, ProjectionNodeStatePayload>();
  const byId = new Map<string, ProjectionNodeStatePayload>();
  for (const state of states) {
    const serialized = keyString(state.key);
    if (serialized !== null) byKey.set(serialized, state);
    if (!byId.has(state.id)) byId.set(state.id, state);
  }
  return { byKey, byId };
}

function stateForNode(
  node: ProjectionNodePayload,
  lookup: ReturnType<typeof indexStates>,
): ProjectionNodeStatePayload | undefined {
  const serialized = keyString(node.key);
  if (serialized !== null) {
    const matched = lookup.byKey.get(serialized);
    if (matched) return matched;
  }
  return lookup.byId.get(node.id);
}

function paint(theme: Theme | undefined, color: ThemeColor, text: string): string {
  return theme ? theme.fg(color, text) : text;
}

function bold(theme: Theme | undefined, text: string): string {
  return theme ? theme.bold(text) : text;
}

function clampLine(line: string, width: number): string {
  return truncateWithOsc8(line.replace(/[\r\n]+/g, " "), width, "…");
}

/**
 * Determine whether ``node`` is the active current step strictly from
 * ``projection.current_node_key`` (or ``current_node_id`` fallback), never
 * from ``state.active`` (which ``GraphProjector._project_flat`` sets on every
 * non-pending step).
 */
function isCurrentNode(node: ProjectionNodePayload, projection: ProjectionPayload): boolean {
  const currentKey = keyString(projection.current_node_key);
  const nodeKey = keyString(node.key);
  if (currentKey !== null && nodeKey !== null) {
    return currentKey === nodeKey;
  }
  return projection.current_node_id !== null && projection.current_node_id === node.id;
}

/**
 * Derive a composed call node's called child workflow ID from its direct
 * children, never repeating the enclosing/root workflow ID.
 */
function resolveCalledWorkflowId(
  node: ProjectionNodePayload,
  projection: ProjectionPayload,
  rootWorkflowId: string | null,
): string | null {
  if (!node.is_call) return null;
  const nodeKey = keyString(node.key);
  if (nodeKey === null) return null;
  const effectiveRoot =
    rootWorkflowId ??
    projection.nodes.find((c) => c.parent_key === null && !c.is_call && c.workflow_id)
      ?.workflow_id ??
    null;
  for (const child of projection.nodes) {
    if (keyString(child.parent_key) !== nodeKey || !child.workflow_id) continue;
    if (child.workflow_id !== node.workflow_id) return child.workflow_id;
    if (node.parent_key === null && effectiveRoot && child.workflow_id !== effectiveRoot) {
      return child.workflow_id;
    }
  }
  return null;
}

function formatNodeLine(
  node: ProjectionNodePayload,
  state: ProjectionNodeStatePayload | undefined,
  projection: ProjectionPayload,
  options: { maxWidth?: number; theme?: Theme; compact: boolean; rootWorkflowId?: string | null },
): string {
  const theme = options.theme;
  const status = state?.status ?? "pending";
  const token = statusStyle(status);
  const isCurrent = isCurrentNode(node, projection);
  const isNext =
    !isCurrent &&
    status === "pending" &&
    projection.next_node_id !== null &&
    projection.next_node_id === node.id;

  const indent = "  ".repeat(Math.max(0, Math.min(node.depth, MAX_INDENT_DEPTH)));
  const icon = paint(theme, token.color, token.symbol);
  const callPrefix = node.is_call ? "↳ " : "";
  const rawLabel = node.label || node.id;

  const tags: string[] = [];
  if (!token.known) tags.push(`[${status}]`);
  if (node.branch) tags.push(`[${node.branch}]`);
  if (node.is_call && !options.compact) {
    const calledWorkflow = resolveCalledWorkflowId(node, projection, options.rootWorkflowId ?? null);
    if (calledWorkflow && calledWorkflow !== rawLabel) {
      tags.push(`(${calledWorkflow})`);
    }
  }
  if (node.gate) tags.push("[gate]");
  if (state && state.attempts > 1) tags.push(`×${state.attempts}`);
  if (state?.handled) tags.push("(handled)");
  if (isNext && !options.compact) tags.push("(next)");

  const suffixPlain = tags.length > 0 ? ` ${tags.join(" ")}` : "";
  const activeTail = isCurrent && !options.compact ? " ←" : "";

  let labelText = rawLabel;
  if (options.compact && options.maxWidth !== undefined) {
    // Keep icon, indent, attempts, branch, and gate tags visible by trimming only the label.
    const reserved = indent.length + 2 + callPrefix.length + suffixPlain.length;
    const labelBudget = Math.max(6, options.maxWidth - reserved);
    labelText = truncateToWidth(rawLabel, labelBudget, "…");
  }

  const styledLabel = isCurrent ? bold(theme, paint(theme, "accent", labelText)) : labelText;
  const styledSuffix = suffixPlain ? paint(theme, "muted", suffixPlain) : "";
  const styledTail = activeTail ? paint(theme, "accent", activeTail) : "";
  const composed = `${indent}${icon} ${callPrefix}${styledLabel}${styledSuffix}${styledTail}`;
  return options.maxWidth !== undefined ? clampLine(composed, options.maxWidth) : composed;
}

export type FormatGraphOptions = {
  maxWidth?: number;
  theme?: Theme;
  maxNodes?: number;
  compact?: boolean;
  rootWorkflowId?: string | null;
};

/**
 * Format Python ``GraphProjector`` output into display lines without
 * recomputing or inferring any step state.
 */
export function formatProcessGraphLines(
  projection: ProjectionPayload,
  options: FormatGraphOptions = {},
): string[] {
  if (projection.nodes.length === 0) return [];
  const lookup = indexStates(projection.states);
  const limit =
    options.maxNodes !== undefined
      ? Math.min(projection.nodes.length, Math.max(1, options.maxNodes))
      : projection.nodes.length;
  const compact = Boolean(options.compact);

  let start = 0;
  let end = limit;
  if (limit < projection.nodes.length) {
    const activeIdx = projection.nodes.findIndex((node) => isCurrentNode(node, projection));
    if (activeIdx >= limit) {
      end = Math.min(projection.nodes.length, activeIdx + 2);
      start = Math.max(0, end - limit);
    }
  }

  const lines: string[] = [];
  if (start > 0) {
    const prefix = paint(options.theme, "muted", `… +${start} earlier node${start === 1 ? "" : "s"}`);
    lines.push(options.maxWidth !== undefined ? clampLine(prefix, options.maxWidth) : prefix);
  }
  for (let i = start; i < end; i++) {
    const node = projection.nodes[i]!;
    lines.push(
      formatNodeLine(node, stateForNode(node, lookup), projection, {
        maxWidth: options.maxWidth,
        theme: options.theme,
        compact,
        rootWorkflowId: options.rootWorkflowId,
      }),
    );
  }
  const hiddenAfter = projection.nodes.length - end;
  if (hiddenAfter > 0) {
    const overflow = paint(
      options.theme,
      "muted",
      `… +${hiddenAfter} more node${hiddenAfter === 1 ? "" : "s"} (/spec-kit-cockpit for full graph)`,
    );
    lines.push(options.maxWidth !== undefined ? clampLine(overflow, options.maxWidth) : overflow);
  }
  return lines;
}

/** True when there is no active run and no pointer/source condition to surface. */
export function shouldClearWidget(envelope: ReadEnvelope): boolean {
  return envelope.run === null && envelope.conditions.length === 0 && envelope.pointer.state === "empty";
}

function gateBadge(gate: GatePayload | null, compact = false): string {
  if (gate === null) return "";
  if (gate.blocked) return "GATE BLOCKED";
  if (compact) {
    const opts = gate.options.length > 0 ? gate.options.join("/") : "open";
    return `GATE: ${opts}`;
  }
  return "GATE OPEN";
}

function countCompleted(projection: ProjectionPayload | null): { done: number; total: number } | null {
  if (projection === null) return null;
  let done = 0;
  for (const state of projection.states) {
    if (state.status === "completed" || state.status === "done") done += 1;
  }
  return { done, total: projection.nodes.length };
}

function formatConditionsSummary(envelope: ReadEnvelope, theme?: Theme): string {
  const first = envelope.conditions[0];
  if (!first) return "";
  const extra = envelope.conditions.length > 1 ? ` (+${envelope.conditions.length - 1} more)` : "";
  const detail = first.detail ? ` — ${first.detail}` : "";
  return paint(theme, "warning", `Conditions: [${first.kind}] ${first.source}${detail}${extra}`);
}

/**
 * Render the status widget lines for one viewport ``width`` across wide,
 * medium, and narrow breakpoints. Every returned line fits within ``width``.
 */
export function renderWidgetLines(
  envelope: ReadEnvelope,
  width: number,
  theme?: Theme,
  options: RenderWidgetOptions = {},
): string[] {
  const safeWidth = Math.max(1, Math.floor(width));
  if (shouldClearWidget(envelope)) return [];
  const viewTag = options.viewMode === "owner" ? "[owner view]" : "[file view]";

  if (envelope.run === null) {
    const pointerDetail = envelope.pointer.detail ? ` — ${envelope.pointer.detail}` : "";
    const lines = [
      clampLine(
        paint(theme, "warning", `${viewTag} Cockpit: pointer ${envelope.pointer.state}${pointerDetail}`),
        safeWidth,
      ),
    ];
    if (envelope.conditions.length > 0) {
      lines.push(clampLine(formatConditionsSummary(envelope, theme), safeWidth));
    }
    return lines;
  }

  const run = envelope.run;
  const workflow = run.workflow_id ?? run.run_id;
  const status = run.status ?? "unknown";
  const badge = gateBadge(envelope.gate);
  const stepText = formatStepDisplay(envelope.step);

  if (safeWidth < MEDIUM_MIN_WIDTH) {
    const counts = countCompleted(envelope.projection);
    const progress = counts ? ` ${counts.done}/${counts.total}` : "";
    const line1 = clampLine(`${bold(theme, status)}${progress} · ${stepText}`, safeWidth);
    const narrowBadge = gateBadge(envelope.gate, true);
    const line2Text = narrowBadge
      ? paint(theme, "warning", `${narrowBadge} · /spec-kit-cockpit`)
      : envelope.conditions.length > 0
        ? paint(theme, "warning", `${envelope.conditions.length} condition(s) · /spec-kit-cockpit`)
        : paint(theme, "muted", "/spec-kit-cockpit for full graph");
    return [line1, clampLine(line2Text, safeWidth)];
  }

  const isWide = safeWidth >= WIDE_MIN_WIDTH;
  const lines: string[] = [];

  if (isWide) {
    const branchPart = run.branch ? ` | ${run.branch}` : "";
    const gatePart = badge ? ` | ${paint(theme, "warning", badge)}` : "";
    lines.push(
      clampLine(`${paint(theme, "muted", viewTag)} ${bold(theme, workflow)}${branchPart} | ${status}${gatePart}`, safeWidth),
    );
  } else {
    const gatePart = badge ? ` · ${paint(theme, "warning", badge)}` : "";
    lines.push(clampLine(`${bold(theme, workflow)} [${status}]${gatePart}`, safeWidth));
  }

  if (envelope.projection !== null && envelope.projection.nodes.length > 0) {
    lines.push(
      ...formatProcessGraphLines(envelope.projection, {
        maxWidth: safeWidth,
        theme,
        maxNodes: MAX_WIDGET_GRAPH_NODES,
        compact: !isWide,
        rootWorkflowId: run.workflow_id,
      }),
    );
  } else {
    lines.push(clampLine(paint(theme, "muted", `Step: ${stepText}`), safeWidth));
  }

  if (envelope.gate !== null) {
    const gate = envelope.gate;
    if (gate.blocked) {
      lines.push(
        clampLine(paint(theme, "warning", `Gate blocked: ${gate.reason || "Abort only"} (/spec-kit-cockpit)`), safeWidth),
      );
    } else {
      const opts = gate.options.length > 0 ? gate.options.join(" | ") : "(none)";
      lines.push(clampLine(paint(theme, "warning", `Gate: Options: ${opts} (/spec-kit-cockpit)`), safeWidth));
      if (isWide && gate.message) {
        lines.push(clampLine(paint(theme, "muted", `  ${gate.message}`), safeWidth));
      }
    }
  }

  if (envelope.feature_files.entries.length > 0) {
    const reviewLine = formatInlineReviewLine(envelope.feature_files.entries, options.cwd ?? process.cwd(), {
      maxWidth: safeWidth,
      mode: options.hyperlinks ? "osc8" : "plain",
      maxFiles: isWide ? 4 : 3,
      truncated: envelope.feature_files.truncated,
      label: envelope.gate !== null ? "Review:" : "Files:",
      labelColor: envelope.gate !== null ? "accent" : "muted",
      theme,
    });
    if (reviewLine) lines.push(reviewLine);
  }

  if (envelope.conditions.length > 0) {
    lines.push(clampLine(formatConditionsSummary(envelope, theme), safeWidth));
  }

  return lines;
}

/** Stable signature for dirty-checking widget updates across polls. */
export function widgetSignature(envelope: ReadEnvelope, viewMode: WidgetViewMode = "file"): string {
  if (shouldClearWidget(envelope)) return "cleared";
  return JSON.stringify({
    viewMode,
    pointer: envelope.pointer,
    run: envelope.run,
    step: envelope.step,
    gate: envelope.gate,
    projection: envelope.projection,
    feature_files: envelope.feature_files,
    conditions: envelope.conditions,
  });
}

/**
 * Create a Pi 1.3.x width-aware TUI ``Component`` factory for
 * ``ctx.ui.setWidget("workflow-cockpit-status", factory, ...)``.
 */
export function createStatusWidgetFactory(
  getEnvelope: () => ReadEnvelope | null,
  getOptions?: () => RenderWidgetOptions,
): WidgetComponentFactory {
  return (_tui: TUI, theme: Theme): Component & { dispose?(): void } => {
    let cachedEnvelope: ReadEnvelope | null = null;
    let cachedKey = "";
    let cachedLines: string[] = [];

    return {
      render(width: number): string[] {
        const current = getEnvelope();
        if (current === null) {
          cachedEnvelope = null;
          cachedKey = "";
          cachedLines = [];
          return cachedLines;
        }
        const opts = getOptions?.() ?? {};
        const key = `${width}\0${opts.viewMode ?? ""}\0${opts.cwd ?? ""}\0${opts.hyperlinks ? "1" : "0"}`;
        if (current === cachedEnvelope && key === cachedKey) {
          return cachedLines;
        }
        cachedEnvelope = current;
        cachedKey = key;
        cachedLines = renderWidgetLines(current, width, theme, opts);
        return cachedLines;
      },
      invalidate(): void {
        cachedKey = "";
        cachedLines = [];
      },
      dispose(): void {
        cachedEnvelope = null;
        cachedKey = "";
        cachedLines = [];
      },
    };
  };
}
