# 7. Deployment View

| Field | Value |
|---|---|
| arc42 | 7. Deployment View |
| Tier | 2 |

## Distribution

The repository has one `pyproject.toml` declaring the `workflow-cockpit` console script, bounded
Python/runtime dependencies, complete distribution metadata, a root MIT `LICENSE`, and packaged
Textual CSS. Its version is dynamic: `pyproject.toml` resolves `__version__` from
`workflow_cockpit/__init__.py`, which is the single editable source. `python -m build` produces an
sdist and wheel; an isolated smoke check installs the wheel and verifies the executable.

```mermaid
flowchart LR
    repo[repository] -->|python -m build| wheel[wheel / sdist]
    wheel -->|pip install| env[clean environment]
    env -->|workflow-cockpit| cli[console script]
    cli --> project[initialized Spec Kit project]
```

| Artifact | Contents |
|---|---|
| `workflow_cockpit` package | All runtime code and `ui/styles.tcss`. |
| Package data | `styling/templates/*.json`, `skills/cockpit-run-context/SKILL.md`, `integrations/pi/*.ts` (plain TypeScript modules; zero Node/Pi runtime dependency). |
| Console script | `workflow-cockpit = workflow_cockpit.cli:main`. |

Repo-only tooling is deliberately not packaged: Extended Flow is installed into the target Spec Kit
project from its GitHub catalog, `integrations/pi/` holds dev/CI TypeScript typecheck and
unit-test configuration only (no `node_modules` in the wheel), and `workflow_ui/prototype/`
remains visual-only tooling.

## Project layout

```
AGENTS.md                     always-on agent context
docs/architecture/            arc42 sections (this set)
docs/decisions/               numbered ADRs
docs/glossary.md              pinned vocabulary
workflow_cockpit/             application source (including packaged integrations/pi/*.ts)
integrations/pi/              dev/CI TypeScript typecheck and unit tests (not shipped)
tests/                        unit, textual, contract, pty, docs
scripts/setup-speckit.sh      Extended Flow bootstrap (GitHub by default)
workflow_ui/prototype/        visual-only prototype
```

A run deploys no external service: run state stays inside the target project's `.specify/` tree,
`install` writes project-local integration artifacts (such as `.agents/skills/` and
`.pi/extensions/workflow-cockpit/`), and `serve` binds the gitignored `.workflow-cockpit.sock` at
the worktree root.

## CI and platforms

`.github/workflows/test.yml` runs on every push and pull request. Its test matrix runs
`ruff check workflow_cockpit tests` and the full suite on `ubuntu-latest` for Python 3.10, 3.11,
and 3.12. A separate Node/`pnpm` job in `test.yml` runs `tsc --noEmit` (against pinned
`@earendil-works/pi-coding-agent` `1.3.x` types) and TypeScript unit tests in `integrations/pi/`,
keeping Node and Pi out of the Python test and distribution jobs
([ADR 0018](../decisions/0018-pi-agent-extension-adapter.md)). `.github/workflows/test-macos.yml`
runs the Python suite on `macos-latest` with Python 3.12 on `main` pushes, nightly, and via manual
dispatch so hosted macOS capacity limits never block PRs or releases. A dependent distribution job
in `test.yml` builds both artifacts and installs the wheel in a fresh virtual environment, where
`tests/release/smoke.py` also verifies the packaged Pi extension resources:

```bash
python -m pip install -e ".[test]"
ruff check workflow_cockpit tests
python -m pytest tests/unit tests/textual tests/contract tests/pty tests/docs -q
python -m build
python tests/release/smoke.py dist
```

`.github/workflows/release.yml` runs on `vMAJOR.MINOR.PATCH` tags. Maintainers cut a release with
`scripts/release.sh`, which bumps `__version__`, commits the bump on `main`, and pushes the matching
tag. The workflow re-verifies the tagged commit with the test workflow, refuses a tag that is not an
ancestor of `main` or that does not match the package version, rebuilds and smoke-installs the
artifacts, and publishes a GitHub Release with generated notes. GitHub is the distribution channel;
PyPI publishing is deliberately not configured.

The opt-in real-`specify` (`WORKFLOW_COCKPIT_REAL_SPECIFY`) and real-Pi
(`WORKFLOW_COCKPIT_REAL_PI`, `tests/contract/test_real_pi.py`,
`tests/contract/test_real_pi_lifecycle.py`, and `tests/contract/test_real_pi_handover.py`)
contract suites skip cleanly unless pointed at a pinned executable; every other suite is
capability-gated. WSL uses the same command and is validated manually.
