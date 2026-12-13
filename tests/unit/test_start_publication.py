import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from tests.support import FakeGit, FakeSupervisor, compatibility_result, write_registry, write_run, write_workflow
from workflow_cockpit.services.context_index import ContextIndexWriter
from workflow_cockpit.services.current_run_pointer import CurrentRunPointerReader
from workflow_cockpit.session.cockpit_session import CockpitSession
from workflow_cockpit.session.dependencies import CockpitEnvironment, CockpitServices, EngineRuntime


class StartPublicationTests(unittest.TestCase):
    def setUp(self):
        project = tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.root = Path(project.name)
        write_workflow(self.root)
        write_registry(self.root)
        env = CockpitEnvironment(self.root, compatibility_result())
        self.writer = ContextIndexWriter(self.root)
        self.supervisor = FakeSupervisor()
        self.session = CockpitSession(
            env,
            services=replace(CockpitServices.for_environment(env), git=FakeGit(), context_writer=self.writer),
            engine=EngineRuntime(supervisor=self.supervisor),
        )
        self.addCleanup(self.session.close)
        self.session.select("demo")

    def test_fast_completed_run_is_published_once_even_with_overlapping_polls(self):
        started = self.session.start({"spec": "search"})
        self.assertEqual(started.context_path, "")
        self.assertFalse(self.writer.index_path.exists())
        write_run(self.root, started.run_id, status="completed")
        self.supervisor.finish()
        writing, release = threading.Event(), threading.Event()
        write = self.writer.write

        def delayed_write(**kwargs):
            writing.set()
            if not release.wait(5):
                raise TimeoutError("test did not release the writer")
            return write(**kwargs)

        with patch.object(self.writer, "write", side_effect=delayed_write) as writer:
            with ThreadPoolExecutor(1) as pool:
                pending = pool.submit(self.session.snapshot)
                try:
                    self.assertTrue(writing.wait(5))
                    self.assertEqual(self.session.snapshot().context_path, "")
                finally:
                    release.set()
                self.assertEqual(pending.result().context_path, self.writer.relative_path)
            self.session.snapshot()
            writer.assert_called_once()
        pointer = CurrentRunPointerReader(self.root).read()
        self.assertTrue(pointer.usable)
        self.assertEqual(pointer.run_id, started.run_id)

    def test_writer_failure_after_materialization_does_not_interrupt_run(self):
        started = self.session.start({"spec": "search"})
        self.assertEqual(started.context_error, "")
        write_run(self.root, started.run_id, status="running")
        with patch.object(self.writer, "write", side_effect=OSError("disk full")):
            snapshot = self.session.snapshot()
        self.assertTrue(snapshot.process_live)
        self.assertEqual(snapshot.context_path, "")
        self.assertIn("disk full", snapshot.context_error)
