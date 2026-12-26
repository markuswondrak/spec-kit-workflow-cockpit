/**
 * Workflow Cockpit Pi extension entry point (read surface scaffold).
 *
 * Loaded directly by Pi via jiti with no build step and no sibling
 * ``node_modules``. Registers the four read-only tools over
 * ``workflow-cockpit context --json`` and the read-only ``/spec-kit-cockpit``
 * slash command, binding per session without ever capturing ``ctx``.
 */

import type {
  ExtensionAPI,
  ExtensionCommandContext,
  ExtensionFactory,
} from "@earendil-works/pi-coding-agent";
import { isTuiMode, safeNotify, type SafeNotifyResult } from "./capabilities.ts";
import { readFileView, type CommandRunner } from "./reader.ts";
import { formatCommandSummary, formatErrorText } from "./renderers.ts";
import { createSessionLifecycleState } from "./session.ts";
import {
  createCockpitFeatureFilesTool,
  createCockpitGateTool,
  createCockpitReadFeatureFileTool,
  createCockpitStatusTool,
} from "./tools.ts";

export const COMMAND_NAME = "spec-kit-cockpit" as const;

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
  /** Optional observer invoked after ``/spec-kit-cockpit`` renders (used by tests). */
  onCommandReport?: (report: CommandExecutionReport) => void;
};

async function runCockpitCommand(
  args: string,
  ctx: ExtensionCommandContext,
  session: ReturnType<typeof createSessionLifecycleState>,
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
  options.onCommandReport?.({ message, level, delivery });
}

export function createWorkflowCockpitExtension(
  options: CockpitExtensionOptions = {},
): ExtensionFactory {
  return (pi: ExtensionAPI) => {
    const session = createSessionLifecycleState();

    pi.on("session_start", (_event, _ctx) => {
      session.start();
    });

    pi.on("session_shutdown", (_event, _ctx) => {
      session.release();
    });

    const toolConfig = {
      session,
      executable: options.executable,
      runner: options.runner,
      timeoutMs: options.timeoutMs,
      installTimeoutMs: options.installTimeoutMs,
      maxBufferBytes: options.maxBufferBytes,
    };

    pi.registerTool(createCockpitStatusTool(toolConfig));
    pi.registerTool(createCockpitGateTool(toolConfig));
    pi.registerTool(createCockpitFeatureFilesTool(toolConfig));
    pi.registerTool(createCockpitReadFeatureFileTool(toolConfig));

    pi.registerCommand(COMMAND_NAME, {
      description:
        "Show Workflow Cockpit run status, current step, open gate, and conditions (read-only file view)",
      handler: async (args, ctx) => {
        await runCockpitCommand(args, ctx, session, options);
      },
    });
  };
}

export default createWorkflowCockpitExtension();
