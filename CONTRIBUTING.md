# Contributing to Workflow Cockpit

## Local setup

Workflow Cockpit supports Linux, macOS, and WSL. Native Windows is unsupported; use WSL instead.
You need Python 3.10 or newer, Git, and a compatible `specify` executable (`>=1.0,<2.0`) for an
end-to-end Cockpit run.

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[test]"
```

## Verify a change

Run the same quality commands as CI:

```bash
ruff check workflow_cockpit tests
python -m pytest tests/unit tests/textual tests/contract tests/pty tests/docs -q
python -m build
python tests/release/smoke.py dist
```

The real-`specify` contract tests skip unless `WORKFLOW_COCKPIT_REAL_SPECIFY` names a pinned,
compatible executable. Set it to include that coverage:

```bash
WORKFLOW_COCKPIT_REAL_SPECIFY=/path/to/specify python -m pytest tests/contract -q
```

The workflow composition contract tests additionally need `specify` 1.1.3 or newer and skip on
older engines. CI runs them in the `composition-contract` job against `specify-cli==1.1.3`
(the same pin as `scripts/record-composition-fixtures.sh`).

## Preferred development path

Drive repository changes through the bundled unattended workflow, then observe and decide each
gate in Workflow Cockpit. This keeps development dogfooded against the product rather than relying
only on direct agent edits.

From an initialized Spec Kit project at this repository root, install the released Extended Flow
from GitHub:

```bash
scripts/setup-speckit.sh --source github
workflow-cockpit
```

Use Spec Kit 1.4.0 or newer and install the Copilot integration before refreshing an
existing project. Start the Cockpit and select **Spec-Kit Extended Flow — Router**
or a child workflow directly. The feature workflow runs the standard Spec-Kit sequence:
`specify`, review gates, `plan`, `tasks`, `analyze`, `implement`, `converge`, documentation
reconciliation, and finish. Review the generated specification and plan at their gates before
approving them. Use Quick Flow for trivial changes. See the catalog guide for
router prerequisites, Fusion settings and the automatic router's data boundary.

For local development against an unreleased sibling checkout:

```bash
scripts/setup-speckit.sh --source local --path ../spec-kit-extended-flow
```

To adopt a newer Extended Flow release in an existing worktree, re-run the setup script and verify
the installed components as described in
[catalog/README.md](catalog/README.md#adopting-a-new-extended-flow-release). Updating the catalog
files alone leaves `.specify/` on the previously installed version.

The cockpit never modifies the workflow engine or imports its internals. Persisted run files are
authoritative.

## Diagnosing a frozen UI

Start the cockpit with `WORKFLOW_COCKPIT_DEBUG_LOG=/tmp/cockpit-debug.log` to write a diagnostic log.
Nothing is printed to the terminal. The log records UI stalls (the event loop did not run for
more than 0.5 s), a count of keys, mouse events, and paste events every 30 s (lengths only, never
content), slow snapshot, review, and document work, and uncaught exceptions.

When the UI stops responding, send `kill -USR1 <pid>`. The stack of every thread is appended to the
same file, and the process keeps running. The variable only takes effect for a newly started
process.

## Releasing

Maintainers cut releases from `main` with `scripts/release.sh`, which bumps the version, commits,
creates the `vMAJOR.MINOR.PATCH` tag, and pushes both. The version lives only in
`workflow_cockpit/__init__.py`; `pyproject.toml` resolves it dynamically. The Release workflow
re-verifies the tagged commit and publishes the artifacts with generated release notes. See
[RELEASING.md](RELEASING.md) for the full flow and hotfix guidance.
