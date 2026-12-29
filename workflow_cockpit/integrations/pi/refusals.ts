/**
 * Structured lifecycle errors and actionable refusal copy (settled Q2 of #34).
 *
 * Maps host protocol error codes (ADR-0016) and local preflight guards
 * (``ui_required``, ``claim_live_foreign``, ``run_id_mismatch``,
 * ``undeclared_option``, ``capability_missing``, ``protocol_mismatch``) onto a
 * uniform JSON-serializable error payload with concrete next steps.
 */

import type { SelfUpdateOutcome } from "./session.ts";

export type LifecycleErrorCode =
  | "claim_live_foreign"
  | "run_in_progress"
  | "host_already_running"
  | "undeclared_option"
  | "stale_token"
  | "gate_not_open"
  | "socket_path_too_long"
  | "ui_required"
  | "run_id_mismatch"
  | "run_missing"
  | "run_not_paused"
  | "run_not_failed"
  | "resume_unavailable"
  | "capability_missing"
  | "protocol_mismatch"
  | "validation_failed"
  | "host_unavailable"
  | "bad_request"
  | "unknown_op"
  | "user_only";

export type LifecycleError = {
  code: LifecycleErrorCode;
  message: string;
  action: string;
  details: Record<string, unknown> | null;
  self_update?: SelfUpdateOutcome | null;
};

export type WireHostError = {
  code: string;
  message: string;
  action?: string;
  details?: Record<string, unknown>;
};

export function uiRequiredRefusal(operation: string): LifecycleError {
  return {
    code: "ui_required",
    message: `${operation} requires interactive user confirmation and cannot run in non-UI (print/JSON) mode.`,
    action: "Run in interactive Pi TUI or RPC mode so the user can confirm this lifecycle action.",
    details: { operation },
  };
}

export function capabilityMissingRefusal(capability: string): LifecycleError {
  return {
    code: "capability_missing",
    message: `This Pi build lacks ${capability}`,
    action: `Upgrade Pi to a build that provides ctx.ui.${capability}, or use the Workflow Cockpit TUI directly.`,
    details: { capability },
  };
}

export function foreignOwnerRefusal(runId: string): LifecycleError {
  return {
    code: "claim_live_foreign",
    message: `Run '${runId}' is currently owned by another live Cockpit surface (such as the Textual TUI).`,
    action:
      "Switch to that live Cockpit surface to decide or abort the run, or close it once the run is paused before adopting here.",
    details: { run_id: runId, owner: "live_foreign" },
  };
}

export function runInProgressRefusal(
  runId: string,
  status?: string | null,
  action?: string,
): LifecycleError {
  const statusNote = status ? ` (${status})` : "";
  return {
    code: "run_in_progress",
    message: `A non-terminal workflow run '${runId}'${statusNote} is already in progress in this worktree.`,
    action:
      action ||
      "Finish, decide, or abort the current run before starting another workflow in this worktree.",
    details: { run_id: runId, status: status ?? null },
  };
}

export function undeclaredOptionRefusal(
  option: string,
  declaredOptions: readonly string[],
): LifecycleError {
  const rendered = declaredOptions.length > 0 ? declaredOptions.join(" | ") : "(none declared)";
  return {
    code: "undeclared_option",
    message: `Option '${option}' is not one of the gate's declared options (${rendered}).`,
    action: `Choose one of the exact declared options: ${rendered}.`,
    details: { option, options: [...declaredOptions] },
  };
}

export function runIdMismatchRefusal(
  expectedRunId: string,
  actualRunId: string | null,
): LifecycleError {
  const detail = actualRunId
    ? `Run '${expectedRunId}' does not match the host-owned run '${actualRunId}'.`
    : `No host-owned run matches '${expectedRunId}' in this worktree.`;
  return {
    code: "run_id_mismatch",
    message: detail,
    action: actualRunId
      ? `Read cockpit_status and target the active host-owned run '${actualRunId}'.`
      : "Read cockpit_status to inspect the current run and owner before retrying.",
    details: { expected_run_id: expectedRunId, actual_run_id: actualRunId },
  };
}

export function staleTokenRefusal(message?: string): LifecycleError {
  return {
    code: "stale_token",
    message: message || "The gate changed before your decision was submitted (stale token).",
    action: "Read cockpit_gate again to get the current gate state and confirm again.",
    details: null,
  };
}

export function gateNotOpenRefusal(message?: string, blockedReason?: string): LifecycleError {
  const base = message || "The run is not currently at an open selectable gate.";
  const full = blockedReason ? `${base} (${blockedReason})` : base;
  return {
    code: "gate_not_open",
    message: full,
    action: blockedReason
      ? "This gate cannot be decided here; only Abort is available."
      : "Read cockpit_status or cockpit_gate until the run pauses at a selectable gate.",
    details: blockedReason ? { blocked_reason: blockedReason } : null,
  };
}

export function socketPathTooLongRefusal(message?: string, details?: Record<string, unknown>): LifecycleError {
  return {
    code: "socket_path_too_long",
    message: message || "The worktree path is too long for a Unix domain socket.",
    action: "Move or clone the worktree to a shorter filesystem path so .workflow-cockpit.sock fits under 104 bytes.",
    details: details ?? null,
  };
}

export function runMissingRefusal(runId?: string | null): LifecycleError {
  return {
    code: "run_missing",
    message: runId
      ? `Run '${runId}' was not found as the active persisted run in this worktree.`
      : "No persisted workflow run exists in this worktree.",
    action: "Read cockpit_status to inspect the current run pointer before retrying.",
    details: { run_id: runId ?? null },
  };
}

export function runNotPausedRefusal(runId: string, status: string | null): LifecycleError {
  const statusLabel = status ?? "unknown";
  const action =
    status === "failed"
      ? "Run /spec-kit-cockpit resume directly as the user to adopt and resume a failed run."
      : "Only a paused run can be adopted; inspect cockpit_status to review this run.";
  return {
    code: "run_not_paused",
    message: `Run '${runId}' cannot be adopted because its persisted status is '${statusLabel}' (only 'paused' runs can be adopted).`,
    action,
    details: { run_id: runId, status: statusLabel },
  };
}

export function runNotFailedRefusal(runId: string, status: string | null): LifecycleError {
  const statusLabel = status ?? "unknown";
  const action =
    status === "paused"
      ? "Run /spec-kit-cockpit adopt or /spec-kit-cockpit decide to continue a paused run."
      : "Only a failed run can be resumed via /spec-kit-cockpit resume.";
  return {
    code: "run_not_failed",
    message: `Run '${runId}' cannot be resumed because its persisted status is '${statusLabel}' (only 'failed' runs can be resumed).`,
    action,
    details: { run_id: runId, status: statusLabel },
  };
}

export function resumeUnavailableRefusal(runId: string, reason?: string): LifecycleError {
  return {
    code: "resume_unavailable",
    message: reason
      ? `Run '${runId}' is not currently resumable: ${reason}`
      : `Run '${runId}' does not have an available resume token.`,
    action: "Inspect cockpit_status and resolve the blocker before retrying /spec-kit-cockpit resume.",
    details: { run_id: runId, reason: reason ?? "" },
  };
}

export function mapWireHostError(
  wire: WireHostError,
  fallbackRunId?: string | null,
): LifecycleError {
  const details = wire.details && typeof wire.details === "object" ? wire.details : null;
  switch (wire.code) {
    case "claim_live_foreign": {
      const runId =
        (typeof details?.run_id === "string" && details.run_id) || fallbackRunId || "current run";
      return foreignOwnerRefusal(runId);
    }
    case "run_in_progress": {
      const runId =
        (typeof details?.run_id === "string" && details.run_id) || fallbackRunId || "current run";
      const status = typeof details?.status === "string" ? details.status : null;
      return {
        code: "run_in_progress",
        message: wire.message || runInProgressRefusal(runId, status).message,
        action: wire.action || runInProgressRefusal(runId, status).action,
        details: details ?? { run_id: runId, status },
      };
    }
    case "host_already_running":
      return {
        code: "host_already_running",
        message: wire.message || "A headless host is already serving this worktree.",
        action: wire.action || "Connect to the running host instead of starting a second one.",
        details,
      };
    case "undeclared_option": {
      const opts = Array.isArray(details?.options)
        ? details.options.filter((v): v is string => typeof v === "string")
        : [];
      return {
        code: "undeclared_option",
        message: wire.message || "That option is not one of the gate's declared options.",
        action:
          wire.action ||
          (opts.length > 0
            ? `Choose one of the exact declared options: ${opts.join(" | ")}.`
            : "Choose one of the gate's declared options."),
        details,
      };
    }
    case "stale_token":
      return staleTokenRefusal(wire.message);
    case "gate_not_open":
      return gateNotOpenRefusal(wire.message);
    case "socket_path_too_long":
      return socketPathTooLongRefusal(wire.message, details ?? undefined);
    case "unknown_op":
    case "run_id_mismatch":
    case "bad_request":
    case "user_only":
      return {
        code: wire.code,
        message: wire.message || "The Cockpit host refused the request.",
        action: wire.action || "Read cockpit_status and retry.",
        details,
      };
    default:
      return {
        code: "bad_request",
        message: wire.message || `Host refused request (${wire.code}).`,
        action: wire.action || "Read cockpit_status and retry.",
        details: details ?? { host_code: wire.code },
      };
  }
}

export function formatLifecycleErrorText(error: LifecycleError): string {
  const lines = [`[owner view] Cockpit refusal (${error.code}): ${error.message}`];
  if (error.action) {
    lines.push(`Next step: ${error.action}`);
  }
  return lines.join("\n");
}
