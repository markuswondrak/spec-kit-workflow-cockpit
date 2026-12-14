#!/usr/bin/env bash
# Bootstrap Spec Kit in a fresh clone of spec-kit-workflow-cockpit.
#
# Installs the published Extended Flow by default. Local development remains
# available explicitly so the sibling checkout can be tested before a release.
#
# Usage:
#   scripts/setup-speckit.sh [--source github|local] [--ref REF] [--path PATH] [--explain-path PATH]
#
#   --source  Installation source (default: github).
#   --ref     Git ref for the Workflow Cockpit catalog (default: main).
#   --path    Local checkout (default: ../spec-kit-extended-flow).
#   --explain-path  Reviewed, pinned Explain Me checkout (optional).
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE="github"
REF="main"
FLOW_PATH="../spec-kit-extended-flow"
EXPLAIN_PATH=""

while [ "$#" -gt 0 ]; do
    case "$1" in
        --source)
            [ "$#" -ge 2 ] || {
                echo "ERROR: --source requires 'github' or 'local'." >&2
                exit 1
            }
            SOURCE="$2"
            [ "$SOURCE" = "github" ] || [ "$SOURCE" = "local" ] || {
                echo "ERROR: --source must be 'github' or 'local'." >&2
                exit 1
            }
            shift 2
            ;;
        --ref)
            [ "$#" -ge 2 ] || {
                echo "ERROR: --ref requires a Git ref." >&2
                exit 1
            }
            REF="$2"
            shift 2
            ;;
        --path)
            [ "$#" -ge 2 ] || {
                echo "ERROR: --path requires a directory." >&2
                exit 1
            }
            FLOW_PATH="$2"
            shift 2
            ;;
        --explain-path)
            [ "$#" -ge 2 ] || {
                echo "ERROR: --explain-path requires a directory." >&2
                exit 1
            }
            EXPLAIN_PATH="$2"
            shift 2
            ;;
        --help|-h)
            sed -n '2,14p' "$0"
            exit 0
            ;;
        *)
            echo "ERROR: Unknown argument: $1" >&2
            exit 1
            ;;
    esac
done

command -v specify >/dev/null 2>&1 || {
    echo "ERROR: 'specify' CLI not found. Install: uv tool install specify-cli" >&2
    exit 1
}

python3 - "$(specify --version)" <<'PY'
import re
import sys

match = re.search(r"\b(\d+)\.(\d+)\.(\d+)\b", sys.argv[1])
if not match or tuple(map(int, match.groups())) < (1, 4, 0):
    sys.exit("ERROR: Extended Flow 0.22.0 requires specify >= 1.4.0.")
PY

if [ "$SOURCE" = "github" ]; then
    CATALOG_BASE="https://raw.githubusercontent.com/markuswondrak/spec-kit-workflow-cockpit/$REF/catalog"
    python3 - "$PROJECT_ROOT" "$CATALOG_BASE" <<'PY'
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("ERROR: PyYAML is required to verify existing catalog registrations.")

root, base = Path(sys.argv[1]), sys.argv[2]
for kind in ("extension", "preset", "workflow", "bundle"):
    path = root / ".specify" / f"{kind}-catalogs.yml"
    if not path.exists():
        continue
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    entries = [item for item in data.get("catalogs", [])
               if item.get("name", item.get("id")) == "spec-kit-extended-flow"]
    expected = f"{base}/{kind}-catalog.json"
    if len(entries) > 1 or any(item.get("url") != expected for item in entries):
        sys.exit(f"ERROR: Existing {kind} catalog registration differs from {expected}; "
                 "inspect and remove the old registration before retrying.")
PY
fi

if [ -n "$EXPLAIN_PATH" ]; then
    expected=9d63e3b209880a5a5ec5a4b76063d95ff4577047
    actual="$(git -C "$EXPLAIN_PATH" rev-parse HEAD)"
    [ "$actual" = "$expected" ] || {
        echo "ERROR: Explain Me checkout must be at commit $expected." >&2
        exit 1
    }
    [ -z "$(git -C "$EXPLAIN_PATH" status --porcelain)" ] || {
        echo "ERROR: Explain Me checkout has uncommitted changes." >&2
        exit 1
    }
    EXPLAIN_PATH="$(cd "$EXPLAIN_PATH" && pwd)"
fi

if [ "$SOURCE" = "local" ] && [ -f "$PROJECT_ROOT/.specify/integration.json" ]; then
    python3 - "$PROJECT_ROOT/.specify/integration.json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as file:
    config = json.load(file)
options = config.get("integration_settings", {}).get("copilot", {}).get("parsed_options", {})
if options.get("commands") is not True:
    sys.exit("ERROR: Local development requires the Copilot commands layout; see catalog/README.md.")
PY
fi

if [ ! -f "$PROJECT_ROOT/.specify/integration.json" ]; then
    echo "==> Initializing Spec Kit core with Copilot"
    if [ "$SOURCE" = "local" ]; then
        (cd "$PROJECT_ROOT" && specify init --here --force --non-interactive \
            --integration copilot --integration-options=--commands --script sh)
    else
        (cd "$PROJECT_ROOT" && specify init --here --force --non-interactive \
            --integration copilot --script sh)
    fi
else
    echo "==> Selecting the installed Copilot integration"
    (cd "$PROJECT_ROOT" && specify integration use copilot)
fi

echo "==> Disabling the Spec Kit git extension when present"
(cd "$PROJECT_ROOT" && specify extension disable git >/dev/null 2>&1 || true)

echo "==> Removing the default speckit workflow when present"
(cd "$PROJECT_ROOT" && specify workflow remove speckit >/dev/null 2>&1 || true)

if [ ! -f "$PROJECT_ROOT/.specify/workflows/steps/decision/step.yml" ]; then
    echo "==> Installing Decision Step 0.9.0 (confirmation required)"
    (cd "$PROJECT_ROOT" && specify workflow step add decision --from \
        https://github.com/markuswondrak/spec-kit-decision-step/releases/download/v0.9.0/decision-0.9.0.zip)
elif ! grep -Eq '^  version: *["'"'"']?0\.9\.0["'"'"']?$' \
    "$PROJECT_ROOT/.specify/workflows/steps/decision/step.yml"; then
    echo "ERROR: Existing Decision Step is not version 0.9.0; inspect and replace it." >&2
    exit 1
fi

if [ "$SOURCE" = "github" ]; then
    echo "==> Registering Extended Flow catalogs ($REF)"
    (cd "$PROJECT_ROOT" && \
        specify extension catalog add "$CATALOG_BASE/extension-catalog.json" \
            --name spec-kit-extended-flow --install-allowed --priority 1 && \
        specify preset catalog add "$CATALOG_BASE/preset-catalog.json" \
            --name spec-kit-extended-flow --install-allowed --priority 1 && \
        specify workflow catalog add "$CATALOG_BASE/workflow-catalog.json" \
            --name spec-kit-extended-flow && \
        specify bundle catalog add "$CATALOG_BASE/bundle-catalog.json" \
            --id spec-kit-extended-flow --priority 1)

    echo "==> Installing released Extended Flow bundle"
    (cd "$PROJECT_ROOT" && specify bundle install spec-kit-extended-flow --refresh)

    if [ -e "$PROJECT_ROOT/.specify/workflows/functions/extendedflow" ]; then
        grep -Eq '^version: *["'"'"']?0\.22\.0["'"'"']?$' \
            "$PROJECT_ROOT/.specify/workflows/functions/extendedflow/function.yml" || {
            echo "ERROR: Existing Extended Flow functions are not version 0.22.0; inspect and replace them." >&2
            exit 1
        }
        echo "==> Extended Flow functions 0.22.0 already installed"
    else
        echo "==> Installing the pinned Extended Flow workflow functions (confirmation required)"
        (cd "$PROJECT_ROOT" && specify workflow function add extendedflow --from \
            https://github.com/markuswondrak/spec-kit-extended-flow/releases/download/v0.22.0/extendedflow-functions-0.22.0.zip)
    fi
else
    if [[ "$FLOW_PATH" = /* ]]; then
        EXTENDED_FLOW_ROOT="$FLOW_PATH"
    else
        EXTENDED_FLOW_ROOT="$PROJECT_ROOT/$FLOW_PATH"
    fi
    EXTENDED_FLOW_ROOT="$(cd "$EXTENDED_FLOW_ROOT" && pwd)"

    for required in preset.yml extension.yml bundle.yml presets/analysis-report/preset.yml presets/sub-agent-delegation/preset.yml functions/extendedflow/function.yml workflows/workflow.yml workflows/feature-flow.yml workflows/bugfix-workflow.yml workflows/quick-flow.yml; do
        [ -e "$EXTENDED_FLOW_ROOT/$required" ] || {
            echo "ERROR: Extended Flow path is missing '$required': $EXTENDED_FLOW_ROOT" >&2
            exit 1
        }
    done

    echo "==> Installing the bug extension"
    (cd "$PROJECT_ROOT" && specify extension add bug)

    echo "==> Installing local Extended Flow extension and preset from $EXTENDED_FLOW_ROOT"
    (cd "$PROJECT_ROOT" && \
        specify extension add --dev "$EXTENDED_FLOW_ROOT" && \
        specify preset add --dev "$EXTENDED_FLOW_ROOT" --priority 10 && \
        specify preset add --dev "$EXTENDED_FLOW_ROOT/presets/analysis-report" --priority 5 && \
        specify preset add --dev "$EXTENDED_FLOW_ROOT/presets/sub-agent-delegation" --priority 20)

    echo "==> Installing local Extended Flow workflows"
    (cd "$PROJECT_ROOT" && \
        specify workflow add --dev "$EXTENDED_FLOW_ROOT/workflows/workflow.yml" && \
        specify workflow add --dev "$EXTENDED_FLOW_ROOT/workflows/feature-flow.yml" && \
        specify workflow add --dev "$EXTENDED_FLOW_ROOT/workflows/bugfix-workflow.yml" && \
        specify workflow add --dev "$EXTENDED_FLOW_ROOT/workflows/quick-flow.yml")

    if [ -e "$PROJECT_ROOT/.specify/workflows/functions/extendedflow" ]; then
        echo "ERROR: Existing Extended Flow functions must be inspected and removed before a local install." >&2
        exit 1
    else
        (cd "$PROJECT_ROOT" && specify workflow function add extendedflow --dev "$EXTENDED_FLOW_ROOT/functions/extendedflow")
    fi
fi

if [ -n "$EXPLAIN_PATH" ]; then
    (cd "$PROJECT_ROOT" && specify extension add --dev "$EXPLAIN_PATH")
fi

echo "==> Done."
