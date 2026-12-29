/**
 * Workflow Cockpit Pi extension entry point (read surface, status widget,
 * gate notifications, headless host client, confirmed lifecycle tools, direct
 * ``/spec-kit-cockpit`` actions + ``alt+c`` shortcut, and agent gate wakes).
 *
 * Loaded directly by Pi via jiti with no build step and no sibling
 * ``node_modules``. Never spawns ``specify``, never signals a PID, and never
 * captures stale ``ctx`` across sessions.
 */

import path from "node:path";
import type {
  ExtensionAPI,
  ExtensionContext,
  ExtensionFactory,
} from "@earendil-works/pi-coding-agent";
import { hasDialogUI, safeNotify } from "./capabilities.ts";
import {
  COMMAND_NAME,
  SHORTCUT_KEY,
  handleCockpitCommand,
  type CommandExecutionReport,
} from "./cockpit_menu.ts";
import type { ReadEnvelope } from "./envelope.ts";
import { createCockpitAdoptTool } from "./handover.ts";
import {
  createCockpitHostClient,
  type CockpitHostClient,
  type HostEvent,
  type HostGatePayload,
} from "./host_client.ts";
import { createLifecycleTools } from "./lifecycle_tools.ts";
import { enrichFeatureFileEntries } from "./links.ts";
import {
  createCockpitStatusController,
  type CockpitStatusController,
} from "./poller.ts";
import { readFileView, type CommandRunner } from "./reader.ts";
import { formatAgentGateWake } from "./renderers.ts";
import { createSessionLifecycleState } from "./session.ts";
import {
  createCockpitFeatureFilesTool,
  createCockpitGateTool,
  createCockpitReadFeatureFileTool,
  createCockpitStatusTool,
} from "./tools.ts";
import { WIDGET_KEY } from "./widget.ts";

export { COMMAND_NAME, SHORTCUT_KEY, WIDGET_KEY };
export type { CommandExecutionReport };

const MAX_WOKEN_GATES = 256;

export type CockpitExtensionOptions = {
  executable?: string;
  runner?: CommandRunner;
  timeoutMs?: number;
  installTimeoutMs?: number;
  maxBufferBytes?: number;
  pollIntervalMs?: number;
  disableAutoPoll?: boolean;
  /** Optional observer invoked after ``/spec-kit-cockpit`` reports (used by tests). */
  onCommandReport?: (report: CommandExecutionReport) => void;
  /** Optional observer exposing the status controller seam (used by tests). */
  onControllerCreated?: (controller: CockpitStatusController) => void;
  /** Optional observer exposing the host client (used by tests). */
  onHostClientCreated?: (client: CockpitHostClient) => void;
};

function wakeKey(runId: string, gate: HostGatePayload): string | null {
  if (!gate.token) return null;
  const stepId = gate.runtime_step_id ?? gate.id ?? "";
  return `${runId}\u0000${stepId}\u0000${gate.token}`;
}

export function createWorkflowCockpitExtension(
  options: CockpitExtensionOptions = {},
): ExtensionFactory {
  return (pi: ExtensionAPI) => {
    const session = createSessionLifecycleState();
    const wokenGates = new Set<string>();
    let activeCwd: string | null = null;
    let activeSessionCtx: ExtensionContext | null = null;
    let sessionGeneration = 0;

    const recordWoken = (key: string): void => {
      if (wokenGates.size >= MAX_WOKEN_GATES) {
        const oldest = wokenGates.values().next().value;
        if (oldest !== undefined) wokenGates.delete(oldest);
      }
      wokenGates.add(key);
    };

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

    const resolveHostOwnership = async (
      cwd: string,
    ): Promise<{ ownsRun: boolean; ownedRunId: string | null }> => {
      if (!hostClient.connected) return { ownsRun: false, ownedRunId: null };
      const statusRes = await hostClient.status(cwd);
      const ownsRun =
        statusRes.ok && statusRes.value.run !== null && statusRes.value.claim !== "live_foreign";
      return { ownsRun, ownedRunId: ownsRun ? statusRes.value.run!.run_id : null };
    };

    const refreshFromHostEvent = async (
      cwd: string,
      expectedGen: number,
    ): Promise<ReadEnvelope | null> => {
      const [read, ownership] = await Promise.all([
        readFileView(cwd, {
          session,
          executable: options.executable,
          runner: options.runner,
          timeoutMs: options.timeoutMs,
          installTimeoutMs: options.installTimeoutMs,
          maxBufferBytes: options.maxBufferBytes,
        }),
        resolveHostOwnership(cwd),
      ]);
      if (sessionGeneration !== expectedGen || activeSessionCtx === null) {
        return read.ok ? read.envelope : null;
      }
      if (hostClient.connected) {
        controller.setHostConnected(true, activeSessionCtx, ownership);
      }
      if (read.ok) {
        controller.applyEnvelope(read.envelope, activeSessionCtx);
        return read.envelope;
      }
      return null;
    };

    const wakeAgentForGate = async (
      runId: string,
      gate: HostGatePayload,
      cwd: string | null,
      expectedGen: number,
      refreshPromise: Promise<ReadEnvelope | null>,
    ): Promise<void> => {
      const envelope = (await refreshPromise) ?? controller.currentEnvelope;
      if (sessionGeneration !== expectedGen) return;
      const entries = envelope?.run?.run_id === runId ? envelope.feature_files.entries : [];
      const reviewFiles = entries.length > 0 ? enrichFeatureFileEntries(entries, cwd ?? process.cwd()) : [];
      try {
        pi.sendMessage(
          {
            customType: "workflow-cockpit-gate",
            content: formatAgentGateWake(runId, gate, reviewFiles),
            display: true,
            details: {
              view: "owner",
              run_id: runId,
              gate_id: gate.id,
              runtime_step_id: gate.runtime_step_id,
              token: gate.token,
              options: gate.options,
            },
          },
          { triggerTurn: true, deliverAs: "followUp" },
        );
      } catch {
        // Session runtime may be reloading or inactive; never crash on stale sendMessage.
      }
    };

    const handleHostEvent = (event: HostEvent): void => {
      const cwd =
        activeCwd ??
        (hostClient.connectedSocketPath ? path.dirname(hostClient.connectedSocketPath) : null);
      const gen = sessionGeneration;
      const refreshPromise = cwd ? refreshFromHostEvent(cwd, gen) : Promise.resolve(null);
      if (event.event === "gate_open" && event.data.gate) {
        const gate = event.data.gate;
        if (!gate.selectable || gate.blocked || gate.options.length === 0 || !gate.token) {
          return;
        }
        const key = wakeKey(event.data.run_id, gate);
        if (key === null || wokenGates.has(key)) return;
        recordWoken(key);
        void wakeAgentForGate(event.data.run_id, gate, cwd, gen, refreshPromise);
      }
    };

    const hostClient = createCockpitHostClient({
      session,
      executable: options.executable,
      runner: options.runner,
      installTimeoutMs: options.installTimeoutMs,
      maxBufferBytes: options.maxBufferBytes,
      onEvent: handleHostEvent,
      onConnectionChange: (connected) => {
        controller.setHostConnected(connected, activeSessionCtx ?? undefined);
      },
      onProtocolMismatch: (err) => {
        if (activeSessionCtx) {
          safeNotify(activeSessionCtx, err.message, "warning");
        }
      },
    });
    options.onHostClientCreated?.(hostClient);

    pi.on("session_start", (_event, ctx) => {
      sessionGeneration += 1;
      const gen = sessionGeneration;
      wokenGates.clear();
      session.start();
      controller.bindSession(ctx);

      let uiAvailable = false;
      let cwd: string | null = null;
      try {
        uiAvailable = hasDialogUI(ctx);
        cwd = ctx.cwd || process.cwd();
      } catch {
        uiAvailable = false;
      }

      if (!uiAvailable || !cwd) {
        activeCwd = null;
        activeSessionCtx = null;
        return;
      }

      activeCwd = cwd;
      activeSessionCtx = ctx;
      // Silently reattach to an already-live headless host without spawning one.
      void hostClient.probeAndConnect(cwd).then((connected) => {
        if (connected && sessionGeneration === gen) {
          void refreshFromHostEvent(cwd, gen);
        }
      });
    });

    pi.on("session_shutdown", (_event, ctx) => {
      sessionGeneration += 1;
      activeCwd = null;
      activeSessionCtx = null;
      wokenGates.clear();
      // Close ONLY the client socket; never stop or abort the detached host!
      hostClient.disconnect();
      controller.shutdown(ctx);
      session.release();
    });

    const readToolConfig = {
      session,
      executable: options.executable,
      runner: options.runner,
      timeoutMs: options.timeoutMs,
      installTimeoutMs: options.installTimeoutMs,
      maxBufferBytes: options.maxBufferBytes,
      hostClient,
      onEnvelopeRead: (
        envelope: Parameters<typeof controller.applyEnvelope>[0],
        ctx: Parameters<typeof controller.applyEnvelope>[1],
        ownership?: { ownsRun: boolean; ownedRunId: string | null },
      ) => {
        if (ownership !== undefined && hostClient.connected) {
          controller.setHostConnected(true, ctx, ownership);
        }
        controller.applyEnvelope(envelope, ctx);
      },
    };

    pi.registerTool(createCockpitStatusTool(readToolConfig));
    pi.registerTool(createCockpitGateTool(readToolConfig));
    pi.registerTool(createCockpitFeatureFilesTool(readToolConfig));
    pi.registerTool(createCockpitReadFeatureFileTool(readToolConfig));

    const lifecycleConfig = {
      session,
      hostClient,
      executable: options.executable,
      runner: options.runner,
      timeoutMs: options.timeoutMs,
      installTimeoutMs: options.installTimeoutMs,
      maxBufferBytes: options.maxBufferBytes,
      onRefresh: async (cwd: string, ctx: ExtensionContext) => {
        const [read, ownership] = await Promise.all([
          readFileView(cwd, {
            session,
            executable: options.executable,
            runner: options.runner,
            timeoutMs: options.timeoutMs,
            installTimeoutMs: options.installTimeoutMs,
            maxBufferBytes: options.maxBufferBytes,
          }),
          resolveHostOwnership(cwd),
        ]);
        if (hostClient.connected) {
          controller.setHostConnected(true, ctx, ownership);
        }
        if (read.ok) {
          controller.applyEnvelope(read.envelope, ctx);
        }
      },
    };
    for (const tool of createLifecycleTools(lifecycleConfig)) {
      pi.registerTool(tool);
    }
    // 8th and final tool (ADR-0010). Resume is strictly user-only via /spec-kit-cockpit resume!
    pi.registerTool(createCockpitAdoptTool(lifecycleConfig));

    const menuOptions = {
      session,
      controller,
      hostClient,
      executable: options.executable,
      runner: options.runner,
      timeoutMs: options.timeoutMs,
      installTimeoutMs: options.installTimeoutMs,
      maxBufferBytes: options.maxBufferBytes,
      onCommandReport: options.onCommandReport,
    };

    pi.registerCommand(COMMAND_NAME, {
      description:
        "Workflow Cockpit status, process graph, and direct start/decide/abort/adopt/resume actions",
      handler: async (args, ctx) => {
        await handleCockpitCommand(args, ctx, menuOptions);
      },
    });

    if (typeof pi.registerShortcut === "function") {
      pi.registerShortcut(SHORTCUT_KEY, {
        description: "Open Workflow Cockpit direct actions (/spec-kit-cockpit)",
        handler: async (ctx) => {
          if (!hasDialogUI(ctx)) return;
          await handleCockpitCommand("", ctx, menuOptions);
        },
      });
    }
  };
}

export default createWorkflowCockpitExtension();
