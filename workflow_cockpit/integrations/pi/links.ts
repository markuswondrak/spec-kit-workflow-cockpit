/**
 * Canonical ``file://`` URI resolution and safe clickable link formatters for
 * Feature Files across Markdown (agent/non-TUI) and OSC 8 (Pi TUI) surfaces.
 *
 * Resolves project-relative paths against the nearest ancestor directory
 * containing ``.specify/`` (falling back to ``cwd``) while preserving
 * already-absolute external paths. Uses ``pathToFileURL`` for RFC 8089
 * percent-encoding and ``@earendil-works/pi-tui`` width/truncation primitives
 * so OSC 8 hyperlinks never distort column math or leak unclosed escapes.
 */

import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import type { Theme, ThemeColor } from "@earendil-works/pi-coding-agent";
import { truncateToWidth } from "@earendil-works/pi-tui";
import type { FeatureFileEntryPayload } from "./envelope.ts";

export const DEFAULT_MAX_REVIEW_LINKS = 6;
export const DEFAULT_WIDGET_MAX_REVIEW_LINKS = 4;

export type LinkRenderMode = "markdown" | "osc8" | "plain";

export type FeatureFileLink = {
  path: string;
  display: string;
  uri: string;
  size: number | null;
  truncated: boolean;
};

export type ReviewFilesSectionOptions = {
  mode?: LinkRenderMode;
  maxFiles?: number;
  truncated?: boolean;
  heading?: string;
  indent?: string;
};

export type InlineReviewLineOptions = {
  maxWidth: number;
  mode: "osc8" | "plain";
  maxFiles?: number;
  truncated?: boolean;
  label?: string;
  labelColor?: ThemeColor;
  theme?: Theme;
};

const REVIEW_DOC_PRIORITY = new Map<string, number>([
  ["spec.md", 0],
  ["plan.md", 1],
  ["tasks.md", 2],
  ["quickstart.md", 3],
  ["research.md", 4],
  ["data-model.md", 5],
]);

// eslint-disable-next-line no-control-regex
const CONTROL_CHAR_REGEX = /[\x00-\x1f\x7f]/g;
// eslint-disable-next-line no-control-regex
const OSC8_SEQUENCE_REGEX = /\x1b\]8;[^;]*;([^\x07\x1b]*)(?:\x07|\x1b\\)/g;

/**
 * Walk upward from ``cwd`` to find the nearest directory containing ``.specify/``.
 * Falls back to ``path.resolve(cwd)`` when no ancestor has ``.specify/``.
 */
export function resolveProjectRoot(cwd: string): string {
  const start = path.resolve(cwd || process.cwd());
  let current = start;
  while (true) {
    try {
      if (fs.statSync(path.join(current, ".specify")).isDirectory()) {
        return current;
      }
    } catch {
      // Directory missing or unreadable; keep walking upward.
    }
    const parent = path.dirname(current);
    if (parent === current) {
      return start;
    }
    current = parent;
  }
}

/**
 * Resolve a Feature File path to an absolute filesystem path.
 * Already-absolute external paths are preserved; relative paths resolve
 * against the discovered Spec Kit project root.
 */
export function resolveFeatureFilePath(entryPath: string, cwd: string): string {
  if (path.isAbsolute(entryPath)) {
    return path.resolve(entryPath);
  }
  return path.resolve(resolveProjectRoot(cwd), entryPath);
}

/** Convert a Feature File path to a properly percent-encoded ``file://`` URI. */
export function toFileUri(entryPath: string, cwd: string): string {
  return pathToFileURL(resolveFeatureFilePath(entryPath, cwd)).href;
}

/** Format a clickable Markdown ``[label](file:///...)`` link with safe escaping. */
export function formatMarkdownFileLink(label: string, uri: string): string {
  const safeLabel = label.replace(/([[\]])/g, "\\$1");
  const safeUri = uri.replace(/\(/g, "%28").replace(/\)/g, "%29");
  return `[${safeLabel}](${safeUri})`;
}

/**
 * Format a BEL-terminated OSC 8 terminal hyperlink (``\x1b]8;;uri\x07label\x1b]8;;\x07``),
 * matching Pi 1.3.x's native BEL hyperlink convention and ``pi-tui`` width math.
 */
export function formatOsc8Link(label: string, uri: string): string {
  const safeUri = uri.replace(CONTROL_CHAR_REGEX, "");
  if (!safeUri) return label;
  return `\x1b]8;;${safeUri}\x07${label}\x1b]8;;\x07`;
}

/** Format one file link according to the target surface mode. */
export function formatFileLink(label: string, uri: string, mode: LinkRenderMode): string {
  if (mode === "markdown") return formatMarkdownFileLink(label, uri);
  if (mode === "osc8") return formatOsc8Link(label, uri);
  return label;
}

/** Return true if ``text`` opens an OSC 8 hyperlink without closing it before the end. */
export function hasUnclosedOsc8(text: string): boolean {
  if (!text.includes("\x1b]8;")) return false;
  let open = false;
  OSC8_SEQUENCE_REGEX.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = OSC8_SEQUENCE_REGEX.exec(text)) !== null) {
    open = Boolean(match[1]);
  }
  return open;
}

/**
 * Clamp ``text`` to ``maxWidth`` visible columns via ``pi-tui``'s
 * ``truncateToWidth``, guaranteeing no unclosed OSC 8 hyperlink escapes remain.
 */
export function truncateWithOsc8(text: string, maxWidth: number, ellipsis = "…"): string {
  const clamped = truncateToWidth(text, Math.max(1, Math.floor(maxWidth)), ellipsis);
  return hasUnclosedOsc8(clamped) ? `${clamped}\x1b]8;;\x07` : clamped;
}

/** Attach canonical ``file://`` URIs to Feature File index entries, preserving order. */
export function enrichFeatureFileEntries(
  entries: readonly FeatureFileEntryPayload[],
  cwd: string,
): FeatureFileLink[] {
  return entries.map((entry) => ({
    path: entry.path,
    display: entry.display,
    uri: toFileUri(entry.path, cwd),
    size: entry.size,
    truncated: entry.truncated,
  }));
}

function reviewDocRank(entry: { path: string; display: string }): number {
  const name = path.posix.basename((entry.display || entry.path).replace(/\\/g, "/")).toLowerCase();
  const known = REVIEW_DOC_PRIORITY.get(name);
  if (known !== undefined) return known;
  if (name.endsWith(".md") || name.endsWith(".markdown")) return 6;
  return 7;
}

/**
 * Stable-sort Feature Files so primary Spec Kit review documents
 * (``spec.md``, ``plan.md``, ``tasks.md``, …) surface first while preserving
 * relative index order within each tier.
 */
export function prioritizeReviewFiles<T extends { path: string; display: string }>(
  entries: readonly T[],
): T[] {
  return entries
    .map((entry, index) => ({ entry, index, rank: reviewDocRank(entry) }))
    .sort((a, b) => a.rank - b.rank || a.index - b.index)
    .map((item) => item.entry);
}

/** Format a bounded multi-line review file list (for gate summaries, command output, wakes). */
export function formatReviewFilesSection(
  entries: readonly FeatureFileLink[],
  options: ReviewFilesSectionOptions = {},
): string[] {
  if (entries.length === 0) return [];
  const mode = options.mode ?? "markdown";
  const cap = Math.max(1, options.maxFiles ?? DEFAULT_MAX_REVIEW_LINKS);
  const heading = options.heading ?? "Review files:";
  const indent = options.indent ?? "  ";
  const ordered = prioritizeReviewFiles(entries);
  const shown = ordered.slice(0, cap);
  const hidden = ordered.length - shown.length;

  const lines: string[] = [heading];
  for (const entry of shown) {
    const label = entry.display || entry.path;
    const linked = formatFileLink(label, entry.uri, mode);
    const pathNote = mode === "plain" && entry.display && entry.display !== entry.path
      ? ` (${entry.path})`
      : "";
    lines.push(`${indent}- ${linked}${pathNote}`);
  }
  if (hidden > 0) {
    lines.push(`${indent}… +${hidden} more`);
  } else if (options.truncated) {
    lines.push(`${indent}… (+more in cockpit_feature_files)`);
  }
  return lines;
}

/**
 * Format a compact single-line review files strip for the status widget,
 * emitting clickable OSC 8 links in TUI mode and plain paths in RPC mode,
 * safely clamped to ``maxWidth`` with zero unclosed OSC 8 escapes.
 */
export function formatInlineReviewLine(
  entries: readonly FeatureFileEntryPayload[],
  cwd: string,
  options: InlineReviewLineOptions,
): string | null {
  if (entries.length === 0) return null;
  const theme = options.theme;
  const cap = Math.max(1, options.maxFiles ?? DEFAULT_WIDGET_MAX_REVIEW_LINKS);
  const ordered = prioritizeReviewFiles(enrichFeatureFileEntries(entries, cwd));
  const shown = ordered.slice(0, cap);
  const hidden = ordered.length - shown.length;

  const paint = (color: ThemeColor, text: string): string => (theme ? theme.fg(color, text) : text);
  const prefixText = options.label ?? "Review:";
  const prefix = paint(options.labelColor ?? "accent", prefixText);

  const items = shown.map((entry) => {
    if (options.mode === "osc8") {
      const label = entry.display || entry.path;
      const underlined = typeof theme?.underline === "function" ? theme.underline(label) : label;
      const styled = theme ? theme.fg("accent", underlined) : underlined;
      return formatOsc8Link(styled, entry.uri);
    }
    return entry.path || entry.display;
  });

  const moreSuffix =
    hidden > 0
      ? ` ${paint("muted", `+${hidden} more`)}`
      : options.truncated
        ? ` ${paint("muted", "+more")}`
        : "";
  const sep = paint("muted", " · ");
  const full = `${prefix} ${items.join(sep)}${moreSuffix}`;
  return truncateWithOsc8(full, options.maxWidth, "…");
}
