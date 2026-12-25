"""Integration-specific spawn preparation dispatched from project metadata.

Adapters implement ``SpawnPreparer`` from ``engine/spawn.py`` and register here
so ``EngineSupervisor`` stays integration-agnostic.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from ..styling.integration import read_default_integration
from .agy import AGY_INTEGRATION, prepare_agy_spawn
from .spawn import SpawnPreparer, SpawnProfile

_INTEGRATION_PREPARERS: Mapping[str, SpawnPreparer] = {
    AGY_INTEGRATION: prepare_agy_spawn,
}


def prepare_integration_spawn(
    env: Mapping[str, str], project_root: Path
) -> SpawnProfile:
    """Resolve the declared project integration and apply its spawn adapter."""
    descriptor = read_default_integration(Path(project_root) / ".specify")
    if not descriptor.value:
        return SpawnProfile(env=dict(env))
    preparer = _INTEGRATION_PREPARERS.get(descriptor.value.strip().lower())
    if preparer is None:
        return SpawnProfile(env=dict(env))
    return preparer(env, project_root)
