/**
 * Wire types, 1 MiB bounded line framing (``FrameDecoder``), and worktree
 * socket-path discovery for the Workflow Cockpit headless host (ADR-0016,
 * ``protocol_version = 2``).
 *
 * Pure framing & types live apart from socket I/O so framing rules stay small
 * and directly testable without opening a socket.
 */

import fs from "node:fs";
import path from "node:path";
import type { WireHostError } from "./refusals.ts";

export const SUPPORTED_PROTOCOL_VERSION = 2 as const;
export const SOCKET_NAME = ".workflow-cockpit.sock" as const;
export const MAX_LINE_BYTES = 1024 * 1024;
export const VIEW_OWNER = "owner" as const;

export type HostWorkflowEntry = {
  id: string;
  name: string;
  version: string;
  description: string;
  enabled: boolean;
};

export type HostValidateResult = {
  workflow_id: string;
  values: Record<string, unknown>;
  errors: Record<string, string>;
  valid: boolean;
};

export type HostRunSummary = {
  run_id: string;
  workflow_id: string;
  workflow_name: string;
  status: string;
  engine_status: string | null;
  current_step_id: string | null;
  branch: string | null;
  process_live: boolean;
  adopted: boolean;
  read_only: boolean;
};

/** Compare session outcomes with the persisted status vocabulary, not a previous attempt's engine_status. */
export function hostRunStatus(run: HostRunSummary): string {
  switch (run.status) {
    case "success": return "completed";
    case "failure": return "failed";
    case "abort": return "aborted";
    default: return run.status;
  }
}

export type HostGateLedger = {
  state: string;
  acknowledged: string;
  reason: string;
  reason_kind: string;
};

export type HostGatePayload = {
  id: string | null;
  runtime_step_id: string | null;
  message: string;
  options: string[];
  on_reject: string | null;
  scope_path: string[];
  token: string | null;
  ledger: HostGateLedger;
  selectable: boolean;
  blocked: boolean;
};

export type HostResumeAffordance = {
  available: boolean;
  reason: string;
  step_id: string | null;
  step_label: string;
  token: string | null;
};

export type HostStatusResult = {
  host: Record<string, unknown>;
  claim: string;
  run: HostRunSummary | null;
  resume: HostResumeAffordance | null;
  user_only: boolean;
};

export type HostResumeResult = {
  run: HostRunSummary | null;
  user_only: boolean;
  reason: string;
};

export type HostAbortResult = {
  run: HostRunSummary | null;
  abort: {
    signalled: boolean;
    reaped: boolean;
    escalation: string | null;
  };
};

export type HostEvent =
  | {
      event: "status_changed";
      seq: number;
      protocol_version: number;
      data: { run_id: string; status: string | null; current_step_id: string | null };
    }
  | {
      event: "gate_open";
      seq: number;
      protocol_version: number;
      data: { run_id: string; gate: HostGatePayload | null };
    }
  | {
      event: "terminal";
      seq: number;
      protocol_version: number;
      data: { run: HostRunSummary | null };
    };

export type DecodedFrame = { line: string } | { oversized: true };

/** Bounded line splitter matching ``workflow_cockpit/host/protocol.py`` (1 MiB). */
export class FrameDecoder {
  private readonly maxBytes: number;
  private buffer: Buffer<ArrayBufferLike> = Buffer.alloc(0);
  private dropping = false;

  constructor(maxBytes: number = MAX_LINE_BYTES) {
    this.maxBytes = maxBytes;
  }

  feed(chunk: Buffer | string): DecodedFrame[] {
    const incoming = typeof chunk === "string" ? Buffer.from(chunk, "utf8") : chunk;
    this.buffer = this.buffer.length === 0 ? incoming : Buffer.concat([this.buffer, incoming]);
    const frames: DecodedFrame[] = [];

    while (true) {
      const nl = this.buffer.indexOf(0x0a);
      if (nl === -1) {
        if (this.buffer.length > this.maxBytes) {
          this.buffer = Buffer.alloc(0);
          if (!this.dropping) {
            this.dropping = true;
            frames.push({ oversized: true });
          }
        }
        break;
      }
      const lineBuf = this.buffer.subarray(0, nl);
      this.buffer = this.buffer.subarray(nl + 1);
      if (this.dropping) {
        this.dropping = false;
        continue;
      }
      if (lineBuf.length > this.maxBytes) {
        frames.push({ oversized: true });
        continue;
      }
      frames.push({ line: lineBuf.toString("utf8") });
    }
    return frames;
  }
}

/** Walk upward from ``cwd`` for ``.specify/`` so ``.workflow-cockpit.sock`` resolves at worktree root. */
export function resolveProjectRoot(cwd: string): string {
  let current = path.resolve(cwd || process.cwd());
  while (true) {
    try {
      if (fs.statSync(path.join(current, ".specify")).isDirectory()) {
        return current;
      }
    } catch {
      // keep walking upward
    }
    const parent = path.dirname(current);
    if (parent === current) return path.resolve(cwd || process.cwd());
    current = parent;
  }
}

export function socketPathFor(cwd: string): string {
  return path.join(resolveProjectRoot(cwd), SOCKET_NAME);
}

/** Extract a structured ``HostError`` emitted on stderr by ``workflow-cockpit serve``. */
export function parseServeError(stderr: string): WireHostError | null {
  const trimmed = stderr.trim();
  if (!trimmed.startsWith("{")) return null;
  try {
    const parsed = JSON.parse(trimmed) as { error?: unknown };
    const err = parsed?.error;
    if (
      err &&
      typeof err === "object" &&
      !Array.isArray(err) &&
      typeof (err as Record<string, unknown>).code === "string"
    ) {
      return err as WireHostError;
    }
  } catch {
    return null;
  }
  return null;
}
