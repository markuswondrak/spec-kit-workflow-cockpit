"""Publish the context pointer only for an existing, owned run."""

from __future__ import annotations

import threading
from pathlib import Path

from ..services.context_index import ContextIndexWriter
from ..services.definition import WorkflowDefinition
from ..services.run_claim import ClaimOutcome, RunClaimStore, current_claim


class RunPublication:
    def __init__(
        self, runs_dir: Path, writer: ContextIndexWriter, claims: RunClaimStore, owner_id: str, executable: Path
    ) -> None:
        self._runs_dir = runs_dir
        self._writer = writer
        self._claims = claims
        self._owner_id = owner_id
        self._executable = executable
        self._lock = threading.Lock()
        self._settled = False
        self.context = ("", "")
        self.claim_error = ""

    def observe_start(self, run_id: str, definition: WorkflowDefinition, branch: str | None) -> None:
        # Host status and its background poll can observe the directory together.
        if self._settled or not self._lock.acquire(blocking=False):
            return
        try:
            if self._settled or not (self._runs_dir / run_id).is_dir():
                return
            claim = current_claim(run_id, self._owner_id, branch=branch)
            try:
                outcome = self._claims.acquire(run_id, claim)
            except Exception as exc:  # noqa: BLE001 - a claim failure must not stop the run
                self.claim_error = f"Ownership claim unavailable: {exc}"
                self._settled = True
                return
            if outcome is ClaimOutcome.FAILED:
                self.claim_error = "Could not establish ownership of this run; retrying."
                return
            self._settled = True
            if outcome is ClaimOutcome.HELD_BY_LIVE_FOREIGN:
                self.claim_error = "Another live Cockpit owns this run."
            else:
                self.claim_error = ""
                self.publish(run_id, definition, branch)
        finally:
            self._lock.release()

    def publish(self, run_id: str, definition: WorkflowDefinition, branch: str | None) -> None:
        try:
            result = self._writer.write(
                run_id=run_id, definition=definition, branch=branch, executable=self._executable
            )
        except Exception as exc:  # noqa: BLE001 - context failure must not stop the run
            self.context = ("", f"Context index unavailable: {exc}")
        else:
            self.context = (result.relative, "")

    def release(self, run_id: str) -> None:
        with self._lock:
            self._settled = True
            self._claims.release(run_id, self._owner_id)
