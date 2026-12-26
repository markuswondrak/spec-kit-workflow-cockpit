/**
 * TypeBox parameter and output schemas for the Workflow Cockpit Pi tools
 * (4 read tools + 3 confirmed lifecycle tools for #39).
 *
 * Every output schema labels its payload with ``view: "file"`` or
 * ``view: "owner"`` matching ADR-0016 / ADR-0017 / ADR-0018.
 */

import { Type, type Static } from "typebox";

const NullableString = Type.Union([Type.String(), Type.Null()]);
const NullableBoolean = Type.Union([Type.Boolean(), Type.Null()]);
const NullableNumber = Type.Union([Type.Number(), Type.Null()]);
const NullableStringArray = Type.Union([Type.Array(Type.String()), Type.Null()]);
const ViewLabelSchema = Type.Union([Type.Literal("file"), Type.Literal("owner")]);

export const ConditionSchema = Type.Object({
  source: Type.String(),
  kind: Type.String(),
  detail: Type.String(),
});

export const PointerSchema = Type.Object({
  state: Type.String(),
  run_id: NullableString,
  detail: Type.String(),
});

export const RunSchema = Type.Object({
  run_id: Type.String(),
  workflow_id: NullableString,
  branch: NullableString,
  status: NullableString,
  owner: NullableString,
});

export const StepSchema = Type.Object({
  step_id: NullableString,
  runtime_step_id: NullableString,
  label: Type.String(),
  scope_path: Type.Array(Type.String()),
  status: NullableString,
  active: NullableBoolean,
});

export const ProjectionSummarySchema = Type.Object({
  current_node_id: NullableString,
  current_node_key: NullableStringArray,
  next_node_id: NullableString,
  total_nodes: Type.Number(),
  status_counts: Type.Record(Type.String(), Type.Number()),
});

export const HostRunSummarySchema = Type.Object({
  run_id: Type.String(),
  workflow_id: Type.String(),
  workflow_name: Type.String(),
  status: Type.String(),
  engine_status: Type.String(),
  current_step_id: NullableString,
  branch: NullableString,
  process_live: Type.Boolean(),
  adopted: Type.Boolean(),
  read_only: Type.Boolean(),
});

export const OwnerStatusViewSchema = Type.Object({
  protocol_version: Type.Number(),
  claim: Type.String(),
  host: Type.Record(Type.String(), Type.Unknown()),
  run: Type.Union([HostRunSummarySchema, Type.Null()]),
});

export const GateLedgerSchema = Type.Object({
  state: Type.String(),
  attempts: Type.Number(),
  acknowledged: Type.Optional(Type.Boolean()),
  reason: Type.Optional(Type.String()),
  reason_kind: Type.Optional(Type.String()),
});

export const GateSchema = Type.Object({
  id: NullableString,
  runtime_step_id: NullableString,
  kind: Type.String(),
  message: Type.String(),
  options: Type.Array(Type.String()),
  on_reject: NullableString,
  scope_path: Type.Array(Type.String()),
  token: NullableString,
  ledger: GateLedgerSchema,
  selectable: Type.Optional(Type.Boolean()),
  blocked: Type.Boolean(),
  reason: Type.String(),
  reason_kind: Type.String(),
});

export const FeatureFileEntrySchema = Type.Object({
  path: Type.String(),
  display: Type.String(),
  uri: Type.String(),
  size: NullableNumber,
  truncated: Type.Boolean(),
});

export const FilePayloadSchema = Type.Object({
  path: Type.String(),
  uri: Type.String(),
  content: Type.String(),
  truncated: Type.Boolean(),
  binary: Type.Boolean(),
  note: Type.String(),
  error: Type.String(),
  total_bytes: NullableNumber,
});

export const EmptyParamsSchema = Type.Object({}, { additionalProperties: false });

export const ReadFeatureFileParamsSchema = Type.Object(
  {
    path: Type.String({
      minLength: 1,
      description:
        "Feature File path returned by cockpit_feature_files (project-relative POSIX path or declared external path).",
    }),
  },
  { additionalProperties: false },
);

export const StatusOutputSchema = Type.Object({
  view: ViewLabelSchema,
  schema_version: Type.Number(),
  pointer: PointerSchema,
  run: Type.Union([RunSchema, Type.Null()]),
  step: Type.Union([StepSchema, Type.Null()]),
  projection: Type.Union([ProjectionSummarySchema, Type.Null()]),
  conditions: Type.Array(ConditionSchema),
  owner_view: Type.Optional(Type.Union([OwnerStatusViewSchema, Type.Null()])),
});

export const GateOutputSchema = Type.Object({
  view: ViewLabelSchema,
  schema_version: Type.Number(),
  pointer: PointerSchema,
  run_id: NullableString,
  gate: Type.Union([GateSchema, Type.Null()]),
  conditions: Type.Array(ConditionSchema),
});

export const FeatureFilesOutputSchema = Type.Object({
  view: Type.Literal("file"),
  schema_version: Type.Number(),
  entries: Type.Array(FeatureFileEntrySchema),
  truncated: Type.Boolean(),
  conditions: Type.Array(ConditionSchema),
});

export const ReadFeatureFileOutputSchema = Type.Object({
  view: Type.Literal("file"),
  schema_version: Type.Number(),
  file: FilePayloadSchema,
  conditions: Type.Array(ConditionSchema),
});

// -- Lifecycle tool schemas (#39) ----------------------------------------

export const StartParamsSchema = Type.Object(
  {
    workflow_id: Type.String({
      minLength: 1,
      description: "Declared enabled Spec Kit workflow identifier to start.",
    }),
    values: Type.Optional(
      Type.Record(Type.String(), Type.String(), {
        description: "Optional workflow input key/value pairs to validate and pass on start.",
      }),
    ),
  },
  { additionalProperties: false },
);

export const DecideParamsSchema = Type.Object(
  {
    run_id: Type.String({
      minLength: 1,
      description: "Explicit run_id of the host-owned run at an open gate.",
    }),
    option: Type.String({
      minLength: 1,
      description: "Exact declared gate option chosen by the user.",
    }),
  },
  { additionalProperties: false },
);

export const AbortParamsSchema = Type.Object(
  {
    run_id: Type.String({
      minLength: 1,
      description: "Explicit run_id of the active host-owned run to abort.",
    }),
  },
  { additionalProperties: false },
);

export const AdoptParamsSchema = Type.Object(
  {
    run_id: Type.String({
      minLength: 1,
      description: "Explicit run_id of the paused persisted run to adopt into the Cockpit host.",
    }),
  },
  { additionalProperties: false },
);

export const StartOutputSchema = Type.Object({
  view: Type.Literal("owner"),
  ok: Type.Boolean(),
  cancelled: Type.Boolean(),
  workflow_id: Type.String(),
  run: Type.Union([HostRunSummarySchema, Type.Null()]),
});

export const DecideOutputSchema = Type.Object({
  view: Type.Literal("owner"),
  ok: Type.Boolean(),
  cancelled: Type.Boolean(),
  run_id: Type.String(),
  option: Type.String(),
  run: Type.Union([HostRunSummarySchema, Type.Null()]),
});

export const AbortInfoSchema = Type.Object({
  signalled: Type.Boolean(),
  reaped: Type.Boolean(),
  escalation: NullableString,
});

export const AbortOutputSchema = Type.Object({
  view: Type.Literal("owner"),
  ok: Type.Boolean(),
  cancelled: Type.Boolean(),
  run_id: Type.String(),
  run: Type.Union([HostRunSummarySchema, Type.Null()]),
  abort: Type.Union([AbortInfoSchema, Type.Null()]),
});

export const AdoptOutputSchema = Type.Object({
  view: Type.Literal("owner"),
  ok: Type.Boolean(),
  cancelled: Type.Boolean(),
  run_id: Type.String(),
  run: Type.Union([HostRunSummarySchema, Type.Null()]),
});

export type EmptyParams = Static<typeof EmptyParamsSchema>;
export type ReadFeatureFileParams = Static<typeof ReadFeatureFileParamsSchema>;
export type StatusOutput = Static<typeof StatusOutputSchema>;
export type GateOutput = Static<typeof GateOutputSchema>;
export type FeatureFilesOutput = Static<typeof FeatureFilesOutputSchema>;
export type ReadFeatureFileOutput = Static<typeof ReadFeatureFileOutputSchema>;

export type StartParams = Static<typeof StartParamsSchema>;
export type DecideParams = Static<typeof DecideParamsSchema>;
export type AbortParams = Static<typeof AbortParamsSchema>;
export type AdoptParams = Static<typeof AdoptParamsSchema>;
export type StartOutput = Static<typeof StartOutputSchema>;
export type DecideOutput = Static<typeof DecideOutputSchema>;
export type AbortOutput = Static<typeof AbortOutputSchema>;
export type AdoptOutput = Static<typeof AdoptOutputSchema>;
