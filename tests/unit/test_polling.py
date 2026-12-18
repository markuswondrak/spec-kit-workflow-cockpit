import unittest
from threading import Event, Thread

from tests.support import FakeSession
from workflow_cockpit.session.polling import PollingLoop


class Clock:
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value


class PollingTests(unittest.TestCase):
    def test_interval_and_snapshot_publication(self):
        clock = Clock()
        loop = PollingLoop(FakeSession(), interval=0.25, clock=clock)
        self.assertTrue(loop.due())
        first = loop.tick()
        self.assertEqual(first.workflow_id, "demo")
        clock.value = 0.10
        self.assertFalse(loop.due())
        clock.value = 0.30
        self.assertTrue(loop.due())
        loop.tick()
        self.assertIs(loop.last_snapshot, loop._snapshot)

    def test_begin_suppresses_overlapping_polls(self):
        clock = Clock()
        loop = PollingLoop(FakeSession(), interval=0.25, clock=clock)
        self.assertTrue(loop.begin())
        self.assertFalse(loop.begin())
        self.assertTrue(loop.pending)
        loop.produce()
        self.assertFalse(loop.pending)

    def test_terminal_readiness_is_published_on_next_cadence_without_overlap(self):
        clock = Clock()
        reader_pending = Event()
        reader_released = Event()
        poll_started = Event()

        class DrainingSession(FakeSession):
            def __init__(self):
                super().__init__(status="running")
                self.calls = 0

            def snapshot(self):
                self.calls += 1
                if reader_pending.is_set():
                    poll_started.set()
                    if not reader_released.wait(2):
                        raise TimeoutError("reader did not drain")
                return super().snapshot()

        session = DrainingSession()
        loop = PollingLoop(session, interval=0.25, clock=clock)
        self.assertEqual(loop.produce().status, "running")
        clock.value = 0.25
        reader_pending.set()
        self.assertTrue(loop.begin())
        worker = Thread(target=loop.produce)
        worker.start()
        try:
            self.assertTrue(poll_started.wait(1), "poll did not reach the pending reader")
            clock.value = 0.50
            self.assertFalse(loop.begin(force=True))
            self.assertEqual(session.calls, 2)
            self.assertEqual(loop.last_snapshot.status, "running")

            session.status = "failed"
            session.outcome_label = "engine output (last lines):"
            session.outcome_detail = "final diagnostic"
            ready_at = clock.value
            reader_released.set()
            worker.join(1)
            self.assertFalse(worker.is_alive(), "poll did not finish after reader drain")
            self.assertEqual(loop.last_snapshot.outcome.detail, "final diagnostic")
            self.assertFalse(loop.pending)

            clock.value = ready_at + 0.25
            self.assertTrue(loop.begin())
            published = loop.produce()
            self.assertTrue(published.terminal)
            self.assertEqual(published.outcome.detail_label, "engine output (last lines):")
            self.assertLess(clock.value - ready_at, 0.5)
        finally:
            reader_released.set()
            worker.join(2)

    def test_begin_respects_the_cadence(self):
        clock = Clock()
        loop = PollingLoop(FakeSession(), interval=0.25, clock=clock)
        loop.produce()
        self.assertFalse(loop.begin())
        clock.value = 0.25
        self.assertTrue(loop.begin())

    def test_failed_snapshot_keeps_last_good_and_records_error(self):
        class FlakySession(FakeSession):
            def __init__(self):
                super().__init__()
                self.calls = 0

            def snapshot(self):
                self.calls += 1
                if self.calls == 2:
                    raise RuntimeError("boom")
                return super().snapshot()

        loop = PollingLoop(FlakySession())
        good = loop.produce()
        self.assertIsNotNone(good)
        after = loop.produce()
        self.assertIs(after, good)
        self.assertIn("boom", loop.last_error)
        self.assertFalse(loop.pending)


if __name__ == "__main__":
    unittest.main()
