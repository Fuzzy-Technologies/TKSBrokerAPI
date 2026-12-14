"""Verify explicit acquisition, request isolation and shutdown for the 2.x client."""

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import Mock, call

import pytest

from tksbrokerapi import client
from tksbrokerapi.client import BrokerClient


def test_ImportAndConstructionAreInert(tmp_path):
    """Check a sterile interpreter without relying on collection order or legacy imports."""

    root = Path(client.__file__).resolve().parents[1]
    script = """
import logging
import sys

sys.path.insert(0, sys.argv[1])
before = (sys.stdout, sys.stderr, tuple(logging.root.handlers), logging.root.level, tuple(sys.path))

def RejectIO(event, args):
    \"\"\"Refuse writes and network initialization during import or construction.\"\"\"

    if event.startswith("socket.") or (event == "open" and args[1] and any(flag in args[1] for flag in "wx+a")):
        raise AssertionError(event)


def Unexpected():
    \"\"\"Catch an eager connector attempt before the host explicitly connects.\"\"\"

    raise AssertionError("Unexpected connector initialization")


sys.addaudithook(RejectIO)
from tksbrokerapi.client import BrokerClient

client = BrokerClient(Unexpected)
client.Close()
assert before == (sys.stdout, sys.stderr, tuple(logging.root.handlers), logging.root.level, tuple(sys.path))
assert "tksbrokerapi.UniLogger" not in sys.modules
assert "tksbrokerapi.TKSBrokerAPI" not in sys.modules
assert "pricegenerator" not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, "-IB", "-c", script, str(root)], cwd=tmp_path, capture_output=True, check=True, timeout=15,
    )
    assert not result.stdout and not result.stderr, "The client printed before the host initiated an operation."
    assert not list(tmp_path.iterdir()), "The client created a local cache or report."


def test_ExplicitLifecycleAndCacheOwnership():
    """Connect once, keep catalogue loads explicit and isolate mutable snapshots."""

    catalogue = {"Shares": {"EXAMPLE": {"lot": 10}}}
    session = Mock()
    factory = Mock(return_value=session)
    load = Mock(return_value=catalogue)
    broker = BrokerClient(factory, load_instruments=load)

    with pytest.raises(RuntimeError, match="Connect"):
        broker.Invoke("positions", None)

    with pytest.raises(RuntimeError, match="Connect"):
        broker.LoadInstruments()

    factory.assert_not_called()
    broker.Connect()
    broker.Connect()
    factory.assert_called_once_with()
    load.assert_not_called()
    first = broker.LoadInstruments()
    first["Shares"]["EXAMPLE"]["lot"] = 1
    assert broker.LoadInstruments(force=True) == {"Shares": {"EXAMPLE": {"lot": 10}}}, "A caller mutated cached terms."
    assert load.call_args_list == [call(session, False), call(session, True)], "The refresh policy or session changed."

    with pytest.raises(TypeError, match="boolean"):
        broker.LoadInstruments(force=1)

    broker.Close()
    broker.Close()
    session.Close.assert_called_once_with()

    with pytest.raises(RuntimeError, match="closed"):
        broker.Connect()

    factory.assert_called_once_with()


def test_CloseBeforeConnectionIsTerminal():
    """Closing a never-used client must not acquire resources."""

    factory = Mock()
    broker = BrokerClient(factory)
    broker.Close()

    with pytest.raises(RuntimeError, match="closed"):
        broker.LoadInstruments()

    factory.assert_not_called()


def test_AcquisitionAndOperationFailuresAreNeverReplayed():
    """A failed factory needs an explicit new Connect, and calls are never implicitly retried."""

    session = Mock()
    session.Invoke.side_effect = TimeoutError("receipt unavailable")
    factory = Mock(side_effect=[ConnectionError("offline"), session])
    broker = BrokerClient(factory)

    with pytest.raises(ConnectionError):
        broker.Connect()

    with pytest.raises(RuntimeError, match="Connect"):
        broker.Invoke("order", "key")

    factory.assert_called_once_with()

    with pytest.raises(TimeoutError), broker:
        broker.Invoke("order", "key")

    session.Invoke.assert_called_once_with("order", "key")
    session.Close.assert_called_once_with()


def test_SameClientHasOneConnectionUnderContention():
    """Simultaneous callers share one session and retain each operation's request."""

    start = Barrier(8, timeout=5)
    session = Mock()
    session.Invoke.side_effect = lambda operation, request: (operation, request)
    factory = Mock(return_value=session)
    broker = BrokerClient(factory)

    def Read(index):
        """Start all callers together before connecting and submitting a unique request."""

        start.wait()

        return broker.Connect().Invoke("read", {"target": index})

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(Read, range(8)))

    broker.Close()
    factory.assert_called_once_with()
    session.Close.assert_called_once_with()
    assert results == [("read", {"target": index}) for index in range(8)], "Concurrent request targets crossed sessions."


def test_IndependentClientsCanRunConcurrently():
    """A slow account must not block a different client's operation, including at another provider."""

    overlap = Barrier(2, timeout=5)

    def Run(account):
        """Bind a single account and require overlap with a second session."""

        def Read(operation, request):
            """Synchronize inside the provider to detect a process-wide lock."""

            overlap.wait()

            return account, operation, request

        session = Mock()
        session.Invoke.side_effect = Read

        with BrokerClient(lambda: session) as broker:
            result = broker.Invoke("read", account)

        session.Close.assert_called_once_with()

        return result

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(Run, ["live", "sandbox"]))

    assert results == [("live", "read", "live"), ("sandbox", "read", "sandbox")], "An account crossed client boundaries."


def test_CloseDrainsAnAdmittedWriteAndRefusesNewWork():
    """Stop a client while a simulated provider has accepted a write but has yet to reply."""

    started = Event()
    release = Event()
    session = Mock()

    def Submit(operation, request):
        """Keep the original provider receipt pending until the closer has stopped admission."""

        started.set()

        if not release.wait(5):
            raise TimeoutError("The test did not release its worker")

        return "receipt"

    session.Invoke.side_effect = Submit
    broker = BrokerClient(lambda: session).Connect()

    with ThreadPoolExecutor(2) as pool:
        future = pool.submit(broker.Invoke, "submit", "request-key")

        try:
            assert started.wait(5), "The fake provider did not accept the request."
            closing = pool.submit(broker.Close)
            assert broker._stopping.wait(5), "Shutdown did not stop admission."
            session.Close.assert_not_called()

            with pytest.raises(RuntimeError, match="closed"):
                broker.Invoke("submit", "request-key")

        finally:
            release.set()

        assert future.result(timeout=5) == "receipt", "The accepted operation lost its receipt."
        closing.result(timeout=5)

    session.Invoke.assert_called_once_with("submit", "request-key")
    session.Close.assert_called_once_with()


def test_CallbackMayRequestShutdownWithoutDroppingAReceipt():
    """Keep cleanup outside a provider callback, including on the calling thread."""

    session = Mock()
    broker = BrokerClient(lambda: session).Connect()

    def Submit(operation, request):
        """Request shutdown without tearing down the provider during a write."""

        broker.Close()
        session.Close.assert_not_called()

        return "receipt"

    session.Invoke.side_effect = Submit
    assert broker.Invoke("submit", None) == "receipt", "Reentrant shutdown masked the write result."
    session.Close.assert_called_once_with()


def test_CleanupFailureDoesNotReplacePrimaryFailure():
    """Keep the original operation error when both an operation and its release fail."""

    session = Mock()
    session.Close.side_effect = OSError("cleanup details")
    broker = BrokerClient(lambda: session)

    with pytest.raises(TimeoutError) as failure, broker:
        raise TimeoutError("unknown outcome")

    assert failure.value.__notes__ == ["Connector cleanup also failed"], "The cleanup failure was silently lost."
    broker.Close()
    session.Close.assert_called_once_with()


def test_NoImplicitLoaderOrNestedContext():
    """A connector without a cache callback has no fallback provider and no nested ownership."""

    session = Mock()

    with BrokerClient(lambda: session) as broker:
        with pytest.raises(RuntimeError, match="No instrument loader"):
            broker.LoadInstruments()

        with pytest.raises(RuntimeError, match="nested"), broker:
            pytest.fail("A nested context took ownership of the session")

        session.Invoke.assert_not_called()
        session.Close.assert_not_called()

    session.Close.assert_called_once_with()


def test_DeferredCleanupFailureCannotMaskCommit():
    """Report a cleanup fault separately even if closure was requested from the operation."""

    session = Mock()
    session.Close.side_effect = OSError("closed socket")
    broker = BrokerClient(lambda: session).Connect()

    def Submit(operation, request):
        """Return the only authoritative receipt after a callback initiates shutdown."""

        broker.Close()

        return "confirmed"

    session.Invoke.side_effect = Submit
    assert broker.Invoke("submit", None) == "confirmed", "Cleanup obscured a successful write."
    assert broker.CleanupFailed, "An unsuccessful deferred release was silently discarded."
    session.Invoke.assert_called_once_with("submit", None)
    session.Close.assert_called_once_with()


def test_CloseDuringConnectionReleasesLateSession():
    """A connector that finishes opening after shutdown may not become usable."""

    started = Event()
    release = Event()
    session = Mock()

    def Connect():
        """Pause acquisition until a concurrent closer signals cancellation."""

        started.set()

        if not release.wait(5):
            raise TimeoutError("The test did not release its factory")

        return session

    broker = BrokerClient(Connect)

    with ThreadPoolExecutor(2) as pool:
        opening = pool.submit(broker.Connect)

        try:
            assert started.wait(5), "The factory did not start."
            closing = pool.submit(broker.Close)
            assert broker._stopping.wait(5), "Close did not seal the client."

        finally:
            release.set()

        with pytest.raises(RuntimeError, match="closed during connection"):
            opening.result(timeout=5)

        closing.result(timeout=5)

    session.Close.assert_called_once_with()
    session.Invoke.assert_not_called()
