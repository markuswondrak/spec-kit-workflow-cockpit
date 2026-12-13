import json
import tempfile
import unittest
from pathlib import Path

from tests.fixtures import run_trees as rt
from tests.support import requires_posix, write_registry
from workflow_cockpit.services.registry import MAX_REGISTRY_BYTES
from workflow_cockpit.services.run_catalog import RunCatalog
from workflow_cockpit.services.run_claim import RunClaimStore
from workflow_cockpit.services.run_state import RunStateReader
from workflow_cockpit.session.adoption import AdoptError, RunAdopter


class WorkflowOriginTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.sandbox = Path(temp.name).resolve()
        self.root = self.sandbox / "project"
        self.owner = self.sandbox / "owner"
        self.run_dir = rt.paused_gate(self.root)
        self.state_path = self.run_dir / "state.json"
        self.catalog = RunCatalog(self.root)

    def record(self, **origin):
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.state_path.write_text(json.dumps({**state, **origin}), encoding="utf-8")

    def test_owner_registry_overrides_local_registry_and_launch_copy_id(self):
        write_registry(self.root, {"demo": {"enabled": False}, "installed-demo": {"enabled": True}})
        self.record(installed_workflow_id="installed-demo", installed_registry_root=str(self.owner))
        write_registry(self.owner, {"installed-demo": {"enabled": True}})
        self.assertTrue(self.catalog.list_runs()[0].adoptable)
        write_registry(self.owner, {"installed-demo": {"enabled": False}})
        descriptor = self.catalog.list_runs()[0]
        self.assertFalse(descriptor.adoptable)
        self.assertTrue(descriptor.viewable)
        self.assertIn("specify workflow enable installed-demo", descriptor.reason)
        self.assertIn("owning project", descriptor.reason)

    @requires_posix
    def test_missing_and_symlinked_owner_do_not_fall_back_to_local_registry(self):
        self.owner.mkdir()
        alias = self.sandbox / "alias"
        alias.symlink_to(self.owner, target_is_directory=True)
        (self.owner / "nested").mkdir()
        for path in (self.sandbox / "missing", alias, alias / "nested", Path("relative")):
            with self.subTest(path=path):
                self.record(installed_workflow_id="demo", installed_registry_root=str(path), status="failed")
                descriptor = self.catalog.describe(rt.RUN_ID)
                self.assertTrue(descriptor.viewable)
                self.assertFalse(descriptor.adoptable)
                self.assertIn("Restore the real owner project", descriptor.reason)
                self.assertIn("specify workflow enable demo", descriptor.reason)

    def test_disablement_is_rechecked_before_claim_but_direct_yaml_bypasses_registry(self):
        self.assertTrue(self.catalog.list_runs()[0].adoptable)
        write_registry(self.root, {"demo": {"enabled": False}})
        claims = RunClaimStore(self.root)
        adopter = RunAdopter(self.root, catalog=self.catalog, claims=claims)
        with self.assertRaisesRegex(AdoptError, "specify workflow enable demo"):
            adopter.prepare(rt.RUN_ID, "owner")
        self.assertIsNone(claims.read(rt.RUN_ID))
        self.assertTrue(adopter.prepare_inspect(rt.RUN_ID)[0].viewable)

        self.record(installed_origin_tracked=True, installed_workflow_id=None)
        state = RunStateReader(self.root, rt.RUN_ID).read()
        self.assertTrue(state.installed_origin_tracked)
        self.assertIsNone(state.installed_workflow_id)
        self.assertTrue(adopter.prepare(rt.RUN_ID, "owner").descriptor.adoptable)

    def test_absence_is_not_disablement_but_unreadable_registry_is_view_only(self):
        self.record(installed_workflow_id="removed", installed_origin_tracked=True)
        registry = write_registry(self.root, {})
        self.assertTrue(self.catalog.describe(rt.RUN_ID).adoptable)
        registry.unlink()
        self.assertTrue(self.catalog.describe(rt.RUN_ID).adoptable)
        for contents in ("{", " " * (MAX_REGISTRY_BYTES + 1)):
            with self.subTest(size=len(contents)):
                registry.write_text(contents, encoding="utf-8")
                descriptor = self.catalog.describe(rt.RUN_ID)
                self.assertFalse(descriptor.adoptable)
                self.assertTrue(descriptor.viewable)
                self.assertIn("Repair the workflow registry", descriptor.reason)
