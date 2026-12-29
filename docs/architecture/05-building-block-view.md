# 5. Building Block View

| Field | Value |
|---|---|
| arc42 | 5. Building Block View |
| Tier | 2 |

## Level 1: process

```mermaid
flowchart TB
    subgraph presentation[Presentation - Textual]
        screens[Screens and widgets]
        viewmodel[CockpitViewModel]
    end
    subgraph host[Headless host - no Textual]
        socket[Unix-socket server]
        ops[Owner-view operations]
        lifetime[Run-scoped lifetime]
    end
    subgraph coordination[Coordination]
        session[CockpitSession]
        guard[StartGuard]
    end
    subgraph domain[Read model and domain services]
        services[Registry, resolver, graph, run state, review, git]
        envelope[FileView read envelope]
        installer[IntegrationInstaller]
    end
    subgraph boundary[Engine boundary]
        supervisor[EngineSupervisor]
        pty[PtySession]
        deciders[VerdictInputDecider / InternalPtyDecider]
    end
    screens --> viewmodel --> session
    screens --> guard
    socket --> ops --> session
    socket --> lifetime
    ops --> guard
    session --> services
    session --> supervisor --> pty
    session --> deciders
    envelope --> services
    installer --> services
```

## Bootstrap and environment

| Component | Responsibility |
|---|---|
| `cli` | `workflow-cockpit` entry point and argument parsing (`--project`, `--specify`) for four surfaces: the default Textual cockpit, `context`, `install`, and `serve`; no config file. |
| `IntegrationInstaller` | The single install/update path for frontend artifacts, keyed on the project integration; per-artifact `user_editable`/`managed` policies, version markers, atomic writes, and a never-fatal report. Ships the skill targets plus the `pi` target (discovering packaged `workflow_cockpit/integrations/pi/*.ts` as `managed` artifacts alongside the `user_editable` skill in `.agents/skills/`). Replaces `SkillInstaller`. |
| `ProjectDiscovery` | Locate the nearest Spec Kit project root from the current directory. |
| `Preflight` | Validate platform, Git worktree with `HEAD`, project initialization, and prerequisites with actionable errors. |
| `Compatibility` | Resolve and retain one `specify` executable; enforce `>=1.0,<2.0` and run non-mutating capability probes. |

## Engine boundary

| Component | Responsibility |
|---|---|
| `EngineSupervisor` | Validate the session's preallocated run ID; start or resume with the pinned executable; own/reap one process group; signal only a verified live group; accepts an optional `SpawnPreparer` seam (`engine/spawn.py`) without importing any integration. |
| `PtySession` | Own the internal output PTY per output-producing command; non-blocking reads and complete-or-classified writes. |
| `OutputNormalizer` | Decode with replacement, normalize carriage returns, strip ANSI/control sequences across chunk boundaries, retain complete lines plus the partial line. |
| `integrations` (`engine/integrations.py`, `engine/agy.py`) | Integration-specific `SpawnPreparer` adapters wired from `session/dependencies.py`; dispatches by `.specify/integration.json` (currently `agy`: `SPECKIT_AGY_ALLOW_ALL_TOOLS`, `SPECKIT_INTEGRATION_AGY_EXTRA_ARGS`, and bounded `stream-json` NDJSON formatting). |
| `CommandOutput` | Retain bounded per-attempt stream evidence (`stream_tail`, truncation flag, and structured `--json` failure detail) alongside the session's output history; supports optional terminal-only line formatting that leaves structured `stdout` untouched. |
| `VerdictInputDecider` | Structured gate decisions via `resume -i <name>=<choice> --json`. |
| `InternalPtyDecider` | Fallback gate decisions written once to the managed PTY. |

After a child exits, `EngineSupervisor` waits for `PtySession` to drain output within a bounded
timeout before marking the process reaped. `ProcessCondition` then carries the attempt's bounded
`stream_tail`, whether earlier lines were omitted (`stream_tail_truncated`), whether the reader
reached EOF cleanly (`output_drained`), and any structured `failure_detail`. A new attempt clears
this evidence only after spawning succeeds; the Engine Output drawer keeps the separate session
history on `EngineSupervisor.normalizer` (see the [Runtime View](06-runtime-view.md)).

## Read model and domain services

| Component | Responsibility |
|---|---|
| `WorkflowRegistry` | Parse `workflow-registry.json` and list installed workflows. |
| `WorkflowDefinitionResolver` | Parse YAML and apply enabled overlays; provide effective launch inputs and steps, and the root inputs a called workflow's gate consumes. |
| `WorkflowDefinitionParser` | Turn the effective definition into declared control flow, following literal call targets into their installed definitions so every scope is validated. |
| `ControlFlowGraph` | Generic graph of nodes, edges, branches, loops, gates, and calls; node identity is the engine's scope path, so a bare step id in two scopes stays distinct. |
| `ExecutionTree` (`services/execution_tree.py`) | Decode `state.json` `execution` version 2 into frozen dataclasses: zip each sequence's YAML `source` against its `nodes`, apply the engine's source-sharing rule, and version-guard everything else as unsupported. |
| `execution_walk` (`services/execution_walk.py`) | Walk the tree: the engine-equivalent active node (children-first, skipping settled subtrees), qualified ids, scope paths, occurrence paths, and the scope-occurrence timing key. |
| `VerdictTrace` (`services/verdict_trace.py`) | Trace a child gate's `verdict_input` through every call's `input:` mapping to the root input name `resume -i` accepts, or report it undecidable. |
| `ShapeRules` (`services/shape_rules.py`) | Cross-scope validation of every gate and call target before Start: mixing, parallel interactive gates, retry, dynamic values, `verdict_input` under fan-out, and missing or disabled targets. |
| `GateTarget` (`services/gate_target.py`) | Resolve the one current gate from persisted evidence — the active node for a composed run, the declared node for a legacy run — or a named Abort-only state. |
| `Limits` (`services/limits.py`) | The one shared `state.json` bound used by both the live reader and run discovery. |
| `RunStateReader` | Tolerant reads of independently written `state.json`, `inputs.json`, and `log.jsonl`; skip unchanged files while detecting atomic replacements. |
| `RunCatalog` | Bounded, read-only discovery of `.specify/workflows/runs/` into `RunDescriptor`s; never infers status and imports no engine internals. |
| `RunStore` | Delete one run directory under explicit single-owner safety: single path segment, no live owner, not the session's run, and not `running`/`initializing`. |
| `RunClaimStore` | Read, acquire, and release the single ownership claim of a run, for both started and adopted runs; liveness and stale/PID-reuse detection never signals a process. |
| `definition_from_launch_copy` | Build a `WorkflowDefinition` from the persisted launch-copy `workflow.yml`; authoritative for an adopted run's graph and gates. |
| `GraphProjector` | Combine the static graph with runtime state into status, active path, attempts, and timings. |
| `GitService` | Read `HEAD`, branch, and dirty state of the project worktree. |
| `FeatureReviewService` | Resolve the declared feature directory; list files; detect binary, large, and Markdown files; read current content. |
| `ContextIndexWriter` | Write the stable `current_run` context index as a pointer to the authoritative sources, never a copy; a failure is reported but never interrupts the run. |
| `CurrentRunPointerWriter`/`Reader` (`services/current_run_pointer.py`) | Write and read the pointer pair: `current_run.json` first, then the Markdown index as the commit marker; report a disagreement between the two instead of guessing. |
| `FileView` (`services/file_view.py`) | Build the versioned, bounded, read-only read envelope from the existing readers: pointer state, run, composed-aware step, gate with declared options and ledger, UI projection, bounded Feature Files index, per-source conditions, and an optional bounded single-file read. |
| `StartGuard` (`services/start_guard.py`) | Refuse Start when the current-run pointer names a non-terminal run, with a message naming the run and the adopt-or-abort alternatives; shared by the TUI and the host. |
| `EditorLauncher` | Suspend and restore Textual around `$EDITOR` at a paused gate only. |

## Coordination

| Component | Responsibility |
|---|---|
| `CockpitSession` | Presentation facade that composes services; starts a new run, adopts an existing one, inspects an existing run read-only, or deletes a stale one; exposes the `submit_decision(choice, token)` and `resume_run(token)` seams. |
| `RunAdopter` | Orchestrate describe -> claim -> launch-copy definition for an existing paused or failed run; binds identity and spawns nothing. |
| `GateDecisionCoordinator` | Project every current gate into one transport-independent `GateSnapshot`; own opaque tokens and write-once reconciliation per scope occurrence, including the single adopted gate resume. |
| `ResumeCoordinator` | Project the resume affordance for an adopted `failed` run and issue exactly one bare `resume`; own the opaque write-once token, the reserve-before-boundary rule, and the release-on-`NOT_WRITTEN` rule. |
| `PollingLoop` | Publish an immutable `RunSnapshot` on a 250 ms monotonic schedule. |
| `RunSnapshot` | Immutable view of status, graph projection, gate, review data, output tail, and outcome. |
| `SignalHandler` | On catchable `SIGINT`, `SIGHUP`, `SIGTERM`, attempt bounded best-effort abort without confirmation. |

## Headless host

| Component | Responsibility |
|---|---|
| `host/protocol.py` | Line-delimited JSON framing (1 MiB line bound), request/response/event envelopes, `protocol_version`, correlation-id echo, and the structured error codes. Pure, so framing is testable without a socket. |
| `host/operations.py` | The owner-view operations (`list`, `validate`, `start`, `status`, `gate`, `decide`, `abort`, `adopt`, `resume`) delegating to the existing session services; mutating operations serialise on one asyncio lock and every blocking call runs in a worker thread. |
| `host/lifetime.py` | The run-scoped lifetime state machine (`starting -> serving -> releasing -> exited`) and the catchable-death abort hook that signals only a verified live group. |
| `host/server.py` | The asyncio Unix-socket server: bind uniqueness (probe, stale-remnant unlink, path-length refusal), per-connection framing, ordered event fan-out, and lifetime evaluation on every poll. |
| `host/launcher.py` | `serve` detach (`Popen(start_new_session=True)`), the `.gitignore` precheck, the parent's bounded status wait, and the foreground child that runs the server. |

## Presentation

| Component | Responsibility |
|---|---|
| `CockpitApp` | Textual application and screen routing. |
| Screens | Preflight, Launch, Cockpit, `StepInspector`, Confirm, Aborting, Help; a resize guard replaces the layout below 88 x 36. |
| `HeaderRail` (`ui/widgets/header.py`) | Four-row Flight Deck HUD: top gradient crown, Delta icon, product/branch hero row, status-and-elapsed capsule (`#run-status` word-only), telemetry row (run ID, step progress, active scope/workflow, `ADOPTED`/`VIEW ONLY`, active style swatch and fallback notice), and a bottom live step-progress rail. |
| `LaunchHeaderRail` (`ui/widgets/launch_header.py`) | Four-row Flight Deck HUD for the Launch Bay sharing `HeaderRail`'s crown, Delta icon, status capsule, and style swatch/fallback chrome alongside the Hangar sidebar and Mission Briefing (`ui/widgets/launch_briefing.py`). |
| `ExistingRunsList` | Compact, subordinate launch-screen list of discovered run descriptors with an explicit empty state. |
| `Runway` | Scrollable control-flow graph with runtime overlay; collapses nested calls to the active workflow scope with a workflow/scope breadcrumb (`#workflow-name`). |
| `StepInspector` (`ui/screens/inspector.py`) | Read-only modal tree of the projected run steps at open, showing per-step scope path, status, attempts, duration, and call target details. |
| `CommandsMixin` (`ui/screens/commands.py`) | Context-aware `CommandRail` shortcut derivation and run-local `CommandPalette` (`Ctrl+P`) search over valid cockpit actions, including confirmed gate choices. |
| `Focus` | State, Files, Gate, Output (including `z` output zoom), and Outcome surfaces showing feature-file content. |
| `outcome_summary` (`ui/screens/summary.py`) | Terminal focus summary from the run outcome and persisted step timings (completion/skip counts and top-3 longest non-call steps). |
| `GateDecisionBar` | Gate decision affordance: equal-weight buttons for 1-3 declared choices or one compact select for 4+; tracks the selection across refresh. |
| `MarkdownDocumentView` | Read-only formatted rendering of Markdown feature files; other text keeps the plain viewer. |
| `EngineOutput` | Bounded, read-only `RichLog` fed from the supervisor, with output freshness, newest-paragraph accent, and full-width zoom (`z`) reflow. |
| `CommandRail` | Actions valid in the current state, including advertised gate decision shortcuts and responsive pruning alongside transient feedback. |
| `CockpitViewModel` | Map `RunSnapshot` to renderable state; preserve selection, focus, and scroll across refreshes. |
| `LaunchScreen` start path | Consult the shared `StartGuard` before starting, so the TUI refuses a non-terminal current run with adopt-or-abort guidance (the only Textual behavior change in issue 006). |
| `ThemeBridge` | Map the resolved styling template to a registered Textual `Theme`. |

## Styling and shipped artifact

| Component | Responsibility |
|---|---|
| `StylingTemplate` | Immutable validated set of ten required token roles plus optional accents. |
| `TemplateRepository` | Data-only discovery of built-in and project-local templates; deterministic name/alias index. |
| `IntegrationDescriptor` | Tolerant read of `.specify/integration.json` `default_integration`, else the bare `integration` key; never raises. |
| `StylingResolver` | Resolve override -> integration -> `cockpit` default, with a non-fatal fallback notice. |
| `cockpit-skill` | Markdown skill for a user-chosen external agent; consumes only the context-index path; installed into the project integration by the shared installer as a `user_editable` artifact. |
| `pi-extension` (`integrations/pi/*.ts`) | Plain TypeScript Pi extension adapter packaged in `workflow_cockpit/integrations/pi/` (no build step, no `node_modules`, zero Python Node/Pi dependency) and installed into `.pi/extensions/workflow-cockpit/` as `managed` artifacts. Connects on demand to `<worktree>/.workflow-cockpit.sock` (launching `workflow-cockpit serve` when needed, reattaching on `session_start`, closing only the client socket on `session_shutdown`), exposes eight tools—four read (`cockpit_status`, `cockpit_gate`, `cockpit_feature_files`, `cockpit_read_feature_file`; `view: "owner"` when host-backed, else `"file"`) and four UI-confirmed lifecycle tools (`cockpit_start`, `cockpit_decide`, `cockpit_abort`, `cockpit_adopt`; refusing `ui_required` when `!ctx.hasUI`, with zero agent tool for resume)—plus `/spec-kit-cockpit` (`alt+c`) for direct graph/gate/start/abort/adopt actions and user-only failed-run `resume`, an inline width-aware `"workflow-cockpit-status"` widget driven by host events with bounded file-view polling fallback, deduplicated gate notifications and host `gate_open` agent wake, actionable refusal copy, runtime UI feature detection without captured `ctx`, and [ADR 0017](../decisions/0017-installer-policies-and-read-envelope.md) schema/protocol-version self-update ([ADR 0018](../decisions/0018-pi-agent-extension-adapter.md)). |

Source lives in `workflow_cockpit/{bootstrap,engine,host,integrations,services,session,skills,styling,ui}/`.
Repo-only TypeScript typecheck/test configuration lives in `integrations/pi/` and the visual
prototype in `workflow_ui/prototype/`; neither is shipped in the wheel.
