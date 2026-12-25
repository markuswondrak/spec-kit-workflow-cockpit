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
  `spec-kit-cockpit`) renders run status, current step, open gate with exact declared options, and
  any `conditions` directly outside the model loop. Subsequent stacked slices layer UI surfaces
  and host-backed lifecycle routing onto this same adapter boundary without moving lifecycle
  ownership into TypeScript.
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
- **Rebind-per-session lifecycle and mode guards.** Session state binds on `session_start` (or
  lazily on first use) and releases idempotently in `session_shutdown`. The extension never
  captures `ctx` across sessions or events; every handler operates only on the `ctx` argument
  passed to that invocation. All four read tools work across TUI, JSON, and print modes; terminal
  UI interactions are guarded behind `ctx.hasUI` and UI capability probes so non-interactive modes
  degrade cleanly without crashing.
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
- Pi and the Textual TUI share one source of truth for run state, composed steps, declared gate
  options, Feature File bounds, and ownership claims.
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
- **Re-implementing lifecycle logic or run-file parsing in TypeScript.** Duplicates
  `ExecutionTree`, `GateTarget`, `StartGuard`, `RunClaimStore`, and `EngineSupervisor` across two
  languages, causes drift from the TUI, and violates the single-owner engine boundary
  ([ADR 0004](0004-engine-boundary-opaque.md), [ADR 0006](0006-signal-only-live-group.md),
  [ADR 0013](0013-context-index-pointer-and-start-claim.md), ADR-0016).
- **Capturing `ctx` across sessions or events.** Retains stale UI/session references across
  reloads, session switches, or mode changes; rebinding per session and using each invocation's
  `ctx` keeps lifecycle cleanup and mode guards accurate.
- **Naming the slash command `/cockpit`.** Too generic inside a multi-extension Pi workspace and
  prone to colliding with unrelated extensions; `/spec-kit-cockpit` scopes the command cleanly to
  Spec Kit workflows.
- **Installing the Pi extension as `user_editable`.** Blocks the ADR-0017 self-update contract
  from replacing an outdated extension when `schema_version` or `protocol_version` changes; only
  the skill is user-owned.
