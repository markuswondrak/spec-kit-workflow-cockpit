"""Contract tests for ``workflow-cockpit install``."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from importlib import resources as stdlib_resources
from pathlib import Path
from unittest import mock

import workflow_cockpit
from workflow_cockpit.cli import main
from workflow_cockpit.services import integration_installer as installer_module
from workflow_cockpit.services.integration_installer import PI_EXTENSION_PACKAGE, SIDECAR_SUFFIX


@contextmanager
def _fake_pi_package(pkg_root: Path):
    real_files = stdlib_resources.files

    def _files(package):
        if package == PI_EXTENSION_PACKAGE:
            return pkg_root
        return real_files(package)

    with mock.patch.object(installer_module.resources, "files", side_effect=_files):
        yield


def run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


class InstallCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / ".specify").mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def declare(self, integration: str) -> None:
        (self.root / ".specify" / "integration.json").write_text(
            json.dumps({"default_integration": integration}), encoding="utf-8"
        )

    def test_install_reports_one_line_per_artifact_and_exits_zero(self):
        self.declare("claude")
        code, out, _err = run_cli("--project", str(self.root), "install")
        self.assertEqual(code, 0)
        self.assertEqual(
            out.strip(),
            "installed .claude/skills/cockpit-run-context/SKILL.md",
        )
        self.assertTrue(
            (self.root / ".claude" / "skills" / "cockpit-run-context" / "SKILL.md").is_file()
        )

    def test_second_install_skips_the_user_editable_skill(self):
        self.declare("claude")
        run_cli("--project", str(self.root), "install")
        code, out, _err = run_cli("--project", str(self.root), "install")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("skipped_present "))

    def test_per_artifact_failure_still_exits_zero(self):
        self.declare("claude")
        (self.root / ".claude").write_text("blocks the directory", encoding="utf-8")
        code, out, _err = run_cli("--project", str(self.root), "install")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("failed "))

    def test_unknown_integration_uses_the_open_standard_fallback(self):
        self.declare("mystery")
        code, out, _err = run_cli("--project", str(self.root), "install")
        self.assertEqual(code, 0)
        self.assertIn(".agents/skills/cockpit-run-context/SKILL.md", out)

    def test_no_project_exits_two(self):
        empty = Path(tempfile.mkdtemp())
        code, _out, err = run_cli("--project", str(empty), "install")
        self.assertEqual(code, 2)
        self.assertIn("not an initialized Spec Kit project", err)

    def test_pi_install_reports_skill_and_managed_extension_files(self):
        self.declare("pi")
        with tempfile.TemporaryDirectory() as pkg_tmp:
            pkg_root = Path(pkg_tmp)
            pi_dir = pkg_root / "pi"
            pi_dir.mkdir()
            (pi_dir / "index.ts").write_text("export default function () {}\n", encoding="utf-8")
            (pi_dir / "tools.ts").write_text("export const TOOLS = 4;\n", encoding="utf-8")
            with _fake_pi_package(pkg_root):
                code, out, _err = run_cli("--project", str(self.root), "install")
        self.assertEqual(code, 0)
        self.assertEqual(
            out.strip().splitlines(),
            [
                "installed .agents/skills/cockpit-run-context/SKILL.md",
                "installed .pi/extensions/workflow-cockpit/index.ts",
                "installed .pi/extensions/workflow-cockpit/tools.ts",
            ],
        )
        self.assertTrue((self.root / ".agents" / "skills" / "cockpit-run-context" / "SKILL.md").is_file())
        ext_dir = self.root / ".pi" / "extensions" / "workflow-cockpit"
        self.assertTrue((ext_dir / "index.ts").is_file())
        self.assertTrue((ext_dir / f"index.ts{SIDECAR_SUFFIX}").is_file())
        self.assertTrue((ext_dir / "tools.ts").is_file())
        self.assertTrue((ext_dir / f"tools.ts{SIDECAR_SUFFIX}").is_file())

    def test_pi_reinstall_and_version_update_follow_policies(self):
        self.declare("pi")
        with tempfile.TemporaryDirectory() as pkg_tmp:
            pkg_root = Path(pkg_tmp)
            pi_dir = pkg_root / "pi"
            pi_dir.mkdir()
            (pi_dir / "index.ts").write_text("export const v = 1;\n", encoding="utf-8")
            with _fake_pi_package(pkg_root):
                run_cli("--project", str(self.root), "install")
                skill = self.root / ".agents" / "skills" / "cockpit-run-context" / "SKILL.md"
                skill.write_text("user customized\n", encoding="utf-8")

                code, out, _err = run_cli("--project", str(self.root), "install")
                self.assertEqual(code, 0)
                lines = out.strip().splitlines()
                self.assertTrue(lines[0].startswith("skipped_present .agents/skills/cockpit-run-context/SKILL.md"))
                self.assertTrue(lines[1].startswith("skipped_current .pi/extensions/workflow-cockpit/index.ts"))

                (pi_dir / "index.ts").write_text("export const v = 2;\n", encoding="utf-8")
                with mock.patch.object(workflow_cockpit, "__version__", "9.9.9"):
                    code, out, _err = run_cli("--project", str(self.root), "install")
                self.assertEqual(code, 0)
                lines = out.strip().splitlines()
                self.assertTrue(lines[0].startswith("skipped_present .agents/skills/cockpit-run-context/SKILL.md"))
                self.assertEqual(lines[1], "updated .pi/extensions/workflow-cockpit/index.ts")
        self.assertEqual(skill.read_text(encoding="utf-8"), "user customized\n")
        ext_file = self.root / ".pi" / "extensions" / "workflow-cockpit" / "index.ts"
        self.assertEqual(ext_file.read_text(encoding="utf-8"), "export const v = 2;\n")
        sidecar = ext_file.with_name(ext_file.name + SIDECAR_SUFFIX)
        self.assertIn("9.9.9", sidecar.read_text(encoding="utf-8"))

    def test_claude_install_does_not_create_pi_directory(self):
        self.declare("claude")
        with tempfile.TemporaryDirectory() as pkg_tmp:
            pkg_root = Path(pkg_tmp)
            (pkg_root / "pi").mkdir()
            (pkg_root / "pi" / "index.ts").write_text("export default function () {}\n", encoding="utf-8")
            with _fake_pi_package(pkg_root):
                code, _out, _err = run_cli("--project", str(self.root), "install")
        self.assertEqual(code, 0)
        self.assertFalse((self.root / ".pi").exists())


if __name__ == "__main__":
    unittest.main()
