"""Safety checks for the dogfooding bootstrap."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.support import requires_posix

ROOT = Path(__file__).resolve().parents[2]


@requires_posix
class SetupSpecKitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.scripts = self.root / "scripts"
        self.scripts.mkdir()
        shutil.copy(ROOT / "scripts" / "setup-speckit.sh", self.scripts)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "calls"

    def fake_specify(self, version):
        executable = self.bin / "specify"
        executable.write_text(
            f'#!/bin/sh\nprintf "%s\\n" "$*" >> "$CALLS"\n'
            f'if [ "$1" = "--version" ]; then echo "specify {version}"; fi\n'
        )
        executable.chmod(0o755)

    def run_setup(self, *args):
        env = os.environ.copy()
        env["PATH"] = f"{self.bin}{os.pathsep}{env['PATH']}"
        env["CALLS"] = str(self.log)
        return subprocess.run(
            ["bash", str(self.scripts / "setup-speckit.sh"), *args],
            cwd=self.root,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_old_engine_is_rejected_before_project_changes(self):
        self.fake_specify("1.0.13")
        result = self.run_setup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires specify >= 1.4.0", result.stderr)
        self.assertEqual(self.log.read_text().splitlines(), ["--version"])

    def test_local_skills_layout_is_rejected_before_project_changes(self):
        self.fake_specify("1.5.0")
        specify = self.root / ".specify"
        specify.mkdir()
        (specify / "integration.json").write_text(
            json.dumps({"integration_settings": {"copilot": {}}}),
            encoding="utf-8",
        )
        result = self.run_setup("--source", "local")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires the Copilot commands layout", result.stderr)
        self.assertEqual(self.log.read_text().splitlines(), ["--version"])

    def test_stale_catalog_is_rejected_before_project_changes(self):
        self.fake_specify("1.5.0")
        specify = self.root / ".specify"
        specify.mkdir()
        (specify / "extension-catalogs.yml").write_text(
            "catalogs:\n- name: spec-kit-extended-flow\n  url: https://example.invalid/old.json\n",
            encoding="utf-8",
        )
        result = self.run_setup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Existing extension catalog registration differs", result.stderr)
        self.assertEqual(self.log.read_text().splitlines(), ["--version"])

    def test_default_speckit_workflow_is_removed_during_setup(self):
        self.fake_specify("1.5.0")
        specify = self.root / ".specify"
        (specify / "workflows" / "steps" / "decision").mkdir(parents=True)
        (specify / "workflows" / "steps" / "decision" / "step.yml").write_text(
            "  version: 0.9.0\n",
            encoding="utf-8",
        )
        (specify / "workflows" / "functions" / "extendedflow").mkdir(parents=True)
        (specify / "workflows" / "functions" / "extendedflow" / "function.yml").write_text(
            "version: 0.23.0\n",
            encoding="utf-8",
        )
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("workflow remove speckit", self.log.read_text().splitlines())


if __name__ == "__main__":
    unittest.main()
