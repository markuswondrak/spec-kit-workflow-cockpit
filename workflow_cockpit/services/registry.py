"""Parse the installed workflow registry, failing closed on corruption."""

from __future__ import annotations

import json
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_REGISTRY_BYTES = 1024 * 1024


class RegistryError(Exception):
    """Raised when the workflow registry cannot be read or is malformed."""


@dataclass(frozen=True)
class WorkflowEntry:
    id: str
    name: str
    version: str
    description: str
    source: str
    enabled: bool
    raw: dict[str, Any]


class WorkflowRegistry:
    """Read ``.specify/workflows/workflow-registry.json``."""

    def __init__(self, project_root: Path) -> None:
        self.project_root = Path(project_root)
        self.registry_path = self.project_root / ".specify" / "workflows" / "workflow-registry.json"

    def load(self) -> dict[str, Any]:
        return self._load()

    def read_for_resume(self) -> dict[str, Any]:
        """Return entries for resume; a missing file is an empty registry."""
        try:
            for path in (self.registry_path, self.registry_path.parent, self.registry_path.parent.parent):
                if path.is_symlink():
                    raise RegistryError("Refusing to read a symlinked workflow registry")
        except OSError as exc:
            raise RegistryError(f"Failed to access workflow registry: {exc}") from exc
        return self._load(missing_ok=True)["workflows"]

    def _load(self, *, missing_ok: bool = False) -> dict[str, Any]:
        try:
            info = self.registry_path.stat()
            if not stat.S_ISREG(info.st_mode):
                raise RegistryError("Workflow registry must be a regular file")
            if info.st_size > MAX_REGISTRY_BYTES:
                raise RegistryError(f"Workflow registry exceeds {MAX_REGISTRY_BYTES} bytes")
            with self.registry_path.open("rb") as handle:
                raw = handle.read(MAX_REGISTRY_BYTES + 1)
            if len(raw) > MAX_REGISTRY_BYTES:
                raise RegistryError(f"Workflow registry exceeds {MAX_REGISTRY_BYTES} bytes")
            data = json.loads(raw.decode("utf-8"))
        except FileNotFoundError as exc:
            if missing_ok:
                return {"workflows": {}}
            raise RegistryError(
                f"Workflow registry not found: {self.registry_path}. "
                "Install a workflow with 'specify workflow add'."
            ) from exc
        except (OSError, ValueError, RecursionError) as exc:
            raise RegistryError(f"Failed to read workflow registry: {exc}") from exc
        if not isinstance(data, dict):
            raise RegistryError("Workflow registry must be a JSON object.")
        workflows = data.get("workflows")
        if not isinstance(workflows, dict):
            raise RegistryError("Workflow registry is missing a 'workflows' object.")
        return data

    def entries(self) -> tuple[WorkflowEntry, ...]:
        """Return every installed (enabled and disabled) entry."""
        workflows = self.load()["workflows"]
        result: list[WorkflowEntry] = []
        for workflow_id, raw in workflows.items():
            if not isinstance(workflow_id, str) or not isinstance(raw, dict):
                raise RegistryError(f"Corrupt registry entry for {workflow_id!r}.")
            result.append(
                WorkflowEntry(
                    id=workflow_id,
                    name=str(raw.get("name") or workflow_id),
                    version=str(raw.get("version") or ""),
                    description=str(raw.get("description") or ""),
                    source=str(raw.get("source") or ""),
                    enabled=raw.get("enabled", True) is not False,
                    raw=raw,
                )
            )
        return tuple(result)

    def list_runnable(self) -> tuple[WorkflowEntry, ...]:
        """Return enabled workflows only, sorted by name then id."""
        return tuple(
            sorted(
                (entry for entry in self.entries() if entry.enabled),
                key=lambda entry: (entry.name.casefold(), entry.id),
            )
        )

    def get(self, workflow_id: str) -> WorkflowEntry | None:
        for entry in self.entries():
            if entry.id == workflow_id:
                return entry
        return None
