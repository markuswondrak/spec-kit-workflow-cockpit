/**
 * Three confirmed Workflow Cockpit lifecycle tools (``cockpit_start``,
 * ``cockpit_decide``, ``cockpit_abort``) backed by the headless host
 * (``<worktree>/.workflow-cockpit.sock``, ``view: "owner"``).
 *
 * Enforces UI-only confirmation (``ui_required`` when ``!ctx.hasUI``),
 * capability probing (``confirm``), explicit ``run_id`` & exact declared
 * ``gate.options`` validation before any dialog, and zero writes on cancel.
 */

import type {
  AgentToolResult,
  ExtensionToolContext,
  ToolAnnotations,
  ToolDefinition,
} from "@earendil-works/pi-coding-agent";
import type { TSchema } from "typebox";
import { hasDialogUI, requireCapability, safeConfirm } from "./capabilities.ts";
import { VIEW_OWNER, type CockpitHostClient, type HostRunSummary } from "./host_client.ts";
import { hostRunStatus } from "./host_protocol.ts";
import { readFileView, type CommandRunner } from "./reader.ts";
import {
  capabilityMissingRefusal,
  foreignOwnerRefusal,
  formatLifecycleErrorText,
  gateNotOpenRefusal,
  runIdMismatchRefusal,
  runInProgressRefusal,
  uiRequiredRefusal,
  undeclaredOptionRefusal,
  type LifecycleError,
} from "./refusals.ts";
import {
  createAbortToolRenderers,
  createDecideToolRenderers,
  createStartToolRenderers,
  type CockpitToolDetails,
} from "./renderers.ts";
import {
  AbortOutputSchema,
  AbortParamsSchema,
  DecideOutputSchema,
  DecideParamsSchema,
  StartOutputSchema,
  StartParamsSchema,
  type AbortOutput,
  type AbortParams,
  type DecideOutput,
  type DecideParams,
  type StartOutput,
  type StartParams,
} from "./schemas.ts";
import type { SessionLifecycleState } from "./session.ts";

type StructuredJson = NonNullable<AgentToolResult["structuredContent"]>;
const TERMINAL_STATUSES = new Set(["completed", "failed", "aborted"]);
const LIFECYCLE_ANNOTATIONS: ToolAnnotations = {
  readOnlyHint: false,
  idempotentHint: false,
  openWorldHint: false,
};

export type LifecycleToolsConfig = {
  session: SessionLifecycleState;
  hostClient: CockpitHostClient;
  executable?: string;
  runner?: CommandRunner;
  timeoutMs?: number;
  installTimeoutMs?: number;
  maxBufferBytes?: number;
  onRefresh?: (cwd: string, ctx: ExtensionToolContext) => Promise<void> | void;
};

function refusalResult(
  toolName: string,
  error: LifecycleError,
): AgentToolResult<CockpitToolDetails> {
  return {
    isError: true,
    content: [{ type: "text", text: formatLifecycleErrorText(error) }],
    details: { view: VIEW_OWNER, ok: false, tool: toolName, error },
    structuredContent: {
      view: VIEW_OWNER,
      ok: false,
      cancelled: false,
      error: {
        code: error.code,
        message: error.message,
        action: error.action,
        details: error.details,
      },
    } as unknown as StructuredJson,
  };
}

function okResult<T>(toolName: string, text: string, payload: T): AgentToolResult<CockpitToolDetails> {
  return {
    content: [{ type: "text", text }],
    details: { view: VIEW_OWNER, ok: true, tool: toolName, summary: text },
    structuredContent: payload as unknown as StructuredJson,
  };
}

function checkUiAndConfirm(
  toolName: string,
  ctx: ExtensionToolContext | undefined,
): LifecycleError | null {
  if (!hasDialogUI(ctx)) return uiRequiredRefusal(toolName);
  if (!requireCapability(ctx, "confirm").ok) return capabilityMissingRefusal("confirm");
  return null;
}

function formatValuesSummary(values: Record<string, unknown>): string {
  const entries = Object.entries(values);
  return entries.length === 0 ? "(none)" : entries.map(([k, v]) => `${k}=${String(v)}`).join(", ");
}

async function inspectFileView(
  cwd: string,
  config: LifecycleToolsConfig,
  signal?: AbortSignal,
) {
  const read = await readFileView(cwd, {
    session: config.session,
    executable: config.executable,
    runner: config.runner,
    timeoutMs: config.timeoutMs,
    installTimeoutMs: config.installTimeoutMs,
    maxBufferBytes: config.maxBufferBytes,
    signal,
  });
  if (!read.ok) return { foreignRunId: null, activeRunId: null, activeStatus: null, branch: null };
  const run = read.envelope.run;
  const active = run && run.status !== null && !TERMINAL_STATUSES.has(run.status);
  return {
    foreignRunId: run && run.owner === "live_foreign" ? run.run_id : null,
    activeRunId: active ? run.run_id : null,
    activeStatus: active ? run.status : null,
    branch: run?.branch ?? null,
  };
}

async function resolveOwnedRun(
  cwd: string,
  expectedRunId: string,
  config: LifecycleToolsConfig,
  signal?: AbortSignal,
): Promise<{ ok: true; run: HostRunSummary } | { ok: false; error: LifecycleError }> {
  const hasHost = config.hostClient.connected || (await config.hostClient.probeAndConnect(cwd));
  if (!hasHost) {
    const fileCheck = await inspectFileView(cwd, config, signal);
    if (fileCheck.foreignRunId) return { ok: false, error: foreignOwnerRefusal(fileCheck.foreignRunId) };
    return { ok: false, error: runIdMismatchRefusal(expectedRunId, null) };
  }
  const statusRes = await config.hostClient.status(cwd);
  if (!statusRes.ok) return { ok: false, error: statusRes.error };
  if (statusRes.value.claim === "live_foreign" && statusRes.value.run) {
    return { ok: false, error: foreignOwnerRefusal(statusRes.value.run.run_id) };
  }
  const run = statusRes.value.run;
  if (!run || run.run_id !== expectedRunId) {
    return { ok: false, error: runIdMismatchRefusal(expectedRunId, run?.run_id ?? null) };
  }
  return { ok: true, run };
}

async function askConfirm(
  ctx: ExtensionToolContext,
  title: string,
  message: string,
  signal?: AbortSignal,
): Promise<{ ok: true; confirmed: boolean } | { ok: false; error: LifecycleError }> {
  const res = await safeConfirm(ctx, title, message, { signal });
  if (!res.ok) {
    return {
      ok: false,
      error: {
        code: res.reason === "capability_missing" ? "capability_missing" : "ui_required",
        message: res.error,
        action: "Confirm the action in an interactive Pi session.",
        details: null,
      },
    };
  }
  return { ok: true, confirmed: res.value };
}

export function createCockpitStartTool(
  config: LifecycleToolsConfig,
): ToolDefinition<typeof StartParamsSchema, CockpitToolDetails> {
  const name = "cockpit_start";
  return {
    name,
    label: "Cockpit Start",
    description:
      "Validate and start a declared Spec Kit workflow through the Workflow Cockpit headless host after explicit one-keypress user confirmation (owner view, UI mode only).",
    promptSnippet: "Start a Spec Kit workflow via the Cockpit host (requires user confirmation)",
    parameters: StartParamsSchema,
    outputSchema: StartOutputSchema,
    annotations: LIFECYCLE_ANNOTATIONS,
    async execute(_toolCallId, params: StartParams, signal, _onUpdate, ctx) {
      config.session.ensureBound();
      const uiError = checkUiAndConfirm(name, ctx);
      if (uiError) return refusalResult(name, uiError);

      const cwd = ctx.cwd || process.cwd();
      const fileCheck = await inspectFileView(cwd, config, signal);
      if (fileCheck.foreignRunId && !config.hostClient.connected && !(await config.hostClient.probeAndConnect(cwd))) {
        return refusalResult(name, foreignOwnerRefusal(fileCheck.foreignRunId));
      }
      if (fileCheck.activeRunId) {
        return refusalResult(name, runInProgressRefusal(fileCheck.activeRunId, fileCheck.activeStatus));
      }

      const connected = await config.hostClient.ensureConnected(cwd);
      if (!connected.ok) return refusalResult(name, connected.error);

      const statusRes = await config.hostClient.status(cwd);
      if (!statusRes.ok) return refusalResult(name, statusRes.error);
      if (statusRes.value.claim === "live_foreign" && statusRes.value.run) {
        return refusalResult(name, foreignOwnerRefusal(statusRes.value.run.run_id));
      }
      if (statusRes.value.run && !TERMINAL_STATUSES.has(hostRunStatus(statusRes.value.run))) {
        return refusalResult(name, runInProgressRefusal(statusRes.value.run.run_id, statusRes.value.run.status));
      }

      const listRes = await config.hostClient.list(cwd);
      if (!listRes.ok) return refusalResult(name, listRes.error);
      const match = listRes.value.workflows.find((w) => w.id === params.workflow_id);
      if (!match || !match.enabled) {
        return refusalResult(name, {
          code: "bad_request",
          message: match
            ? `Workflow '${params.workflow_id}' is currently disabled.`
            : `Workflow '${params.workflow_id}' is not registered in this project.`,
          action: "Use an enabled workflow id from the project's Spec Kit workflow registry.",
          details: { workflow_id: params.workflow_id },
        });
      }

      const validateRes = await config.hostClient.validate(cwd, params.workflow_id, params.values ?? {});
      if (!validateRes.ok) return refusalResult(name, validateRes.error);
      if (!validateRes.value.valid) {
        const errText = Object.entries(validateRes.value.errors).map(([k, v]) => `${k}: ${v}`).join("; ");
        return refusalResult(name, {
          code: "validation_failed",
          message: `Workflow inputs for '${params.workflow_id}' failed validation: ${errText || "invalid inputs"}.`,
          action: "Provide valid input values and retry.",
          details: { workflow_id: params.workflow_id, errors: validateRes.value.errors },
        });
      }

      const branchLabel = statusRes.value.run?.branch ?? fileCheck.branch ?? "(current branch)";
      const confirmMsg = [
        `Workflow: ${params.workflow_id}${match.name && match.name !== params.workflow_id ? ` (${match.name})` : ""}`,
        `Branch: ${branchLabel}`,
        `Inputs: ${formatValuesSummary(validateRes.value.values)}`,
      ].join("\n");
      const check = await askConfirm(ctx, "Start workflow", confirmMsg, signal);
      if (!check.ok) return refusalResult(name, check.error);
      if (!check.confirmed) {
        const payload: StartOutput = { view: VIEW_OWNER, ok: false, cancelled: true, workflow_id: params.workflow_id, run: null };
        return okResult(name, `[owner view] Start workflow '${params.workflow_id}' cancelled by user.`, payload);
      }

      const started = await config.hostClient.start(cwd, params.workflow_id, validateRes.value.values);
      if (!started.ok) return refusalResult(name, started.error);
      await config.onRefresh?.(cwd, ctx);

      const payload: StartOutput = { view: VIEW_OWNER, ok: true, cancelled: false, workflow_id: params.workflow_id, run: started.value.run };
      return okResult(
        name,
        `[owner view] Started workflow '${params.workflow_id}' (run: ${started.value.run?.run_id ?? "started"}).`,
        payload,
      );
    },
    ...createStartToolRenderers(),
  };
}

export function createCockpitDecideTool(
  config: LifecycleToolsConfig,
): ToolDefinition<typeof DecideParamsSchema, CockpitToolDetails> {
  const name = "cockpit_decide";
  return {
    name,
    label: "Cockpit Decide",
    description:
      "Submit an exact declared gate option for a host-owned Workflow Cockpit run after explicit one-keypress user confirmation (owner view, UI mode only). Never call without the user explicitly choosing an option.",
    promptSnippet: "Submit a user-chosen gate option via the Cockpit host (requires confirmation)",
    parameters: DecideParamsSchema,
    outputSchema: DecideOutputSchema,
    annotations: LIFECYCLE_ANNOTATIONS,
    async execute(_toolCallId, params: DecideParams, signal, _onUpdate, ctx) {
      config.session.ensureBound();
      const uiError = checkUiAndConfirm(name, ctx);
      if (uiError) return refusalResult(name, uiError);

      const cwd = ctx.cwd || process.cwd();
      const owned = await resolveOwnedRun(cwd, params.run_id, config, signal);
      if (!owned.ok) return refusalResult(name, owned.error);

      const gateRes = await config.hostClient.gate(cwd);
      if (!gateRes.ok) return refusalResult(name, gateRes.error);
      const gate = gateRes.value.gate;
      if (gate.blocked || !gate.selectable || !gate.token) {
        return refusalResult(
          name,
          gateNotOpenRefusal("The current gate is blocked or not selectable.", gate.ledger.reason || undefined),
        );
      }
      if (!gate.options.includes(params.option)) {
        return refusalResult(name, undeclaredOptionRefusal(params.option, gate.options));
      }

      const gateId = gate.id ?? gate.runtime_step_id ?? "gate";
      const scope = gate.scope_path.length > 0 ? `${gate.scope_path.join(" > ")} > ${gateId}` : gateId;
      const confirmMsg = [
        `Run: ${params.run_id}`,
        `Gate: ${scope}`,
        ...(gate.message ? [`Message: ${gate.message}`] : []),
        `Decision: ${params.option}`,
      ].join("\n");
      const check = await askConfirm(ctx, "Confirm gate decision", confirmMsg, signal);
      if (!check.ok) return refusalResult(name, check.error);
      if (!check.confirmed) {
        const payload: DecideOutput = { view: VIEW_OWNER, ok: false, cancelled: true, run_id: params.run_id, option: params.option, run: owned.run };
        return okResult(name, `[owner view] Gate decision '${params.option}' for run '${params.run_id}' cancelled by user.`, payload);
      }

      const decided = await config.hostClient.decide(cwd, params.option, gate.token);
      if (!decided.ok) return refusalResult(name, decided.error);
      await config.onRefresh?.(cwd, ctx);

      const payload: DecideOutput = { view: VIEW_OWNER, ok: true, cancelled: false, run_id: params.run_id, option: decided.value.option, run: decided.value.run };
      return okResult(
        name,
        `[owner view] Submitted gate decision '${decided.value.option}' for run '${params.run_id}'.`,
        payload,
      );
    },
    ...createDecideToolRenderers(),
  };
}

export function createCockpitAbortTool(
  config: LifecycleToolsConfig,
): ToolDefinition<typeof AbortParamsSchema, CockpitToolDetails> {
  const name = "cockpit_abort";
  return {
    name,
    label: "Cockpit Abort",
    description:
      "Abort an active host-owned Workflow Cockpit run after explicit one-keypress user confirmation (owner view, UI mode only).",
    promptSnippet: "Abort the active Workflow Cockpit run via the host (requires confirmation)",
    parameters: AbortParamsSchema,
    outputSchema: AbortOutputSchema,
    annotations: LIFECYCLE_ANNOTATIONS,
    async execute(_toolCallId, params: AbortParams, signal, _onUpdate, ctx) {
      config.session.ensureBound();
      const uiError = checkUiAndConfirm(name, ctx);
      if (uiError) return refusalResult(name, uiError);

      const cwd = ctx.cwd || process.cwd();
      const owned = await resolveOwnedRun(cwd, params.run_id, config, signal);
      if (!owned.ok) return refusalResult(name, owned.error);
      if (TERMINAL_STATUSES.has(hostRunStatus(owned.run))) {
        return refusalResult(name, {
          code: "bad_request",
          message: `Run '${params.run_id}' is already terminal (${owned.run.status}).`,
          action: "No abort is needed for a finished run.",
          details: { run_id: params.run_id, status: owned.run.status },
        });
      }

      const confirmMsg = [
        `Run: ${owned.run.run_id}`,
        `Workflow: ${owned.run.workflow_id || owned.run.workflow_name || "unknown"}`,
        `Step: ${owned.run.current_step_id ?? "unknown"} (${owned.run.status})`,
      ].join("\n");
      const check = await askConfirm(ctx, "Abort workflow run", confirmMsg, signal);
      if (!check.ok) return refusalResult(name, check.error);
      if (!check.confirmed) {
        const payload: AbortOutput = { view: VIEW_OWNER, ok: false, cancelled: true, run_id: params.run_id, run: owned.run, abort: null };
        return okResult(name, `[owner view] Abort for run '${params.run_id}' cancelled by user.`, payload);
      }

      const aborted = await config.hostClient.abort(cwd, owned.run.run_id);
      if (!aborted.ok) return refusalResult(name, aborted.error);
      await config.onRefresh?.(cwd, ctx);

      const payload: AbortOutput = { view: VIEW_OWNER, ok: true, cancelled: false, run_id: params.run_id, run: aborted.value.run, abort: aborted.value.abort };
      return okResult(name, `[owner view] Aborted run '${params.run_id}'.`, payload);
    },
    ...createAbortToolRenderers(),
  };
}

export function createLifecycleTools(
  config: LifecycleToolsConfig,
): readonly ToolDefinition<TSchema, CockpitToolDetails>[] {
  return [
    createCockpitStartTool(config),
    createCockpitDecideTool(config),
    createCockpitAbortTool(config),
  ];
}
