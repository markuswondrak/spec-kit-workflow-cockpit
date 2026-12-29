# 3. Context and Scope

| Field | Value |
|---|---|
| arc42 | 3. Context and Scope |
| Tier | 2 |

## Business context

The Cockpit sits between a user's terminal and an already initialized Spec Kit project. It shows
one run and owns that run's lifecycle; the workflow engine remains the only thing that actually
advances a workflow. It starts a new run, discovers and adopts an existing paused or failed run, or
inspects an existing run read-only under `.specify/workflows/runs/`.

```mermaid
flowchart TB
    user([User]) -->|select, adopt, inspect, decide, resume, abort| cockpit[workflow-cockpit]
    cockpit -->|run / resume / status| specify[specify CLI]
    cockpit -->|read state.json, inputs.json, log.jsonl, workflow.yml| runfiles[(.specify run files)]
    cockpit -->|read HEAD, branch, dirty| git[(Git worktree)]
    cockpit -->|SIGINT, TERM, KILL| group[owned engine process group]
    cockpit -->|write current_run index and JSON twin| runfiles
    cockpit -->|write ownership claim| runfiles
    cockpit -->|suspend + restore| editor[$EDITOR]
    frontend(["Frontend / Pi adapter"]) -->|context --json| cockpit
    frontend -->|install| cockpit
    frontend -->|line-delimited JSON over .workflow-cockpit.sock| cockpit
    agent([External coding agent]) -->|invoke cockpit-run-context| runfiles
    specify --> runfiles
```

The engine is never modified. Cockpit's only writes inside `.specify/` are the stable context index
at `.specify/workflows/runs/current_run` and its JSON twin `current_run.json`, which point at the
authoritative sources instead of copying them, and the Cockpit-owned ownership claim
`runs/<run_id>/.cockpit-owner.json`, held for every run Cockpit starts or adopts; lifecycle state
changes only through `specify workflow resume`. The headless host adds one artifact outside
`.specify/`: the gitignored socket `.workflow-cockpit.sock` at the worktree root.

## Technical context

| Neighbor | Interface | Direction |
|---|---|---|
| `specify` CLI | `workflow run`, `workflow resume`, capability probes; argv without a shell | write |
| Persisted run files | `state.json`, `inputs.json`, `log.jsonl`, `workflow.yml` | read |
| Run directories | bounded discovery of `.specify/workflows/runs/` and the `current_run` index | read |
| Ownership claim | `runs/<run_id>/.cockpit-owner.json` (owner identity plus liveness evidence) | write |
| Workflow catalog | `.specify/workflows/workflow-registry.json` | read |
| Git | `HEAD`, branch, dirty state via `GitService` | read |
| Engine process group | signals only while the owned child is verified live | signal |
| `$EDITOR` | suspend/restore Textual while paused at a gate | interactive |
| External agent | `cockpit-run-context` skill reads the context index only | read |
| Other frontends | `context --json` envelope, `install`, and the host socket | read/write |
| Pi agent | Managed `.pi/extensions/workflow-cockpit/*.ts` adapter (`context --json`, `.workflow-cockpit.sock`, `/spec-kit-cockpit` / `alt+c`, read and confirmed lifecycle tools) and `.agents/skills/` skill | read/write |
| Host socket | `.workflow-cockpit.sock` at the worktree root (gitignored) | read/write |

## External interfaces

- **Launch:** `workflow-cockpit [--project PATH]`; discovers the nearest Spec Kit project root. The
  default surface is the Textual cockpit; `context`, `install`, and `serve` are subcommands of the
  same entry point, sharing `--project`/`--specify`.
- **Read command:** `workflow-cockpit context --json [--file PATH]` prints exactly one
  versioned JSON envelope (the file view) on stdout and nothing else; diagnostics go to stderr. It
  exits 0 whenever an envelope is produced — including no run and any source condition — and 2 only
  for no discoverable project or invalid arguments (a `--file` outside the declared Feature Files
  index or escaping the resolved declared feature directory). It is read-only: no writes, no claim,
  no signals.
- **Install command:** `workflow-cockpit install` installs every artifact registered for the
  project's integration and prints one `<outcome> <relative-path> [reason]` line per artifact. It
  exits 0 even when an individual artifact fails, and 2 only when no project is found. The TUI
  start path runs the same installer, non-fatally.
- **Host command:** `workflow-cockpit serve` detaches a headless host that owns one run over the
  line-delimited JSON socket at the worktree root; a second host is refused with
  `host_already_running`. `serve` is POSIX-only: Unix domain sockets and process groups are the
  mechanism, so native Windows is out of scope for it (`context` and `install` stay portable).
- **Compatibility:** one resolved `specify` executable in the tested range (`>=1.0,<2.0`); refused
  outside it with install guidance.
- **Context index:** a Markdown index (not a snapshot) listing authoritative live sources for a
  user-chosen external agent, plus the `current_run.json` pointer twin for programs. Both carry the
  same run identity; a reader that finds them disagreeing reports the disagreement instead of
  guessing.
- **Skill:** `cockpit-run-context` consumes only the context-index path and never invokes workflow
  lifecycle commands. It stays inside the worktree: process liveness is read with `ps`, never
  `/proc`, so it triggers no out-of-project permission prompt.
- **Pi extension adapter:** when `.specify/integration.json` declares `pi`, `workflow-cockpit
  install` (and TUI start) installs the packaged plain-TypeScript modules from
  `workflow_cockpit/integrations/pi/` into `.pi/extensions/workflow-cockpit/` as `managed`
  artifacts (with `.workflow-cockpit-artifact` version sidecars) and installs
  `cockpit-run-context` into `.agents/skills/cockpit-run-context/SKILL.md` as `user_editable`.
  Inside Pi, the adapter exposes eight tools—four read-only (`cockpit_status`, `cockpit_gate`,
  `cockpit_feature_files`, `cockpit_read_feature_file`; labeled `view: "owner"` when backed by a
  live host owning the run, else `view: "file"`) and four confirmed UI-only lifecycle tools
  (`cockpit_start`, `cockpit_decide`, `cockpit_abort`, `cockpit_adopt` routed through
  `<worktree>/.workflow-cockpit.sock` after one-keypress `ctx.ui.confirm`, refusing with
  `ui_required` when `!ctx.hasUI`)—with no agent tool for failed-run resume. The direct
  `/spec-kit-cockpit` command (`alt+c`) provides full process-graph inspection and direct
  gate/start/abort/adopt actions plus strictly user-only failed-run `resume` (warning that
  restarting discards failure evidence before adopting and calling host `op: "resume"`) outside
  the model loop. In UI modes only, an inline width-aware `"workflow-cockpit-status"` widget is
  driven by host events (with automatic fallback to bounded file-view polling) alongside
  deduplicated gate-open notifications and host-event agent wake (without autonomous
  decision-making). Closing Pi disconnects only the client socket so a live host keeps running;
  the adapter never spawns `specify` or signals processes
  ([ADR 0018](../decisions/0018-pi-agent-extension-adapter.md)).
- **Adoption, inspection, and deletion:** the launch screen lists bounded, read-only run descriptors.
  An adoptable `paused` run can be claimed and decided and an adoptable `failed` run claimed and
  resumed once from its recorded step; any usable run (including `running`, terminal, or
  foreign-owned) can be inspected read-only without acquiring a claim or spawning processes; and a
  confirmed user action may delete one stale run directory under the safety rules in
  [ADR 0011](../decisions/0011-delete-run-directories.md).

## Engine contract

Recorded against `specify 1.0.6.dev0` and applied to every build that passes the range check and
workflow capability probe; every row is covered by a Cockpit test or a code reference.

- **Version.** `specify --version` prints `specify <pep440>`. Tested range `>=1.0,<2.0`; prereleases
  in range are accepted, `0.16.1` and `2.0.0` are refused. Probes are non-mutating:
  `specify workflow --help` lists `run resume status list`, and `specify workflow run --help`
  lists `--input/-i` and `--json`.
- **Launch.** `specify workflow run <workflow_id> -i <name>=<value> ...` with **no shell**. `-i`
  values are strings the engine coerces. cwd is the selected canonical project root and
  `SPECIFY_INIT_DIR` is set to it on every child. `SPECKIT_WORKFLOW_RUN_ID` is used verbatim.
- **`agy` integration defaults.** When `.specify/integration.json` declares `agy`, both `start`
  and `resume` set `SPECKIT_AGY_ALLOW_ALL_TOOLS=1` in `child_env` (unless either
  `SPECKIT_AGY_ALLOW_ALL_TOOLS` or `SPECKIT_INTEGRATION_AGY_ALLOW_ALL_TOOLS` is already present)
  and append `--output-format stream-json` to `SPECKIT_INTEGRATION_AGY_EXTRA_ARGS` (preserving
  existing flags; skipped if `--output-format` is already supplied or quoting cannot be parsed).
  When `stream-json` is active, Cockpit formats terminal NDJSON events into bounded readable lines
  without altering structured `resume --json` stdout parsing. Other integrations are unchanged.
- **Run files.** `runs/<run_id>/` contains `workflow.yml` (written first), then atomic
  `state.json`/`inputs.json` (temp file + `os.replace`) and append-only `log.jsonl`. Cockpit
  refuses to spawn when the run directory already exists. Since `specify 1.4.3`, startup
  validation can exit before the engine creates the directory. Cockpit defers Start pointer
  publication until the directory exists and it holds the claim, so an early rejection leaves the
  prior pointer pair untouched. With no readable state it reports a bounded, normalized excerpt
  from the exited process as a diagnostic, not as run state.
- **Feature directory.** When `SPECIFY_FEATURE_DIRECTORY` is set and non-empty, it takes
  precedence over `.specify/feature.json` with no silent fallback if missing or invalid (including
  when `SPECIFY_FEATURE_NO_PERSIST` suppresses `.specify/feature.json`). Relative paths resolve
  against the project root and absolute paths resolve directly; directories inside the project root
  normalize to project-relative POSIX paths while declared external directories normalize to
  canonical absolute POSIX paths. Directory scans, TUI reads, `$EDITOR` opens, and
  `context --json --file` are strictly confined to the resolved declared feature directory
  (blocking `..` traversal and symlink escapes).
- **Workflow origin.** Optional `state.json` fields `installed_workflow_id`,
  `installed_registry_root`, and `installed_origin_tracked` identify the registry that gates
  resume. An installed ID uses the current project unless a cross-project root is recorded; that
  root must be absolute, present, a directory and non-symlinked. Legacy runs check the persisted
  `workflow_id` locally; tracked runs without an installed ID bypass the check. Cockpit reads but
  never changes the owner registry. Disabled workflows and unsafe or unreadable owners or
  registries stay view-only; a missing registry or an absent entry is not itself disablement.
- **Run-file bounds.** Every read of `state.json` is bounded by one shared constant,
  `MAX_STATE_BYTES` = 4 MiB (`workflow_cockpit/services/limits.py`), in both run discovery and the
  live reader. Above it the run is reported "state.json too large" and never read unbounded; the
  log tail keeps its separate 256 KiB window. A composed run's `state.json` embeds one frozen
  definition per bound call and retains each step's output after completion, which is why the bound
  is above the old 256 KiB discovery limit. The read command reuses these bounds and reports each
  truncation: the Feature Files index is capped at `MAX_FEATURE_FILES`, a single-file read is capped
  at the UI's preview limit, the pointer pair is capped at 64 KiB, and the workflow registry read
  is capped at 1 MiB.
- **Execution tree.** From `specify 1.1.3`, `state.json` also carries `execution` (version 2): the
  persisted tree of the root and called scopes, with a YAML `source` string zipped against a
  parallel `nodes` list of `phase`/`active`/`result`/`outcome` records, one frozen definition per
  bound `type: workflow` call, and single-sequence `children` expansions for `if`, `switch`, and
  custom `next_steps` steps (own YAML `source`, same workflow scope with `scope_path` extended only
  by the parent step id, bare `qualified_id`).
  Cockpit reads it as a persisted structure
  ([ADR 0015](../decisions/0015-read-the-persisted-execution-tree.md)): only version 2 is
  interpreted, an absent `execution` is a legacy run, `done` leaves with
  `result.status == "skipped"` (such as unfilled `type: slot` steps) project as `"skipped"`, and
  the active node is the engine's first
  unfinished node in a children-first walk — never the per-node `active` marker, which every
  entered node carries. `log.jsonl` events from a called scope add `workflow_id` and an index-based
  `execution_path`; Cockpit treats the path as an opaque tuple key, so scopes never merge. Cockpit
  never imports the engine: the reading is re-verified by a gated contract test that diffs it
  against the engine's own `status --json`.
- **Gates.** `verdict_input` gates resume with `resume -i <name>=<choice> --json`; gates without it
  are answered by one write to the managed PTY. The recorded prompt contract applies to any
  supported engine, so interactive gates are not restricted to a single release. The engine exposes
  no abort command, so Abort uses signals. A gate inside a called scope is taken from the active
  node of the execution tree, and its `verdict_input` is traced through every call's `input:`
  mapping to the root input name the engine accepts, so the submission is always one
  `resume -i <root_input>=<choice>`.
- **Resume errors.** On a non-zero exit, a structured resume can return an stdout JSON `error`
  or stderr text. Cockpit captures stdout separately for `resume --json` (64 KiB parse limit) and
  prefers a usable JSON error, then normalized stderr, then that invocation's output tail.
  Bare Resume keeps its existing transport. The supervisor drains the exited command within a
  bounded window before a new command can be submitted. Output and exit codes explain failures
  without overriding `state.json` or authorizing another submission.

Out of scope: workflow authoring/installation, built-in multi-run history, multi-run dashboards,
automatic run cleanup or archiving, launching or editing workflow definitions, adopting `running`
runs, taking over a run held by another live process, hosted services, launching or managing coding
agents, notifications, localization, and native Windows. Deleting a stale run is an explicit,
confirmed capability, not automatic history management. The headless host is POSIX-only (Unix
domain sockets and process groups); the read and install commands stay portable.
