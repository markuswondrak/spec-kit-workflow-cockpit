"""Resume eligibility from the persisted workflow origin and owner registry."""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .registry import RegistryError, WorkflowRegistry


@dataclass(frozen=True)
class WorkflowOrigin:
    installed_workflow_id: str | None
    installed_registry_root: str | None
    installed_origin_tracked: bool

    @classmethod
    def from_state(cls, state: dict[str, Any]) -> WorkflowOrigin:
        workflow_id = state.get("installed_workflow_id")
        root = state.get("installed_registry_root")
        return cls(
            workflow_id if isinstance(workflow_id, str) else None,
            root if isinstance(root, str) else None,
            state.get("installed_origin_tracked") is True,
        )

    def resume_refusal(
        self,
        project_root: Path,
        legacy_workflow_id: str,
        registries: dict[Path, dict[str, Any] | RegistryError],
    ) -> str:
        owner = project_root
        workflow_id = self.installed_workflow_id
        if workflow_id is None:
            if self.installed_origin_tracked or not legacy_workflow_id:
                return ""
            workflow_id = legacy_workflow_id
        elif self.installed_registry_root:
            candidate = Path(self.installed_registry_root)
            if not _available_owner(candidate):
                return (
                    f"Installed workflow owner is unavailable for {workflow_id!r}. Restore the real "
                    f"owner project, then check it with: specify workflow enable {shlex.quote(workflow_id)}"
                )
            owner = candidate

        if owner not in registries:
            try:
                registries[owner] = WorkflowRegistry(owner).read_for_resume()
            except RegistryError as exc:
                registries[owner] = exc
        registry = registries[owner]
        if isinstance(registry, RegistryError):
            return f"{registry}. Repair the workflow registry in the owning project before adopting"
        metadata = registry.get(workflow_id)
        if metadata is None:
            return ""
        if not isinstance(metadata, dict):
            return f"Registry entry for {workflow_id!r} is corrupted. Repair it before adopting"
        if not metadata.get("enabled", True):
            location = " from the owning project" if owner != project_root else ""
            return (
                f"Workflow {workflow_id!r} is disabled. "
                f"Enable{location} with: specify workflow enable {shlex.quote(workflow_id)}"
            )
        return ""


def _available_owner(path: Path) -> bool:
    if not path.is_absolute():
        return False
    try:
        return not any(part.is_symlink() for part in (*reversed(path.parents), path)) and path.is_dir()
    except (OSError, ValueError):
        return False
