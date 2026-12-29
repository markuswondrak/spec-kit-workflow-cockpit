# 6. Runtime View

| Field | Value |
|---|---|
| arc42 | 6. Runtime View |
| Tier | 2 |

## Launch and start

```mermaid
sequenceDiagram
    participant U as User
    participant C as cockpit
    participant S as specify
    participant R as run files
    U->>C: workflow-cockpit [--project PATH]
    C->>C: discover root, preflight, compatibility
    C->>C: install frontend artifacts (registered integration targets, non-fatal)
    C->>C: list workflows, present inputs
    U->>C: Start
    C->>C: refuse if the current-run pointer names a non-terminal run
    C->>C: generate run ID, verify run dir absent
    C->>S: workflow run <id> -i name=value (no shell)
    C->>R: write current_run.json, then the Markdown index (pointer only)
    S->>R: create run dir, write state.json / inputs.json / log.jsonl
    C->>R: acquire ownership claim on first poll observing the run dir
```

Skill installation happens only for a real TUI start, not `--check`. A dirty worktree warns but does
not block Start. Start is refused when the current-run pointer names a running or paused run, with
guidance to adopt or abort first; that refusal is the shared `StartGuard` the host also uses. The
run ID is allocated before spawn and passed through `SPECKIT_WORKFLOW_RUN_ID`; directory scanning
never claims ownership during Start. The context index is a pointer to the authoritative sources,
never a copy of them, and its JSON twin is written first so the Markdown file stays the commit
marker. Because the engine creates the run directory after spawn, the ownership claim is written on
the first poll that observes it; a clean close releases it. Adoption is the explicit alternative: a
bounded catalog plus a single-owner claim (below).

### Read and install surfaces

```mermaid
sequenceDiagram
    participant F as Frontend or script
    participant C as cockpit
    participant R as run files
    F->>C: context --json [--file PATH]
    C->>R: read the pointer pair and the run files (bounded)
    C-->>F: one versioned JSON envelope (exit 0, even with conditions)
    F->>C: install
    C->>C: read the project integration key
    C-->>F: one outcome line per artifact (exit 0, even on a failure)
```

Both surfaces are stateless and safe to run with no host and no UI. `context --json` never writes,
never takes the claim, and never signals; a missing, stale, oversized, or partially readable source
is reported in `conditions` and the fields derived from it stay null, so a consumer can never
mistake a guess for persisted evidence. `install` is the single install/update path: a
`user_editable` artifact is never overwritten, a `managed` artifact is replaced atomically when its
version marker differs, and one failure never stops the others.

## Discover and adopt

```mermaid
sequenceDiagram
    participant U as User
    participant C as cockpit
    participant K as RunCatalog
    participant J as RunClaimStore
    participant R as run files
    U->>C: open launch screen
    C->>K: list_existing_runs (bounded, thread worker)
    K->>R: read state.json / workflow.yml / current_run
    K-->>C: RunDescriptor list (newest first, unusable reported)
    U->>C: choose an adoptable paused or failed run, confirm
    C->>J: acquire ownership claim (atomic write)
    J-->>C: acquired / held by live foreign owner (refused)
    C->>R: build definition from launch-copy workflow.yml
    C->>R: write current_run index for the adopted run
    Note over C: no engine process is spawned
    U->>C: confirm a gate decision
    C->>R: exactly one resume (structured or guarded PTY)
```

Discovery is read-only and bounded by run count and per-file caps; a malformed run is reported
unusable with a reason, never hidden or assigned an inferred status. Adoption binds the existing run
ID and spawns nothing; a second live owner is refused and a stale claim from a crash is recovered
without signalling any process.

Alternatively, any usable run (including `running`, terminal, or foreign-owned runs) can be
inspected read-only without acquiring an ownership claim, binding a supervisor, or writing
`current_run`. In view-only mode, gate submission and abort are disabled.

## Delete a stale run

A confirmed delete on the launch screen calls `RunStore.delete`, which refuses a live-owned run, the
session's current run, a `running`/`initializing` run, and any target that is not a direct child of
`.specify/workflows/runs/`. On success it removes that one directory; `ContextIndexWriter` then clears
the `current_run` index if it named the deleted run. No process is signalled and nothing is deleted
without the confirmation ([ADR 0011](../decisions/0011-delete-run-directories.md)).

## Observe

```mermaid
sequenceDiagram
    participant P as PollingLoop (250 ms)
    participant R as RunStateReader
    participant G as GraphProjector
    participant V as CockpitViewModel
    participant W as widgets
    P->>R: read state/inputs/log (skip unchanged)
    R-->>P: tolerant RunStateData
    P->>G: overlay runtime on declared graph
    G-->>P: projection
    P->>V: publish immutable RunSnapshot
    V->>W: update without stealing focus or scroll
```

`PtySession` streams output through `OutputNormalizer` into a bounded `RichLog`. `log.jsonl` remains
the complete source; output is diagnostic, not a second state model. When the snapshot shows the run
leaving a gate for another step, `EngineOutput` restarts so only the new phase is
shown; an abort, a stale snapshot, or a failure with no new output keeps what is on screen. The decision uses the snapshot's gate and outcome, never log text, and the panel stays bounded
with its truncation marker.

## Gate decision

```mermaid
flowchart TB
    gate{Current gate} -->|execution tree present| active[active node from the persisted tree]
    gate -->|legacy run| declared[declared node of current_step_id]
    active --> rules{decidable from this process?}
    rules -->|no| abortOnly[undecidable: named scope and reason, Abort only]
    rules -->|unresolved or unsupported version| abortOnly
    rules -->|yes| kind{has verdict_input}
    declared --> kind
    kind -->|yes| trace[trace call mappings to the root input name]
    trace --> structured[resume -i root_input=choice --json]
    kind -->|no| pty[write selected choice once to managed PTY]
    structured --> persisted[(persisted state authoritative)]
    pty --> persisted
    persisted -->|advanced| observe[continue observing]
    persisted -->|not advanced| abortOnly
```

The decide bar selects its affordance from the declared choice count: one to three choices render as equal-weight buttons, four or more render as one compact select box. Every declared choice is confirmed before dispatch. A PTY submission is sent at most once and never resent while state stays paused. Mixed, dynamic, loop/fan-out, and interactive-retry gate shapes are rejected before Start when deterministic prompt ownership cannot be proven, and the same rules are re-applied to a dynamically bound subtree when the engine binds it.

For a composed run the gate is the *active node* of the execution tree, with its own persisted message and options, so a child gate is never confused with a root step of the same id. Its `verdict_input` is traced upward through every call's `input:` mapping: a mapping value that is exactly `{{ inputs.<name> }}` continues the trace, and anything else makes the gate undecidable. The decision is then exactly one `resume -i <root_input>=<choice>`, and the write-once attempt is keyed per scope occurrence, so the same child called twice can be decided once per occurrence. An unresolved position, an unsupported `execution.version`, or an undecidable bound gate yields a named Abort-only state with the scope path and reason, never a guessed gate.

## Resume a failed run

```mermaid
sequenceDiagram
    participant U as User
    participant B as Cockpit outcome surface
    participant Y as ResumeCoordinator
    participant S as EngineSupervisor
    participant R as run files
    U->>B: press r on an adopted failed run
    B->>Y: project (persisted status is failed)
    Y-->>B: available, named step (and enclosing call when nested), write-once token
    U->>B: confirm Resume
    B->>Y: submit(token)
    Y->>Y: reserve the attempt under the lock
    Y->>S: one bare resume <run_id> (validated stdin policy)
    S->>R: engine continues from current_step_index
    Y-->>B: token consumed (WRITTEN/UNCERTAIN); NOT_WRITTEN releases it
    B->>R: re-read state.json (status is never inferred)
```

Only an adopted run whose persisted status is `failed` offers Resume. The confirmation names the
recorded current step and, when it is nested, its enclosing call chain and the whole nested body
that runs again; for a composed run both the failing leaf and its calls come from the frozen
execution tree, so a child step id is never presented as a root step. A refusal (view-only, stale
token, status outside `paused`/`failed`, or spawn failure) writes nothing and leaves the run
resumable; exactly one bare `specify workflow resume <run_id>` is issued per confirmation
([ADR 0014](../decisions/0014-resume-failed-runs.md)). A call whose own result failed under
`continue_on_error` is shown as failed-and-handled and never changes the persisted run status.

## Abort and lifecycle

```mermaid
stateDiagram-v2
    [*] --> Running
    Running --> Aborting: confirmed Abort or catchable signal
    Aborting --> Reaped: SIGINT, bounded grace, TERM/KILL if needed
    Reaped --> Aborted: clear PID/PGID, record Cockpit-owned outcome
    Running --> Completed
    Running --> Failed
    Aborted --> [*]
    Completed --> [*]
    Failed --> [*]
```

The engine exposes no abort command, so Cockpit sends SIGINT to the recorded engine process group.
A paused run whose command already exited is aborted locally with no signal. `SIGKILL`, host loss,
and power loss carry no cleanup guarantee.

## Headless host

```mermaid
sequenceDiagram
    participant F as Frontend
    participant P as serve (parent)
    participant H as host (detached child)
    participant S as CockpitSession
    F->>P: workflow-cockpit serve
    P->>P: probe the socket, refuse a second host, append .gitignore entry
    P->>H: Popen(start_new_session=True)
    H->>H: bind .workflow-cockpit.sock
    F->>H: {"id","op":"status"}
    H->>S: snapshot (worker thread)
    H-->>F: {"id","ok",result,protocol_version}
    F->>H: {"op":"decide","option","token"}
    H->>S: submit_decision (serialised, write-once)
    H-->>F: response and a gate_open/status_changed/terminal event fan-out
    H->>H: run terminal, or paused with no client past the grace window
    H->>S: release the claim; bounded best-effort abort if a group is live
    H->>H: unlink the socket and exit
```

Every operation delegates to the same `CockpitSession`, gate coordinator, adopter, and supervisor
the TUI uses, so the two surfaces cannot disagree about what a decision or an abort means. A
connection is not a controller: a reconnecting frontend is the same controller, and events fan out
to every connected client ordered by `seq`. Lifetime is run-scoped, never connection-scoped, so a
reload or a disconnect never kills a step. Mutating operations serialise on one asyncio lock, and
blocking session work runs in worker threads, so the loop that reads sockets and evaluates lifetime
never stalls.

### Pi extension host attachment and confirmed lifecycle

On `session_start`, the Pi extension silently reattaches if `<worktree>/.workflow-cockpit.sock` is
already live; when a lifecycle action needs a host and none is listening, it launches detached
`workflow-cockpit serve` and connects (reconnecting cleanly on `host_already_running`). While
connected, host-pushed `status_changed`, `gate_open`, and `terminal` events drive the inline
`"workflow-cockpit-status"` widget and human gate notifications, falling back automatically to
bounded file-view polling unless the host owns the displayed run. Selectable `gate_open` events
also wake the agent once per gate token (`pi.sendMessage(..., { triggerTurn: true, ... })`, queued while
busy) without authorizing autonomous decisions. Lifecycle writes (`cockpit_start`, `cockpit_decide`, `cockpit_abort`, `cockpit_adopt`, and direct
`/spec-kit-cockpit` / `alt+c` actions) require `ctx.hasUI` and an explicit one-keypress
`ctx.ui.confirm` after validating `run_id`, claim/status preconditions, and exact declared gate
options, surfacing structured refusals (`ui_required`, `claim_live_foreign`, `run_in_progress`,
`undeclared_option`, `stale_token`, `gate_not_open`, `socket_path_too_long`, `run_missing`,
`run_not_paused`, `run_not_failed`, `resume_unavailable`) before mutating state. Adoption accepts
only `paused` runs (unclaimed or stale dead-PID claim recovered without signalling) and feeds
directly into normal gate/abort control; failed-run resume is strictly user-only via
`/spec-kit-cockpit resume` (never an agent tool), confirming that restarting discards failure
evidence before adopting (when needed) and submitting host `op: "resume"` with the fresh
`status.resume.token`. On `session_shutdown`, the extension closes only its client socket so the
detached host keeps owning any active step
([ADR 0018](../decisions/0018-pi-agent-extension-adapter.md)).

## Process and state reconciliation

| Process | Persisted state | Cockpit interpretation |
|---|---|---|
| live | running/initializing | Running; continue polling and reading output. |
| reaped normally | paused | Paused with no signalable process; Abort only. |
| reaped | completed | Success after output drain and reap. |
| reaped | failed/aborted | Engine terminal result after bounded output drain and reap, with persisted step/cause or eligible live excerpt. |
| reaped | paused at a composed gate | Gate from the execution tree's active node; scope path shown; one `resume -i root_input=choice`. |
| reaped | missing/nonterminal | Unexpected process death; preserve output tail and report failure. |
| live | paused/failed, after confirmed Resume | Running; the resume has started but `state.json` has not advanced yet. |
| reaped non-zero | failed | Resume returned non-zero; the run remains failed and resumable; surface the exit diagnostic. |
| live | any, after confirmed Abort | Aborting; signal only the verified owned group. |
| reaped | any, after Cockpit Abort began | Cockpit-aborted after cleanup completes. |

Failure detail uses nonblank captured `stderr`, then `stdout`, then an eligible live excerpt,
then the persisted step error, run error, or generic `Engine status:` message.

Only a persisted `failed` command or integration result from a Cockpit-owned attempt whose output
reader drained cleanly to EOF (`output_drained`) can use the live excerpt. After process exit,
`EngineSupervisor` completes a bounded drain before reporting the process reaped, including any
final unterminated fragment. An unconfirmed drain (for example, a descendant holding the PTY slave
descriptor open past the drain bound) or output containing no visible text leaves persisted detail
in place. The `engine output (last lines):` excerpt drops trailing blank/invisible lines and keeps
the newest 20 lines and at most 2,000 characters, prefixing `… ` when older lines or characters
were omitted. Early startup crashes with no readable terminal state still surface a bounded
normalized output excerpt when owned.

Read-only inspection, adoption before an owned attempt, `shell` or other step types, successes, and
aborts do not use the live excerpt. Cockpit derives it locally without writing it to disk, calling
an external summarizer, or changing the Engine Output drawer's retention. It is evidence for
display, not a source of run state: persisted run files remain authoritative, and per-attempt
scoping avoids attributing older output to a later failure.

## Dogfooding workflow

Repository changes run through the published `spec-kit-extended-flow` Feature Flow installed from
GitHub:
`specify -> spec-gate -> plan -> plan-gate -> tasks -> analyze -> implement -> converge ->
documentation -> finish`. The documentation step invokes `speckit.extendedflow.documentation`,
which updates affected architecture documents in the same change. The final finish step gathers
context, removes the temporary feature artifacts, and leaves the engine-owned run directory intact.
See [§7 Deployment View](07-deployment-view.md).
