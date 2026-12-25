/**
 * Versioned read-envelope contract matching ``workflow-cockpit context --json``.
 *
 * Mirrors ``workflow_cockpit/services/file_view.py`` and
 * ``workflow_cockpit/services/file_view_payloads.py`` field-for-field.
 * Nothing here infers state: conditioned sources stay null and conditions pass
 * through verbatim.
 */

export const SUPPORTED_SCHEMA_VERSION = 1 as const;
export const VIEW_FILE = "file" as const;

export type Condition = { source: string; kind: string; detail: string };
export type PointerPayload = { state: string; run_id: string | null; detail: string };
export type RunPayload = {
  run_id: string;
  workflow_id: string | null;
  branch: string | null;
  status: string | null;
  owner: string | null;
};
export type StepPayload = {
  step_id: string | null;
  runtime_step_id: string | null;
  label: string;
  scope_path: string[];
  status: string | null;
  active: boolean | null;
};
export type GateLedgerPayload = { state: string; attempts: number };
export type GatePayload = {
  id: string | null;
  runtime_step_id: string | null;
  kind: string;
  message: string;
  options: string[];
  on_reject: string | null;
  scope_path: string[];
  token: string | null;
  ledger: GateLedgerPayload;
  blocked: boolean;
  reason: string;
  reason_kind: string;
};
export type ProjectionNodePayload = {
  id: string;
  label: string;
  key: string[] | null;
  parent_key: string[] | null;
  depth: number;
  branch: string | null;
  gate: boolean;
  is_call: boolean;
  workflow_id: string | null;
  order: number;
};
export type ProjectionNodeStatePayload = {
  id: string;
  key: string[] | null;
  status: string;
  active: boolean;
  attempts: number;
  duration_seconds: number | null;
  handled: boolean;
};
export type ProjectionPayload = {
  nodes: ProjectionNodePayload[];
  states: ProjectionNodeStatePayload[];
  current_node_id: string | null;
  current_node_key: string[] | null;
  next_node_id: string | null;
};
export type ProjectionSummary = {
  current_node_id: string | null;
  current_node_key: string[] | null;
  next_node_id: string | null;
  total_nodes: number;
  status_counts: Record<string, number>;
};
export type FeatureFileEntryPayload = {
  path: string;
  display: string;
  size: number | null;
  truncated: boolean;
};
export type FeatureFilesPayload = { entries: FeatureFileEntryPayload[]; truncated: boolean };
export type FilePayload = {
  path: string;
  content: string;
  truncated: boolean;
  binary: boolean;
  note: string;
  error: string;
  total_bytes: number | null;
};
export type ReadEnvelope = {
  schema_version: number;
  pointer: PointerPayload;
  run: RunPayload | null;
  step: StepPayload | null;
  gate: GatePayload | null;
  projection: ProjectionPayload | null;
  feature_files: FeatureFilesPayload;
  conditions: Condition[];
  file: FilePayload | null;
};

export type EnvelopeParseResult =
  | { ok: true; envelope: ReadEnvelope }
  | { ok: false; kind: "schema_mismatch"; reportedVersion: number; supportedVersion: number }
  | { ok: false; kind: "malformed"; message: string };

type PlainObject = Record<string, unknown>;

const isObj = (v: unknown): v is PlainObject =>
  typeof v === "object" && v !== null && !Array.isArray(v);
const isStr = (v: unknown): v is string => typeof v === "string";
const isNullStr = (v: unknown): v is string | null => v === null || typeof v === "string";
const isBool = (v: unknown): v is boolean => typeof v === "boolean";
const isNullBool = (v: unknown): v is boolean | null => v === null || typeof v === "boolean";
const isNum = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const isNullNum = (v: unknown): v is number | null => v === null || isNum(v);
const isStrArr = (v: unknown): v is string[] => Array.isArray(v) && v.every(isStr);
const isNullStrArr = (v: unknown): v is string[] | null => v === null || isStrArr(v);

function parseCondition(raw: unknown): Condition | undefined {
  if (!isObj(raw)) return undefined;
  const detail = raw.detail ?? "";
  if (!isStr(raw.source) || !isStr(raw.kind) || !isStr(detail)) return undefined;
  return { source: raw.source, kind: raw.kind, detail };
}

function parsePointer(raw: unknown): PointerPayload | undefined {
  if (!isObj(raw)) return undefined;
  const detail = raw.detail ?? "";
  if (!isStr(raw.state) || !isNullStr(raw.run_id) || !isStr(detail)) return undefined;
  return { state: raw.state, run_id: raw.run_id, detail };
}

function parseRun(raw: unknown): RunPayload | null | undefined {
  if (raw === null) return null;
  if (!isObj(raw)) return undefined;
  if (
    !isStr(raw.run_id) ||
    !isNullStr(raw.workflow_id) ||
    !isNullStr(raw.branch) ||
    !isNullStr(raw.status) ||
    !isNullStr(raw.owner)
  ) {
    return undefined;
  }
  return {
    run_id: raw.run_id,
    workflow_id: raw.workflow_id,
    branch: raw.branch,
    status: raw.status,
    owner: raw.owner,
  };
}

function parseStep(raw: unknown): StepPayload | null | undefined {
  if (raw === null) return null;
  if (!isObj(raw)) return undefined;
  const label = raw.label ?? "";
  if (
    !isNullStr(raw.step_id) ||
    !isNullStr(raw.runtime_step_id) ||
    !isStr(label) ||
    !isStrArr(raw.scope_path) ||
    !isNullStr(raw.status) ||
    !isNullBool(raw.active)
  ) {
    return undefined;
  }
  return {
    step_id: raw.step_id,
    runtime_step_id: raw.runtime_step_id,
    label,
    scope_path: [...raw.scope_path],
    status: raw.status,
    active: raw.active,
  };
}

function parseGate(raw: unknown): GatePayload | null | undefined {
  if (raw === null) return null;
  if (!isObj(raw) || !isObj(raw.ledger)) return undefined;
  const reason = raw.reason ?? "";
  const reason_kind = raw.reason_kind ?? "";
  if (
    !isNullStr(raw.id) ||
    !isNullStr(raw.runtime_step_id) ||
    !isStr(raw.kind) ||
    !isStr(raw.message) ||
    !isStrArr(raw.options) ||
    !isNullStr(raw.on_reject) ||
    !isStrArr(raw.scope_path) ||
    !isNullStr(raw.token) ||
    !isBool(raw.blocked) ||
    !isStr(reason) ||
    !isStr(reason_kind) ||
    !isStr(raw.ledger.state) ||
    !isNum(raw.ledger.attempts)
  ) {
    return undefined;
  }
  return {
    id: raw.id,
    runtime_step_id: raw.runtime_step_id,
    kind: raw.kind,
    message: raw.message,
    options: [...raw.options],
    on_reject: raw.on_reject,
    scope_path: [...raw.scope_path],
    token: raw.token,
    ledger: { state: raw.ledger.state, attempts: raw.ledger.attempts },
    blocked: raw.blocked,
    reason,
    reason_kind,
  };
}

function parseProjectionNode(raw: unknown): ProjectionNodePayload | undefined {
  if (!isObj(raw)) return undefined;
  const label = raw.label ?? "";
  if (
    !isStr(raw.id) ||
    !isStr(label) ||
    !isNullStrArr(raw.key) ||
    !isNullStrArr(raw.parent_key) ||
    !isNum(raw.depth) ||
    !isNullStr(raw.branch) ||
    !isBool(raw.gate) ||
    !isBool(raw.is_call) ||
    !isNullStr(raw.workflow_id) ||
    !isNum(raw.order)
  ) {
    return undefined;
  }
  return {
    id: raw.id,
    label,
    key: raw.key ? [...raw.key] : null,
    parent_key: raw.parent_key ? [...raw.parent_key] : null,
    depth: raw.depth,
    branch: raw.branch,
    gate: raw.gate,
    is_call: raw.is_call,
    workflow_id: raw.workflow_id,
    order: raw.order,
  };
}

function parseProjectionState(raw: unknown): ProjectionNodeStatePayload | undefined {
  if (!isObj(raw)) return undefined;
  if (
    !isStr(raw.id) ||
    !isNullStrArr(raw.key) ||
    !isStr(raw.status) ||
    !isBool(raw.active) ||
    !isNum(raw.attempts) ||
    !isNullNum(raw.duration_seconds) ||
    !isBool(raw.handled)
  ) {
    return undefined;
  }
  return {
    id: raw.id,
    key: raw.key ? [...raw.key] : null,
    status: raw.status,
    active: raw.active,
    attempts: raw.attempts,
    duration_seconds: raw.duration_seconds,
    handled: raw.handled,
  };
}

function parseProjection(raw: unknown): ProjectionPayload | null | undefined {
  if (raw === null) return null;
  if (!isObj(raw) || !Array.isArray(raw.nodes) || !Array.isArray(raw.states)) return undefined;
  if (
    !isNullStr(raw.current_node_id) ||
    !isNullStrArr(raw.current_node_key) ||
    !isNullStr(raw.next_node_id)
  ) {
    return undefined;
  }
  const nodes: ProjectionNodePayload[] = [];
  for (const item of raw.nodes) {
    const parsed = parseProjectionNode(item);
    if (!parsed) return undefined;
    nodes.push(parsed);
  }
  const states: ProjectionNodeStatePayload[] = [];
  for (const item of raw.states) {
    const parsed = parseProjectionState(item);
    if (!parsed) return undefined;
    states.push(parsed);
  }
  return {
    nodes,
    states,
    current_node_id: raw.current_node_id,
    current_node_key: raw.current_node_key ? [...raw.current_node_key] : null,
    next_node_id: raw.next_node_id,
  };
}

function parseFeatureFiles(raw: unknown): FeatureFilesPayload | undefined {
  if (!isObj(raw) || !Array.isArray(raw.entries) || !isBool(raw.truncated)) return undefined;
  const entries: FeatureFileEntryPayload[] = [];
  for (const item of raw.entries) {
    if (!isObj(item)) return undefined;
    const display = item.display ?? "";
    if (!isStr(item.path) || !isStr(display) || !isNullNum(item.size) || !isBool(item.truncated)) {
      return undefined;
    }
    entries.push({ path: item.path, display, size: item.size, truncated: item.truncated });
  }
  return { entries, truncated: raw.truncated };
}

function parseFile(raw: unknown): FilePayload | null | undefined {
  if (raw === null) return null;
  if (!isObj(raw)) return undefined;
  const note = raw.note ?? "";
  const error = raw.error ?? "";
  if (
    !isStr(raw.path) ||
    !isStr(raw.content) ||
    !isBool(raw.truncated) ||
    !isBool(raw.binary) ||
    !isStr(note) ||
    !isStr(error) ||
    !isNullNum(raw.total_bytes)
  ) {
    return undefined;
  }
  return {
    path: raw.path,
    content: raw.content,
    truncated: raw.truncated,
    binary: raw.binary,
    note,
    error,
    total_bytes: raw.total_bytes,
  };
}

/**
 * Validate a parsed JSON value as a versioned read envelope.
 *
 * ``schema_version`` is checked before shape fields so an incompatible future
 * schema triggers the ADR-0017 self-update flow instead of a shape error.
 */
export function parseReadEnvelope(raw: unknown): EnvelopeParseResult {
  if (!isObj(raw)) {
    return { ok: false, kind: "malformed", message: "Read envelope must be a JSON object." };
  }
  const schemaVersion = raw.schema_version;
  if (typeof schemaVersion !== "number" || !Number.isInteger(schemaVersion)) {
    return {
      ok: false,
      kind: "malformed",
      message: "Read envelope is missing an integer schema_version.",
    };
  }
  if (schemaVersion !== SUPPORTED_SCHEMA_VERSION) {
    return {
      ok: false,
      kind: "schema_mismatch",
      reportedVersion: schemaVersion,
      supportedVersion: SUPPORTED_SCHEMA_VERSION,
    };
  }

  const pointer = parsePointer(raw.pointer);
  if (!pointer) return { ok: false, kind: "malformed", message: "Read envelope has an invalid pointer field." };
  const run = parseRun(raw.run);
  if (run === undefined) return { ok: false, kind: "malformed", message: "Read envelope has an invalid run field." };
  const step = parseStep(raw.step);
  if (step === undefined) return { ok: false, kind: "malformed", message: "Read envelope has an invalid step field." };
  const gate = parseGate(raw.gate);
  if (gate === undefined) return { ok: false, kind: "malformed", message: "Read envelope has an invalid gate field." };
  const projection = parseProjection(raw.projection);
  if (projection === undefined) {
    return { ok: false, kind: "malformed", message: "Read envelope has an invalid projection field." };
  }
  const feature_files = parseFeatureFiles(raw.feature_files);
  if (!feature_files) {
    return { ok: false, kind: "malformed", message: "Read envelope has an invalid feature_files field." };
  }
  if (!Array.isArray(raw.conditions)) {
    return { ok: false, kind: "malformed", message: "Read envelope has an invalid conditions field." };
  }
  const conditions: Condition[] = [];
  for (const item of raw.conditions) {
    const parsed = parseCondition(item);
    if (!parsed) {
      return { ok: false, kind: "malformed", message: "Read envelope contains a malformed condition entry." };
    }
    conditions.push(parsed);
  }
  const file = parseFile(raw.file);
  if (file === undefined) {
    return { ok: false, kind: "malformed", message: "Read envelope has an invalid file field." };
  }

  return {
    ok: true,
    envelope: {
      schema_version: schemaVersion,
      pointer,
      run,
      step,
      gate,
      projection,
      feature_files,
      conditions,
      file,
    },
  };
}

/** Compact, non-inferring summary of ``envelope.projection`` for ``cockpit_status``. */
export function summarizeProjection(projection: ProjectionPayload | null): ProjectionSummary | null {
  if (projection === null) return null;
  const statusCounts: Record<string, number> = {};
  for (const state of projection.states) {
    statusCounts[state.status] = (statusCounts[state.status] ?? 0) + 1;
  }
  return {
    current_node_id: projection.current_node_id,
    current_node_key: projection.current_node_key,
    next_node_id: projection.next_node_id,
    total_nodes: projection.nodes.length,
    status_counts: statusCounts,
  };
}

/** Format a composed-aware step display label without inventing missing fields. */
export function formatStepDisplay(step: StepPayload | null): string {
  if (step === null) return "none";
  const baseId = step.step_id ?? step.runtime_step_id ?? "unknown";
  const scoped = step.scope_path.length > 0 ? `${step.scope_path.join(" > ")} > ${baseId}` : baseId;
  return step.label && step.label !== baseId ? `${scoped} (${step.label})` : scoped;
}
