# 9. Architecture Decisions

| Field | Value |
|---|---|
| arc42 | 9. Architecture Decisions |
| Tier | 2 |

## Decision log

Architecture decisions are numbered ADRs under [`docs/decisions/`](../decisions/README.md). This
section is the index; each ADR records context, the decision, consequences, and what was rejected.

| ADR | Decision |
|---|---|
| [0001](../decisions/0001-snapshot-transport.md) | Snapshot transport is an `asyncio.Queue` published with `post_message`. |
| [0002](../decisions/0002-heavy-io-thread-workers.md) | Heavy I/O runs in Textual `@work(thread=True)` workers. |
| [0003](../decisions/0003-minimum-terminal-size.md) | Minimum terminal size is 88 x 36 with a reversible resize guard. |
| [0004](../decisions/0004-engine-boundary-opaque.md) | Engine transport and decision strategy stay opaque to presentation. |
| [0005](../decisions/0005-preallocated-run-identity.md) | Run identity is preallocated and passed via `SPECKIT_WORKFLOW_RUN_ID`. |
| [0006](../decisions/0006-signal-only-live-group.md) | A process group is signalable only while its owned child is verified live. |
| [0007](../decisions/0007-effective-definition-launch-model.md) | The launch model is the effective base-plus-overlay definition. |
| [0008](../decisions/0008-install-run-context-skill.md) | The run-context skill installs into the project integration at startup. |
| [0009](../decisions/0009-universal-interactive-contract.md) | The interactive gate contract applies to any workflow-capable engine. |
| [0010](../decisions/0010-adopt-paused-runs.md) | A paused run may be adopted through an explicit single-owner claim. |
| [0011](../decisions/0011-delete-run-directories.md) | A run directory may be deleted through explicit confirmation. |
| [0012](../decisions/0012-release-versioning.md) | The package version is single-sourced and releases are tag-driven from main. |
| [0013](../decisions/0013-context-index-pointer-and-start-claim.md) | The context index is a pointer, and every Cockpit-owned run holds the claim. |
| [0014](../decisions/0014-resume-failed-runs.md) | A failed run may be adopted and resumed once from its recorded step. |
| [0015](../decisions/0015-read-the-persisted-execution-tree.md) | The persisted execution tree is read as a versioned structure, never guessed at. |
| [0016](../decisions/0016-headless-host-and-json-protocol.md) | A headless host owns one run over a line-delimited JSON socket, reusing the session services. |
| [0017](../decisions/0017-installer-policies-and-read-envelope.md) | One installer with artifact policies and version markers, plus a versioned read envelope and a JSON pointer twin. |
| [0018](../decisions/0018-pi-agent-extension-adapter.md) | The Pi agent integration is a thin managed TypeScript extension adapter over the read envelope and headless host. |

## How to add an ADR

1. Take the next free number in `docs/decisions/`.
2. Use the same template: Title, Status, Context, Decision, Consequences, Rejected alternatives.
3. Add the row above and list it in [`docs/decisions/README.md`](../decisions/README.md) in the same
   change. The ADR test fails on any orphaned or unlisted ADR.
