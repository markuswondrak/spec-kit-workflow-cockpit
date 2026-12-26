"""The shared integration installer: policies, versions, atomicity, non-fatality."""

from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import contextmanager
from importlib import resources as stdlib_resources
from pathlib import Path
from unittest import mock

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 compatibility
    import tomli as tomllib

import workflow_cockpit
from workflow_cockpit.services import integration_installer as installer_module
from workflow_cockpit.services.integration_installer import (
    FAILED,
    INSTALLED,
    MANAGED,
    PI_EXTENSION_PACKAGE,
    SIDECAR_SUFFIX,
    SKIPPED_CURRENT,
    SKIPPED_PRESENT,
    SKIPPED_UNREGISTERED,
    UPDATED,
    USER_EDITABLE,
    Artifact,
    FileSource,
    IntegrationInstaller,
    pi_extension_artifacts,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_SOURCE = REPO_ROOT / "workflow_cockpit" / "skills" / "cockpit-run-context" / "SKILL.md"


def artifact(name: str, policy: str, source: Path, relative: str, version: str = "") -> Artifact:
    return Artifact(
        name=name,
        policy=policy,
        source=FileSource(source),
        relative_path=relative,
        version=version,
    )


class IntegrationInstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / ".specify").mkdir(parents=True, exist_ok=True)
        self.source = self.root / "packaged.md"
        self.source.write_text("packaged body\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def declare(self, integration: str | None, *, key: str = "default_integration") -> None:
        if integration is None:
            return
        (self.root / ".specify" / "integration.json").write_text(
            json.dumps({key: integration}), encoding="utf-8"
        )

    def installer(self, targets, *, fallback=()) -> IntegrationInstaller:
        return IntegrationInstaller(self.root, targets=targets, fallback=fallback)

    # -- policies -------------------------------------------------------

    def test_absent_user_editable_is_installed(self):
        self.declare("demo")
        targets = {"demo": (artifact("skill", USER_EDITABLE, self.source, ".demo/skill.md"),)}
        report = self.installer(targets).install()
        self.assertEqual([o.outcome for o in report.outcomes], [INSTALLED])
        self.assertEqual((self.root / ".demo" / "skill.md").read_text(), "packaged body\n")

    def test_present_user_editable_is_never_overwritten(self):
        self.declare("demo")
        target = self.root / ".demo" / "skill.md"
        target.parent.mkdir(parents=True)
        target.write_text("user edit", encoding="utf-8")
        targets = {"demo": (artifact("skill", USER_EDITABLE, self.source, ".demo/skill.md"),)}
        report = self.installer(targets).install()
        self.assertEqual([o.outcome for o in report.outcomes], [SKIPPED_PRESENT])
        self.assertEqual(target.read_text(encoding="utf-8"), "user edit")

    def test_outdated_managed_artifact_is_updated_atomically(self):
        self.declare("demo")
        target = self.root / ".demo" / "widget.md"
        target.parent.mkdir(parents=True)
        target.write_text(
            "<!-- workflow-cockpit-artifact: widget 1 -->\nold\n", encoding="utf-8"
        )
        targets = {"demo": (artifact("widget", MANAGED, self.source, ".demo/widget.md", "2"),)}
        replaced: list[tuple[str, str]] = []
        original = installer_module.os.replace

        def recorder(src, dst):
            replaced.append((str(src), str(dst)))
            return original(src, dst)

        installer_module.os.replace = recorder
        try:
            report = self.installer(targets).install()
        finally:
            installer_module.os.replace = original
        self.assertEqual([o.outcome for o in report.outcomes], [UPDATED])
        self.assertTrue(replaced, "the managed write must move a temp file into place")
        content = target.read_text(encoding="utf-8")
        self.assertTrue(content.startswith("<!-- workflow-cockpit-artifact: widget 2 -->"))
        self.assertIn("packaged body", content)
        leftovers = [p.name for p in target.parent.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_current_managed_artifact_is_skipped(self):
        self.declare("demo")
        target = self.root / ".demo" / "widget.md"
        target.parent.mkdir(parents=True)
        target.write_text(
            "<!-- workflow-cockpit-artifact: widget 2 -->\npackaged body\n", encoding="utf-8"
        )
        targets = {"demo": (artifact("widget", MANAGED, self.source, ".demo/widget.md", "2"),)}
        report = self.installer(targets).install()
        self.assertEqual([o.outcome for o in report.outcomes], [SKIPPED_CURRENT])

    def test_unregistered_integration_is_reported_not_failed(self):
        self.declare("gemini")
        targets = {"demo": (artifact("widget", MANAGED, self.source, ".demo/widget.md", "1"),)}
        report = self.installer(targets).install()
        self.assertTrue(report.ok)
        self.assertEqual([o.outcome for o in report.outcomes], [SKIPPED_UNREGISTERED])

    def test_one_failure_does_not_stop_the_other_artifacts(self):
        self.declare("demo")
        (self.root / ".demo").write_text("blocks the directory", encoding="utf-8")
        targets = {
            "demo": (
                artifact("blocked", USER_EDITABLE, self.source, ".demo/widget.md"),
                artifact("fine", USER_EDITABLE, self.source, ".other/widget.md"),
            )
        }
        report = self.installer(targets).install()
        self.assertEqual([o.outcome for o in report.outcomes], [FAILED, INSTALLED])
        self.assertTrue((self.root / ".other" / "widget.md").is_file())

    def test_install_never_raises(self):
        self.declare("demo")
        targets = {
            "demo": (
                Artifact(
                    name="broken",
                    policy=USER_EDITABLE,
                    source=FileSource(self.root / "missing-source"),
                    relative_path=".demo/x.md",
                ),
            )
        }
        report = self.installer(targets).install()
        self.assertEqual([o.outcome for o in report.outcomes], [FAILED])
        self.assertFalse(report.failures == ())

    def test_report_lines_are_outcome_path_reason(self):
        self.declare("demo")
        targets = {"demo": (artifact("skill", USER_EDITABLE, self.source, ".demo/skill.md"),)}
        lines = self.installer(targets).install().lines()
        self.assertEqual(lines, (f"{INSTALLED} .demo/skill.md",))

    # -- integration key ------------------------------------------------

    def test_bare_integration_key_is_honoured(self):
        self.declare("demo", key="integration")
        targets = {"demo": (artifact("skill", USER_EDITABLE, self.source, ".demo/skill.md"),)}
        report = self.installer(targets).install()
        self.assertEqual(report.integration, "demo")
        self.assertEqual([o.outcome for o in report.outcomes], [INSTALLED])


class SkillTargetTests(unittest.TestCase):
    """The shipped skill target keeps its previous behavior through the installer."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / ".specify").mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def declare(self, integration: str | None) -> None:
        if integration is None:
            return
        (self.root / ".specify" / "integration.json").write_text(
            json.dumps({"default_integration": integration}), encoding="utf-8"
        )

    def install(self):
        return IntegrationInstaller(self.root).install()

    def test_installs_into_matching_integration_directory(self):
        cases = {
            "claude": ".claude/skills",
            "claude code": ".claude/skills",
            "github-copilot": ".github/skills",
            "copilot": ".github/skills",
            "opencode": ".opencode/skills",
        }
        for integration, relative in cases.items():
            with self.subTest(integration=integration), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / ".specify").mkdir()
                (root / ".specify" / "integration.json").write_text(
                    json.dumps({"default_integration": integration}), encoding="utf-8"
                )
                report = IntegrationInstaller(root).install()
                self.assertEqual([o.outcome for o in report.outcomes], [INSTALLED])
                self.assertEqual(
                    report.outcomes[0].relative, f"{relative}/cockpit-run-context/SKILL.md"
                )
                self.assertTrue((root / relative / "cockpit-run-context" / "SKILL.md").is_file())

    def test_unknown_or_absent_integration_uses_open_standard(self):
        for integration in (None, "gemini"):
            with self.subTest(integration=integration), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / ".specify").mkdir()
                if integration is not None:
                    (root / ".specify" / "integration.json").write_text(
                        json.dumps({"default_integration": integration}), encoding="utf-8"
                    )
                report = IntegrationInstaller(root).install()
                self.assertEqual([o.outcome for o in report.outcomes], [INSTALLED])
                self.assertTrue(
                    (root / ".agents" / "skills" / "cockpit-run-context" / "SKILL.md").is_file()
                )

    def test_malformed_integration_file_falls_back_non_fatally(self):
        (self.root / ".specify" / "integration.json").write_text("}{", encoding="utf-8")
        report = self.install()
        self.assertEqual([o.outcome for o in report.outcomes], [INSTALLED])
        self.assertTrue(
            (self.root / ".agents" / "skills" / "cockpit-run-context" / "SKILL.md").is_file()
        )

    def test_installed_content_matches_the_shipped_skill_byte_for_byte(self):
        self.declare("claude")
        self.install()
        installed = self.root / ".claude" / "skills" / "cockpit-run-context" / "SKILL.md"
        self.assertEqual(installed.read_text(encoding="utf-8"), SKILL_SOURCE.read_text(encoding="utf-8"))

    def test_existing_skill_is_left_untouched(self):
        self.declare("claude")
        target = self.root / ".claude" / "skills" / "cockpit-run-context" / "SKILL.md"
        target.parent.mkdir(parents=True)
        target.write_text("user edit", encoding="utf-8")
        report = self.install()
        self.assertEqual([o.outcome for o in report.outcomes], [SKIPPED_PRESENT])
        self.assertEqual(target.read_text(encoding="utf-8"), "user edit")

    def test_uninitialized_project_installs_nothing_non_fatally(self):
        project = Path(tempfile.mkdtemp())
        report = IntegrationInstaller(project).install()
        self.assertTrue(report.ok)
        self.assertEqual([o.outcome for o in report.outcomes], [SKIPPED_UNREGISTERED])
        self.assertFalse((project / ".agents").exists())

    def test_no_temp_files_remain(self):
        self.declare("opencode")
        self.install()
        base = self.root / ".opencode" / "skills" / "cockpit-run-context"
        leftovers = [p.name for p in base.iterdir() if p.name.startswith(".artifact-")]
        self.assertEqual(leftovers, [])

    def test_write_failure_is_reported_not_raised(self):
        self.declare("claude")
        (self.root / ".claude").write_text("blocks the directory", encoding="utf-8")
        report = self.install()
        self.assertEqual([o.outcome for o in report.outcomes], [FAILED])
        self.assertFalse(report.outcomes[0].ok)


@contextmanager
def _fake_pi_package(pkg_root: Path):
    """Redirect ``workflow_cockpit.integrations`` resources to ``pkg_root``."""
    real_files = stdlib_resources.files

    def _files(package):
        if package == PI_EXTENSION_PACKAGE:
            return pkg_root
        return real_files(package)

    with mock.patch.object(installer_module.resources, "files", side_effect=_files):
        yield


class PiTargetTests(unittest.TestCase):
    """Pi target: user-editable skill + dynamically discovered managed ``*.ts`` modules."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "project"
        (self.root / ".specify").mkdir(parents=True)
        self.pkg_root = Path(self.tmp.name) / "pkg"
        self.pi_dir = self.pkg_root / "pi"
        self.pi_dir.mkdir(parents=True)
        (self.pi_dir / "index.ts").write_text("export default function () {}\n", encoding="utf-8")
        (self.pi_dir / "reader.ts").write_text("export const VIEW = 'file';\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def declare(self, integration: str, *, key: str = "default_integration") -> None:
        (self.root / ".specify" / "integration.json").write_text(
            json.dumps({key: integration}), encoding="utf-8"
        )

    def test_discovery_sorts_runtime_ts_modules_and_ignores_non_runtime_files(self):
        (self.pi_dir / "a_first.ts").write_text("export const a = 1;\n", encoding="utf-8")
        (self.pi_dir / "z_last.ts").write_text("export const z = 2;\n", encoding="utf-8")
        (self.pi_dir / "index.test.ts").write_text("// test\n", encoding="utf-8")
        (self.pi_dir / "reader.spec.ts").write_text("// spec\n", encoding="utf-8")
        (self.pi_dir / "types.d.ts").write_text("export type X = string;\n", encoding="utf-8")
        (self.pi_dir / ".hidden.ts").write_text("// dotfile\n", encoding="utf-8")
        (self.pi_dir / "README.md").write_text("# docs\n", encoding="utf-8")
        (self.pi_dir / "package.json").write_text("{}\n", encoding="utf-8")
        (self.pi_dir / "index.js").write_text("// js\n", encoding="utf-8")
        (self.pi_dir / "node_modules").mkdir()
        (self.pi_dir / "node_modules" / "dep.ts").write_text("// nested\n", encoding="utf-8")

        expected_paths = [
            ".pi/extensions/workflow-cockpit/a_first.ts",
            ".pi/extensions/workflow-cockpit/index.ts",
            ".pi/extensions/workflow-cockpit/reader.ts",
            ".pi/extensions/workflow-cockpit/z_last.ts",
        ]
        with _fake_pi_package(self.pkg_root):
            discovered = pi_extension_artifacts()
        self.assertEqual([a.relative_path for a in discovered], expected_paths)
        self.assertTrue(all(a.policy == MANAGED for a in discovered))
        self.assertTrue(all(a.version == workflow_cockpit.__version__ for a in discovered))

        from_dir = pi_extension_artifacts(source_dir=self.pi_dir, version="9.9.9")
        self.assertEqual([a.relative_path for a in from_dir], expected_paths)
        self.assertTrue(all(a.version == "9.9.9" for a in from_dir))

    def test_discovery_returns_empty_when_package_or_subdir_is_absent(self):
        self.assertEqual(pi_extension_artifacts(source_dir=self.root / "missing"), ())
        self.assertEqual(pi_extension_artifacts(package="workflow_cockpit.no_such_pkg"), ())

    def test_pi_install_writes_skill_and_managed_ts_files_with_sidecars(self):
        for key, value in (("default_integration", "pi"), ("integration", "pi"), ("default_integration", " Pi ")):
            with self.subTest(key=key, value=value), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp)
                (project / ".specify").mkdir()
                (project / ".specify" / "integration.json").write_text(
                    json.dumps({key: value}), encoding="utf-8"
                )
                with _fake_pi_package(self.pkg_root):
                    report = IntegrationInstaller(project).install()
                self.assertEqual(
                    [(o.outcome, o.relative) for o in report.outcomes],
                    [
                        (INSTALLED, ".agents/skills/cockpit-run-context/SKILL.md"),
                        (INSTALLED, ".pi/extensions/workflow-cockpit/index.ts"),
                        (INSTALLED, ".pi/extensions/workflow-cockpit/reader.ts"),
                    ],
                )
                skill = project / ".agents" / "skills" / "cockpit-run-context" / "SKILL.md"
                self.assertEqual(skill.read_text(encoding="utf-8"), SKILL_SOURCE.read_text(encoding="utf-8"))
                ext_dir = project / ".pi" / "extensions" / "workflow-cockpit"
                self.assertEqual((ext_dir / "index.ts").read_text(encoding="utf-8"), "export default function () {}\n")
                self.assertEqual((ext_dir / "reader.ts").read_text(encoding="utf-8"), "export const VIEW = 'file';\n")
                sidecar = ext_dir / f"index.ts{SIDECAR_SUFFIX}"
                self.assertEqual(
                    sidecar.read_text(encoding="utf-8").strip(),
                    f"<!-- workflow-cockpit-artifact: pi/index.ts {workflow_cockpit.__version__} -->",
                )
                leftovers = [p.name for p in ext_dir.iterdir() if p.name.startswith(".artifact-")]
                self.assertEqual(leftovers, [])

    def test_pi_reinstall_skips_current_and_preserves_skill_edits(self):
        self.declare("pi")
        with _fake_pi_package(self.pkg_root):
            IntegrationInstaller(self.root).install()
            skill = self.root / ".agents" / "skills" / "cockpit-run-context" / "SKILL.md"
            skill.write_text("custom user skill notes\n", encoding="utf-8")
            report = IntegrationInstaller(self.root).install()
        self.assertEqual(
            [o.outcome for o in report.outcomes],
            [SKIPPED_PRESENT, SKIPPED_CURRENT, SKIPPED_CURRENT],
        )
        self.assertEqual(skill.read_text(encoding="utf-8"), "custom user skill notes\n")

    def test_pi_version_change_updates_ts_atomically_and_keeps_skill(self):
        self.declare("pi")
        with _fake_pi_package(self.pkg_root):
            IntegrationInstaller(self.root).install()
            skill = self.root / ".agents" / "skills" / "cockpit-run-context" / "SKILL.md"
            skill.write_text("keep my skill\n", encoding="utf-8")
            (self.pi_dir / "index.ts").write_text("export default function v2() {}\n", encoding="utf-8")
            replaced: list[tuple[str, str]] = []
            original_replace = installer_module.os.replace

            def recorder(src, dst):
                replaced.append((str(src), str(dst)))
                return original_replace(src, dst)

            with (
                mock.patch.object(workflow_cockpit, "__version__", "9.9.9"),
                mock.patch.object(installer_module.os, "replace", side_effect=recorder),
            ):
                report = IntegrationInstaller(self.root).install()

        self.assertEqual([o.outcome for o in report.outcomes], [SKIPPED_PRESENT, UPDATED, UPDATED])
        self.assertEqual(skill.read_text(encoding="utf-8"), "keep my skill\n")
        ext_dir = self.root / ".pi" / "extensions" / "workflow-cockpit"
        self.assertEqual((ext_dir / "index.ts").read_text(encoding="utf-8"), "export default function v2() {}\n")
        self.assertIn("9.9.9", (ext_dir / f"index.ts{SIDECAR_SUFFIX}").read_text(encoding="utf-8"))
        replaced_dsts = {Path(dst).name for _src, dst in replaced}
        self.assertIn("index.ts", replaced_dsts)
        self.assertIn(f"index.ts{SIDECAR_SUFFIX}", replaced_dsts)
        self.assertEqual([p.name for p in ext_dir.iterdir() if p.name.endswith(".tmp")], [])

    def test_pi_missing_sidecar_triggers_atomic_update(self):
        self.declare("pi")
        with _fake_pi_package(self.pkg_root):
            IntegrationInstaller(self.root).install()
            ext_dir = self.root / ".pi" / "extensions" / "workflow-cockpit"
            (ext_dir / f"index.ts{SIDECAR_SUFFIX}").unlink()
            (ext_dir / "index.ts").write_text("corrupted local edit\n", encoding="utf-8")
            report = IntegrationInstaller(self.root).install()
        self.assertEqual([o.outcome for o in report.outcomes], [SKIPPED_PRESENT, UPDATED, SKIPPED_CURRENT])
        self.assertEqual((ext_dir / "index.ts").read_text(encoding="utf-8"), "export default function () {}\n")
        self.assertTrue((ext_dir / f"index.ts{SIDECAR_SUFFIX}").is_file())

    def test_pi_extension_failure_does_not_stop_skill_install(self):
        self.declare("pi")
        (self.root / ".pi").write_text("blocks directory", encoding="utf-8")
        with _fake_pi_package(self.pkg_root):
            report = IntegrationInstaller(self.root).install()
        self.assertEqual([o.outcome for o in report.outcomes], [INSTALLED, FAILED, FAILED])
        self.assertTrue((self.root / ".agents" / "skills" / "cockpit-run-context" / "SKILL.md").is_file())

    def test_other_integrations_never_create_pi_directory(self):
        for integration in (None, "claude", "github-copilot", "opencode", "gemini"):
            with self.subTest(integration=integration), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp)
                (project / ".specify").mkdir()
                if integration is not None:
                    (project / ".specify" / "integration.json").write_text(
                        json.dumps({"default_integration": integration}), encoding="utf-8"
                    )
                with _fake_pi_package(self.pkg_root):
                    IntegrationInstaller(project).install()
                self.assertFalse((project / ".pi").exists())

    def test_packaged_pi_modules_read_cleanly_when_present(self):
        real_pi_dir = REPO_ROOT / "workflow_cockpit" / "integrations" / "pi"
        if not real_pi_dir.is_dir():
            return
        artifacts = pi_extension_artifacts()
        names = [Path(a.relative_path).name for a in artifacts]
        self.assertIn("index.ts", names)
        for item in artifacts:
            self.assertEqual(item.policy, MANAGED)
            self.assertEqual(item.version, workflow_cockpit.__version__)
            self.assertTrue(item.source.read())

    def test_pyproject_packages_pi_ts_without_node_or_pi_dependencies(self):
        data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        package_data = data["tool"]["setuptools"]["package-data"]
        self.assertEqual(package_data["workflow_cockpit.integrations"], ["pi/*.ts"])
        deps = [dep.lower() for dep in data["project"]["dependencies"]]
        for forbidden in ("node", "npm", "pnpm", "pi-coding-agent", "pi-tui"):
            self.assertFalse(any(forbidden in dep for dep in deps), f"unexpected dependency {forbidden}")


if __name__ == "__main__":
    unittest.main()
