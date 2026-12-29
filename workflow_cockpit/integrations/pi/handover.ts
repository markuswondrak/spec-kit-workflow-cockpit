/**
 * Run handover flows for PR #40:
 * - Adopt a paused run (ADR-0010): confirmed ``cockpit_adopt`` agent tool AND
 *   direct ``/spec-kit-cockpit adopt [run_id]`` action.
 * - Resume a failed run (ADR-0014): STRICTLY user-only via
 *   ``/spec-kit-cockpit resume [run_id]`` (NEVER exposed as an agent tool).
 *
 * Pre-validates persisted state and ownership claims before spawning any host
 * or presenting a dialog, never signals any PID (stale claims recover via host
 * ``op: "adopt"``), and performs zero writes when cancelled.
 */

import type {
  AgentToolResult,
  ExtensionContext,
  ExtensionToolContext,
  ToolAnnotations,
  ToolDefinition,
} from "@earendil-works/pi-coding-agent";
import {
  hasDialogUI,
  requireCapability,
  safeConfirm,
  safeNotify,
  type SafeNotifyResult,
} from "./capabilities.ts";
import { formatStepDisplay, type ReadEnvelope } from "./envelope.ts";
import {
  VIEW_OWNER,
  type CockpitHostClient,
  type HostRunSummary,
  type HostStatusResult,
} from "./host_client.ts";
import { hostRunStatus } from "./host_protocol.ts";
import type { CockpitStatusController } from "./poller.ts";
import { readFileView, type CommandRunner } from "./reader.ts";
import {
  capabilityMissingRefusal,
  foreignOwnerRefusal,
  formatLifecycleErrorText,
  resumeUnavailableRefusal,
  runMissingRefusal,
  runNotFailedRefusal,
  runNotPausedRefusal,
  uiRequiredRefusal,
  type LifecycleError,
} from "./refusals.ts";
import {
  createAdoptToolRenderers,
  type CockpitToolDetails,
} from "./renderers.ts";
import {
  AdoptOutputSchema,
  AdoptParamsSchema,
  type AdoptOutput,
  type AdoptParams,
} from "./schemas.ts";
import type { SessionLifecycleState } from "./session.ts";

type StructuredJson = NonNullable<AgentToolResult["structuredContent"]>;

const ADOPT_ANNOTATIONS: ToolAnnotations = {
  readOnlyHint: false,
  idempotentHint: false,
  openWorldHint: false,
};

export type HandoverBaseConfig = {
  session: SessionLifecycleState;
  hostClient: CockpitHostClient;
  executable?: string;
  runner?: CommandRunner;
  timeoutMs?: number;
  installTimeoutMs?: number;
  maxBufferBytes?: number;
};

export type AdoptToolConfig = HandoverBaseConfig & {
  onRefresh?: (cwd: string, ctx: ExtensionToolContext) => Promise<void> | void;
};

export type HandoverCommandReport = {
  message: string;
  level: "info" | "warning" | "error";
  delivery: SafeNotifyResult;
};

export type HandoverMenuConfig = HandoverBaseConfig & {
  controller: CockpitStatusController;
  onCommandReport?: (report: HandoverCommandReport) => void;
};

type AdoptCandidate = {
  runId: string;
  workflow: string;
  stepText: string;
  gateSummary: string | null;
  staleClaim: boolean;
  alreadyHostOwned: boolean;
};

type ResumeCandidate = {
  runId: string;
  workflow: string;
  failingStep: string;
  staleClaim: boolean;
  alreadyHostOwned: boolean;
};

function readViewOptions(config: HandoverBaseConfig, signal?: AbortSignal) {
  return {
    session: config.session,
    executable: config.executable,
    runner: config.runner,
    timeoutMs: config.timeoutMs,
    installTimeoutMs: config.installTimeoutMs,
    maxBufferBytes: config.maxBufferBytes,
    signal,
  };
}

function requireConfirmUI(ctx: ExtensionContext, actionName: string): LifecycleError | null {
  if (!hasDialogUI(ctx)) return uiRequiredRefusal(actionName);
  if (!requireCapability(ctx, "confirm").ok) return capabilityMissingRefusal("confirm");
  return null;
}

function adoptToolResult(
  payload: AdoptOutput,
  text: string,
): AgentToolResult<CockpitToolDetails> {
  return {
    content: [{ type: "text", text }],
    details: { view: VIEW_OWNER, ok: true, tool: "cockpit_adopt", summary: text },
    structuredContent: payload as unknown as StructuredJson,
  };
}

function refusalResult(error: LifecycleError): AgentToolResult<CockpitToolDetails> {
  return {
    isError: true,
    content: [{ type: "text", text: formatLifecycleErrorText(error) }],
    details: { view: VIEW_OWNER, ok: false, tool: "cockpit_adopt", error },
    structuredContent: {
      view: VIEW_OWNER,
      ok: false,
      cancelled: false,
      error: { code: error.code, message: error.message, action: error.action, details: error.details },
    } as unknown as StructuredJson,
  };
}

function reportCommand(
  ctx: ExtensionContext,
  message: string,
  level: "info" | "warning" | "error",
  opts: HandoverMenuConfig,
): void {
  const delivery = safeNotify(ctx, message, level);
  opts.onCommandReport?.({ message, level, delivery });
}

function reportCommandRefusal(
  ctx: ExtensionContext,
  error: LifecycleError,
  opts: HandoverMenuConfig,
): void {
  reportCommand(
    ctx,
    formatLifecycleErrorText(error),
    error.code === "protocol_mismatch" ? "warning" : "error",
    opts,
  );
}

async function readHandoverContext(
  cwd: string,
  config: HandoverBaseConfig,
  signal?: AbortSignal,
): Promise<{
  envelope: ReadEnvelope | null;
  hasLiveHost: boolean;
  hostStatus: HostStatusResult | null;
}> {
  const [read, connected] = await Promise.all([
    readFileView(cwd, readViewOptions(config, signal)),
    config.hostClient.connected ? Promise.resolve(true) : config.hostClient.probeAndConnect(cwd),
  ]);
  let hostStatus: HostStatusResult | null = null;
  if (connected) {
    const res = await config.hostClient.status(cwd);
    if (res.ok) hostStatus = res.value;
  }
  return { envelope: read.ok ? read.envelope : null, hasLiveHost: connected, hostStatus };
}

type ResolvedHandoverRun = {
  runId: string;
  status: string | null;
  workflow: string;
  staleClaim: boolean;
  alreadyHostOwned: boolean;
};

function resolveHandoverRun(
  explicitRunId: string | undefined,
  state: Awaited<ReturnType<typeof readHandoverContext>>,
): { ok: true; run: ResolvedHandoverRun } | { ok: false; error: LifecycleError } {
  const envRun = state.envelope?.run ?? null;
  const hostRun = state.hostStatus?.run ?? null;
  const runId = explicitRunId ?? envRun?.run_id ?? state.envelope?.pointer.run_id ?? hostRun?.run_id ?? null;
  if (!runId) return { ok: false, error: runMissingRefusal(explicitRunId) };

  const matchesEnv = envRun !== null && envRun.run_id === runId;
  const matchesHost = hostRun !== null && hostRun.run_id === runId;
  if (!matchesEnv && !matchesHost) return { ok: false, error: runMissingRefusal(runId) };

  const alreadyHostOwned = matchesHost && state.hostStatus?.claim === "owned";
  if (state.hasLiveHost && state.hostStatus?.claim === "live_foreign") {
    return { ok: false, error: foreignOwnerRefusal(runId) };
  }
  if (!alreadyHostOwned && matchesEnv && envRun.owner === "live_foreign") {
    return { ok: false, error: foreignOwnerRefusal(runId) };
  }

  return {
    ok: true,
    run: {
      runId,
      status: matchesEnv ? envRun.status : hostRun ? hostRunStatus(hostRun) : null,
      workflow:
        (matchesEnv ? envRun.workflow_id : null) ?? hostRun?.workflow_id ?? hostRun?.workflow_name ?? "unknown",
      staleClaim: matchesEnv && envRun.owner === "stale",
      alreadyHostOwned,
    },
  };
}

function validateAdoptCandidate(
  explicitRunId: string | undefined,
  state: Awaited<ReturnType<typeof readHandoverContext>>,
): { ok: true; candidate: AdoptCandidate } | { ok: false; error: LifecycleError } {
  const resolved = resolveHandoverRun(explicitRunId, state);
  if (!resolved.ok) return resolved;
  const { run } = resolved;
  if (run.status !== "paused") return { ok: false, error: runNotPausedRefusal(run.runId, run.status) };

  const stepText = state.envelope?.step
    ? formatStepDisplay(state.envelope.step)
    : state.hostStatus?.run?.current_step_id ?? "unknown";
  const gate = state.envelope?.gate;
  const gateSummary = gate
    ? `${gate.id ?? gate.runtime_step_id ?? "gate"}${gate.options.length > 0 ? ` (${gate.options.join(" | ")})` : ""}`
    : null;
  return {
    ok: true,
    candidate: {
      runId: run.runId,
      workflow: run.workflow,
      stepText,
      gateSummary,
      staleClaim: run.staleClaim,
      alreadyHostOwned: run.alreadyHostOwned,
    },
  };
}

function formatAdoptConfirm(candidate: AdoptCandidate): string {
  const lines = [`Run: ${candidate.runId}`, `Workflow: ${candidate.workflow}`, `Step: ${candidate.stepText}`];
  if (candidate.gateSummary) lines.push(`Gate: ${candidate.gateSummary}`);
  if (candidate.staleClaim) {
    lines.push("Claim: stale dead-PID claim will be recovered without signalling any process.");
  }
  return lines.join("\n");
}

function validateResumeCandidate(
  explicitRunId: string | undefined,
  state: Awaited<ReturnType<typeof readHandoverContext>>,
): { ok: true; candidate: ResumeCandidate } | { ok: false; error: LifecycleError } {
  const resolved = resolveHandoverRun(explicitRunId, state);
  if (!resolved.ok) return resolved;
  const { run } = resolved;
  if (run.status !== "failed") return { ok: false, error: runNotFailedRefusal(run.runId, run.status) };

  const failingStep =
    state.hostStatus?.resume?.step_label ||
    (state.envelope?.step ? formatStepDisplay(state.envelope.step) : null) ||
    state.hostStatus?.run?.current_step_id ||
    "recorded failing step";
  return {
    ok: true,
    candidate: {
      runId: run.runId,
      workflow: run.workflow,
      failingStep,
      staleClaim: run.staleClaim,
      alreadyHostOwned: run.alreadyHostOwned,
    },
  };
}

function formatResumeConfirm(candidate: ResumeCandidate): string {
  const lines = [
    `Run: ${candidate.runId}`,
    `Workflow: ${candidate.workflow}`,
    `Failing step: ${candidate.failingStep}`,
    "Warning: restarting the failed step discards failure evidence for this step.",
  ];
  if (candidate.staleClaim) {
    lines.push("Claim: stale dead-PID claim will be recovered without signalling any process.");
  }
  return lines.join("\n");
}

async function performAdopt(
  cwd: string,
  runId: string,
  config: HandoverBaseConfig,
): Promise<{ ok: true; run: HostRunSummary | null } | { ok: false; error: LifecycleError }> {
  const ensured = await config.hostClient.ensureConnected(cwd);
  if (!ensured.ok) return ensured;
  const adopted = await config.hostClient.adopt(cwd, runId);
  if (!adopted.ok) return adopted;
  return { ok: true, run: adopted.value.run };
}

/** Confirmed ``cockpit_adopt`` agent tool (ADR-0010, paused runs only). */
export function createCockpitAdoptTool(
  config: AdoptToolConfig,
): ToolDefinition<typeof AdoptParamsSchema, CockpitToolDetails> {
  const name = "cockpit_adopt";
  return {
    name,
    label: "Cockpit Adopt",
    description:
      "Adopt an unclaimed or stale-claimed paused Spec Kit run into the Workflow Cockpit headless host after explicit one-keypress user confirmation (owner view, UI mode only). For failed runs, the user must run /spec-kit-cockpit resume directly.",
    promptSnippet: "Adopt a paused Spec Kit run into the Cockpit host (requires user confirmation)",
    parameters: AdoptParamsSchema,
    outputSchema: AdoptOutputSchema,
    annotations: ADOPT_ANNOTATIONS,
    async execute(_toolCallId, params: AdoptParams, signal, _onUpdate, ctx) {
      config.session.ensureBound();
      const uiErr = requireConfirmUI(ctx, name);
      if (uiErr) return refusalResult(uiErr);

      const cwd = ctx.cwd || process.cwd();
      const state = await readHandoverContext(cwd, config, signal);
      const validated = validateAdoptCandidate(params.run_id, state);
      if (!validated.ok) return refusalResult(validated.error);

      const confirm = await safeConfirm(ctx, "Adopt paused run", formatAdoptConfirm(validated.candidate), { signal });
      if (!confirm.ok) {
        return refusalResult({
          code: confirm.reason === "capability_missing" ? "capability_missing" : "ui_required",
          message: confirm.error,
          action: "Confirm adoption in an interactive Pi session.",
          details: null,
        });
      }
      if (!confirm.value) {
        return adoptToolResult(
          { view: VIEW_OWNER, ok: false, cancelled: true, run_id: params.run_id, run: null },
          `[owner view] Adoption of run '${params.run_id}' cancelled by user.`,
        );
      }

      const adopted = await performAdopt(cwd, params.run_id, config);
      if (!adopted.ok) return refusalResult(adopted.error);
      await config.onRefresh?.(cwd, ctx);

      return adoptToolResult(
        { view: VIEW_OWNER, ok: true, cancelled: false, run_id: params.run_id, run: adopted.run },
        `[owner view] Adopted paused run '${params.run_id}'.`,
      );
    },
    ...createAdoptToolRenderers(),
  };
}

async function refreshWidget(cwd: string, ctx: ExtensionContext, opts: HandoverMenuConfig): Promise<void> {
  const [read, statusRes] = await Promise.all([
    readFileView(cwd, readViewOptions(opts)),
    opts.hostClient.connected ? opts.hostClient.status(cwd) : Promise.resolve(null),
  ]);
  if (opts.hostClient.connected) {
    const ownsRun =
      statusRes !== null &&
      statusRes.ok &&
      statusRes.value.run !== null &&
      statusRes.value.claim !== "live_foreign";
    opts.controller.setHostConnected(true, ctx, {
      ownsRun,
      ownedRunId: ownsRun && statusRes?.ok ? statusRes.value.run!.run_id : null,
    });
  }
  if (read.ok) opts.controller.applyEnvelope(read.envelope, ctx);
}

/** Direct ``/spec-kit-cockpit adopt [run_id]`` action outside the LLM loop. */
export async function runAdoptFlow(
  ctx: ExtensionContext,
  opts: HandoverMenuConfig,
  explicitRunId?: string,
): Promise<void> {
  const uiErr = requireConfirmUI(ctx, "/spec-kit-cockpit adopt");
  if (uiErr) return void reportCommandRefusal(ctx, uiErr, opts);

  const cwd = ctx.cwd || process.cwd();
  const state = await readHandoverContext(cwd, opts);
  const validated = validateAdoptCandidate(explicitRunId, state);
  if (!validated.ok) return void reportCommandRefusal(ctx, validated.error, opts);

  const confirmed = await safeConfirm(ctx, "Adopt paused run", formatAdoptConfirm(validated.candidate));
  if (!confirmed.ok) return void reportCommand(ctx, confirmed.error, "error", opts);
  if (!confirmed.value) {
    return void reportCommand(ctx, `Adoption of run '${validated.candidate.runId}' cancelled.`, "info", opts);
  }

  const adopted = await performAdopt(cwd, validated.candidate.runId, opts);
  if (!adopted.ok) return void reportCommandRefusal(ctx, adopted.error, opts);
  await refreshWidget(cwd, ctx, opts);
  reportCommand(
    ctx,
    `[owner view] Adopted paused run '${validated.candidate.runId}'. Run /spec-kit-cockpit decide or /spec-kit-cockpit abort to continue.`,
    "info",
    opts,
  );
}

/** Direct USER-ONLY ``/spec-kit-cockpit resume [run_id]`` action (ADR-0014). */
export async function runResumeFlow(
  ctx: ExtensionContext,
  opts: HandoverMenuConfig,
  explicitRunId?: string,
): Promise<void> {
  const uiErr = requireConfirmUI(ctx, "/spec-kit-cockpit resume");
  if (uiErr) return void reportCommandRefusal(ctx, uiErr, opts);

  const cwd = ctx.cwd || process.cwd();
  const state = await readHandoverContext(cwd, opts);
  const validated = validateResumeCandidate(explicitRunId, state);
  if (!validated.ok) return void reportCommandRefusal(ctx, validated.error, opts);

  const confirmed = await safeConfirm(ctx, "Resume failed run", formatResumeConfirm(validated.candidate));
  if (!confirmed.ok) return void reportCommand(ctx, confirmed.error, "error", opts);
  if (!confirmed.value) {
    return void reportCommand(ctx, `Resume of failed run '${validated.candidate.runId}' cancelled.`, "info", opts);
  }

  const ensured = await opts.hostClient.ensureConnected(cwd);
  if (!ensured.ok) return void reportCommandRefusal(ctx, ensured.error, opts);

  let statusRes = await opts.hostClient.status(cwd);
  if (!statusRes.ok) return void reportCommandRefusal(ctx, statusRes.error, opts);

  const ownsRun =
    statusRes.value.run?.run_id === validated.candidate.runId && statusRes.value.claim === "owned";
  if (!ownsRun) {
    const adopted = await opts.hostClient.adopt(cwd, validated.candidate.runId);
    if (!adopted.ok) return void reportCommandRefusal(ctx, adopted.error, opts);
    statusRes = await opts.hostClient.status(cwd);
    if (!statusRes.ok) return void reportCommandRefusal(ctx, statusRes.error, opts);
  }

  const affordance = statusRes.value.resume;
  if (!affordance || !affordance.available || !affordance.token) {
    return void reportCommandRefusal(
      ctx,
      resumeUnavailableRefusal(validated.candidate.runId, affordance?.reason),
      opts,
    );
  }

  const resumed = await opts.hostClient.resume(cwd, affordance.token);
  if (!resumed.ok) return void reportCommandRefusal(ctx, resumed.error, opts);
  await refreshWidget(cwd, ctx, opts);
  reportCommand(
    ctx,
    `[owner view] Resumed failed run '${validated.candidate.runId}' from step '${affordance.step_label || validated.candidate.failingStep}'.`,
    "info",
    opts,
  );
}
