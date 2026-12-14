# Workflow Cockpit Catalog

This is the repository-owned Spec Kit catalog for Workflow Cockpit's dogfooding
stack. It curates released components from `spec-kit-extended-flow`; it does not
reimplement or republish them.

The files under `catalog/` are the single source of truth for the pinned Extended Flow
release: they name its version and point at its GitHub release assets and tag-pinned
workflow definitions. Update them together when adopting a new Extended Flow release; see
[Adopting a new Extended Flow release](#adopting-a-new-extended-flow-release).

## Adopting a new Extended Flow release

Adopting a release means updating the catalog **and** refreshing the components already
installed in this worktree. Editing the catalog files alone does not touch `.specify/`,
so the installed preset, extension, and workflow definitions keep running the old code.

1. **Bump every catalog together.** Point each file in `catalog/` at the new release.
   Update the versions asserted in `tests/docs/test_release_assets.py` in the same
   change, then run `python -m pytest tests/docs -q`.

2. **Reinstall so `.specify/` matches the catalog.** Extended Flow 0.22.0 requires
   Spec Kit 1.4.0 or newer, the Copilot integration, and the separately installed
   `extendedflow` workflow functions. The function install prompts for trust in its
   executable package; review the source before confirming. The catalog registrations
   refer to the selected Cockpit Git ref; the component URLs in them are pinned to
   the Extended Flow release. A fresh registration plus bundle install replaces the
   installed extension, preset, and workflow definitions:

   ```bash
   scripts/setup-speckit.sh --source github
   ```

   If a catalog with the same name points to a different URL, the script stops.
   Inspect and remove that registration with the corresponding `specify` catalog
   command before retrying. This script is both the bootstrap and upgrade path. When the catalogs are already
   registered, `specify bundle install spec-kit-extended-flow --refresh` refreshes the
   bundle components. Functions are separate from the bundle. If an older function
   package is already installed, inspect it and explicitly replace it with the
   released version; the setup script does not overwrite it.

3. **Verify the installed state, not just the catalog.** Confirm the reinstall actually
   landed before trusting the next run:

   | Check | Expected |
   |---|---|
   | `.specify/presets/spec-kit-extended-flow/preset.yml` | new `version` |
   | `.specify/extensions/extendedflow/extension.yml` | new `version` |
   | `.specify/presets/.registry`, `.specify/bundle-records.json` | new `version`, recent `installed_at` |
   | `.specify/workflows/<flow>/workflow.yml` | matches the released definition |
   | `specify workflow function list` | `extendedflow` 0.22.0 |

4. **Start a new Cockpit run.** Workflow definitions are copied into
   `.specify/workflows/<flow>/workflow.yml` at install time and frozen per run as a launch
   copy under `.specify/workflows/runs/<run_id>/workflow.yml`. A run that already started
   keeps using its old copy, so adoption only takes effect for runs started after the
   reinstall.

For an unreleased local checkout, use `scripts/setup-speckit.sh --source local --path
../spec-kit-extended-flow` in step 2 instead. Local development with Copilot requires
the commands layout: the skills layout links development extension skills, which
the preset installer refuses to overwrite. Initialize a separate project with
`--integration copilot --integration-options=--commands`; do not switch an existing
project's layout without reviewing its managed files.

The router `spec-kit-extended-flow` dispatches to `spec-kit-feature-flow`,
`spec-kit-bugfix-flow`, or `spec-kit-quick-flow`. Set the `flow` input explicitly
to bypass automatic classification. Installing the router requires the separately
installed Decision Step even when the flow is explicit; setup installs version
0.9.0 and prompts for trust in its executable package. Its default backend sends the
request and optional project context to an external service; review and configure
an appropriate backend before using it. Do not send sensitive project content.

The project `model.config.json` selects Copilot's `auto` model by default and
GPT-6.1 Terra with medium reasoning for bug fixes, convergence fixes,
documentation, and finish steps. Fusion High is a Copilot CLI user setting, not
a workflow model or reasoning-effort value: select `fusionTier` = `high` in
Copilot's user configuration. This affects other new Auto sessions too.
Run-level model or reasoning overrides take precedence over the project file.

To trial the optional Explain Me `after_plan` hook, prepare a reviewed local
checkout at commit `9d63e3b209880a5a5ec5a4b76063d95ff4577047` and pass
`--explain-path /path/to/explain-me` to the setup script. The checkout must remain
available for the development installation. The hook is optional; verify its
actual behavior in your agent before relying on an HTML review at the plan gate.
The Quick Flow uses a different planning command.

## Install

```bash
BASE=https://raw.githubusercontent.com/markuswondrak/spec-kit-workflow-cockpit/main/catalog
specify extension catalog add "$BASE/extension-catalog.json" --name workflow-cockpit --install-allowed --priority 1
specify preset catalog add "$BASE/preset-catalog.json" --name workflow-cockpit --install-allowed --priority 1
specify workflow catalog add "$BASE/workflow-catalog.json" --name workflow-cockpit
specify bundle catalog add "$BASE/bundle-catalog.json" --id workflow-cockpit --priority 1
specify bundle install spec-kit-extended-flow
```

The local development alternative is documented in `CONTRIBUTING.md` and uses
`scripts/setup-speckit.sh --source local --path ../spec-kit-extended-flow`.
