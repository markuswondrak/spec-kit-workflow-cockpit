/**
 * Workflow Cockpit Pi extension entry point (read surface, status widget, and
 * gate notification).
 *
 * Loaded directly by Pi via jiti with no build step and no sibling
 * ``node_modules``. Registers the four read-only tools over
 * ``workflow-cockpit context --json``, the read-only ``/spec-kit-cockpit``
 * slash command, the width-aware ``workflow-cockpit-status`` widget, and
 * deduplicated human-facing gate notifications without ever capturing stale
 * ``ctx`` across sessions.
 */

import type {
  ExtensionAPI,
  ExtensionCommandContext,
  ExtensionFactory,
} from "@earendil-works/pi-coding-agent";
import { isTuiMode, safeNotify, type SafeNotifyResult } from "./capabilities.ts";
import {
  createCockpitStatusController,
  type CockpitStatusController,
} from "./poller.ts";
import { readFileView, type CommandRunner } from "./reader.ts";
import { formatCommandSummary, formatErrorText } from "./renderers.ts";
import { createSessionLifecycleState } from "./session.ts";
import {
  createCockpitFeatureFilesTool,
  createCockpitGateTool,
  createCockpitReadFeatureFileTool,
  createCockpitStatusTool,
} from "./tools.ts";
import { WIDGET_KEY } from "./widget.ts";

export const COMMAND_NAME = "spec-kit-cockpit" as const;
export { WIDGET_KEY };

export type CommandExecutionReport = {
  message: string;
  level: "info" | "warning" | "error";
  delivery: SafeNotifyResult;
};

export type CockpitExtensionOptions = {
  executable?: string;
  runner?: CommandRunner;
  timeoutMs?: number;
  installTimeoutMs?: number;
  maxBufferBytes?: number;
  pollIntervalMs?: number;
  disableAutoPoll?: boolean;
  /** Optional observer invoked after ``/spec-kit-cockpit`` renders (used by tests). */
  onCommandReport?: (report: CommandExecutionReport) => void;
  /** Optional observer exposing the status controller seam (used by tests / host wiring). */
  onControllerCreated?: (controller: CockpitStatusController) => void;
};

async function runCockpitCommand(
  args: string,
  ctx: ExtensionCommandContext,
  session: ReturnType<typeof createSessionLifecycleState>,
  controller: CockpitStatusController,
  options: CockpitExtensionOptions,
): Promise<void> {
  session.ensureBound();
  const trimmed = args.trim();
  if (trimmed.length > 0 && trimmed !== "status") {
    const message =
      `Usage: /${COMMAND_NAME} (read-only status, step, gate, and conditions).`;
    const delivery = safeNotify(ctx, message, "warning");
    options.onCommandReport?.({ message, level: "warning", delivery });
    return;
  }

  const cwd = ctx.cwd || process.cwd();
  const result = await readFileView(cwd, {
    session,
    executable: options.executable,
    runner: options.runner,
    timeoutMs: options.timeoutMs,
    installTimeoutMs: options.installTimeoutMs,
    maxBufferBytes: options.maxBufferBytes,
  });

  if (!result.ok) {
    const level = result.error.code === "schema_mismatch" ? "warning" : "error";
    const message = formatErrorText(result.error);
    const delivery = safeNotify(ctx, message, level);
    options.onCommandReport?.({ message, level, delivery });
    return;
  }

  const message = formatCommandSummary(result.envelope, {
    cwd,
    linkMode: isTuiMode(ctx) ? "osc8" : "markdown",
  });
  const level =
    result.envelope.conditions.length > 0 || result.envelope.gate?.blocked
      ? "warning"
      : "info";
  const delivery = safeNotify(ctx, message, level);
  controller.applyEnvelope(result.envelope, ctx, {
    notifyGate: false,
    markGateSeen: delivery.delivered,
  });
  options.onCommandReport?.({ message, level, delivery });
}

export function createWorkflowCockpitExtension(
  options: CockpitExtensionOptions = {},
): ExtensionFactory {
  return (pi: ExtensionAPI) => {
    const session = createSessionLifecycleState();
    const controller = createCockpitStatusController({
      session,
      executable: options.executable,
      runner: options.runner,
      timeoutMs: options.timeoutMs,
      installTimeoutMs: options.installTimeoutMs,
      maxBufferBytes: options.maxBufferBytes,
      pollIntervalMs: options.pollIntervalMs,
      disableAutoPoll: options.disableAutoPoll,
    });
    options.onControllerCreated?.(controller);

    pi.on("session_start", (_event, ctx) => {
      session.start();
      controller.bindSession(ctx);
    });

    pi.on("session_shutdown", (_event, ctx) => {
      controller.shutdown(ctx);
      session.release();
    });

    const toolConfig = {
      session,
      executable: options.executable,
      runner: options.runner,
      timeoutMs: options.timeoutMs,
      installTimeoutMs: options.installTimeoutMs,
      maxBufferBytes: options.maxBufferBytes,
      onEnvelopeRead: (envelope: Parameters<typeof controller.applyEnvelope>[0], ctx: Parameters<typeof controller.applyEnvelope>[1]) => {
        controller.applyEnvelope(envelope, ctx);
      },
    };

    pi.registerTool(createCockpitStatusTool(toolConfig));
    pi.registerTool(createCockpitGateTool(toolConfig));
    pi.registerTool(createCockpitFeatureFilesTool(toolConfig));
    pi.registerTool(createCockpitReadFeatureFileTool(toolConfig));

    pi.registerCommand(COMMAND_NAME, {
      description:
        "Show Workflow Cockpit run status, process graph, open gate, and conditions (read-only file view)",
      handler: async (args, ctx) => {
        await runCockpitCommand(args, ctx, session, controller, options);
      },
    });
  };
}

export default createWorkflowCockpitExtension();
