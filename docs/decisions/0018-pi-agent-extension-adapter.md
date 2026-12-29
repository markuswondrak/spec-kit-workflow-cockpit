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
- **Read surface and owner vs file view.** The extension invokes
  `workflow-cockpit context --json` (and `--file <path>` for single-file reads) via `execFile`
  with argv and no shell, with bounded stdout and timeout, turning missing binaries, exit code 2,
  malformed JSON, or timeouts into structured errors rather than uncaught exceptions. It exposes
  four read-only tools (`readOnlyHint: true`, TypeBox `parameters`, `outputSchema`,
  `structuredContent`, and compact `renderCall`/`renderResult` renderers) reporting `conditions`
  verbatim:
  - `cockpit_status` — pointer state, run identity, workflow, branch, owner, composed-aware step,
    projection summary, and `conditions`.
  - `cockpit_gate` — open gate (`id`, `runtime_step_id`, `message`, exact declared `options`,
    `on_reject`, `scope_path`, `blocked`, `ledger`) or `null`, plus `conditions`.
  - `cockpit_feature_files` — bounded Feature Files index (`entries` with canonical `file://`
    `uri`, `truncated`) and `conditions`.
  - `cockpit_read_feature_file` — bounded read of one declared Feature File via `--file <path>`
    (with canonical `file://` `uri`) and `conditions`.
  Feature File links resolve relative paths against the discovered project root (`.specify/`)
  while preserving external absolute paths, rendering Markdown `file://` links in agent-facing
  tool output, non-TUI `/spec-kit-cockpit`, and `gate_open` wake messages, and width-safe OSC 8
  terminal hyperlinks in Pi TUI renderers, `/spec-kit-cockpit`, and the status widget (with
  plain-path fallback in RPC mode).
  When a live headless host owns the current run, `cockpit_status` and `cockpit_gate` label their
  results `view: "owner"` (surfacing owner-side `claim`, `host`, `gate.token`, and `gate.ledger`);
  otherwise all read results come from the stateless read envelope labeled `view: "file"`.
- **Headless host client and session attachment.** For lifecycle operations and live event
  delivery, the adapter speaks ADR-0016's line-delimited JSON protocol (`protocol_version = 2`,
  1 MiB line bound, correlation `id`, pushed events `gate_open`, `status_changed`, `terminal`)
  over `<worktree>/.workflow-cockpit.sock`. On `session_start`, it silently reattaches when the
  socket is already live. When a lifecycle operation needs a host and none is listening, it
  launches detached `workflow-cockpit serve` via `execFile` (no shell) and connects once ready,
  handling `host_already_running` by connecting to the live host; it never spawns `specify` and
  never signals a PID. On `session_shutdown`, it closes only the client socket and never stops or
  aborts the host, preserving ADR-0016's run-scoped lifetime so in-flight steps continue running.
- **Confirmed lifecycle tools (`cockpit_start`, `cockpit_decide`, `cockpit_abort`, `cockpit_adopt`).**
  Four write-side tools (`readOnlyHint: false`, TypeBox `parameters`, `outputSchema`,
  `structuredContent`, `renderCall`/`renderResult`, `view: "owner"`) route lifecycle writes
  through the headless host behind mandatory UI confirmation—bringing the adapter's registered
  Pi tool surface to exactly eight tools (four read + four write), with **no** agent tool for
  failed-run resume:
  - When `!ctx.hasUI` (JSON or print modes), all four refuse immediately with structured error
    code `ui_required` before spawning a host or mutating state; missing Pi UI capabilities
    (`confirm`, `select`) return structured errors via feature detection rather than crashing.
  - `cockpit_start` (`{ workflow_id, values? }`) validates the workflow and inputs via host
    `list`/`validate`, checks for a non-terminal current run, presents a one-keypress
    `ctx.ui.confirm` naming workflow, branch, and resolved inputs, returns `{ ok: false,
    cancelled: true }` on cancel without calling `start`, and calls host `op: "start"` only on
    confirm.
  - `cockpit_decide` (`{ run_id, option }`) validates against latest host `status` and `gate`
    (matching `run_id`, open selectable gate, and `option` strictly within exact declared
    `gate.options`, refusing undeclared options before any dialog), shows a one-keypress
    `ctx.ui.confirm` naming `run_id`, gate id/message, and proposed `option`, and submits host
    `op: "decide"` with `{ option, token }` only on confirm.
  - `cockpit_abort` (`{ run_id }`) validates `run_id` against the host-owned non-terminal run,
    shows a one-keypress `ctx.ui.confirm` naming `run_id`, workflow, and step, and calls host
    `op: "abort"` with the confirmed `run_id` for the host to check under its mutation lock.
  - `cockpit_adopt` (`{ run_id }`, [ADR 0010](0010-adopt-paused-runs.md)) pre-validates against
    latest persisted file-view and claim state: it accepts only `paused` runs with
    `owner: "none"` or `owner: "stale"` (recovering a stale dead-PID claim via host `op: "adopt"`
    without signalling any PID) and refuses missing runs (`run_missing`), non-paused runs
    (`run_not_paused`, directing `failed` runs to `/spec-kit-cockpit resume`), and live foreign
    claims (`claim_live_foreign`). It shows a one-keypress `ctx.ui.confirm` naming `run_id`,
    workflow, current step/gate, and any stale-claim recovery note; cancel returns `{ ok: false,
    cancelled: true }` with zero host writes, while confirm connects/spawns the host on demand,
    calls host `op: "adopt"` with `{ run_id }`, and refreshes widget/events so the adopted run
    continues cleanly with `cockpit_decide`, `cockpit_abort`, and `/spec-kit-cockpit`.
- **Direct `/spec-kit-cockpit` actions, `alt+c` shortcut, and user-only failed-run resume.** A
  direct `/spec-kit-cockpit` slash command (command name `spec-kit-cockpit`, also reachable via
  the `alt+c` shortcut registered with `pi.registerShortcut` when `ctx.hasUI`) renders run status,
  current step, the full formatted process graph, open gate with exact declared options, and any
  `conditions` outside the model loop, refreshes the status widget immediately, and in UI modes
  offers direct user-driven actions via `ctx.ui.select` and `ctx.ui.confirm`:
  - Decide an open gate (selecting from exact declared `gate.options` only plus confirm -> host
    `op: "decide"` with a fresh token).
  - Start a workflow (pick an enabled workflow from `list`, gather/validate inputs, confirm ->
    host `op: "start"`).
  - Abort an active run (confirm -> host `op: "abort"`).
  - Adopt a paused run (`/spec-kit-cockpit adopt [run_id]`, defaulting to the current pointer's
    `run_id` when omitted, and offered in the interactive menu when an adoptable paused run
    exists), applying the same ADR-0010 pre-validation, stale-claim recovery, and one-keypress
    confirmation as `cockpit_adopt`.
  - **Resume a failed run (strictly user-only, [ADR 0014](0014-resume-failed-runs.md)):** exposed
    exclusively through `/spec-kit-cockpit resume [run_id]` and the interactive menu when a failed
    run exists—never as an agent tool. For a host-owned failure the menu requires an available
    resume token and does not offer Abort. It pre-validates before any host mutation (refusing
    `!ctx.hasUI` with `ui_required`, `run_missing`, `run_not_failed`, and `claim_live_foreign`),
    then shows an explicit one-keypress `ctx.ui.confirm` naming `run_id`, workflow, failing step
    if known, and warning that restarting the failed step discards failure evidence. Cancelling
    performs zero host spawn, zero adopt, zero resume, and zero writes. Only after confirmation
    does it connect to the host, call host `op: "adopt"` (`{ run_id }`) if the host does not yet
    own the run, re-read `status.resume`, verify `status.resume.available` and
    `status.resume.token` (refusing cleanly with `resume_unavailable` and `status.resume.reason`
    when unavailable), and submit host `op: "resume"` with `{ token: status.resume.token }`.
  - View status and the full process graph (read-only).
- **Inline status widget and width-aware degradation.** Instead of a modal overlay, the adapter
  renders the Python `GraphProjector` projection (`envelope.projection`: `nodes`, `states`,
  `current_node_id`, `current_node_key`, `next_node_id`) inline via
  `ctx.ui.setWidget("workflow-cockpit-status", ...)` without recomputing projection state in
  TypeScript—passing a width-aware TUI Component factory in TUI mode (`ctx.mode === "tui"`) and
  `string[]` lines in RPC mode (`ctx.mode === "rpc"`, because Pi 1.3.x RPC ignores component
  factories), and `undefined` to clear in both. It displays step states (finished, executing,
  pending, failed, aborted, skipped), attempts (`×N` when greater than one), branch paths, and
  composed hierarchy (`depth`, `is_call`, `workflow_id`), degrading cleanly by terminal width:
  - Wide (`>= 72` columns): header line (`[owner view]` when backed by a live host owning the run,
    otherwise `[file view]`, plus workflow, branch, status, and gate badge if open), full process
    graph, and a bounded clickable review-file strip when Feature Files exist.
  - Medium (`44–71` columns): compact multi-line graph with truncated labels preserving status,
    attempts, and gate visibility.
  - Narrow (`< 44` columns): compact 1–2 line summary (`status`, `done/total` progress, active
    step, open gate notice, and `/spec-kit-cockpit` hint); `/spec-kit-cockpit` provides the full
    process graph on demand.
  When no current run exists (`envelope.run === null`), the widget clears
  (`setWidget("workflow-cockpit-status", undefined)`) rather than cluttering the editor, showing a
  brief notice only when a pointer disagreement or source condition exists.
- **Host-event updates, bounded polling fallback, gate notifications, and agent wake.** While
  connected to a live headless host, pushed `status_changed`, `gate_open`, and `terminal` events
  drive widget refreshes and notifications through the status controller's host-event seam; when
  no host owns the displayed run or the socket disconnects, the controller falls back automatically to
  bounded, non-overlapping file-view polling (`workflow-cockpit context --json`) within the 500 ms
  responsiveness budget without overlapping in-flight calls or blocking the UI. Executing any
  cockpit tool or `/spec-kit-cockpit` refreshes the widget immediately. When a gate opens, the
  adapter emits a human-facing `ctx.ui.notify(...)` toast containing the gate step/message, exact
  declared options, and a `/spec-kit-cockpit` hint, deduplicated per gate occurrence
  `(run_id, runtime_step_id, attempts)` so polling never spams repeated toasts while a new gate or
  new attempt notifies again. When the live host pushes `gate_open` for a selectable gate, the
  adapter additionally wakes the agent via `pi.sendMessage(..., { triggerTurn: true, ... })`
  (queued while Pi is busy so wakes are never dropped), deduplicated per
  `(run_id, runtime_step_id, token)`; the wake message names `run_id`, gate id/message, and exact
  declared options and explicitly instructs the agent to ask the user and call `cockpit_decide`
  only after the user states their verdict, never deciding autonomously.
- **Actionable refusal copy.** Tools and `/spec-kit-cockpit` surface clear structured codes and
  remediation guidance for ownership, lifecycle, and handover refusals: `claim_live_foreign`
  (including when the file view reports `owner: "live_foreign"` with no host socket, explaining
  that another live Cockpit surface such as the TUI owns `<run_id>` and instructing the user to
  switch to it or close it once paused to adopt), `run_in_progress`, `host_already_running`,
  `undeclared_option`, `stale_token`, `gate_not_open`, `socket_path_too_long`, `ui_required`,
  `run_missing`, `run_not_paused`, `run_not_failed`, `resume_unavailable`, and run-id mismatch.
- **Feature detection, CI typecheck, and opt-in real-Pi contract tests.** The extension probes
  optional Pi UI capabilities (`ctx.ui?.setWidget`, `ctx.ui?.confirm`, `ctx.ui?.select`,
  `ctx.ui?.notify`, etc.) at runtime and returns a structured capability error when one is absent;
  it never refuses to load based on a runtime Pi version check. Repo-only TypeScript verification
  lives in `integrations/pi/` (not packaged in the wheel), declaring
  `@earendil-works/pi-coding-agent`, `@earendil-works/pi-tui`, and `typebox` in
  `peerDependencies` as `"*"` (nothing bundled) and pinning `@earendil-works/pi-coding-agent`
  `1.3.x` in `devDependencies` for CI `tsc --noEmit` and TypeScript unit tests in a dedicated CI
  job. End-to-end real-Pi verification lives in `tests/contract/test_real_pi.py`,
  `tests/contract/test_real_pi_lifecycle.py`, and `tests/contract/test_real_pi_handover.py`
  (sharing harness helpers in `tests/contract/pi_support.py`), gated on `WORKFLOW_COCKPIT_REAL_PI`
  (mirroring `WORKFLOW_COCKPIT_REAL_SPECIFY`) and skipping cleanly when unset.
- **Rebind-per-session lifecycle and mode guards.** Session state binds on `session_start`
  (which Pi 1.3.x fires for `"startup"`, `"reload"`, `"new"`, `"resume"`, and `"fork"`, silently
  reattaching to any live `.workflow-cockpit.sock`, or lazily on first use) and releases
  idempotently in `session_shutdown`, stopping polling timers, clearing the
  `"workflow-cockpit-status"` widget, and closing only the client socket while leaving any live
  headless host running. The extension never captures `ctx` across sessions or events; every
  handler operates only on the `ctx` argument passed to that invocation. All four read tools work
  across TUI, JSON, and print modes; the status widget, gate notifications, `alt+c`, and
  interactive `/spec-kit-cockpit` actions run in TUI/RPC UI modes only (`ctx.hasUI`), skipping
  silently in JSON and print modes with zero terminal UI calls, while write-side lifecycle tools
  refuse with `ui_required` when `!ctx.hasUI` and degrade cleanly with structured capability
  reporting when `setWidget`, `notify`, `confirm`, or `select` is absent on older Pi builds.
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
- Closing or reloading Pi mid-run leaves the detached headless host running, and reopening Pi
  silently reattaches to `.workflow-cockpit.sock` without losing in-flight workflow steps.
- No workflow start, gate decision, abort, adoption, or failed-run resume reaches the engine
  without an explicit user confirmation dialog (`ctx.ui.confirm`), preventing autonomous agent
  gate decisions and keeping non-UI modes strictly read-only.
- Paused runs released by another Cockpit surface (or left with a stale dead-PID claim) hand over
  cleanly to Pi through `cockpit_adopt` or `/spec-kit-cockpit adopt` without signalling any PID,
  while failed-run resume stays strictly user-initiated under `/spec-kit-cockpit resume` (never an
  agent tool) so failure evidence is never discarded without direct human consent.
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
  holds no ownership claim or gate token; agent wake fires strictly from host-pushed `gate_open`
  events (deduplicated per gate token), while file-view polling notifies only the human via
  `ctx.ui.notify()`.
- **Stopping or aborting the headless host on `session_shutdown`.** Violates ADR-0016's
  run-scoped lifetime and would kill an in-flight workflow step on Pi reload or exit;
  `session_shutdown` closes only the client socket.
- **Allowing autonomous agent gate decisions or headless-mode writes without `ctx.ui.confirm`.**
  Undermines human gate authority and operational certainty; every lifecycle write tool refuses
  with `ui_required` when `!ctx.hasUI` and requires one-keypress user confirmation before
  submitting to the host.
- **Exposing failed-run `resume` as an agent tool.** Restarting a failed step discards failure
  evidence and re-executes step side effects; keeping resume strictly user-only via
  `/spec-kit-cockpit resume` ensures direct human initiation and explicit confirmation before any
  host `op: "adopt"` or `op: "resume"` call.
- **Capturing `ctx` across sessions or events.** Retains stale UI/session references across
  reloads, session switches, or mode changes; rebinding per session and using each invocation's
  `ctx` keeps lifecycle cleanup and mode guards accurate.
- **Naming the slash command `/cockpit`.** Too generic inside a multi-extension Pi workspace and
  prone to colliding with unrelated extensions; `/spec-kit-cockpit` scopes the command cleanly to
  Spec Kit workflows.
- **Installing the Pi extension as `user_editable`.** Blocks the ADR-0017 self-update contract
  from replacing an outdated extension when `schema_version` or `protocol_version` changes; only
  the skill is user-owned.
