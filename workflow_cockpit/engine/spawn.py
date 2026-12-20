"""Core spawn-preparation contract owned by the engine boundary."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

LineFormatter = Callable[[str], str | None]


@dataclass(frozen=True)
class SpawnProfile:
    """Prepared child environment and optional terminal line formatter."""

    env: Mapping[str, str]
    line_formatter: LineFormatter | None = None


SpawnPreparer = Callable[[Mapping[str, str], Path], SpawnProfile]
