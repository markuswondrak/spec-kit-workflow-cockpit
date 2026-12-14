"""Feature Files review: list the declared feature directory and read its files."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .review import FeatureFile, ReviewDocument, ReviewSnapshot

FEATURE_JSON = Path(".specify") / "feature.json"
SPECIFY_FEATURE_DIRECTORY_ENV = "SPECIFY_FEATURE_DIRECTORY"
DEFAULT_PREVIEW_BYTES = 200_000
_BINARY_SAMPLE_BYTES = 8_000
MARKDOWN_SUFFIXES = frozenset({".md", ".markdown"})


@dataclass(frozen=True)
class ResolvedFeatureDirectory:
    """Resolved declared feature directory with its canonical identity."""

    root: Path
    canonical: str
    is_external: bool
    source: str


def is_binary_bytes(data: bytes) -> bool:
    return b"\x00" in data[:_BINARY_SAMPLE_BYTES]


def is_markdown_path(path: str | None) -> bool:
    """Return whether a path carries a Markdown extension (case-insensitive)."""
    if not path:
        return False
    return Path(path).suffix.lower() in MARKDOWN_SUFFIXES


def _non_empty_env_feature_directory(env: Mapping[str, str] | None) -> str | None:
    environ = os.environ if env is None else env
    value = environ.get(SPECIFY_FEATURE_DIRECTORY_ENV)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _read_feature_json_directory(root: Path) -> str | None:
    try:
        data = json.loads((root / FEATURE_JSON).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    declared = data.get("feature_directory")
    if not isinstance(declared, str) or not declared.strip():
        return None
    return declared


def resolve_feature_directory_info(
    project_root: Path,
    *,
    env: Mapping[str, str] | None = None,
) -> ResolvedFeatureDirectory | None:
    """Resolve the declared feature directory from env or ``.specify/feature.json``.

    When ``SPECIFY_FEATURE_DIRECTORY`` is set and non-empty, it takes precedence
    with no fallback to ``.specify/feature.json`` if missing or invalid. Relative
    paths resolve against ``project_root``; absolute paths resolve directly.
    Directories inside ``project_root`` normalize to project-relative POSIX paths,
    while declared external directories normalize to canonical absolute POSIX paths.
    """
    root = Path(project_root).resolve()
    env_declared = _non_empty_env_feature_directory(env)
    if env_declared is not None:
        declared = env_declared
        source = SPECIFY_FEATURE_DIRECTORY_ENV
    else:
        declared = _read_feature_json_directory(root)
        if declared is None:
            return None
        source = FEATURE_JSON.as_posix()

    if "\x00" in declared:
        return None

    candidate = Path(declared)
    try:
        resolved = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
        if not resolved.is_dir():
            return None
    except OSError:
        return None

    try:
        relative = resolved.relative_to(root)
    except ValueError:
        return ResolvedFeatureDirectory(
            root=resolved,
            canonical=resolved.as_posix(),
            is_external=True,
            source=source,
        )
    return ResolvedFeatureDirectory(
        root=resolved,
        canonical=relative.as_posix(),
        is_external=False,
        source=source,
    )


def resolve_feature_directory(
    project_root: Path,
    *,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Return the canonical declared feature directory path, or ``None``."""
    info = resolve_feature_directory_info(project_root, env=env)
    return info.canonical if info is not None else None


class FeatureReviewService:
    """List and render the files under the declared feature directory."""

    def __init__(
        self,
        project_root: Path,
        *,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.project_root = Path(project_root)
        self._env = env

    def _feature_directory(self) -> ResolvedFeatureDirectory | None:
        return resolve_feature_directory_info(self.project_root, env=self._env)

    def _missing_directory_error(self) -> str:
        if _non_empty_env_feature_directory(self._env) is not None:
            return (
                f"{SPECIFY_FEATURE_DIRECTORY_ENV} does not point to an existing directory."
            )
        return (
            f"No feature directory is declared in {SPECIFY_FEATURE_DIRECTORY_ENV} "
            "or .specify/feature.json."
        )

    def _canonical_and_display(
        self,
        resolved: Path,
        feature: ResolvedFeatureDirectory,
        *,
        base: Path | None = None,
    ) -> tuple[str, str]:
        display = resolved.relative_to(feature.root).as_posix()
        if feature.is_external:
            canonical = resolved.as_posix()
        else:
            project_base = self.project_root.resolve() if base is None else base
            canonical = resolved.relative_to(project_base).as_posix()
        return canonical, display

    def refresh(self) -> ReviewSnapshot:
        feature = self._feature_directory()
        if feature is None:
            return ReviewSnapshot(status="error", error=self._missing_directory_error())
        base = self.project_root.resolve()
        files: list[FeatureFile] = []
        try:
            for path in feature.root.rglob("*"):
                try:
                    resolved = path.resolve()
                    if not resolved.is_file():
                        continue
                    resolved.relative_to(feature.root)
                    display = path.relative_to(feature.root).as_posix()
                    canonical = (
                        path.as_posix()
                        if feature.is_external
                        else path.relative_to(base).as_posix()
                    )
                except (OSError, ValueError):
                    continue
                files.append(FeatureFile(path=canonical, display=display))
        except OSError as exc:
            return ReviewSnapshot(feature_dir=feature.canonical, status="error", error=str(exc))
        files.sort(key=lambda item: item.path)
        return ReviewSnapshot(feature_dir=feature.canonical, files=tuple(files))

    def _resolve_within(self, path: str, feature: ResolvedFeatureDirectory) -> Path | None:
        if not path or "\x00" in path:
            return None
        candidate_input = Path(path)
        try:
            candidate = (
                candidate_input.resolve()
                if candidate_input.is_absolute()
                else (self.project_root.resolve() / candidate_input).resolve()
            )
            candidate.relative_to(feature.root)
        except (OSError, ValueError):
            return None
        return candidate

    def resolve_path(self, path: str) -> Path | None:
        """Resolve a relative or absolute path confined to the declared feature directory."""
        feature = self._feature_directory()
        if feature is None:
            return None
        return self._resolve_within(path, feature)

    def document(self, path: str, *, full: bool = False) -> ReviewDocument:
        """Render one feature file as current text or binary metadata."""
        feature = self._feature_directory()
        resolved = self._resolve_within(path, feature) if feature is not None else None
        if feature is None or resolved is None or not resolved.is_file():
            display = ""
            if feature is not None and resolved is not None:
                try:
                    _, display = self._canonical_and_display(resolved, feature)
                except ValueError:
                    display = ""
            return ReviewDocument(
                path=path, display=display, error="The file is unavailable in the worktree."
            )
        canonical, display = self._canonical_and_display(resolved, feature)
        limit = None if full else DEFAULT_PREVIEW_BYTES
        try:
            size = resolved.stat().st_size
            with resolved.open("rb") as handle:
                data = handle.read() if limit is None else handle.read(limit + 1)
        except OSError:
            return ReviewDocument(
                path=canonical, display=display, error="The file is unavailable in the worktree."
            )
        truncated = limit is not None and len(data) > limit
        data = data[:limit] if truncated else data
        if is_binary_bytes(data):
            return ReviewDocument(
                path=canonical,
                display=display,
                binary=True,
                total_bytes=size,
                note=f"Binary file · {size} bytes",
            )
        return ReviewDocument(
            path=canonical,
            display=display,
            text=data.decode("utf-8", errors="replace"),
            truncated=truncated,
            limit_bytes=DEFAULT_PREVIEW_BYTES if truncated else None,
            total_bytes=size,
            markdown=is_markdown_path(canonical),
        )
