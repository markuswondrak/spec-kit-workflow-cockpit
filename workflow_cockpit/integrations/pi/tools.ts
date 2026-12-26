/**
 * Four read-only Workflow Cockpit tools backed by ``workflow-cockpit context --json``.
 *
 * All tools declare ``annotations: { readOnlyHint: true }``, TypeBox
 * ``parameters`` and ``outputSchema``, return ``structuredContent`` labeled
 * with ``view: "file"``, surface ``conditions`` verbatim without inferring
 * state, and convert failures to structured ``isError: true`` results.
 */

import type {
  AgentToolResult,
  ExtensionToolContext,
  ToolAnnotations,
  ToolDefinition,
} from "@earendil-works/pi-coding-agent";
import type { TSchema } from "typebox";
import { VIEW_FILE, summarizeProjection, type ReadEnvelope } from "./envelope.ts";
import { enrichFeatureFileEntries, toFileUri } from "./links.ts";
import {
  readFileView,
  type CockpitError,
  type CommandRunner,
  type ReadFileViewOptions,
} from "./reader.ts";
import {
  createReadFeatureFileRenderers,
  createSimpleToolRenderers,
  formatErrorText,
  formatFeatureFilesText,
  formatFeatureFileText,
  formatGateText,
  formatStatusText,
  type CockpitToolDetails,
} from "./renderers.ts";
import {
  EmptyParamsSchema,
  FeatureFilesOutputSchema,
  GateOutputSchema,
  ReadFeatureFileOutputSchema,
  ReadFeatureFileParamsSchema,
  StatusOutputSchema,
  type FeatureFilesOutput,
  type GateOutput,
  type ReadFeatureFileOutput,
  type ReadFeatureFileParams,
  type StatusOutput,
} from "./schemas.ts";
import type { SessionLifecycleState } from "./session.ts";

export type ReadToolsConfig = {
  session: SessionLifecycleState;
  executable?: string;
  runner?: CommandRunner;
  timeoutMs?: number;
  installTimeoutMs?: number;
  maxBufferBytes?: number;
  /** Optional callback to refresh UI status widget & gate notifications immediately. */
  onEnvelopeRead?: (envelope: ReadEnvelope, ctx: ExtensionToolContext) => void;
};

const READ_ONLY_ANNOTATIONS: ToolAnnotations = {
  readOnlyHint: true,
  idempotentHint: true,
  openWorldHint: false,
};

function errorResult(
  toolName: string,
  error: CockpitError,
): AgentToolResult<CockpitToolDetails> {
  const selfUpdateJson = error.self_update
    ? {
        attempted: error.self_update.attempted,
        ok: error.self_update.ok,
        updated: error.self_update.updated,
        reload_required: error.self_update.reload_required,
        residual_incompatibility: error.self_update.residual_incompatibility,
        skipped_already_attempted: error.self_update.skipped_already_attempted,
        output: error.self_update.output,
        error: error.self_update.error ?? null,
      }
    : null;

  return {
    isError: true,
    content: [{ type: "text", text: formatErrorText(error) }],
    details: { view: VIEW_FILE, ok: false, tool: toolName, error },
    structuredContent: {
      view: VIEW_FILE,
      ok: false,
      error: {
        code: error.code,
        message: error.message,
        exit_code: error.exit_code,
        stderr: error.stderr,
        reported_schema_version: error.reported_schema_version,
        supported_schema_version: error.supported_schema_version,
        self_update: selfUpdateJson,
      },
    },
  };
}

function readOptionsFromConfig(
  config: ReadToolsConfig,
  signal: AbortSignal | undefined,
  filePath?: string,
): ReadFileViewOptions {
  return {
    session: config.session,
    executable: config.executable,
    runner: config.runner,
    timeoutMs: config.timeoutMs,
    installTimeoutMs: config.installTimeoutMs,
    maxBufferBytes: config.maxBufferBytes,
    signal,
    ...(filePath !== undefined ? { filePath } : {}),
  };
}

function cwdFromContext(ctx: ExtensionToolContext | undefined): string {
  return ctx?.cwd || process.cwd();
}

export function createCockpitStatusTool(
  config: ReadToolsConfig,
): ToolDefinition<typeof EmptyParamsSchema, CockpitToolDetails> {
  const name = "cockpit_status";
  return {
    name,
    label: "Cockpit Status",
    description:
      "Read the current Workflow Cockpit run status, pointer, workflow, branch, owner, composed-aware step, projection summary, and source conditions from persisted files (file view).",
    promptSnippet: "Read Workflow Cockpit run status, step, projection, and conditions",
    parameters: EmptyParamsSchema,
    outputSchema: StatusOutputSchema,
    annotations: READ_ONLY_ANNOTATIONS,
    async execute(_toolCallId, _params, signal, _onUpdate, ctx) {
      config.session.ensureBound();
      const result = await readFileView(
        cwdFromContext(ctx),
        readOptionsFromConfig(config, signal),
      );
      if (!result.ok) {
        return errorResult(name, result.error);
      }
      const { envelope } = result;
      config.onEnvelopeRead?.(envelope, ctx);
      const payload: StatusOutput = {
        view: VIEW_FILE,
        schema_version: envelope.schema_version,
        pointer: envelope.pointer,
        run: envelope.run,
        step: envelope.step,
        projection: summarizeProjection(envelope.projection),
        conditions: envelope.conditions,
      };
      const text = formatStatusText(payload);
      return {
        content: [{ type: "text", text }],
        details: { view: VIEW_FILE, ok: true, tool: name, summary: text },
        structuredContent: payload,
      };
    },
    ...createSimpleToolRenderers(name),
  };
}

export function createCockpitGateTool(
  config: ReadToolsConfig,
): ToolDefinition<typeof EmptyParamsSchema, CockpitToolDetails> {
  const name = "cockpit_gate";
  return {
    name,
    label: "Cockpit Gate",
    description:
      "Read the currently open Workflow Cockpit gate (id, runtime_step_id, message, exact declared options, on_reject, scope_path, blocked status, and ledger) or null when no gate is open, plus conditions (file view).",
    promptSnippet: "Read the open Workflow Cockpit gate and declared options",
    parameters: EmptyParamsSchema,
    outputSchema: GateOutputSchema,
    annotations: READ_ONLY_ANNOTATIONS,
    async execute(_toolCallId, _params, signal, _onUpdate, ctx) {
      config.session.ensureBound();
      const cwd = cwdFromContext(ctx);
      const result = await readFileView(
        cwd,
        readOptionsFromConfig(config, signal),
      );
      if (!result.ok) {
        return errorResult(name, result.error);
      }
      const { envelope } = result;
      config.onEnvelopeRead?.(envelope, ctx);
      const payload: GateOutput = {
        view: VIEW_FILE,
        schema_version: envelope.schema_version,
        pointer: envelope.pointer,
        run_id: envelope.run?.run_id ?? null,
        gate: envelope.gate,
        conditions: envelope.conditions,
      };
      const reviewFiles =
        payload.gate !== null
          ? enrichFeatureFileEntries(envelope.feature_files.entries, cwd)
          : [];
      const text = formatGateText(payload, reviewFiles, "markdown");
      const tuiText =
        reviewFiles.length > 0 ? formatGateText(payload, reviewFiles, "osc8") : undefined;
      return {
        content: [{ type: "text", text }],
        details: {
          view: VIEW_FILE,
          ok: true,
          tool: name,
          summary: text,
          ...(tuiText ? { tuiText } : {}),
        },
        structuredContent: payload,
      };
    },
    ...createSimpleToolRenderers(name),
  };
}

export function createCockpitFeatureFilesTool(
  config: ReadToolsConfig,
): ToolDefinition<typeof EmptyParamsSchema, CockpitToolDetails> {
  const name = "cockpit_feature_files";
  return {
    name,
    label: "Cockpit Feature Files",
    description:
      "List the bounded Feature Files index declared for the current Spec Kit project, with truncation metadata and conditions (file view).",
    promptSnippet: "List declared Feature Files for the active Spec Kit run",
    parameters: EmptyParamsSchema,
    outputSchema: FeatureFilesOutputSchema,
    annotations: READ_ONLY_ANNOTATIONS,
    async execute(_toolCallId, _params, signal, _onUpdate, ctx) {
      config.session.ensureBound();
      const cwd = cwdFromContext(ctx);
      const result = await readFileView(
        cwd,
        readOptionsFromConfig(config, signal),
      );
      if (!result.ok) {
        return errorResult(name, result.error);
      }
      const { envelope } = result;
      config.onEnvelopeRead?.(envelope, ctx);
      const payload: FeatureFilesOutput = {
        view: VIEW_FILE,
        schema_version: envelope.schema_version,
        entries: enrichFeatureFileEntries(envelope.feature_files.entries, cwd),
        truncated: envelope.feature_files.truncated,
        conditions: envelope.conditions,
      };
      const text = formatFeatureFilesText(payload, "markdown");
      const tuiText = formatFeatureFilesText(payload, "osc8");
      return {
        content: [{ type: "text", text }],
        details: { view: VIEW_FILE, ok: true, tool: name, summary: text, tuiText },
        structuredContent: payload,
      };
    },
    ...createSimpleToolRenderers(name),
  };
}

export function createCockpitReadFeatureFileTool(
  config: ReadToolsConfig,
): ToolDefinition<typeof ReadFeatureFileParamsSchema, CockpitToolDetails> {
  const name = "cockpit_read_feature_file";
  return {
    name,
    label: "Cockpit Read Feature File",
    description:
      "Read one bounded Feature File inside the declared Feature Files index via workflow-cockpit context --json --file <path> (file view).",
    promptSnippet: "Read a bounded Feature File declared in the Cockpit index",
    parameters: ReadFeatureFileParamsSchema,
    outputSchema: ReadFeatureFileOutputSchema,
    annotations: READ_ONLY_ANNOTATIONS,
    async execute(_toolCallId, params: ReadFeatureFileParams, signal, _onUpdate, ctx) {
      config.session.ensureBound();
      const cwd = cwdFromContext(ctx);
      const result = await readFileView(
        cwd,
        readOptionsFromConfig(config, signal, params.path),
      );
      if (!result.ok) {
        return errorResult(name, result.error);
      }
      const { envelope } = result;
      config.onEnvelopeRead?.(envelope, ctx);
      if (envelope.file === null) {
        return errorResult(name, {
          code: "malformed_envelope",
          message: `Read envelope omitted the file payload for '${params.path}'.`,
          exit_code: null,
          stderr: null,
          reported_schema_version: envelope.schema_version,
          supported_schema_version: envelope.schema_version,
          self_update: null,
        });
      }
      const payload: ReadFeatureFileOutput = {
        view: VIEW_FILE,
        schema_version: envelope.schema_version,
        file: {
          ...envelope.file,
          uri: toFileUri(envelope.file.path, cwd),
        },
        conditions: envelope.conditions,
      };
      const text = formatFeatureFileText(payload, "markdown");
      const tuiText = formatFeatureFileText(payload, "osc8");
      return {
        content: [{ type: "text", text }],
        details: { view: VIEW_FILE, ok: true, tool: name, summary: text, tuiText },
        structuredContent: payload,
      };
    },
    ...createReadFeatureFileRenderers(),
  };
}

export function createReadTools(
  config: ReadToolsConfig,
): readonly ToolDefinition<TSchema, CockpitToolDetails>[] {
  return [
    createCockpitStatusTool(config),
    createCockpitGateTool(config),
    createCockpitFeatureFilesTool(config),
    createCockpitReadFeatureFileTool(config),
  ];
}
