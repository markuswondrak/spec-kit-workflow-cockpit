/**
 * Stateless file-view reader over ``workflow-cockpit context --json``.
 *
 * Uses ``execFile`` (no shell interpolation), bounded stdout/stderr buffers,
 * and bounded timeouts. Never throws uncaught exceptions: every failure mode
 * (missing binary, non-zero exit, timeout, abort, oversized output, malformed
 * JSON/envelope, or schema mismatch) resolves to a structured ``CockpitError``.
 *
 * On ``schema_version !== SUPPORTED_SCHEMA_VERSION``, runs
 * ``workflow-cockpit install`` at most once per session (ADR-0017) and returns
 * a structured message asking the user to run ``/reload`` (reporting residual
 * incompatibility when install fails or leaves managed artifacts unchanged).
 */

import { execFile } from "node:child_process";
import {
  SUPPORTED_SCHEMA_VERSION,
  parseReadEnvelope,
  type ReadEnvelope,
} from "./envelope.ts";
import type { SelfUpdateOutcome, SessionLifecycleState } from "./session.ts";

export const DEFAULT_EXECUTABLE = "workflow-cockpit";
export const DEFAULT_READ_TIMEOUT_MS = 10_000;
export const DEFAULT_INSTALL_TIMEOUT_MS = 15_000;
export const DEFAULT_MAX_BUFFER_BYTES = 2 * 1024 * 1024;
const MAX_ERROR_SNIPPET_CHARS = 1_500;

export type ExecOutcome =
  | { ok: true; stdout: string; stderr: string }
  | {
      ok: false;
      kind: "binary_not_found" | "timeout" | "aborted" | "output_too_large" | "exit_error";
      exitCode: number | null;
      stdout: string;
      stderr: string;
      message: string;
    };

export type CommandRunOptions = {
  cwd: string;
  timeoutMs: number;
  maxBufferBytes: number;
  signal?: AbortSignal;
};

export type CommandRunner = (
  executable: string,
  args: readonly string[],
  options: CommandRunOptions,
) => Promise<ExecOutcome>;

export type CockpitErrorCode =
  | "binary_not_found"
  | "cli_error"
  | "timeout"
  | "aborted"
  | "output_too_large"
  | "malformed_json"
  | "malformed_envelope"
  | "schema_mismatch"
  | "invalid_argument"
  | "capability_missing";

export type CockpitError = {
  code: CockpitErrorCode;
  message: string;
  exit_code: number | null;
  stderr: string | null;
  reported_schema_version: number | null;
  supported_schema_version: number | null;
  self_update: SelfUpdateOutcome | null;
};

export type FileViewReadResult =
  | { ok: true; envelope: ReadEnvelope }
  | { ok: false; error: CockpitError };

export type ReadFileViewOptions = {
  filePath?: string;
  executable?: string;
  timeoutMs?: number;
  installTimeoutMs?: number;
  maxBufferBytes?: number;
  signal?: AbortSignal;
  runner?: CommandRunner;
  session?: SessionLifecycleState;
};

function clipText(text: string): string {
  const trimmed = text.trim();
  if (trimmed.length <= MAX_ERROR_SNIPPET_CHARS) return trimmed;
  return `${trimmed.slice(0, MAX_ERROR_SNIPPET_CHARS - 1).trimEnd()}…`;
}

export function resolveExecutable(explicit?: string): string {
  const candidate = explicit?.trim() || process.env.WORKFLOW_COCKPIT_BIN?.trim();
  return candidate && candidate.length > 0 ? candidate : DEFAULT_EXECUTABLE;
}

type NodeExecError = Error & {
  code?: string | number;
  killed?: boolean;
  signal?: NodeJS.Signals | null;
};

/** Default ``execFile`` command runner (never invokes a shell). */
export const defaultCommandRunner: CommandRunner = (executable, args, options) => {
  return new Promise<ExecOutcome>((resolve) => {
    if (options.signal?.aborted) {
      resolve({
        ok: false,
        kind: "aborted",
        exitCode: null,
        stdout: "",
        stderr: "",
        message: "Cockpit read cancelled.",
      });
      return;
    }

    try {
      execFile(
        executable,
        [...args],
        {
          cwd: options.cwd,
          timeout: options.timeoutMs,
          maxBuffer: options.maxBufferBytes,
          signal: options.signal,
          encoding: "utf8",
          windowsHide: true,
        },
        (error, stdout, stderr) => {
          const outText = typeof stdout === "string" ? stdout : "";
          const errText = typeof stderr === "string" ? stderr : "";
          if (!error) {
            resolve({ ok: true, stdout: outText, stderr: errText });
            return;
          }
          const execErr = error as NodeExecError;
          if (execErr.code === "ENOENT") {
            resolve({
              ok: false,
              kind: "binary_not_found",
              exitCode: null,
              stdout: outText,
              stderr: errText,
              message: `Could not find '${executable}' on PATH.`,
            });
            return;
          }
          if (
            execErr.name === "AbortError" ||
            execErr.code === "ABORT_ERR" ||
            options.signal?.aborted
          ) {
            resolve({
              ok: false,
              kind: "aborted",
              exitCode: null,
              stdout: outText,
              stderr: errText,
              message: "Cockpit command cancelled.",
            });
            return;
          }
          if (execErr.code === "ERR_CHILD_PROCESS_STDIO_MAXBUFFER") {
            resolve({
              ok: false,
              kind: "output_too_large",
              exitCode: null,
              stdout: outText,
              stderr: errText,
              message: `Cockpit output exceeded the ${options.maxBufferBytes} byte read bound.`,
            });
            return;
          }
          if (execErr.code === "ETIMEDOUT" || (execErr.killed && execErr.signal)) {
            resolve({
              ok: false,
              kind: "timeout",
              exitCode: null,
              stdout: outText,
              stderr: errText,
              message: `Cockpit command timed out after ${options.timeoutMs} ms.`,
            });
            return;
          }
          const exitCode = typeof execErr.code === "number" ? execErr.code : null;
          const detail = clipText(errText) || execErr.message || "Command failed.";
          resolve({
            ok: false,
            kind: "exit_error",
            exitCode,
            stdout: outText,
            stderr: errText,
            message: detail,
          });
        },
      );
    } catch (err) {
      const detail = err instanceof Error ? err.message : String(err);
      resolve({
        ok: false,
        kind: "exit_error",
        exitCode: null,
        stdout: "",
        stderr: "",
        message: detail,
      });
    }
  });
};

function makeError(
  code: CockpitErrorCode,
  message: string,
  extra: Partial<Omit<CockpitError, "code" | "message">> = {},
): CockpitError {
  return {
    code,
    message,
    exit_code: extra.exit_code ?? null,
    stderr: extra.stderr ?? null,
    reported_schema_version: extra.reported_schema_version ?? null,
    supported_schema_version: extra.supported_schema_version ?? null,
    self_update: extra.self_update ?? null,
  };
}

function analyzeInstallOutput(stdout: string): {
  updated: boolean;
  hasFailure: boolean;
  failureSummary: string;
} {
  const lines = stdout
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
  const failedLines = lines.filter((line) => line.startsWith("failed ") || line === "failed");
  const extensionLines = lines.filter((line) => line.includes(".pi/extensions/"));
  const updated = extensionLines.some(
    (line) => line.startsWith("updated ") || line.startsWith("installed "),
  );
  return {
    updated,
    hasFailure: failedLines.length > 0,
    failureSummary: clipText(failedLines.join("; ")),
  };
}

function formatMismatchMessage(
  label: "schema_version" | "protocol_version",
  reportedVersion: number,
  supportedVersion: number,
  outcome: SelfUpdateOutcome,
): string {
  const subject = label === "protocol_version" ? "Host protocol_version" : "Read envelope schema_version";
  const prefix = `${subject} ${reportedVersion} does not match supported version ${supportedVersion}.`;
  if (outcome.skipped_already_attempted) {
    const suffix = outcome.residual_incompatibility
      ? "Run /reload in Pi, or upgrade workflow-cockpit if incompatibility persists."
      : "Run /reload in Pi to load the updated extension.";
    return `${prefix} Self-update was already attempted in this session. ${suffix}`;
  }
  if (!outcome.ok) {
    return `${prefix} Automatic 'workflow-cockpit install' failed (${outcome.error ?? "unknown error"}); residual incompatibility remains. Resolve the install error or upgrade workflow-cockpit, then run /reload in Pi.`;
  }
  if (outcome.updated) {
    return `${prefix} Ran 'workflow-cockpit install' to update managed extension artifacts; run /reload in Pi to load the updated extension.`;
  }
  return `${prefix} Ran 'workflow-cockpit install', but managed extension artifacts were unchanged (residual incompatibility). Run /reload in Pi or align your workflow-cockpit installation.`;
}

export type VersionMismatchUpdateResult = {
  outcome: SelfUpdateOutcome;
  message: string;
  exitCode: number | null;
  stderr: string | null;
};

async function runSelfUpdateInstall(
  cwd: string,
  executable: string,
  runner: CommandRunner,
  options: ReadFileViewOptions,
): Promise<{ outcome: SelfUpdateOutcome; exitCode: number | null; stderr: string | null }> {
  const installResult = await runner(executable, ["install"], {
    cwd,
    timeoutMs: options.installTimeoutMs ?? DEFAULT_INSTALL_TIMEOUT_MS,
    maxBufferBytes: options.maxBufferBytes ?? DEFAULT_MAX_BUFFER_BYTES,
    signal: options.signal,
  });

  if (!installResult.ok) {
    return {
      outcome: {
        attempted: true,
        ok: false,
        updated: false,
        reload_required: false,
        residual_incompatibility: true,
        skipped_already_attempted: false,
        output: clipText(installResult.stdout),
        error: clipText(installResult.message),
      },
      exitCode: installResult.exitCode,
      stderr: clipText(installResult.stderr) || null,
    };
  }

  const analysis = analyzeInstallOutput(installResult.stdout);
  const clippedOut = clipText(installResult.stdout);
  if (analysis.hasFailure) {
    return {
      outcome: {
        attempted: true,
        ok: false,
        updated: analysis.updated,
        reload_required: analysis.updated,
        residual_incompatibility: true,
        skipped_already_attempted: false,
        output: clippedOut,
        error: analysis.failureSummary || "install reported an artifact failure",
      },
      exitCode: null,
      stderr: null,
    };
  }

  return {
    outcome: {
      attempted: true,
      ok: true,
      updated: analysis.updated,
      reload_required: true,
      residual_incompatibility: !analysis.updated,
      skipped_already_attempted: false,
      output: clippedOut,
    },
    exitCode: null,
    stderr: null,
  };
}

/**
 * Shared ADR-0017 once-per-session self-update handler for both read-envelope
 * ``schema_version`` and headless-host ``protocol_version`` mismatches.
 */
export async function runVersionMismatchSelfUpdate(
  cwd: string,
  label: "schema_version" | "protocol_version",
  reportedVersion: number,
  supportedVersion: number,
  options: ReadFileViewOptions = {},
): Promise<VersionMismatchUpdateResult> {
  const runner = options.runner ?? defaultCommandRunner;
  const executable = resolveExecutable(options.executable);
  const session = options.session;
  let exitCode: number | null = null;
  let stderr: string | null = null;

  const executeInstall = async (): Promise<SelfUpdateOutcome> => {
    const attempt = await runSelfUpdateInstall(cwd, executable, runner, options);
    exitCode = attempt.exitCode;
    stderr = attempt.stderr;
    return attempt.outcome;
  };

  const runResult = session
    ? await session.runSelfUpdateOnce(executeInstall)
    : { outcome: await executeInstall(), alreadyAttempted: false };

  const outcome: SelfUpdateOutcome = runResult.alreadyAttempted
    ? {
        ...runResult.outcome,
        reload_required: true,
        skipped_already_attempted: true,
      }
    : runResult.outcome;

  return {
    outcome,
    message: formatMismatchMessage(label, reportedVersion, supportedVersion, outcome),
    exitCode,
    stderr,
  };
}

async function handleSchemaMismatch(
  cwd: string,
  reportedVersion: number,
  supportedVersion: number,
  options: ReadFileViewOptions,
): Promise<CockpitError> {
  const update = await runVersionMismatchSelfUpdate(
    cwd,
    "schema_version",
    reportedVersion,
    supportedVersion,
    options,
  );
  return makeError("schema_mismatch", update.message, {
    exit_code: update.exitCode,
    stderr: update.stderr,
    reported_schema_version: reportedVersion,
    supported_schema_version: supportedVersion,
    self_update: update.outcome,
  });
}

/**
 * Execute ``workflow-cockpit context --json [--file <path>]`` and validate the
 * returned read envelope.
 */
export async function readFileView(
  cwd: string,
  options: ReadFileViewOptions = {},
): Promise<FileViewReadResult> {
  const runner = options.runner ?? defaultCommandRunner;
  const executable = resolveExecutable(options.executable);
  const args = ["context", "--json"];

  if (options.filePath !== undefined) {
    if (options.filePath.length === 0 || options.filePath.includes("\0")) {
      return {
        ok: false,
        error: makeError("invalid_argument", "Feature File path must be a non-empty string."),
      };
    }
    args.push("--file", options.filePath);
  }

  const outcome = await runner(executable, args, {
    cwd,
    timeoutMs: options.timeoutMs ?? DEFAULT_READ_TIMEOUT_MS,
    maxBufferBytes: options.maxBufferBytes ?? DEFAULT_MAX_BUFFER_BYTES,
    signal: options.signal,
  });

  if (!outcome.ok) {
    const codeMap: Record<typeof outcome.kind, CockpitErrorCode> = {
      binary_not_found: "binary_not_found",
      timeout: "timeout",
      aborted: "aborted",
      output_too_large: "output_too_large",
      exit_error: "cli_error",
    };
    return {
      ok: false,
      error: makeError(codeMap[outcome.kind], clipText(outcome.message), {
        exit_code: outcome.exitCode,
        stderr: clipText(outcome.stderr) || null,
      }),
    };
  }

  let parsedJson: unknown;
  try {
    parsedJson = JSON.parse(outcome.stdout);
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    return {
      ok: false,
      error: makeError(
        "malformed_json",
        `workflow-cockpit context --json emitted invalid JSON: ${detail}`,
      ),
    };
  }

  const validated = parseReadEnvelope(parsedJson);
  if (validated.ok) {
    return { ok: true, envelope: validated.envelope };
  }

  if (validated.kind === "schema_mismatch") {
    const mismatchError = await handleSchemaMismatch(
      cwd,
      validated.reportedVersion,
      validated.supportedVersion,
      options,
    );
    return { ok: false, error: mismatchError };
  }

  return {
    ok: false,
    error: makeError("malformed_envelope", validated.message, {
      supported_schema_version: SUPPORTED_SCHEMA_VERSION,
    }),
  };
}
