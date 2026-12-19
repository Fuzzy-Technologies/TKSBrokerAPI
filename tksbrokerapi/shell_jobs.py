"""Run one cancellable read or in-memory computation for a shell session.

Only the UI thread manages the view. A worker returns an immutable result and
never renders, submits orders or writes an export destination. Apply a ready
result only while its scope and revision are still current. Local cancellation
does not interrupt a synchronous connector or cancel any broker operation.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from math import isfinite
from threading import TIMEOUT_MAX, Event, Lock, Thread, current_thread
from time import monotonic


class JobStatus(StrEnum):
    """Local view state, independent of order or transport status."""

    IDLE = "idle"
    RUNNING = "running"
    READY = "ready"
    CANCELLED = "cancelled"
    FAILED = "failed"
    CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class Progress:
    """Elapsed seconds, completed work units and an optional measured time estimate."""

    elapsed: float
    completed: int
    total: int | None
    remaining: float | None


@dataclass(frozen=True, slots=True)
class ViewState[T]:
    """One UI snapshot. Busy includes a cancelled read still holding the client."""

    scope: str = field(repr=False)
    revision: int
    status: JobStatus
    busy: bool
    view: T | None = field(repr=False)
    progress: Progress | None


class JobControl:
    """Cooperative cancellation and monotone measurements for one invocation."""

    def __init__(self) -> None:
        """Start timing with no assumptions about total work."""

        self._stop = Event()
        self._lock = Lock()
        self._start = monotonic()
        self._completed = 0
        self._total: int | None = None
        self._remaining: float | None = None

    def Wait(self, seconds: float = 0) -> bool:
        """Return True on local cancellation. Use instead of sleeping during backoff."""

        return self._stop.wait(seconds)

    def Report(self, completed: int, total: int | None = None) -> None:
        """Record completed units, optionally supplying a fixed positive total."""

        with self._lock:
            if type(completed) is not int or completed < self._completed:
                raise ValueError("completed units must be non-negative and monotone")
            if total is not None and (type(total) is not int or total <= 0 or self._total not in (None, total)):
                raise ValueError("total must be a fixed positive integer")
            size = self._total if total is None else total
            if size is not None and completed > size:
                raise ValueError("completed units exceed total")

            if completed > self._completed and size is not None:
                elapsed = monotonic() - self._start
                self._remaining = elapsed * (size - completed) / completed if elapsed > 0 else None
            self._completed, self._total = completed, size

    def _Snapshot(self) -> Progress:
        """Copy one consistent measurement without waiting on the connector."""

        with self._lock:
            return Progress(monotonic() - self._start, self._completed, self._total, self._remaining)


class _ViewWorker(Thread):
    """Carry one prompt update until the owner accepts its corresponding view."""

    _pending: tuple[object, Callable[[], bool]] | None = None

    def _StageShellView(self, result: object, publish: Callable[[], bool]) -> None:
        """Bind the update to this worker and the exact command result it returns."""

        if current_thread() is not self or self._pending is not None:
            raise RuntimeError("expected one shell view per worker")

        self._pending = result, publish


class _Read[T]:
    """Keep the worker result private until the owner observes thread termination."""

    def __init__(self, revision: int, operation: Callable[[JobControl], T]) -> None:
        """Create a single-use worker with no pending queue."""

        self.revision = revision
        self.control = JobControl()
        self.result: T | None = None
        self.failed = True

        def Run() -> None:
            """Avoid exposing raw connector exceptions to the terminal or stderr."""

            if self.control.Wait():
                return
            try:
                self.result = operation(self.control)
            except BaseException:  # noqa: BLE001 - Keep worker interruptions local, including SystemExit.
                return
            self.failed = False

        self.thread = _ViewWorker(target=Run, name="tks-shell-read")


class ViewJobs[T]:
    """One owner thread, one in-flight job and no queued reads per session."""

    def __init__(self, scope: str) -> None:
        """Bind an opaque context label. Use Select on every context change."""

        self._owner = current_thread()
        self._scope = scope
        self._revision = 0
        self._status = JobStatus.IDLE
        self._view: T | None = None
        self._active: _Read[T] | None = None

    def _Owner(self) -> None:
        """Prevent workers from changing UI state or trying to join themselves."""

        if current_thread() is not self._owner:
            raise RuntimeError("only the shell thread can manage views")

    def _Collect(self) -> None:
        """Commit completed results only for an active, unretired read."""

        job = self._active
        if job is None or job.thread.is_alive():
            return
        job.thread.join()
        pending, job.thread._pending = job.thread._pending, None
        self._active = None

        if self._status != JobStatus.RUNNING or job.revision != self._revision:
            return
        if job.failed:
            self._status = JobStatus.FAILED
            return

        if pending is not None:
            expected, publish = pending

            try:
                accepted = expected is job.result and publish()

            except Exception:  # noqa: BLE001 - Keep presentation failures private.
                self._status = JobStatus.FAILED
                return

            if not accepted:
                self._status = JobStatus.CANCELLED
                return

        self._view = job.result
        self._status = JobStatus.READY

    def Start(self, operation: Callable[[JobControl], T]) -> bool:
        """Admit one background job. Return False immediately when busy or closed.

        For an instrument read, return the original ShellSession.Execute outcome.
        A cancelled, retired or substituted outcome cannot select an instrument.
        """

        self._Owner()
        self._Collect()
        if self._active is not None or self._status == JobStatus.CLOSED:
            return False
        job = _Read(self._revision + 1, operation)
        job.thread.start()
        self._revision = job.revision
        self._active = job
        self._status = JobStatus.RUNNING
        return True

    def Inspect(self) -> ViewState[T]:
        """Poll without waiting for a read. Retain the prior view on refresh failure."""

        self._Owner()
        self._Collect()
        progress = None
        if self._active is not None and self._status == JobStatus.RUNNING:
            progress = self._active.control._Snapshot()
        return ViewState(
            self._scope, self._revision, self._status, self._active is not None, self._view, progress,
        )

    def Cancel(self) -> None:
        """Retire an uncollected result, keeping its worker slot until actual exit."""

        self._Owner()
        if self._active is not None and self._status == JobStatus.RUNNING:
            self._active.control._stop.set()
            self._status = JobStatus.CANCELLED

    def Select(self, scope: str) -> None:
        """Discard the old view even on a switch back to the same display label."""

        self._Owner()
        if self._status == JobStatus.CLOSED:
            raise RuntimeError("shell jobs are closed")
        self.Cancel()
        self._revision += 1
        self._scope, self._view, self._status = scope, None, JobStatus.IDLE

    def Close(self, timeout: float = 0) -> bool:
        """Stop admission and wait at most timeout seconds for cooperative cleanup.

        False means an in-flight call still owns the worker. Poll Close again
        before releasing its client. The transport must bound synchronous I/O.
        """

        self._Owner()
        if (
            type(timeout) not in (int, float)
            or timeout < 0
            or timeout > TIMEOUT_MAX
            or not isfinite(timeout)
        ):
            raise ValueError("timeout must be finite and non-negative, and no greater than TIMEOUT_MAX")
        self.Cancel()
        self._status, self._view = JobStatus.CLOSED, None
        if self._active is not None:
            self._active.thread.join(timeout)
            self._Collect()
        return self._active is None
