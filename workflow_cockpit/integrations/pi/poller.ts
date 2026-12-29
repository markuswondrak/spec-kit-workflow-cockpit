/**
 * Bounded non-overlapping file-view poller, widget controller, and deduplicated
 * human-facing gate notification manager.
 *
 * Exposes a host-event push seam (``applyEnvelope``, ``notifyGate``,
 * ``setHostConnected``) so PR #39 can drive the widget and notifications from
 * host-pushed events without rewriting rendering or deduplication logic.
 *
 * Never captures a stale ``ExtensionContext`` across sessions: session-bound UI
 * hooks are cleared idempotently in ``shutdown`` and replaced on ``bindSession``.
 */

import type { ExtensionContext } from "@earendil-works/pi-coding-agent";
import {
  hasDialogUI,
  safeNotify,
  safeSetWidget,
  type SafeNotifyResult,
  type SafeSetWidgetResult,
  type UIProbeContext,
} from "./capabilities.ts";
import type { ReadEnvelope } from "./envelope.ts";
import { readFileView, type CommandRunner } from "./reader.ts";
import { formatErrorText } from "./renderers.ts";
import type { SessionLifecycleState } from "./session.ts";
import {
  DEFAULT_RPC_WIDTH,
  WIDGET_KEY,
  createStatusWidgetFactory,
  renderWidgetLines,
  shouldClearWidget,
  widgetSignature,
  type WidgetViewMode,
} from "./widget.ts";

export const DEFAULT_POLL_INTERVAL_MS = 400;
export const MAX_NOTIFIED_GATES = 256;
const MIN_POLL_INTERVAL_MS = 50;

export type StatusControllerOptions = {
  session: SessionLifecycleState;
  executable?: string;
  runner?: CommandRunner;
  timeoutMs?: number;
  installTimeoutMs?: number;
  maxBufferBytes?: number;
  pollIntervalMs?: number;
  /** Disable automatic timer scheduling after ``bindSession`` (useful in unit tests). */
  disableAutoPoll?: boolean;
};

export type ApplyEnvelopeOptions = {
  /** Emit a gate-open toast if this gate occurrence has not been notified yet (default: true). */
  notifyGate?: boolean;
  /** Record the current gate occurrence as already surfaced to the user (e.g. via /spec-kit-cockpit). */
  markGateSeen?: boolean;
};

export type HostConnectionOptions = {
  /** True when the connected live host owns the current run (enables ``[owner view]``). */
  ownsRun?: boolean;
  /** Only a matching run can rely on host events instead of file polling. */
  ownedRunId?: string | null;
};

export type CockpitStatusController = {
  readonly isPolling: boolean;
  readonly isHostConnected: boolean;
  readonly viewMode: WidgetViewMode;
  readonly currentEnvelope: ReadEnvelope | null;
  readonly lastCapabilityError: string | null;
  bindSession(ctx: ExtensionContext): void;
  applyEnvelope(
    envelope: ReadEnvelope,
    ctx?: UIProbeContext,
    applyOptions?: ApplyEnvelopeOptions,
  ): void;
  notifyGate(envelope: ReadEnvelope, ctx?: UIProbeContext): SafeNotifyResult | null;
  setHostConnected(
    connected: boolean,
    ctx?: UIProbeContext,
    hostOptions?: HostConnectionOptions,
  ): void;
  pollOnce(): Promise<void>;
  shutdown(ctx?: UIProbeContext): void;
};

/** Stable deduplication key ``(run_id, runtime_step_id, attempts)`` for a gate. */
export function gateOccurrenceKey(envelope: ReadEnvelope): string | null {
  if (envelope.gate === null) return null;
  const runId = envelope.run?.run_id ?? envelope.pointer.run_id ?? "";
  const stepId = envelope.gate.runtime_step_id ?? envelope.gate.id ?? "";
  return `${runId}\0${stepId}\0${envelope.gate.ledger.attempts}`;
}

/** Human-facing notification text when a gate is open (or blocked). */
export function formatGateNotification(envelope: ReadEnvelope): string | null {
  const gate = envelope.gate;
  if (gate === null) return null;
  const gateId = gate.id ?? gate.runtime_step_id ?? "unknown";
  const scope = gate.scope_path.length > 0 ? `${gate.scope_path.join(" > ")} > ${gateId}` : gateId;
  if (gate.blocked) {
    const reason = gate.reason || "Only Abort is available.";
    return `Workflow Cockpit gate blocked (${scope}): ${reason} Run /spec-kit-cockpit for details.`;
  }
  const msgPart = gate.message ? `${gate.message} | ` : "";
  const optionsPart =
    gate.options.length > 0 ? gate.options.join(" | ") : "(none declared)";
  return `Workflow Cockpit gate open (${scope}): ${msgPart}Options: ${optionsPart} | Run /spec-kit-cockpit for details.`;
}

function readSafeContext(ctx: UIProbeContext | null | undefined): {
  ok: boolean;
  hasUI: boolean;
  mode: string;
} {
  if (!ctx) return { ok: false, hasUI: false, mode: "print" };
  try {
    return {
      ok: true,
      hasUI: Boolean(ctx.hasUI),
      mode: typeof ctx.mode === "string" ? ctx.mode : "print",
    };
  } catch {
    return { ok: false, hasUI: false, mode: "print" };
  }
}

function readSafeCwd(ctx: ExtensionContext | null): string | null {
  if (!ctx) return null;
  try {
    return ctx.cwd || process.cwd();
  } catch {
    return null;
  }
}

export function createCockpitStatusController(
  options: StatusControllerOptions,
): CockpitStatusController {
  const pollIntervalMs = Math.max(
    MIN_POLL_INTERVAL_MS,
    options.pollIntervalMs ?? DEFAULT_POLL_INTERVAL_MS,
  );

  let generation = 0;
  let activeSessionCtx: ExtensionContext | null = null;
  let hostConnected = false;
  let hostOwnsRun = false;
  let hostOwnedRunId: string | null = null;
  let currentCwd = process.cwd();
  let currentEnvelope: ReadEnvelope | null = null;
  let widgetVisible = false;
  let lastWidgetSig: string | null = null;
  let lastCapabilityError: string | null = null;
  let inFlight = false;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let pollAbort: AbortController | null = null;
  const notifiedGates = new Set<string>();

  const effectiveViewMode = (envelope: ReadEnvelope | null): WidgetViewMode => {
    return hostConnected &&
      hostOwnsRun &&
      envelope !== null &&
      envelope.run !== null &&
      envelope.run.run_id === hostOwnedRunId
      ? "owner"
      : "file";
  };

  const resolveContextCwd = (targetCtx: UIProbeContext | null | undefined): string => {
    const maybeCwd = readSafeCwd(targetCtx as ExtensionContext | null);
    return maybeCwd ?? currentCwd;
  };

  const clearTimer = (): void => {
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
  };

  const abortInFlight = (): void => {
    if (pollAbort !== null) {
      pollAbort.abort();
      pollAbort = null;
    }
  };

  const recordNotified = (key: string): void => {
    if (notifiedGates.size >= MAX_NOTIFIED_GATES) {
      const oldest = notifiedGates.values().next().value;
      if (oldest !== undefined) notifiedGates.delete(oldest);
    }
    notifiedGates.add(key);
  };

  const applyWidget = (
    envelope: ReadEnvelope,
    targetCtx: UIProbeContext,
  ): SafeSetWidgetResult => {
    const probed = readSafeContext(targetCtx);
    if (!probed.ok) {
      stopPollingOnStaleContext();
      return { applied: false, reason: "set_widget_failed", error: "Context is stale." };
    }
    if (!probed.hasUI || probed.mode === "print" || probed.mode === "json") {
      return { applied: false, reason: "no_ui" };
    }

    if (shouldClearWidget(envelope)) {
      if (!widgetVisible) {
        lastWidgetSig = "cleared";
        return { applied: true };
      }
      const cleared = safeSetWidget(targetCtx, WIDGET_KEY, undefined);
      if (cleared.applied) {
        widgetVisible = false;
        lastWidgetSig = "cleared";
      } else if (cleared.reason === "capability_missing") {
        lastCapabilityError = cleared.error ?? null;
      } else if (cleared.reason === "set_widget_failed" && targetCtx === activeSessionCtx) {
        stopPollingOnStaleContext();
      }
      return cleared;
    }

    const viewMode = effectiveViewMode(envelope);
    currentCwd = resolveContextCwd(targetCtx);
    const sig = widgetSignature(envelope, viewMode);
    if (widgetVisible && sig === lastWidgetSig) {
      return { applied: true };
    }

    const content =
      probed.mode === "tui"
        ? createStatusWidgetFactory(
            () => currentEnvelope,
            () => ({
              viewMode: effectiveViewMode(currentEnvelope),
              cwd: currentCwd,
              hyperlinks: true,
            }),
          )
        : renderWidgetLines(envelope, DEFAULT_RPC_WIDTH, undefined, {
            viewMode,
            cwd: currentCwd,
            hyperlinks: false,
          });
    const result = safeSetWidget(targetCtx, WIDGET_KEY, content, {
      placement: "aboveEditor",
    });
    if (result.applied) {
      widgetVisible = true;
      lastWidgetSig = sig;
    } else if (result.reason === "capability_missing") {
      lastCapabilityError = result.error ?? null;
    } else if (result.reason === "set_widget_failed" && targetCtx === activeSessionCtx) {
      stopPollingOnStaleContext();
    }
    return result;
  };

  const notifyGate = (
    envelope: ReadEnvelope,
    ctx?: UIProbeContext,
  ): SafeNotifyResult | null => {
    const key = gateOccurrenceKey(envelope);
    if (key === null || notifiedGates.has(key)) return null;
    const message = formatGateNotification(envelope);
    if (message === null) return null;

    const targetCtx = ctx ?? activeSessionCtx;
    if (!targetCtx) return null;
    const probed = readSafeContext(targetCtx);
    if (!probed.ok) {
      stopPollingOnStaleContext();
      return { delivered: false, reason: "notify_failed", error: "Context is stale." };
    }
    if (!probed.hasUI || probed.mode === "print" || probed.mode === "json") {
      return { delivered: false, reason: "no_ui" };
    }

    const delivery = safeNotify(targetCtx, message, "warning");
    if (delivery.delivered) {
      recordNotified(key);
    } else if (delivery.reason === "capability_missing") {
      lastCapabilityError = delivery.error ?? null;
    } else if (delivery.reason === "notify_failed" && targetCtx === activeSessionCtx) {
      stopPollingOnStaleContext();
    }
    return delivery;
  };

  const applyEnvelope = (
    envelope: ReadEnvelope,
    ctx?: UIProbeContext,
    applyOptions: ApplyEnvelopeOptions = {},
  ): void => {
    currentEnvelope = envelope;
    if (effectiveViewMode(envelope) === "owner") {
      clearTimer();
      abortInFlight();
    } else if (!inFlight && timer === null) {
      scheduleNextPoll(generation);
    }
    const targetCtx = ctx ?? activeSessionCtx;
    if (!targetCtx) return;
    applyWidget(envelope, targetCtx);
    if (applyOptions.markGateSeen) {
      const key = gateOccurrenceKey(envelope);
      if (key !== null) recordNotified(key);
    }
    if (applyOptions.notifyGate !== false) {
      notifyGate(envelope, targetCtx);
    }
  };

  const stopPollingOnStaleContext = (): void => {
    clearTimer();
    abortInFlight();
    activeSessionCtx = null;
  };

  const scheduleNextPoll = (expectedGen: number): void => {
    if (
      options.disableAutoPoll ||
      effectiveViewMode(currentEnvelope) === "owner" ||
      activeSessionCtx === null ||
      generation !== expectedGen
    ) {
      return;
    }
    clearTimer();
    timer = setTimeout(() => {
      timer = null;
      void pollOnce();
    }, pollIntervalMs);
    timer.unref?.();
  };

  const pollOnce = async (): Promise<void> => {
    if (inFlight || effectiveViewMode(currentEnvelope) === "owner" || activeSessionCtx === null) return;
    const runGen = generation;
    const sessionCtx = activeSessionCtx;
    const cwd = readSafeCwd(sessionCtx);
    if (cwd === null) {
      stopPollingOnStaleContext();
      return;
    }

    inFlight = true;
    const abort = new AbortController();
    pollAbort = abort;
    try {
      const result = await readFileView(cwd, {
        session: options.session,
        executable: options.executable,
        runner: options.runner,
        timeoutMs: options.timeoutMs,
        installTimeoutMs: options.installTimeoutMs,
        maxBufferBytes: options.maxBufferBytes,
        signal: abort.signal,
      });
      if (generation !== runGen || abort.signal.aborted || activeSessionCtx !== sessionCtx) {
        return;
      }
      if (result.ok) {
        applyEnvelope(result.envelope, sessionCtx);
      } else if (
        result.error.code === "schema_mismatch" &&
        !result.error.self_update?.skipped_already_attempted
      ) {
        const mismatchNotify = safeNotify(sessionCtx, formatErrorText(result.error), "warning");
        if (
          !mismatchNotify.delivered &&
          mismatchNotify.reason === "notify_failed" &&
          sessionCtx === activeSessionCtx
        ) {
          stopPollingOnStaleContext();
        }
      }
    } finally {
      if (pollAbort === abort) {
        pollAbort = null;
      }
      inFlight = false;
      scheduleNextPoll(runGen);
    }
  };

  const bindSession = (ctx: ExtensionContext): void => {
    generation += 1;
    clearTimer();
    abortInFlight();
    currentEnvelope = null;
    widgetVisible = false;
    lastWidgetSig = null;
    lastCapabilityError = null;
    notifiedGates.clear();
    activeSessionCtx = null;

    const probed = readSafeContext(ctx);
    if (!probed.ok || !hasDialogUI(probed)) {
      return;
    }
    activeSessionCtx = ctx;
    currentCwd = readSafeCwd(ctx) ?? currentCwd;
    if (!options.disableAutoPoll) {
      void pollOnce();
    }
  };

  const setHostConnected = (
    connected: boolean,
    ctx?: UIProbeContext,
    hostOptions?: HostConnectionOptions,
  ): void => {
    hostConnected = connected;
    hostOwnsRun = connected ? Boolean(hostOptions?.ownsRun) : false;
    hostOwnedRunId = connected && hostOwnsRun ? (hostOptions?.ownedRunId ?? null) : null;
    const ownerView = effectiveViewMode(currentEnvelope) === "owner";
    if (ownerView) {
      clearTimer();
      abortInFlight();
    } else if (ctx && activeSessionCtx === null) {
      const probed = readSafeContext(ctx);
      if (probed.ok && hasDialogUI(probed)) {
        activeSessionCtx = ctx as ExtensionContext;
      }
    }
    const refreshTarget = ctx ?? activeSessionCtx;
    if (currentEnvelope !== null && refreshTarget) {
      applyWidget(currentEnvelope, refreshTarget);
    }
    if (!ownerView && activeSessionCtx !== null && !options.disableAutoPoll && timer === null) {
      void pollOnce();
    }
  };

  const shutdown = (ctx?: UIProbeContext): void => {
    const clearTarget = ctx ?? activeSessionCtx;
    const hadWidget = widgetVisible;
    generation += 1;
    clearTimer();
    abortInFlight();
    activeSessionCtx = null;
    hostConnected = false;
    hostOwnsRun = false;
    hostOwnedRunId = null;
    currentEnvelope = null;
    widgetVisible = false;
    lastWidgetSig = null;
    notifiedGates.clear();

    if (hadWidget && clearTarget) {
      const probed = readSafeContext(clearTarget);
      if (probed.ok && probed.hasUI && probed.mode !== "print" && probed.mode !== "json") {
        safeSetWidget(clearTarget, WIDGET_KEY, undefined);
      }
    }
  };

  return {
    get isPolling() {
      return timer !== null || inFlight;
    },
    get isHostConnected() {
      return hostConnected;
    },
    get viewMode() {
      return effectiveViewMode(currentEnvelope);
    },
    get currentEnvelope() {
      return currentEnvelope;
    },
    get lastCapabilityError() {
      return lastCapabilityError;
    },
    bindSession,
    applyEnvelope,
    notifyGate,
    setHostConnected,
    pollOnce,
    shutdown,
  };
}
