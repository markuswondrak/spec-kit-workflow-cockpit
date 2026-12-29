# 0018. The Pi agent integration is a thin managed TypeScript extension adapter

- Status: Accepted
- Supersedes: -

## Context

[ADR 0016](0016-headless-host-and-json-protocol.md) and
[ADR 0017](0017-installer-policies-and-read-envelope.md) established the UI-free frontend
contracts: one `IntegrationInstaller` with `user_editable` and `managed` artifact policies, one
versioned read envelope (`workflow-cockpit context --json`), and one headless host over
`<worktree>/.workflow-cockpit.sock`.

Pi (`@earendil-works/pi-coding-agent`) loads project-local TypeScript extensions directly via
`jiti` from `.pi/extensions/<name>/index.ts` and discovers skills under `.agents/skills/`. Pi
users need Workflow Cockpit visibility inside Pi — structured read-only tools for the agent and a
direct slash command outside the model loop — without pulling Node or Pi into `workflow-cockpit`'s
Python package, duplicating lifecycle logic in TypeScript, or coupling the extension to brittle
runtime Pi version checks.

## Decision

The Pi integration is a thin, render-and-route TypeScript extension adapter shipped as package
data inside `workflow-cockpit` and installed by `IntegrationInstaller`.

- **Thin render-and-route boundary.** The extension contains no workflow lifecycle logic. It reads
  run state exclusively through `workflow-cockpit context --json` (ADR-0017) and, where lifecycle
  control is routed, speaks only the headless host protocol over
  `<worktree>/.workflow-cockpit.sock` (ADR-0016, including user-only `op: "resume"`). It never
  owns the engine, never spawns `specify` lifecycle commands, never writes `.cockpit-owner.json`,
  never signals a PID or process group, and never infers state when persisted sources report
  `conditions`.
- **Packaged plain `.ts` modules, installed as managed artifacts.** Plain TypeScript modules live
  under `workflow_cockpit/integrations/pi/` (`index.ts` plus small domain-scoped submodules) and
  are included in the Python wheel via package data with no build step, no `node_modules`, and zero
  Python runtime dependency on Node or Pi. `IntegrationInstaller` adds a `pi` target (keyed on
  `.specify/integration.json`) that discovers packaged `workflow_cockpit/integrations/pi/*.ts`
  files (sorted by filename, excluding test files) and installs each into
  `.pi/extensions/workflow-cockpit/<name>.ts` as a `managed` artifact with a
  `.workflow-cockpit-artifact` version sidecar and atomic `os.replace` writes. Pi loads the plain
  `.ts` files directly through `jiti`. For `pi`, the `cockpit-run-context` skill installs into
  `.agents/skills/cockpit-run-context/SKILL.md` under the `user_editable` policy (installed once,
  never overwritten, per [ADR 0008](0008-install-run-context-skill.md) and ADR-0017).
- **Read surface.** The extension invokes `workflow-cockpit context --json` (and `--file <path>`
  for single-file reads) via `execFile` with argv and no shell, with bounded stdout and timeout,
  turning missing binaries, exit code 2, malformed JSON, or timeouts into structured errors rather
  than uncaught exceptions. It exposes four read-only tools (`readOnlyHint: true`, TypeBox
  `parameters`, `outputSchema`, `structuredContent`, and compact `renderCall`/`renderResult`
  renderers), every result tagged with `view: "file"` and reporting `conditions` verbatim:
  - `cockpit_status` — pointer state, run identity, workflow, branch, owner, composed-aware step,
    projection summary, and `conditions`.
  - `cockpit_gate` — open gate (`id`, `runtime_step_id`, `message`, exact declared `options`,
    `on_reject`, `scope_path`, `blocked`, `ledger`) or `null`, plus `conditions`.
  - `cockpit_feature_files` — bounded Feature Files index (`entries`, `truncated`) and
    `conditions`.
  - `cockpit_read_feature_file` — bounded read of one declared Feature File via `--file <path>`
    and `conditions`.
- **Direct `/spec-kit-cockpit` command.** A direct `/spec-kit-cockpit` slash command (command name
  `spec-kit-cockpit`) renders run status, current step, the full formatted process graph, open
  gate with exact declared options, and any `conditions` directly outside the model loop, and
  triggers an immediate status-widget refresh when UI is available. Subsequent stacked slices
  layer host-backed lifecycle routing onto this same adapter boundary without moving lifecycle
  ownership into TypeScript.
- **Inline status widget and width-aware degradation.** Instead of a modal overlay, the adapter
  renders the Python `GraphProjector` projection (`envelope.projection`: `nodes`, `states`,
  `current_node_id`, `current_node_key`, `next_node_id`) inline via
  `ctx.ui.setWidget("workflow-cockpit-status", ...)` without recomputing projection state in
  TypeScript—passing a width-aware TUI Component factory in TUI mode (`ctx.mode === "tui"`) and
  `string[]` lines in RPC mode (`ctx.mode === "rpc"`, because Pi 1.3.x RPC ignores component
  factories), and `undefined` to clear in both. It displays step states (finished, executing,
  pending, failed, aborted, skipped), attempts (`×N` when greater than one), branch paths, and
  composed hierarchy (`depth`, `is_call`, `workflow_id`), degrading cleanly by terminal width:
  - Wide (`>= 72` columns): header line (workflow, branch, status, and gate badge if open) plus
    the full process graph.
  - Medium (`44–71` columns): compact multi-line graph with truncated labels preserving status,
    attempts, and gate visibility.
  - Narrow (`< 44` columns): compact 1–2 line summary (`status`, `done/total` progress, active
    step, open gate notice, and `/spec-kit-cockpit` hint); `/spec-kit-cockpit` provides the full
    process graph on demand.
  When no current run exists (`envelope.run === null`), the widget clears
  (`setWidget("workflow-cockpit-status", undefined)`) rather than cluttering the editor, showing a
  brief notice only when a pointer disagreement or source condition exists.
- **Bounded polling, host-event push seam, and gate notifications.** While no headless host is
  attached, a bounded, non-overlapping poller refreshes the stateless file view
  (`workflow-cockpit context --json`) within the 500 ms responsiveness budget without overlapping
  in-flight calls or blocking the UI; executing any cockpit read tool or `/spec-kit-cockpit` also
  refreshes the widget immediately. The widget/poller controller exposes a clean push/mode seam so
  host-backed lifecycle slices can drive updates from pushed host events without rewriting widget
  rendering. When a gate opens, the adapter emits a human-facing `ctx.ui.notify(...)` toast
  containing the gate step/message, exact declared options, and a `/spec-kit-cockpit` hint,
  deduplicated per gate occurrence `(run_id, runtime_step_id, attempts)` so polling never spams
  repeated toasts while a new gate or new attempt notifies again. Agent wake (`pi.sendMessage`)
  is excluded from this read/widget surface and deferred to the host-backed lifecycle slice.
- **Feature detection, CI typecheck, and opt-in real-Pi contract tests.** The extension probes
  optional Pi UI capabilities (`ctx.ui?.setWidget`, `ctx.ui?.confirm`, `ctx.ui?.select`,
  `ctx.ui?.notify`, etc.) at runtime and returns a structured capability error when one is absent;
  it never refuses to load based on a runtime Pi version check. Repo-only TypeScript verification
  lives in `integrations/pi/` (not packaged in the wheel), declaring
  `@earendil-works/pi-coding-agent`, `@earendil-works/pi-tui`, and `typebox` in
  `peerDependencies` as `"*"` (nothing bundled) and pinning `@earendil-works/pi-coding-agent`
  `1.3.x` in `devDependencies` for CI `tsc --noEmit` and TypeScript unit tests in a dedicated CI
  job. End-to-end real-Pi verification lives in `tests/contract/test_real_pi.py`, gated on
  `WORKFLOW_COCKPIT_REAL_PI` (mirroring `WORKFLOW_COCKPIT_REAL_SPECIFY`) and skipping cleanly
  when unset.
- **Rebind-per-session lifecycle and mode guards.** Session state binds on `session_start`
  (which Pi 1.3.x fires for `"startup"`, `"reload"`, `"new"`, `"resume"`, and `"fork"`, or lazily
  on first use) and releases idempotently in `session_shutdown`, stopping polling timers and
  clearing the `"workflow-cockpit-status"` widget. The extension never captures `ctx` across
  sessions or events; every handler operates only on the `ctx` argument passed to that invocation.
  All four read tools work across TUI, JSON, and print modes; the status widget and gate
  notifications run in TUI/RPC UI modes only (`ctx.hasUI`), skipping silently in JSON and print
  modes with zero terminal UI calls, and degrading cleanly with structured capability reporting
  when `setWidget` or `notify` is absent on older Pi builds.
- **Schema and protocol mismatch self-update.** Following ADR-0017's self-update contract, the
  extension records the `schema_version` it supports for `context --json` (starts at `1`) and the
  `protocol_version` it supports for the headless host (starts at `1`). On mismatch it runs
  `workflow-cockpit install` at most once per session to update its managed
  `.pi/extensions/workflow-cockpit/` files atomically and prompts the user to run `/reload`,
  reporting any residual incompatibility and never modifying `user_editable` artifacts.

## Consequences

- `workflow-cockpit` remains a standalone Python package with zero Node or Pi runtime
  dependencies; non-Pi integrations and existing installer behavior are unchanged.
- Projects configured with `"pi"` in `.specify/integration.json` get both the managed extension
  and the user-editable skill from one `workflow-cockpit install` (or TUI start), with atomic
  updates driven by `.workflow-cockpit-artifact` sidecars.
- Pi and the Textual TUI share one source of truth for run state, graph projection, composed
  steps, declared gate options, Feature File bounds, and ownership claims.
- Inline widget rendering keeps workflow progress visible without modal input lock-in, and narrow
  terminals stay legible via 1–2 line degradation with `/spec-kit-cockpit` supplying the full
  process graph on demand.
- Because `jiti` executes the packaged `.ts` files without `node_modules`, runtime imports in
  `workflow_cockpit/integrations/pi/` must stay restricted to Node built-ins and Pi's host-provided
  peer packages (`@earendil-works/pi-coding-agent`, `@earendil-works/pi-tui`, `typebox`).
- A self-update on schema or protocol mismatch takes effect only after the user runs `/reload` in
  Pi; the extension does not attempt in-process hot reloading.
- CI adds an isolated Node/`pnpm` job for `tsc --noEmit` and TypeScript unit tests without adding
  Node or Pi to the Python test matrix or wheel distribution checks.

## Rejected alternatives

- **Bundling compiled JavaScript or adding a Node/Pi dependency to the Python package.** Adds a
  build step, bundled drift, and a Node runtime requirement to a standalone Python distribution,
  whereas Pi loads plain `.ts` files via `jiti` and provides its peer packages at runtime.
- **Hard-refusing on runtime Pi version checks.** Brittle across minor/fork builds and redundant
  with capability probing; runtime feature detection degrades per touchpoint while CI
  `tsc --noEmit` pins compatibility against `@earendil-works/pi-coding-agent` `1.3.x`.
- **Re-implementing lifecycle logic, graph projection, or run-file parsing in TypeScript.**
  Duplicates `ExecutionTree`, `GraphProjector`, `GateTarget`, `StartGuard`, `RunClaimStore`, and
  `EngineSupervisor` across two languages, causes drift from the TUI, and violates the
  single-owner engine boundary ([ADR 0004](0004-engine-boundary-opaque.md),
  [ADR 0006](0006-signal-only-live-group.md),
  [ADR 0013](0013-context-index-pointer-and-start-claim.md), ADR-0016).
- **A modal `ctx.ui.custom()` overlay for status display.** Blocks typing and interrupts the
  conversation to view passive workflow status; an inline
  `ctx.ui.setWidget("workflow-cockpit-status", ...)` with width-aware degradation and
  `/spec-kit-cockpit` full-graph output keeps progress visible without modal lock-in.
- **Waking the agent (`pi.sendMessage`) from file-view polling.** Stateless file-view polling
  holds no ownership claim or gate token; waking the agent belongs to the host-backed lifecycle
  slice, while the status widget slice notifies only the human via `ctx.ui.notify()`.
- **Capturing `ctx` across sessions or events.** Retains stale UI/session references across
  reloads, session switches, or mode changes; rebinding per session and using each invocation's
  `ctx` keeps lifecycle cleanup and mode guards accurate.
- **Naming the slash command `/cockpit`.** Too generic inside a multi-extension Pi workspace and
  prone to colliding with unrelated extensions; `/spec-kit-cockpit` scopes the command cleanly to
  Spec Kit workflows.
- **Installing the Pi extension as `user_editable`.** Blocks the ADR-0017 self-update contract
  from replacing an outdated extension when `schema_version` or `protocol_version` changes; only
  the skill is user-owned.
