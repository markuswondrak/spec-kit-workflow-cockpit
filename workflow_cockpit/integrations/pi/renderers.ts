/**
 * Compact text formatters and Pi TUI renderers for the read tools and
 * ``/spec-kit-cockpit`` command.
 */

import type {
  AgentToolResult,
  Theme,
  ToolDefinition,
  ToolRenderResultOptions,
} from "@earendil-works/pi-coding-agent";
import { Text } from "@earendil-works/pi-tui";
import type { TSchema } from "typebox";
import {
  formatStepDisplay,
  type Condition,
  type ReadEnvelope,
} from "./envelope.ts";
import {
  enrichFeatureFileEntries,
  formatFileLink,
  formatReviewFilesSection,
  type FeatureFileLink,
  type LinkRenderMode,
} from "./links.ts";
import type { CockpitError } from "./reader.ts";
import { formatProcessGraphLines } from "./widget.ts";
import type {
  EmptyParams,
  EmptyParamsSchema,
  FeatureFilesOutput,
  GateOutput,
  ReadFeatureFileOutput,
  ReadFeatureFileParams,
  ReadFeatureFileParamsSchema,
  StatusOutput,
} from "./schemas.ts";

export type CockpitToolRenderContext<TParams extends TSchema = TSchema> = Parameters<
  NonNullable<ToolDefinition<TParams, CockpitToolDetails>["renderCall"]>
>[2];

export type CockpitToolDetails =
  | { view: "file"; ok: true; tool: string; summary: string; tuiText?: string }
  | { view: "file"; ok: false; tool: string; error: CockpitError };

export type CommandSummaryOptions = {
  cwd?: string;
  linkMode?: LinkRenderMode;
};

const COMPACT_PREVIEW_LINES = 8;

function formatConditionsLines(conditions: readonly Condition[]): string[] {
  if (conditions.length === 0) return [];
  return [
    `Conditions (${conditions.length}):`,
    ...conditions.map((c) => {
      const detail = c.detail ? ` — ${c.detail}` : "";
      return `  - [${c.kind}] ${c.source}${detail}`;
    }),
  ];
}

export function formatErrorText(error: CockpitError): string {
  const parts = [`[file view] Cockpit error (${error.code}): ${error.message}`];
  if (error.exit_code !== null) {
    parts.push(`Exit code: ${error.exit_code}`);
  }
  return parts.join("\n");
}

export function formatStatusText(output: StatusOutput): string {
  const lines: string[] = ["[file view] Workflow Cockpit status"];
  if (output.run === null) {
    const pointerNote = output.pointer.detail ? ` (${output.pointer.detail})` : "";
    lines.push(`Run: none (pointer: ${output.pointer.state}${pointerNote})`);
  } else {
    lines.push(
      `Run: ${output.run.run_id} | workflow: ${output.run.workflow_id ?? "unknown"} | status: ${output.run.status ?? "unknown"}`,
    );
    lines.push(
      `Branch: ${output.run.branch ?? "unknown"} | owner: ${output.run.owner ?? "none"}`,
    );
  }
  lines.push(`Step: ${formatStepDisplay(output.step)}`);
  if (output.step?.status) {
    lines.push(`Step status: ${output.step.status}`);
  }
  if (output.projection !== null) {
    const counts = Object.entries(output.projection.status_counts)
      .map(([status, count]) => `${status}=${count}`)
      .join(", ");
    const nextPart = output.projection.next_node_id
      ? ` | next: ${output.projection.next_node_id}`
      : "";
    lines.push(
      `Projection: ${output.projection.total_nodes} nodes${counts ? ` (${counts})` : ""}${nextPart}`,
    );
  }
  lines.push(...formatConditionsLines(output.conditions));
  return lines.join("\n");
}

export function formatGateText(
  output: GateOutput,
  reviewFiles: readonly FeatureFileLink[] = [],
  mode: LinkRenderMode = "markdown",
): string {
  const lines: string[] = ["[file view] Workflow Cockpit gate"];
  if (output.gate === null) {
    lines.push(output.run_id ? `Gate: none open (run: ${output.run_id})` : "Gate: none open");
    lines.push(...formatConditionsLines(output.conditions));
    return lines.join("\n");
  }
  const gate = output.gate;
  const gateId = gate.id ?? gate.runtime_step_id ?? "unknown";
  const scope = gate.scope_path.length > 0 ? `${gate.scope_path.join(" > ")} > ${gateId}` : gateId;
  lines.push(`Gate: ${scope} [${gate.ledger.state}, kind=${gate.kind}, attempts=${gate.ledger.attempts}]`);
  if (gate.message) {
    lines.push(`Message: ${gate.message}`);
  }
  lines.push(
    gate.options.length > 0
      ? `Options: ${gate.options.join(" | ")}`
      : "Options: (none declared)",
  );
  if (gate.on_reject) {
    lines.push(`On reject: ${gate.on_reject}`);
  }
  if (gate.blocked) {
    lines.push(`Blocked (${gate.reason_kind || "blocked"}): ${gate.reason}`);
  }
  if (reviewFiles.length > 0) {
    lines.push(...formatReviewFilesSection(reviewFiles, { mode }));
  }
  lines.push(...formatConditionsLines(output.conditions));
  return lines.join("\n");
}

export function formatFeatureFilesText(
  output: FeatureFilesOutput,
  mode: LinkRenderMode = "markdown",
): string {
  const lines: string[] = [
    `[file view] Feature Files (${output.entries.length}${output.truncated ? ", truncated" : ""})`,
  ];
  if (output.entries.length === 0) {
    lines.push("No Feature Files declared.");
  } else {
    for (const entry of output.entries) {
      const label = entry.display || entry.path;
      const linked = formatFileLink(label, entry.uri, mode);
      const pathPart = entry.display && entry.display !== entry.path ? ` — ${entry.path}` : "";
      const sizePart = entry.size !== null ? ` (${entry.size} B)` : "";
      const truncPart = entry.truncated ? " [preview truncated]" : "";
      lines.push(`- ${linked}${pathPart}${sizePart}${truncPart}`);
    }
  }
  lines.push(...formatConditionsLines(output.conditions));
  return lines.join("\n");
}

export function formatFeatureFileText(
  output: ReadFeatureFileOutput,
  mode: LinkRenderMode = "markdown",
): string {
  const file = output.file;
  const flags: string[] = [];
  if (file.binary) flags.push("binary");
  if (file.truncated) flags.push("truncated");
  if (file.total_bytes !== null) flags.push(`${file.total_bytes} B`);
  const meta = flags.length > 0 ? ` (${flags.join(", ")})` : "";
  const linked = formatFileLink(file.path, file.uri, mode);
  const lines: string[] = [`[file view] Feature File: ${linked}${meta}`];
  if (file.error) {
    lines.push(`Error: ${file.error}`);
  } else if (file.binary) {
    lines.push(file.note || "Binary file; preview omitted.");
  } else {
    if (file.note) lines.push(`Note: ${file.note}`);
    lines.push(file.content);
  }
  lines.push(...formatConditionsLines(output.conditions));
  return lines.join("\n");
}

/**
 * Format the read-only summary displayed by ``/spec-kit-cockpit``.
 */
export function formatCommandSummary(
  envelope: ReadEnvelope,
  options: CommandSummaryOptions = {},
): string {
  const lines: string[] = ["[file view] Workflow Cockpit"];
  if (envelope.run === null) {
    const pointerDetail = envelope.pointer.detail ? ` — ${envelope.pointer.detail}` : "";
    lines.push(`Run: none (pointer: ${envelope.pointer.state}${pointerDetail})`);
  } else {
    lines.push(
      `Run: ${envelope.run.run_id} (${envelope.run.status ?? "unknown"}) | workflow: ${envelope.run.workflow_id ?? "unknown"} | branch: ${envelope.run.branch ?? "unknown"} | owner: ${envelope.run.owner ?? "none"}`,
    );
  }

  lines.push(
    `Step: ${formatStepDisplay(envelope.step)}${envelope.step?.status ? ` [${envelope.step.status}]` : ""}`,
  );

  if (envelope.gate === null) {
    lines.push("Gate: none");
  } else {
    const gate = envelope.gate;
    const gateId = gate.id ?? gate.runtime_step_id ?? "unknown";
    const scope = gate.scope_path.length > 0 ? `${gate.scope_path.join(" > ")} > ${gateId}` : gateId;
    lines.push(`Gate: ${scope} [${gate.ledger.state}]`);
    if (gate.message) {
      lines.push(`  Message: ${gate.message}`);
    }
    lines.push(
      `  Options: ${gate.options.length > 0 ? gate.options.join(" | ") : "(none declared)"}`,
    );
    if (gate.blocked && gate.reason) {
      lines.push(`  Blocked: ${gate.reason}`);
    }
  }

  if (envelope.projection !== null && envelope.projection.nodes.length > 0) {
    lines.push("Process graph:");
    lines.push(
      ...formatProcessGraphLines(envelope.projection, {
        rootWorkflowId: envelope.run?.workflow_id ?? null,
      }),
    );
  }

  if (envelope.feature_files.entries.length > 0) {
    const reviewLinks = enrichFeatureFileEntries(
      envelope.feature_files.entries,
      options.cwd ?? process.cwd(),
    );
    lines.push(
      ...formatReviewFilesSection(reviewLinks, {
        mode: options.linkMode ?? "markdown",
        truncated: envelope.feature_files.truncated,
        heading: envelope.gate !== null ? "Review files:" : "Feature files:",
      }),
    );
  }

  lines.push(...formatConditionsLines(envelope.conditions));
  return lines.join("\n");
}

function reuseText<TParams extends TSchema>(context: CockpitToolRenderContext<TParams>): Text {
  return context.lastComponent instanceof Text ? context.lastComponent : new Text("", 0, 0);
}

function firstTextContent(result: AgentToolResult<CockpitToolDetails>): string {
  return result.content
    .filter((block): block is { type: "text"; text: string } => block.type === "text")
    .map((block) => block.text)
    .join("\n")
    .trim();
}

function renderResultBody<TParams extends TSchema>(
  result: AgentToolResult<CockpitToolDetails>,
  options: ToolRenderResultOptions,
  theme: Theme,
  context: CockpitToolRenderContext<TParams>,
): Text {
  const component = reuseText(context);
  if (options.isPartial) {
    component.setText(theme.fg("muted", "Reading Cockpit file view…"));
    return component;
  }

  const isError = Boolean(result.isError || context.isError || result.details?.ok === false);
  const rawText =
    !isError && result.details?.ok && result.details.tuiText
      ? result.details.tuiText
      : firstTextContent(result);
  if (isError) {
    component.setText(theme.fg("error", rawText || "Cockpit read failed."));
    return component;
  }

  if (!rawText) {
    component.setText(theme.fg("muted", "(no output)"));
    return component;
  }

  const lines = rawText.split("\n");
  const limit = options.expanded ? lines.length : COMPACT_PREVIEW_LINES;
  const visible = lines.slice(0, limit).map((line) => theme.fg("toolOutput", line));
  const remaining = lines.length - limit;
  if (remaining > 0) {
    visible.push(theme.fg("muted", `… (${remaining} more lines)`));
  }
  component.setText(visible.join("\n"));
  return component;
}

export function createSimpleToolRenderers(toolName: string) {
  return {
    renderCall(
      _args: EmptyParams,
      theme: Theme,
      context: CockpitToolRenderContext<typeof EmptyParamsSchema>,
    ): Text {
      const component = reuseText(context);
      component.setText(
        `${theme.fg("toolTitle", theme.bold(toolName))} ${theme.fg("muted", "[file view]")}`,
      );
      return component;
    },
    renderResult(
      result: AgentToolResult<CockpitToolDetails>,
      options: ToolRenderResultOptions,
      theme: Theme,
      context: CockpitToolRenderContext<typeof EmptyParamsSchema>,
    ): Text {
      return renderResultBody(result, options, theme, context);
    },
  };
}

export function createReadFeatureFileRenderers() {
  return {
    renderCall(
      args: ReadFeatureFileParams,
      theme: Theme,
      context: CockpitToolRenderContext<typeof ReadFeatureFileParamsSchema>,
    ): Text {
      const component = reuseText(context);
      const pathDisplay = typeof args?.path === "string" && args.path.length > 0 ? args.path : "(missing path)";
      component.setText(
        `${theme.fg("toolTitle", theme.bold("cockpit_read_feature_file"))} ${theme.fg("accent", pathDisplay)} ${theme.fg("muted", "[file view]")}`,
      );
      return component;
    },
    renderResult(
      result: AgentToolResult<CockpitToolDetails>,
      options: ToolRenderResultOptions,
      theme: Theme,
      context: CockpitToolRenderContext<typeof ReadFeatureFileParamsSchema>,
    ): Text {
      return renderResultBody(result, options, theme, context);
    },
  };
}
