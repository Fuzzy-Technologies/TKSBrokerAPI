"""Local read cancellation and navigation with no network or interactive UI."""

from decimal import Decimal
from pathlib import Path
from threading import TIMEOUT_MAX, Event
from time import monotonic, sleep

import pytest

from tksbrokerapi import shell_jobs
from tksbrokerapi.client import BrokerClient
from tksbrokerapi.shell_jobs import JobControl, JobStatus, Progress, ViewJobs, ViewState


def _Finished[T](jobs: ViewJobs[T]) -> ViewState[T]:
    """Collect a finished worker with a finite test deadline."""

    deadline = monotonic() + 5
    while (state := jobs.Inspect()).busy:
        assert monotonic() < deadline, "worker did not finish"
        sleep(0.001)
    return state


def test_BlockedSession() -> None:
    """A cancelled synchronous read keeps its slot. A late view cannot cross scopes."""

    entered, release = Event(), Event()
    reads: list[str] = []
    closes: list[bool] = []

    class Session:
        """Hold a real BrokerClient gate while the operator navigates locally."""

        def Invoke(self, operation: str, request: str) -> str:
            """Wait until the UI has handled a switch and a second request."""

            reads.append(request)
            entered.set()
            if not release.wait(5):
                raise TimeoutError
            return request

        def Close(self) -> None:
            """Observe client cleanup outside the worker."""

            closes.append(True)

    jobs = ViewJobs[str]("AAA")
    with BrokerClient(Session) as client:
        try:
            assert jobs.Start(lambda _: client.Invoke("depth", "AAA"))
            assert entered.wait(5)
            first = jobs.Inspect()
            assert first.busy and first.progress and first.progress.remaining is None
            jobs.Cancel()
            assert jobs.Inspect().status == JobStatus.CANCELLED
            jobs.Select("BBB")
            assert not jobs.Start(lambda _: client.Invoke("depth", "BBB"))
            # Reusing a display alias must not make the old result current again.
            jobs.Select("AAA")
            current = jobs.Inspect()
            assert current.busy and current.progress is None and current.revision > first.revision
            assert reads == ["AAA"]
        finally:
            release.set()

        result = _Finished(jobs)
        assert result.status == JobStatus.IDLE and result.view is None
        assert jobs.Start(lambda _: client.Invoke("depth", "new"))
        assert _Finished(jobs).view == "new"
        assert jobs.Close()
    assert reads == ["AAA", "new"] and closes == [True]


def test_RetainLastGoodView(capsys: pytest.CaptureFixture[str]) -> None:
    """A failed refresh preserves the displayed result without emitting diagnostics."""

    jobs = ViewJobs[str]("internal-scope")
    assert jobs.Start(lambda _: "cached")
    assert _Finished(jobs).status == JobStatus.READY

    def Fail(control: JobControl) -> str:
        """Model an exception carrying private connector data."""

        raise RuntimeError("sentinel")

    assert jobs.Start(Fail)
    state = _Finished(jobs)
    assert state.status == JobStatus.FAILED and state.view == "cached"
    assert "internal-scope" not in repr(state) and "cached" not in repr(state)
    assert jobs.Close() and jobs.Close()
    assert not jobs.Start(Fail)
    with pytest.raises(RuntimeError, match="closed"):
        jobs.Select("elsewhere")
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize(
    "failure",
    [KeyboardInterrupt("private-interrupt"), SystemExit("private-exit")],
)
def test_BaseExceptionsStayPrivate(
    failure: BaseException,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A worker-only control exception must not reach the terminal's exception hook."""

    jobs = ViewJobs[str]("private-scope")

    def Fail(control: JobControl) -> str:
        """Raise the supplied worker failure without touching the UI."""

        raise failure

    assert jobs.Start(Fail)
    state = _Finished(jobs)
    assert state.status == JobStatus.FAILED and state.view is None
    assert jobs.Close()
    assert capsys.readouterr() == ("", "")


def test_StopBackoff(tmp_path: Path) -> None:
    """Closing interrupts a retry delay and discards an unpublished export."""

    jobs = ViewJobs[bytes]("export")
    waiting = Event()
    attempts: list[int] = []

    def Read(control: JobControl) -> bytes:
        """Stop before a second read if shutdown arrives during backoff."""

        attempts.append(1)
        waiting.set()
        if not control.Wait(10):
            attempts.append(2)
        return b"partial"

    assert jobs.Start(Read)
    assert waiting.wait(5)
    assert jobs.Close(timeout=5)
    state = jobs.Inspect()
    if state.status == JobStatus.READY and state.view is not None:
        (tmp_path / "report").write_bytes(state.view)
    assert state.status == JobStatus.CLOSED and not state.busy
    assert state.view is None and attempts == [1] and not list(tmp_path.iterdir())


def test_CloseDuringRead() -> None:
    """An uninterruptible read must report pending cleanup rather than a false close."""

    jobs = ViewJobs[bool]("history")
    entered, release = Event(), Event()

    def Block(control: JobControl) -> bool:
        """Delay transport cleanup until the test permits it."""

        entered.set()
        return release.wait(5)

    try:
        assert jobs.Start(Block)
        assert entered.wait(5)
        assert not jobs.Close()
        assert jobs.Inspect().busy and not jobs.Start(Block)
    finally:
        release.set()
        assert jobs.Close(5)
    assert not jobs.Inspect().busy


@pytest.mark.parametrize(
    "timeout",
    [
        Decimal("0.1"),
        True,
        "0.1",
        float("nan"),
        float("inf"),
        -float("inf"),
        10**400,
        TIMEOUT_MAX + 1,
    ],
)
def test_InvalidCloseTimeoutLeavesJobRunning(timeout: object) -> None:
    """Reject unsupported timeout scalars before cancellation or state mutation."""

    jobs = ViewJobs[bool]("history")
    entered, release = Event(), Event()

    def Block(control: JobControl) -> bool:
        """Remain active until cleanup after the rejected close attempt."""

        entered.set()
        return release.wait(5)

    try:
        assert jobs.Start(Block)
        assert entered.wait(5)
        with pytest.raises(ValueError, match="finite and non-negative"):
            jobs.Close(timeout)  # type: ignore[arg-type]
        state = jobs.Inspect()
        assert state.status == JobStatus.RUNNING and state.busy
    finally:
        release.set()
        assert jobs.Close(5)


def test_MaximumCloseTimeoutIsAccepted() -> None:
    """Accept the platform boundary when no worker needs to be joined."""

    jobs = ViewJobs[bool]("history")
    assert jobs.Close(TIMEOUT_MAX)
    assert jobs.Inspect().status == JobStatus.CLOSED


def test_MeasuredProgress(monkeypatch: pytest.MonkeyPatch) -> None:
    """Estimate time only after completed work and reject inconsistent reports."""

    now = 10.0
    monkeypatch.setattr(shell_jobs, "monotonic", lambda: now)
    control = JobControl()
    control.Report(0, 10)
    now = 14.0
    assert control._Snapshot() == Progress(4, 0, 10, None)
    control.Report(2)
    assert control._Snapshot() == Progress(4, 2, 10, 16)
    for completed, total in ((1, 10), (3, 11), (11, None), (3, 0)):
        with pytest.raises(ValueError):
            control.Report(completed, total)
    assert control._Snapshot() == Progress(4, 2, 10, 16)


@pytest.mark.parametrize("action", ["accept", "cancel", "late", "select", "close", "failed", "retired", "different", "error"])
def test_AcceptShellViewOnOwner(action: str) -> None:
    """Publish a staged effect only when the owner accepts the exact returned result."""

    jobs = ViewJobs[object]("paper")
    previous, candidate = object(), object()
    entered, release = Event(), Event()
    calls = []

    def Publish() -> bool:
        """Reject a retired session even if the jobs controller is still current."""

        calls.append(shell_jobs.current_thread())
        if action == "error":
            raise ValueError("private")

        return action != "retired"

    def Read(control: JobControl) -> object:
        """Stage a change, then hold the operation before returning to the controller."""

        worker = shell_jobs.current_thread()
        assert isinstance(worker, shell_jobs._ViewWorker)
        worker._StageShellView(candidate, Publish)
        entered.set()
        assert release.wait(5)

        if action == "failed":
            raise ValueError("private")

        return object() if action == "different" else candidate

    try:
        assert jobs.Start(lambda _: previous)
        assert _Finished(jobs).view is previous
        assert jobs.Start(Read)
        assert entered.wait(5)
        assert not calls and jobs.Inspect().view is previous

        if action == "late":
            release.set()
            assert jobs._active is not None
            jobs._active.thread.join(5)
            assert not jobs._active.thread.is_alive() and not calls
            jobs.Cancel()
        elif action == "cancel":
            jobs.Cancel()
        elif action == "select":
            jobs.Select("paper")
        elif action == "close":
            assert not jobs.Close()

        release.set()
        state = _Finished(jobs)
        assert calls == ([shell_jobs.current_thread()] if action in ("accept", "retired", "error") else [])

        if action == "accept":
            assert state.status == JobStatus.READY and state.view is candidate
        elif action in ("select", "close"):
            assert state.status in (JobStatus.IDLE, JobStatus.CLOSED) and state.view is None
        else:
            expected = JobStatus.FAILED if action in ("failed", "error") else JobStatus.CANCELLED
            assert state.status == expected and state.view is previous

    finally:
        release.set()
        assert jobs.Close(5)
