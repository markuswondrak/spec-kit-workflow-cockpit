/**
 * Direct ``/spec-kit-cockpit`` actions and ``alt+c`` shortcut handler outside
 * the LLM loop (status/graph, decide open gate, start workflow, abort run,
 * adopt paused run, and user-only resume failed run).
 */

import type { ExtensionContext } from "@earendil-works/pi-coding-agent";
import {
  hasDialogUI,
  isTuiMode,
  safeConfirm,
  safeInput,
  safeNotify,
  safeSelect,
  type SafeNotifyResult,
} from "./capabilities.ts";
import { runAdoptFlow, runResumeFlow } from "./handover.ts";
import type { CockpitHostClient, HostRunSummary } from "./host_client.ts";
import { hostRunStatus } from "./host_protocol.ts";
import type { CockpitStatusController } from "./poller.ts";
import { readFileView, type CommandRunner } from "./reader.ts";
import {
  foreignOwnerRefusal,
  formatLifecycleErrorText,
  gateNotOpenRefusal,
  runInProgressRefusal,
  uiRequiredRefusal,
  type LifecycleError,
} from "./refusals.ts";
import { formatCommandSummary, formatErrorText } from "./renderers.ts";
import type { SessionLifecycleState } from "./session.ts";

export const COMMAND_NAME = "spec-kit-cockpit" as const;
export const SHORTCUT_KEY = "alt+c" as const;

const TERMINAL_STATUSES = new Set(["completed", "failed", "aborted"]);
const ACTION_DECIDE = "Decide gate";
const ACTION_START = "Start workflow";
const ACTION_ABORT = "Abort run";
const ACTION_ADOPT = "Adopt paused run";
const ACTION_RESUME = "Resume failed run";
const ACTION_STATUS = "View status & full graph";

export type CommandExecutionReport = {
  message: string;
  level: "info" | "warning" | "error";
  delivery: SafeNotifyResult;
};

export type CockpitMenuOptions = {
  session: SessionLifecycleState;
  controller: CockpitStatusController;
  hostClient: CockpitHostClient;
  executable?: string;
  runner?: CommandRunner;
  timeoutMs?: number;
  installTimeoutMs?: number;
  maxBufferBytes?: number;
  onCommandReport?: (report: CommandExecutionReport) => void;
};

function report(
  ctx: ExtensionContext,
  message: string,
  level: "info" | "warning" | "error",
  opts: CockpitMenuOptions,
): SafeNotifyResult {
  const delivery = safeNotify(ctx, message, level);
  opts.onCommandReport?.({ message, level, delivery });
  return delivery;
}

function reportRefusal(ctx: ExtensionContext, error: LifecycleError, opts: CockpitMenuOptions): void {
  report(ctx, formatLifecycleErrorText(error), error.code === "protocol_mismatch" ? "warning" : "error", opts);
}

async function readEnvelope(cwd: string, opts: CockpitMenuOptions) {
  return readFileView(cwd, {
    session: opts.session,
    executable: opts.executable,
    runner: opts.runner,
    timeoutMs: opts.timeoutMs,
    installTimeoutMs: opts.installTimeoutMs,
    maxBufferBytes: opts.maxBufferBytes,
  });
}

async function resolveHostOwnership(
  cwd: string,
  opts: CockpitMenuOptions,
): Promise<{ ownsRun: boolean; ownedRunId: string | null }> {
  if (!opts.hostClient.connected) return { ownsRun: false, ownedRunId: null };
  const statusRes = await opts.hostClient.status(cwd);
  const ownsRun =
    statusRes.ok && statusRes.value.run !== null && statusRes.value.claim !== "live_foreign";
  return { ownsRun, ownedRunId: ownsRun ? statusRes.value.run!.run_id : null };
}

async function refreshWidget(cwd: string, ctx: ExtensionContext, opts: CockpitMenuOptions): Promise<void> {
  const [read, ownership] = await Promise.all([readEnvelope(cwd, opts), resolveHostOwnership(cwd, opts)]);
  if (opts.hostClient.connected) {
    opts.controller.setHostConnected(true, ctx, ownership);
  }
  if (read.ok) opts.controller.applyEnvelope(read.envelope, ctx);
}

async function requireOwnedRunForMenu(
  cwd: string,
  ctx: ExtensionContext,
  opts: CockpitMenuOptions,
  noHostMessage: string,
): Promise<HostRunSummary | null> {
  const connected = opts.hostClient.connected || (await opts.hostClient.probeAndConnect(cwd));
  if (!connected) {
    const envRes = await readEnvelope(cwd, opts);
    if (envRes.ok && envRes.envelope.run?.owner === "live_foreign") {
      reportRefusal(ctx, foreignOwnerRefusal(envRes.envelope.run.run_id), opts);
      return null;
    }
    report(ctx, noHostMessage, "warning", opts);
    return null;
  }
  const statusRes = await opts.hostClient.status(cwd);
  if (!statusRes.ok) {
    reportRefusal(ctx, statusRes.error, opts);
    return null;
  }
  if (statusRes.value.claim === "live_foreign" && statusRes.value.run) {
    reportRefusal(ctx, foreignOwnerRefusal(statusRes.value.run.run_id), opts);
    return null;
  }
  if (!statusRes.value.run) {
    report(ctx, noHostMessage, "info", opts);
    return null;
  }
  return statusRes.value.run;
}

async function showReadOnlyStatus(ctx: ExtensionContext, opts: CockpitMenuOptions): Promise<void> {
  const cwd = ctx.cwd || process.cwd();
  const [result, ownership] = await Promise.all([readEnvelope(cwd, opts), resolveHostOwnership(cwd, opts)]);
  if (!result.ok) {
    report(ctx, formatErrorText(result.error), result.error.code === "schema_mismatch" ? "warning" : "error", opts);
    return;
  }
  const hasOwner =
    ownership.ownsRun &&
    result.envelope.run !== null &&
    (ownership.ownedRunId === null || ownership.ownedRunId === result.envelope.run.run_id);
  const message = formatCommandSummary(result.envelope, {
    view: hasOwner ? "owner" : "file",
    cwd,
    linkMode: isTuiMode(ctx) ? "osc8" : "markdown",
  });
  const level = result.envelope.conditions.length > 0 || result.envelope.gate?.blocked ? "warning" : "info";
  const delivery = report(ctx, message, level, opts);
  if (opts.hostClient.connected) {
    opts.controller.setHostConnected(true, ctx, ownership);
  }
  opts.controller.applyEnvelope(result.envelope, ctx, { notifyGate: false, markGateSeen: delivery.delivered });
}

async function runDecideFlow(ctx: ExtensionContext, opts: CockpitMenuOptions): Promise<void> {
  if (!hasDialogUI(ctx)) {
    reportRefusal(ctx, uiRequiredRefusal(`/${COMMAND_NAME} decide`), opts);
    return;
  }
  const cwd = ctx.cwd || process.cwd();
  const run = await requireOwnedRunForMenu(
    cwd,
    ctx,
    opts,
    "No live Workflow Cockpit host currently owns a run in this worktree.",
  );
  if (!run) return;

  const gateRes = await opts.hostClient.gate(cwd);
  if (!gateRes.ok) {
    reportRefusal(ctx, gateRes.error, opts);
    return;
  }
  const gate = gateRes.value.gate;
  if (gate.blocked || !gate.selectable || !gate.token || gate.options.length === 0) {
    reportRefusal(
      ctx,
      gateNotOpenRefusal("The current gate is blocked or has no selectable options.", gate.ledger.reason || undefined),
      opts,
    );
    return;
  }

  const pick = await safeSelect(ctx, "Select gate option", [...gate.options]);
  if (!pick.ok) return void report(ctx, pick.error, "error", opts);
  if (!pick.value || !gate.options.includes(pick.value)) {
    return void report(ctx, "Gate decision cancelled.", "info", opts);
  }

  const gateId = gate.id ?? gate.runtime_step_id ?? "gate";
  const scope = gate.scope_path.length > 0 ? `${gate.scope_path.join(" > ")} > ${gateId}` : gateId;
  const confirmMsg = [
    `Run: ${run.run_id}`,
    `Gate: ${scope}`,
    ...(gate.message ? [`Message: ${gate.message}`] : []),
    `Decision: ${pick.value}`,
  ].join("\n");
  const confirmed = await safeConfirm(ctx, "Confirm gate decision", confirmMsg);
  if (!confirmed.ok) return void report(ctx, confirmed.error, "error", opts);
  if (!confirmed.value) return void report(ctx, "Gate decision cancelled.", "info", opts);

  const decided = await opts.hostClient.decide(cwd, pick.value, gate.token);
  if (!decided.ok) return void reportRefusal(ctx, decided.error, opts);
  await refreshWidget(cwd, ctx, opts);
  report(ctx, `[owner view] Submitted gate decision '${decided.value.option}' for run '${run.run_id}'.`, "info", opts);
}

async function runStartFlow(
  ctx: ExtensionContext,
  opts: CockpitMenuOptions,
  explicitWorkflowId?: string,
): Promise<void> {
  if (!hasDialogUI(ctx)) {
    reportRefusal(ctx, uiRequiredRefusal(`/${COMMAND_NAME} start`), opts);
    return;
  }
  const cwd = ctx.cwd || process.cwd();
  const envRes = await readEnvelope(cwd, opts);
  if (envRes.ok && envRes.envelope.run) {
    const run = envRes.envelope.run;
    if (run.owner === "live_foreign" && !opts.hostClient.connected && !(await opts.hostClient.probeAndConnect(cwd))) {
      return void reportRefusal(ctx, foreignOwnerRefusal(run.run_id), opts);
    }
    if (run.status && !TERMINAL_STATUSES.has(run.status)) {
      return void reportRefusal(ctx, runInProgressRefusal(run.run_id, run.status), opts);
    }
  }

  const ensured = await opts.hostClient.ensureConnected(cwd);
  if (!ensured.ok) return void reportRefusal(ctx, ensured.error, opts);
  const listRes = await opts.hostClient.list(cwd);
  if (!listRes.ok) return void reportRefusal(ctx, listRes.error, opts);

  const enabled = listRes.value.workflows.filter((w) => w.enabled);
  if (enabled.length === 0) return void report(ctx, "No enabled Spec Kit workflows found in this project.", "warning", opts);

  let workflowId = explicitWorkflowId;
  if (!workflowId) {
    const pick = await safeSelect(ctx, "Select workflow", enabled.map((w) => w.id));
    if (!pick.ok) return void report(ctx, pick.error, "error", opts);
    if (!pick.value) return void report(ctx, "Start workflow cancelled.", "info", opts);
    workflowId = pick.value;
  }
  if (!enabled.some((workflow) => workflow.id === workflowId)) {
    return void report(ctx, `Workflow '${workflowId}' is not enabled in this project.`, "error", opts);
  }
  const status = await opts.hostClient.status(cwd);
  if (!status.ok) return void reportRefusal(ctx, status.error, opts);
  const current = status.value.run;
  if (current && status.value.claim === "live_foreign") {
    return void reportRefusal(ctx, foreignOwnerRefusal(current.run_id), opts);
  }
  if (current && !TERMINAL_STATUSES.has(hostRunStatus(current))) {
    return void reportRefusal(ctx, runInProgressRefusal(current.run_id, current.status), opts);
  }

  const values: Record<string, string> = {};
  let validation = await opts.hostClient.validate(cwd, workflowId, values);
  if (!validation.ok) return void reportRefusal(ctx, validation.error, opts);
  if (!validation.value.valid) {
    for (const [field, errMsg] of Object.entries(validation.value.errors)) {
      const entered = await safeInput(ctx, `Input '${field}' for ${workflowId}`, errMsg);
      if (!entered.ok) return void report(ctx, entered.error, "error", opts);
      if (entered.value === undefined) return void report(ctx, "Start workflow cancelled.", "info", opts);
      values[field] = entered.value;
    }
    validation = await opts.hostClient.validate(cwd, workflowId, values);
    if (!validation.ok) return void reportRefusal(ctx, validation.error, opts);
    if (!validation.value.valid) {
      const detail = Object.entries(validation.value.errors).map(([k, v]) => `${k}: ${v}`).join("; ");
      return void report(ctx, `Validation failed for '${workflowId}': ${detail}`, "error", opts);
    }
  }

  const branch = envRes.ok ? envRes.envelope.run?.branch ?? "(current branch)" : "(current branch)";
  const inputsText = Object.entries(validation.value.values).map(([k, v]) => `${k}=${String(v)}`).join(", ") || "(none)";
  const confirmed = await safeConfirm(ctx, "Start workflow", `Workflow: ${workflowId}\nBranch: ${branch}\nInputs: ${inputsText}`);
  if (!confirmed.ok) return void report(ctx, confirmed.error, "error", opts);
  if (!confirmed.value) return void report(ctx, "Start workflow cancelled.", "info", opts);

  const started = await opts.hostClient.start(cwd, workflowId, validation.value.values);
  if (!started.ok) return void reportRefusal(ctx, started.error, opts);
  await refreshWidget(cwd, ctx, opts);
  report(ctx, `[owner view] Started workflow '${workflowId}' (run: ${started.value.run?.run_id ?? "started"}).`, "info", opts);
}

async function runAbortFlow(ctx: ExtensionContext, opts: CockpitMenuOptions): Promise<void> {
  if (!hasDialogUI(ctx)) {
    reportRefusal(ctx, uiRequiredRefusal(`/${COMMAND_NAME} abort`), opts);
    return;
  }
  const cwd = ctx.cwd || process.cwd();
  const run = await requireOwnedRunForMenu(cwd, ctx, opts, "No live Workflow Cockpit host currently owns a run to abort.");
  if (!run) return;
  if (TERMINAL_STATUSES.has(hostRunStatus(run))) {
    return void report(ctx, "No active non-terminal run to abort.", "info", opts);
  }

  const confirmed = await safeConfirm(
    ctx,
    "Abort workflow run",
    `Run: ${run.run_id}\nWorkflow: ${run.workflow_id || run.workflow_name}\nStep: ${run.current_step_id ?? "unknown"} (${run.status})`,
  );
  if (!confirmed.ok) return void report(ctx, confirmed.error, "error", opts);
  if (!confirmed.value) return void report(ctx, `Abort for run '${run.run_id}' cancelled.`, "info", opts);

  const aborted = await opts.hostClient.abort(cwd, run.run_id);
  if (!aborted.ok) return void reportRefusal(ctx, aborted.error, opts);
  await refreshWidget(cwd, ctx, opts);
  report(ctx, `[owner view] Aborted run '${run.run_id}'.`, "info", opts);
}

async function runInteractiveMenu(ctx: ExtensionContext, opts: CockpitMenuOptions): Promise<void> {
  if (!hasDialogUI(ctx)) return showReadOnlyStatus(ctx, opts);
  const cwd = ctx.cwd || process.cwd();
  const envRes = await readEnvelope(cwd, opts);
  const connected = opts.hostClient.connected || (await opts.hostClient.probeAndConnect(cwd));
  let hasSelectableGate = false;
  let hasActiveOwnedRun = false;
  let hasBoundRun = false;
  let resumableRunId: string | undefined;

  const envRun = envRes.ok ? envRes.envelope.run : null;
  let hostOwnsCurrentRun = false;

  if (connected) {
    const statusRes = await opts.hostClient.status(cwd);
    if (statusRes.ok && statusRes.value.run) {
      if (statusRes.value.claim === "live_foreign") {
        return void reportRefusal(ctx, foreignOwnerRefusal(statusRes.value.run.run_id), opts);
      }
      const { run, claim, resume } = statusRes.value;
      const status = hostRunStatus(run);
      hasBoundRun = true;
      hostOwnsCurrentRun = claim === "owned" && run.run_id === envRun?.run_id;
      hasActiveOwnedRun = !TERMINAL_STATUSES.has(status);
      if (claim === "owned" && status === "failed" && !run.process_live && resume?.available && resume.token) {
        resumableRunId = run.run_id;
      }
      if (hasActiveOwnedRun) {
        const gateRes = await opts.hostClient.gate(cwd);
        if (gateRes.ok && gateRes.value.gate.selectable && !gateRes.value.gate.blocked) {
          hasSelectableGate = gateRes.value.gate.options.length > 0;
        }
      }
    }
  }
  if (!hostOwnsCurrentRun && envRun?.owner === "live_foreign") {
    return void reportRefusal(ctx, foreignOwnerRefusal(envRun.run_id), opts);
  }

  const canAdoptPaused =
    !hasBoundRun &&
    envRun !== null &&
    envRun.status === "paused" &&
    envRun.owner !== "live_foreign";
  if (!hasBoundRun && envRun?.status === "failed" && envRun.owner !== "live_foreign") {
    resumableRunId = envRun.run_id;
  }

  const actions: string[] = [];
  if (hasSelectableGate) actions.push(ACTION_DECIDE);
  if (canAdoptPaused) actions.push(ACTION_ADOPT);
  if (resumableRunId) actions.push(ACTION_RESUME);
  if (!hasBoundRun && !canAdoptPaused) actions.push(ACTION_START);
  if (hasActiveOwnedRun) actions.push(ACTION_ABORT);
  actions.push(ACTION_STATUS);

  const pick = await safeSelect(ctx, "Workflow Cockpit", actions);
  if (!pick.ok) return showReadOnlyStatus(ctx, opts);
  switch (pick.value) {
    case ACTION_DECIDE:
      return runDecideFlow(ctx, opts);
    case ACTION_ADOPT:
      return runAdoptFlow(ctx, opts);
    case ACTION_RESUME:
      return runResumeFlow(ctx, opts, resumableRunId);
    case ACTION_START:
      return runStartFlow(ctx, opts);
    case ACTION_ABORT:
      return runAbortFlow(ctx, opts);
    case ACTION_STATUS:
      return showReadOnlyStatus(ctx, opts);
    default:
      return;
  }
}

export async function handleCockpitCommand(
  args: string,
  ctx: ExtensionContext,
  opts: CockpitMenuOptions,
): Promise<void> {
  opts.session.ensureBound();
  const tokens = args.trim().split(/\s+/).filter(Boolean);
  const sub = tokens[0] ?? "";

  if (sub === "") {
    if (isTuiMode(ctx)) await runInteractiveMenu(ctx, opts);
    else await showReadOnlyStatus(ctx, opts);
    return;
  }
  if (sub === "status") return showReadOnlyStatus(ctx, opts);
  if (sub === "menu" || sub === "actions") return runInteractiveMenu(ctx, opts);
  if (sub === "decide") return runDecideFlow(ctx, opts);
  if (sub === "start") return runStartFlow(ctx, opts, tokens[1]);
  if (sub === "abort") return runAbortFlow(ctx, opts);
  if (sub === "adopt") return runAdoptFlow(ctx, opts, tokens[1]);
  if (sub === "resume") return runResumeFlow(ctx, opts, tokens[1]);

  report(
    ctx,
    `Usage: /${COMMAND_NAME} [status|menu|start [workflow_id]|decide|abort|adopt [run_id]|resume [run_id]]`,
    "warning",
    opts,
  );
}
