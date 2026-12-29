/**
 * Unix-socket client for the Workflow Cockpit headless host
 * (``<worktree>/.workflow-cockpit.sock``, ADR-0016, ``protocol_version = 2``).
 *
 * Spawns ``workflow-cockpit serve`` on demand via ``execFile`` (never spawns
 * ``specify`` and never signals any PID), recovers cleanly on
 * ``host_already_running``, checks ``protocol_version`` with ADR-0017
 * once-per-session self-update, and closes ONLY the client socket on
 * ``disconnect()`` so the detached host keeps owning live runs.
 */

import net from "node:net";
import {
  FrameDecoder,
  MAX_LINE_BYTES,
  SOCKET_NAME,
  SUPPORTED_PROTOCOL_VERSION,
  VIEW_OWNER,
  parseServeError,
  resolveProjectRoot,
  socketPathFor,
  type DecodedFrame,
  type HostAbortResult,
  type HostEvent,
  type HostGateLedger,
  type HostGatePayload,
  type HostResumeAffordance,
  type HostResumeResult,
  type HostRunSummary,
  type HostStatusResult,
  type HostValidateResult,
  type HostWorkflowEntry,
} from "./host_protocol.ts";
import {
  DEFAULT_MAX_BUFFER_BYTES,
  defaultCommandRunner,
  resolveExecutable,
  runVersionMismatchSelfUpdate,
  type CommandRunner,
} from "./reader.ts";
import {
  mapWireHostError,
  type LifecycleError,
  type WireHostError,
} from "./refusals.ts";
import type { SessionLifecycleState } from "./session.ts";

export {
  FrameDecoder,
  MAX_LINE_BYTES,
  SOCKET_NAME,
  SUPPORTED_PROTOCOL_VERSION,
  VIEW_OWNER,
  resolveProjectRoot,
  socketPathFor,
};
export type {
  HostAbortResult,
  HostEvent,
  HostGateLedger,
  HostGatePayload,
  HostResumeAffordance,
  HostResumeResult,
  HostRunSummary,
  HostStatusResult,
  HostValidateResult,
  HostWorkflowEntry,
};

const DEFAULT_REQUEST_TIMEOUT_MS = 15_000;
const DEFAULT_SERVE_TIMEOUT_MS = 20_000;
const DEFAULT_CONNECT_TIMEOUT_MS = 1_500;

export type HostResult<T> = { ok: true; value: T } | { ok: false; error: LifecycleError };

export type HostClientOptions = {
  session: SessionLifecycleState;
  executable?: string;
  runner?: CommandRunner;
  requestTimeoutMs?: number;
  serveTimeoutMs?: number;
  connectTimeoutMs?: number;
  installTimeoutMs?: number;
  maxBufferBytes?: number;
  onEvent?: (event: HostEvent) => void;
  onConnectionChange?: (connected: boolean) => void;
  onProtocolMismatch?: (error: LifecycleError) => void;
};

type PendingRequest = {
  resolve: (result: HostResult<Record<string, unknown>>) => void;
  timer: ReturnType<typeof setTimeout>;
};

export type CockpitHostClient = {
  readonly connected: boolean;
  readonly connectedSocketPath: string | null;
  probeAndConnect(cwd: string): Promise<boolean>;
  ensureConnected(cwd: string): Promise<HostResult<true>>;
  disconnect(): void;
  list(cwd: string): Promise<HostResult<{ workflows: HostWorkflowEntry[] }>>;
  validate(
    cwd: string,
    workflowId: string,
    values?: Record<string, string>,
  ): Promise<HostResult<HostValidateResult>>;
  status(cwd: string): Promise<HostResult<HostStatusResult>>;
  gate(cwd: string): Promise<HostResult<{ gate: HostGatePayload }>>;
  start(
    cwd: string,
    workflowId: string,
    values?: Record<string, unknown>,
  ): Promise<HostResult<{ run: HostRunSummary | null }>>;
  decide(
    cwd: string,
    option: string,
    token: string,
  ): Promise<HostResult<{ run: HostRunSummary | null; option: string }>>;
  abort(cwd: string, runId: string): Promise<HostResult<HostAbortResult>>;
  adopt(cwd: string, runId: string): Promise<HostResult<{ run: HostRunSummary | null }>>;
  resume(cwd: string, token: string): Promise<HostResult<HostResumeResult>>;
};

export function createCockpitHostClient(options: HostClientOptions): CockpitHostClient {
  const requestTimeoutMs = options.requestTimeoutMs ?? DEFAULT_REQUEST_TIMEOUT_MS;
  const serveTimeoutMs = options.serveTimeoutMs ?? DEFAULT_SERVE_TIMEOUT_MS;
  const connectTimeoutMs = options.connectTimeoutMs ?? DEFAULT_CONNECT_TIMEOUT_MS;

  let socket: net.Socket | null = null;
  let connecting: { path: string; client: net.Socket; promise: Promise<boolean> } | null = null;
  let generation = 0;
  let verified = false;
  let connectedPath: string | null = null;
  let connectedCwd: string | null = null;
  let decoder = new FrameDecoder(MAX_LINE_BYTES);
  let nextId = 1;
  const pending = new Map<string, PendingRequest>();

  const failAllPending = (error: LifecycleError): void => {
    for (const [id, entry] of pending) {
      clearTimeout(entry.timer);
      pending.delete(id);
      entry.resolve({ ok: false, error });
    }
  };

  const cleanupSocket = (reasonError?: LifecycleError): void => {
    generation += 1;
    connecting?.client.destroy();
    connecting = null;
    verified = false;
    const wasConnected = socket !== null;
    const current = socket;
    socket = null;
    connectedPath = null;
    connectedCwd = null;
    decoder = new FrameDecoder(MAX_LINE_BYTES);
    if (current) {
      current.removeAllListeners();
      current.destroy();
    }
    failAllPending(
      reasonError ?? {
        code: "host_unavailable",
        message: "Connection to the Workflow Cockpit host closed.",
        action: "Retry the action or inspect cockpit_status.",
        details: null,
      },
    );
    if (wasConnected) {
      options.onConnectionChange?.(false);
    }
  };

  const handleProtocolMismatch = async (reportedVersion: number, cwd: string): Promise<LifecycleError> => {
    const update = await runVersionMismatchSelfUpdate(
      cwd,
      "protocol_version",
      reportedVersion,
      SUPPORTED_PROTOCOL_VERSION,
      {
        session: options.session,
        executable: options.executable,
        runner: options.runner,
        installTimeoutMs: options.installTimeoutMs,
        maxBufferBytes: options.maxBufferBytes,
      },
    );
    const error: LifecycleError = {
      code: "protocol_mismatch",
      message: update.message,
      action: update.outcome.residual_incompatibility
        ? "Run /reload in Pi or align your workflow-cockpit installation."
        : "Run /reload in Pi to load the updated extension.",
      details: {
        reported_protocol_version: reportedVersion,
        supported_protocol_version: SUPPORTED_PROTOCOL_VERSION,
      },
      self_update: update.outcome,
    };
    cleanupSocket(error);
    options.onProtocolMismatch?.(error);
    return error;
  };

  const handleFrame = (frame: DecodedFrame): void => {
    if ("oversized" in frame) {
      failAllPending({
        code: "bad_request",
        message: `Host frame exceeded the ${MAX_LINE_BYTES} byte read bound.`,
        action: "Reconnect and retry.",
        details: null,
      });
      return;
    }
    const trimmed = frame.line.trim();
    if (!trimmed) return;
    let msg: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(trimmed);
      if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) return;
      msg = parsed as Record<string, unknown>;
    } catch {
      return;
    }

    const version = msg.protocol_version;
    if (version !== SUPPORTED_PROTOCOL_VERSION) {
      void handleProtocolMismatch(typeof version === "number" ? version : 0, connectedCwd || process.cwd());
      return;
    }
    verified = true;

    if (typeof msg.event === "string" && !("id" in msg)) {
      if (
        msg.event === "status_changed" ||
        msg.event === "gate_open" ||
        msg.event === "terminal"
      ) {
        options.onEvent?.(msg as unknown as HostEvent);
      }
      return;
    }

    const id = typeof msg.id === "string" ? msg.id : null;
    if (id === null) return;
    const entry = pending.get(id);
    if (!entry) return;
    clearTimeout(entry.timer);
    pending.delete(id);

    if (msg.ok === true) {
      const result =
        typeof msg.result === "object" && msg.result !== null && !Array.isArray(msg.result)
          ? (msg.result as Record<string, unknown>)
          : {};
      entry.resolve({ ok: true, value: result });
      return;
    }
    const rawErr =
      typeof msg.error === "object" && msg.error !== null && !Array.isArray(msg.error)
        ? (msg.error as WireHostError)
        : { code: "bad_request", message: "Host returned an error." };
    entry.resolve({ ok: false, error: mapWireHostError(rawErr) });
  };

  const connectSocket = (targetSocketPath: string, cwd: string): Promise<boolean> => {
    if (socket !== null && !socket.destroyed && connectedPath === targetSocketPath) {
      return Promise.resolve(true);
    }
    if (connecting?.path === targetSocketPath) return connecting.promise;
    if (socket !== null || connecting !== null) cleanupSocket();

    const client = net.createConnection({ path: targetSocketPath });
    const promise = new Promise<boolean>((resolve) => {
      let settled = false;
      const fail = () => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        if (connecting?.client === client) connecting = null;
        client.destroy();
        resolve(false);
      };
      const timer = setTimeout(fail, connectTimeoutMs);
      timer.unref?.();
      client.once("error", fail);
      client.once("close", fail);

      client.once("connect", () => {
        if (connecting?.client !== client || client.destroyed) return fail();
        connecting = null;
        settled = true;
        clearTimeout(timer);
        client.unref();
        socket = client;
        connectedPath = targetSocketPath;
        connectedCwd = cwd;
        decoder = new FrameDecoder(MAX_LINE_BYTES);

        client.on("data", (chunk: Buffer) => {
          for (const frame of decoder.feed(chunk)) handleFrame(frame);
        });
        client.on("close", () => {
          if (socket === client) cleanupSocket();
        });
        client.on("error", () => {
          if (socket === client) cleanupSocket();
        });

        options.onConnectionChange?.(true);
        resolve(true);
      });
    });
    connecting = { path: targetSocketPath, client, promise };
    return promise;
  };

  const probeAndConnect = (cwd: string): Promise<boolean> => connectSocket(socketPathFor(cwd), cwd);

  const ensureConnected = async (cwd: string): Promise<HostResult<true>> => {
    const sockPath = socketPathFor(cwd);
    const probe = connectSocket(sockPath, cwd);
    const expected = generation;
    const cancelled = {
      ok: false,
      error: { code: "host_unavailable", message: "Host connection cancelled.", action: "Retry.", details: null },
    } as const;
    const connected = await probe;
    if (generation !== expected) return cancelled;
    if (connected) return { ok: true, value: true };

    const runner = options.runner ?? defaultCommandRunner;
    const executable = resolveExecutable(options.executable);
    const serveOutcome = await runner(executable, ["serve"], {
      cwd,
      timeoutMs: serveTimeoutMs,
      maxBufferBytes: options.maxBufferBytes ?? DEFAULT_MAX_BUFFER_BYTES,
    });
    if (generation !== expected) return cancelled;

    if (!serveOutcome.ok) {
      const wireErr = parseServeError(serveOutcome.stderr);
      if (wireErr?.code === "host_already_running" && (await connectSocket(sockPath, cwd))) {
        return { ok: true, value: true };
      }
      if (wireErr) return { ok: false, error: mapWireHostError(wireErr) };
      return {
        ok: false,
        error: {
          code: "host_unavailable",
          message: `Failed to start Workflow Cockpit host: ${serveOutcome.message}`,
          action: "Ensure workflow-cockpit is installed and run inside an initialized Spec Kit worktree.",
          details: { exit_code: serveOutcome.exitCode },
        },
      };
    }

    if (await connectSocket(sockPath, cwd)) return { ok: true, value: true };
    return {
      ok: false,
      error: {
        code: "host_unavailable",
        message: `Workflow Cockpit host started but socket ${sockPath} did not accept a connection.`,
        action: "Retry the action or set WORKFLOW_COCKPIT_DEBUG_LOG to inspect host diagnostics.",
        details: { socket: sockPath },
      },
    };
  };

  const requestOp = async <T>(
    cwd: string,
    op: string,
    args?: Record<string, unknown>,
  ): Promise<HostResult<T>> => {
    const sockPath = socketPathFor(cwd);
    // Older hosts mutate on validate and ignore run_id on abort. Never replay on an unverified socket.
    if (["validate", "start", "abort"].includes(op) && (!verified || connectedPath !== sockPath || socket?.destroyed)) {
      return {
        ok: false,
        error: {
          code: "host_unavailable",
          message: "The verified host connection closed.",
          action: "Read cockpit_status and retry the action.",
          details: null,
        },
      };
    }
    if (
      (socket === null || socket.destroyed || connectedPath !== sockPath) &&
      !(await connectSocket(sockPath, cwd))
    ) {
      return {
        ok: false,
        error: {
          code: "host_unavailable",
          message: "No live Workflow Cockpit host is serving this worktree.",
          action: "Start a run or read cockpit_status (file view) to inspect persisted run state.",
          details: { socket: sockPath },
        },
      };
    }

    const active = socket;
    if (!active || active.destroyed || connectedPath !== sockPath) {
      return {
        ok: false,
        error: {
          code: "host_unavailable",
          message: "Host socket is not connected.",
          action: "Retry the operation.",
          details: null,
        },
      };
    }

    const id = String(nextId++);
    const line = `${JSON.stringify(args ? { id, op, args } : { id, op })}\n`;
    if (Buffer.byteLength(line, "utf8") > MAX_LINE_BYTES) {
      return {
        ok: false,
        error: {
          code: "bad_request",
          message: `Request exceeds the ${MAX_LINE_BYTES} byte host framing bound.`,
          action: "Reduce input payload size and retry.",
          details: null,
        },
      };
    }

    return new Promise<HostResult<T>>((resolve) => {
      const timer = setTimeout(() => {
        pending.delete(id);
        resolve({
          ok: false,
          error: {
            code: "host_unavailable",
            message: `Host operation '${op}' timed out after ${requestTimeoutMs} ms.`,
            action: "Check cockpit_status and retry.",
            details: { op },
          },
        });
      }, requestTimeoutMs);
      timer.unref?.();

      pending.set(id, {
        resolve: resolve as (r: HostResult<Record<string, unknown>>) => void,
        timer,
      });
      active.write(line, "utf8", (err) => {
        if (!err) return;
        const entry = pending.get(id);
        if (!entry) return;
        clearTimeout(entry.timer);
        pending.delete(id);
        resolve({
          ok: false,
          error: {
            code: "host_unavailable",
            message: `Failed to write host request '${op}': ${err.message}`,
            action: "Reconnect and retry.",
            details: { op },
          },
        });
      });
    });
  };

  return {
    get connected() {
      return socket !== null && !socket.destroyed;
    },
    get connectedSocketPath() {
      return connectedPath;
    },
    probeAndConnect,
    ensureConnected,
    disconnect() {
      cleanupSocket();
    },
    list: (cwd) => requestOp<{ workflows: HostWorkflowEntry[] }>(cwd, "list"),
    validate: (cwd, workflowId, values = {}) =>
      requestOp<HostValidateResult>(cwd, "validate", { workflow_id: workflowId, values }),
    status: (cwd) => requestOp<HostStatusResult>(cwd, "status"),
    gate: (cwd) => requestOp<{ gate: HostGatePayload }>(cwd, "gate"),
    start: (cwd, workflowId, values = {}) =>
      requestOp<{ run: HostRunSummary | null }>(cwd, "start", { workflow_id: workflowId, values }),
    decide: (cwd, option, token) =>
      requestOp<{ run: HostRunSummary | null; option: string }>(cwd, "decide", { option, token }),
    abort: (cwd, runId) => requestOp<HostAbortResult>(cwd, "abort", { run_id: runId }),
    adopt: (cwd, runId) => requestOp<{ run: HostRunSummary | null }>(cwd, "adopt", { run_id: runId }),
    resume: (cwd, token) => requestOp<HostResumeResult>(cwd, "resume", { token }),
  };
}
