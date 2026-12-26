# Architecture Decision Records

Numbered decisions for `workflow-cockpit`. Each ADR records what was decided and what was
rejected. The set is indexed from [§9 Architecture Decisions](../architecture/09-architecture-decisions.md).

| ADR | Title | Status |
|---|---|---|
| [0001](0001-snapshot-transport.md) | Snapshot transport is an `asyncio.Queue` published with `post_message` | Accepted |
| [0002](0002-heavy-io-thread-workers.md) | Heavy I/O runs in Textual `@work(thread=True)` workers | Accepted |
| [0003](0003-minimum-terminal-size.md) | Minimum terminal size is 88 x 36 with a reversible resize guard | Accepted |
| [0004](0004-engine-boundary-opaque.md) | Engine transport and decision strategy stay opaque to presentation | Accepted |
| [0005](0005-preallocated-run-identity.md) | Run identity is preallocated and passed via `SPECKIT_WORKFLOW_RUN_ID` | Accepted |
| [0006](0006-signal-only-live-group.md) | A process group is signalable only while its owned child is verified live | Accepted |
| [0007](0007-effective-definition-launch-model.md) | The launch model is the effective base-plus-overlay definition | Accepted |
| [0008](0008-install-run-context-skill.md) | The run-context skill installs into the project integration at startup | Accepted |
| [0009](0009-universal-interactive-contract.md) | The interactive gate contract applies to any workflow-capable engine | Accepted |
| [0010](0010-adopt-paused-runs.md) | A paused run may be adopted through an explicit single-owner claim | Accepted |
| [0011](0011-delete-run-directories.md) | A run directory may be deleted through explicit confirmation | Accepted |
| [0012](0012-release-versioning.md) | The package version is single-sourced and releases are tag-driven from main | Accepted |
| [0013](0013-context-index-pointer-and-start-claim.md) | The context index is a pointer, and every Cockpit-owned run holds the claim | Accepted |
| [0014](0014-resume-failed-runs.md) | A failed run may be adopted and resumed once from its recorded step | Accepted |
| [0015](0015-read-the-persisted-execution-tree.md) | The persisted execution tree is read as a versioned structure | Accepted |
| [0016](0016-headless-host-and-json-protocol.md) | A headless host owns one run over a line-delimited JSON socket | Accepted |
| [0017](0017-installer-policies-and-read-envelope.md) | One installer with artifact policies, version markers, and a read envelope | Accepted |
| [0018](0018-pi-agent-extension-adapter.md) | The Pi agent integration is a thin managed TypeScript extension adapter | Accepted |

An ADR test asserts every file here is listed and every listed ADR resolves to a file.
