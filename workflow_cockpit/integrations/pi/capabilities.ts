/**
 * Feature detection and mode guards for Pi extension UI touchpoints.
 *
 * Never inspects or refuses on a Pi runtime version string. Every optional UI
 * touchpoint is probed on the active handler's ``ctx``; missing capabilities
 * produce a structured error (``"This Pi build lacks <capability>"``) rather
 * than throwing.
 */

import type {
  ExtensionContext,
  ExtensionUIContext,
  ExtensionUIDialogOptions,
  ExtensionWidgetOptions,
  Theme,
} from "@earendil-works/pi-coding-agent";
import type { Component, TUI } from "@earendil-works/pi-tui";

export type ExtensionMode = ExtensionContext["mode"];

export type WidgetComponentFactory = (
  tui: TUI,
  theme: Theme,
) => Component & { dispose?(): void };

export type WidgetContent = string[] | WidgetComponentFactory | undefined;

export type UICapability =
  | "notify"
  | "setWidget"
  | "confirm"
  | "select"
  | "input"
  | "setStatus"
  | "custom";

export type DetectedCapabilities = {
  hasUI: boolean;
  mode: ExtensionMode | string;
  notify: boolean;
  setWidget: boolean;
  confirm: boolean;
  select: boolean;
  input: boolean;
  setStatus: boolean;
  custom: boolean;
};

export type CapabilityCheckResult =
  | { ok: true; capability: UICapability }
  | {
      ok: false;
      capability: UICapability;
      code: "capability_missing";
      error: string;
    };

export type SafeNotifyResult =
  | { delivered: true }
  | {
      delivered: false;
      reason: "no_ui" | "capability_missing" | "notify_failed";
      error?: string;
    };

export type SafeSetWidgetResult =
  | { applied: true }
  | {
      applied: false;
      reason: "no_ui" | "capability_missing" | "set_widget_failed";
      error?: string;
    };

export type SafeDialogResult<T> =
  | { ok: true; value: T }
  | {
      ok: false;
      reason: "no_ui" | "capability_missing" | "dialog_failed";
      error: string;
    };

export type UIProbeContext = {
  mode?: ExtensionContext["mode"] | string;
  hasUI?: boolean;
  ui?: Partial<ExtensionUIContext> | null;
};

function hasMethod(ui: Partial<ExtensionUIContext> | null | undefined, name: UICapability): boolean {
  if (!ui || typeof ui !== "object") return false;
  return typeof ui[name] === "function";
}

/** Probe UI capabilities on the active context without throwing. */
export function probeCapabilities(ctx: UIProbeContext | null | undefined): DetectedCapabilities {
  const ui = ctx?.ui;
  const mode = typeof ctx?.mode === "string" ? ctx.mode : "print";
  const hasUI = Boolean(ctx?.hasUI);
  return {
    hasUI,
    mode,
    notify: hasMethod(ui, "notify"),
    setWidget: hasMethod(ui, "setWidget"),
    confirm: hasMethod(ui, "confirm"),
    select: hasMethod(ui, "select"),
    input: hasMethod(ui, "input"),
    setStatus: hasMethod(ui, "setStatus"),
    custom: hasMethod(ui, "custom"),
  };
}

/** True only when the active Pi context runs in interactive TUI mode. */
export function isTuiMode(ctx: UIProbeContext | null | undefined): boolean {
  return Boolean(ctx?.hasUI) && ctx?.mode === "tui";
}

/** True when a dialog/notification-capable UI exists (TUI or RPC mode). */
export function hasDialogUI(ctx: UIProbeContext | null | undefined): boolean {
  return Boolean(ctx?.hasUI) && (ctx?.mode === "tui" || ctx?.mode === "rpc");
}

/**
 * Verify that the active Pi build exposes ``capability`` on ``ctx.ui``.
 *
 * Returns a structured error with ``"This Pi build lacks <capability>"`` when
 * the method is absent instead of throwing.
 */
export function requireCapability(
  ctx: UIProbeContext | null | undefined,
  capability: UICapability,
): CapabilityCheckResult {
  if (hasMethod(ctx?.ui, capability)) {
    return { ok: true, capability };
  }
  return {
    ok: false,
    capability,
    code: "capability_missing",
    error: `This Pi build lacks ${capability}`,
  };
}

/**
 * Emit a notification when UI mode is active and ``ctx.ui.notify`` exists.
 *
 * Never attempts terminal UI in print/json modes and never throws if the host
 * lacks ``notify`` or rejects a stale context call.
 */
export function safeNotify(
  ctx: UIProbeContext | null | undefined,
  message: string,
  type: "info" | "warning" | "error" = "info",
): SafeNotifyResult {
  if (!ctx?.hasUI || ctx.mode === "print" || ctx.mode === "json") {
    return { delivered: false, reason: "no_ui" };
  }
  const check = requireCapability(ctx, "notify");
  if (!check.ok) {
    return { delivered: false, reason: "capability_missing", error: check.error };
  }
  try {
    ctx.ui?.notify?.(message, type);
    return { delivered: true };
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    return { delivered: false, reason: "notify_failed", error: detail };
  }
}

/**
 * Update or clear a status widget when UI mode is active and ``ctx.ui.setWidget``
 * exists. Never attempts terminal UI in print/json modes and never throws.
 */
export function safeSetWidget(
  ctx: UIProbeContext | null | undefined,
  key: string,
  content: WidgetContent,
  options?: ExtensionWidgetOptions,
): SafeSetWidgetResult {
  if (!ctx?.hasUI || ctx.mode === "print" || ctx.mode === "json") {
    return { applied: false, reason: "no_ui" };
  }
  const check = requireCapability(ctx, "setWidget");
  if (!check.ok) {
    return { applied: false, reason: "capability_missing", error: check.error };
  }
  try {
    if (typeof content === "function") {
      ctx.ui?.setWidget?.(key, content, options);
    } else {
      ctx.ui?.setWidget?.(key, content, options);
    }
    return { applied: true };
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    return { applied: false, reason: "set_widget_failed", error: detail };
  }
}

/** Prompt a one-keypress confirmation dialog when UI mode and ``confirm`` exist. */
export async function safeConfirm(
  ctx: UIProbeContext | null | undefined,
  title: string,
  message: string,
  opts?: ExtensionUIDialogOptions,
): Promise<SafeDialogResult<boolean>> {
  if (!hasDialogUI(ctx)) {
    return { ok: false, reason: "no_ui", error: "Interactive UI is not available." };
  }
  const check = requireCapability(ctx, "confirm");
  if (!check.ok) {
    return { ok: false, reason: "capability_missing", error: check.error };
  }
  try {
    const confirmed = await ctx!.ui!.confirm!(title, message, opts);
    return { ok: true, value: Boolean(confirmed) };
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    return { ok: false, reason: "dialog_failed", error: detail };
  }
}

/** Prompt a selector dialog when UI mode and ``select`` exist. */
export async function safeSelect(
  ctx: UIProbeContext | null | undefined,
  title: string,
  options: string[],
  opts?: ExtensionUIDialogOptions,
): Promise<SafeDialogResult<string | undefined>> {
  if (!hasDialogUI(ctx)) {
    return { ok: false, reason: "no_ui", error: "Interactive UI is not available." };
  }
  const check = requireCapability(ctx, "select");
  if (!check.ok) {
    return { ok: false, reason: "capability_missing", error: check.error };
  }
  try {
    const selected = await ctx!.ui!.select!(title, options, opts);
    return { ok: true, value: selected };
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    return { ok: false, reason: "dialog_failed", error: detail };
  }
}

/** Prompt a single-line input dialog when UI mode and ``input`` exist. */
export async function safeInput(
  ctx: UIProbeContext | null | undefined,
  title: string,
  placeholder?: string,
  opts?: ExtensionUIDialogOptions,
): Promise<SafeDialogResult<string | undefined>> {
  if (!hasDialogUI(ctx)) {
    return { ok: false, reason: "no_ui", error: "Interactive UI is not available." };
  }
  const check = requireCapability(ctx, "input");
  if (!check.ok) {
    return { ok: false, reason: "capability_missing", error: check.error };
  }
  try {
    const value = await ctx!.ui!.input!(title, placeholder, opts);
    return { ok: true, value };
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    return { ok: false, reason: "dialog_failed", error: detail };
  }
}
