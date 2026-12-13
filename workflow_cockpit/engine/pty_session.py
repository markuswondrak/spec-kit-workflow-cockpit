"""Incremental reads from the engine's PTY and optional structured stdout."""

from __future__ import annotations

import errno
import os
import selectors
import threading
from collections.abc import Callable
from enum import Enum
from typing import BinaryIO

_IO_ERRORS = (errno.EIO, errno.EBADF, errno.EINVAL)
_DRAIN_SECONDS = 0.25
_READ_POLL_SECONDS = 0.05


class WriteOutcome(str, Enum):
    """Classification of one attempted PTY write.

    ``WRITTEN`` means the complete payload was accepted exactly once.
    ``NOT_WRITTEN`` means zero bytes reached the PTY. ``UNCERTAIN`` means a
    partial write or an ambiguous I/O failure occurred, so the input may or may
    not have been received; the caller must treat the attempt as consumed.
    """

    NOT_WRITTEN = "not_written"
    WRITTEN = "written"
    UNCERTAIN = "uncertain"


class PtySession:
    """Read one PTY master in a background thread; write only confirmed input."""

    def __init__(
        self,
        master_fd: int,
        on_chunk: Callable[[bytes], None],
        read_size: int = 65536,
        *,
        stdout: BinaryIO | None = None,
        on_stdout: Callable[[bytes], None] | None = None,
    ) -> None:
        self.master_fd = master_fd
        self._on_chunk = on_chunk
        self._read_size = read_size
        self._stdout = stdout
        self._on_stdout = on_stdout
        self._stop = threading.Event()
        self._finished = threading.Event()
        self._stdout_complete = False
        self._thread: threading.Thread | None = None
        self._closed = False
        self.exit_reason: str | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="cockpit-pty", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(self.master_fd, selectors.EVENT_READ, self._on_chunk)
                if self._stdout is not None:
                    selector.register(self._stdout, selectors.EVENT_READ, self._on_stdout)
                while selector.get_map() and not self._stop.is_set():
                    for key, _ in selector.select(timeout=_READ_POLL_SECONDS):
                        try:
                            data = os.read(key.fd, self._read_size)
                        except OSError as exc:
                            if exc.errno != errno.EIO or key.fd != self.master_fd:
                                self.exit_reason = f"error:{exc.errno}"
                                return
                            data = b""  # PTYs report EIO when the slave closes on Linux.
                        if data:
                            key.data(data)
                        else:
                            if key.fileobj is self._stdout:
                                self._stdout_complete = True
                            selector.unregister(key.fileobj)
                self.exit_reason = "eof" if not selector.get_map() else "closed"
        except Exception:
            self.exit_reason = "consumer"
        finally:
            self._finished.set()

    def write(self, data: bytes) -> WriteOutcome:
        """Write the complete payload, classifying the result.

        Short writes are retried until the whole payload is accepted, and an
        interrupted ``os.write`` (``EINTR``) is retried. The returned
        classification lets the caller keep write-once protection for a partial
        or ambiguous write instead of treating it as complete.
        """
        if self._stop.is_set():
            return WriteOutcome.NOT_WRITTEN
        if not data:
            return WriteOutcome.WRITTEN
        written = 0
        while written < len(data):
            try:
                count = os.write(self.master_fd, data[written:])
            except InterruptedError:
                continue
            except OSError as exc:
                if exc.errno == errno.EINTR:
                    continue
                return WriteOutcome.UNCERTAIN if written else WriteOutcome.NOT_WRITTEN
            if count <= 0:
                return WriteOutcome.UNCERTAIN if written else WriteOutcome.NOT_WRITTEN
            written += count
        return WriteOutcome.WRITTEN

    def finish(self) -> bool:
        """Drain output after child exit without waiting on inherited descriptors."""
        self._finished.wait(_DRAIN_SECONDS)
        self.close()
        return self._stdout_complete

    def stop_reading(self) -> None:
        self._stop.set()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.stop_reading()
        if self._thread is not None:
            self._thread.join()
        os.close(self.master_fd)
        if self._stdout is not None:
            self._stdout.close()
