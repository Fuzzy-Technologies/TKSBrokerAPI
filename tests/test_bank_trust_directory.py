"""Verify deterministic legacy CA-bundle ownership without broker I/O."""

import atexit
import gc
import importlib
import subprocess
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

import pytest

from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi import _bank_trust
from tksbrokerapi._bank_trust import BankTrustStore
from tksbrokerapi._certificates import WriteBankTrustBundle


def test_BankTrustDirectoryLivesUntilExplicitClose() -> None:
    """Reuse one complete bundle and remove it only through its owner."""

    store = BankTrustStore()

    with warnings.catch_warnings():
        warnings.simplefilter("error", ResourceWarning)
        first = store.Directory()
        root = Path(first.name)
        assert root.is_dir() and (root / "ca.pem").is_file(), "The shared trust bundle is unavailable"
        assert store.Directory() is first, "Repeated requests acquired different CA lifetimes"
        store.Close()
        assert not root.exists(), "Explicit close retained private CA material"
        del first
        gc.collect()


def test_BankTrustCleanupIsIdempotentAndReusable() -> None:
    """Allow repeated cleanup and a later request without relying on finalizers."""

    store = BankTrustStore()
    first = store.Directory()
    first_root = Path(first.name)
    store.Close()
    store.Close()
    second = store.Directory()
    second_root = Path(second.name)

    assert second is not first and second_root.is_dir(), "A closed directory was reused"
    assert not first_root.exists(), "The first CA directory leaked across recreation"

    store.Close()
    assert not second_root.exists(), "The recreated CA directory was not closed"


def test_ConcurrentBankTrustCreationIsSerialized() -> None:
    """Publish one complete directory when multiple requests arrive together."""

    writes = []

    def Write(directory: str) -> str:
        writes.append(directory)

        return WriteBankTrustBundle(directory)

    store = BankTrustStore(Write)

    with ThreadPoolExecutor(max_workers=8) as executor:
        directories = list(executor.map(lambda _: store.Directory(), range(32)))

    assert len(writes) == 1, "Concurrent acquisition rebuilt the shared CA bundle"
    assert all(directory is directories[0] for directory in directories)
    assert Path(directories[0].name, "ca.pem").is_file(), "A partial bundle was published"
    store.Close()


def test_BankTrustWriteFailureLeavesNoDirectory() -> None:
    """Clean partial filesystem state when bundle creation cannot complete."""

    created = []

    def Fail(directory: str) -> None:
        created.append(Path(directory))
        raise RuntimeError("fixture bundle failure")

    store = BankTrustStore(Fail)

    with warnings.catch_warnings():
        warnings.simplefilter("error", ResourceWarning)

        with pytest.raises(RuntimeError, match="fixture bundle failure"):
            store.Directory()

        gc.collect()

    assert len(created) == 1 and not created[0].exists(), "A failed bundle left private CA material"
    store.Close()


def test_BankTrustCleanupFailureRetainsOwnershipForRetry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the original directory owned until an explicit cleanup retry succeeds."""

    original_cleanup = TemporaryDirectory.cleanup
    cleanup_calls = []

    def FlakyCleanup(directory: TemporaryDirectory[str]) -> None:
        cleanup_calls.append(Path(directory.name))

        if len(cleanup_calls) == 1:
            raise PermissionError("fixture cleanup failure")

        original_cleanup(directory)

    monkeypatch.setattr(TemporaryDirectory, "cleanup", FlakyCleanup)
    store = BankTrustStore()
    directory = store.Directory()
    root = Path(directory.name)

    with pytest.raises(PermissionError, match="fixture cleanup failure"):
        store.Close()

    assert root.is_dir(), "Failed cleanup abandoned the owned CA directory"
    assert store._directory is directory and store._cleanup_pending

    store.Close()
    assert not root.exists() and store._directory is None and not store._cleanup_pending
    assert cleanup_calls == [root, root], "Cleanup retry changed the owned directory"


def test_BankTrustWriteAndCleanupFailurePreservesOriginalError(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retain an unexposed partial directory and keep the writer failure primary."""

    original_cleanup = TemporaryDirectory.cleanup
    cleanup_calls = []
    writes = []

    def FlakyCleanup(directory: TemporaryDirectory[str]) -> None:
        cleanup_calls.append(Path(directory.name))

        if len(cleanup_calls) == 1:
            raise PermissionError("fixture cleanup failure")

        original_cleanup(directory)

    def Write(directory: str) -> str:
        root = Path(directory)
        writes.append(root)
        bundle = root / "ca.pem"
        bundle.write_bytes(b"partial" if len(writes) == 1 else b"complete")

        if len(writes) == 1:
            raise RuntimeError("fixture bundle failure")

        return str(bundle)

    monkeypatch.setattr(TemporaryDirectory, "cleanup", FlakyCleanup)
    store = BankTrustStore(Write)

    with pytest.raises(RuntimeError, match="fixture bundle failure") as failure:
        store.Directory()

    partial = writes[0]
    assert failure.value.__notes__ == [
        "Bank trust cleanup also failed with PermissionError; cleanup remains pending."
    ]
    assert partial.joinpath("ca.pem").read_bytes() == b"partial"
    assert store._directory is not None and Path(store._directory.name) == partial and store._cleanup_pending

    directory = store.Directory()
    complete = Path(directory.name)
    assert complete != partial and not partial.exists(), "Retry exposed or retained partial CA material"
    assert complete.joinpath("ca.pem").read_bytes() == b"complete"
    assert cleanup_calls == [partial, partial]
    store.Close()


def test_ConcurrentAcquisitionWaitsForFailedCleanupRetry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Block replacement creation until one failed cleanup is serialized and retried."""

    original_cleanup = TemporaryDirectory.cleanup
    cleanup_calls = []
    writes = []
    cleanup_entered = Event()
    allow_failure = Event()
    acquisition_started = Event()

    def FlakyCleanup(directory: TemporaryDirectory[str]) -> None:
        cleanup_calls.append(Path(directory.name))

        if len(cleanup_calls) == 1:
            cleanup_entered.set()
            assert allow_failure.wait(5), "Fixture did not release failed cleanup"
            raise PermissionError("fixture cleanup failure")

        original_cleanup(directory)

    def Write(directory: str) -> str:
        writes.append(Path(directory))

        return WriteBankTrustBundle(directory)

    def Acquire(store: BankTrustStore) -> TemporaryDirectory[str]:
        acquisition_started.set()

        return store.Directory()

    monkeypatch.setattr(TemporaryDirectory, "cleanup", FlakyCleanup)
    store = BankTrustStore(Write)
    first = store.Directory()
    first_root = Path(first.name)

    with ThreadPoolExecutor(max_workers=2) as executor:
        closing = executor.submit(store.Close)
        assert cleanup_entered.wait(5), "Close did not enter cleanup"
        acquiring = executor.submit(Acquire, store)
        assert acquisition_started.wait(5), "Concurrent acquisition did not start"
        assert not acquiring.done(), "Acquisition bypassed serialized cleanup"
        allow_failure.set()

        with pytest.raises(PermissionError, match="fixture cleanup failure"):
            closing.result()

        second = acquiring.result()

    second_root = Path(second.name)
    assert second is not first and second_root != first_root
    assert not first_root.exists() and second_root.joinpath("ca.pem").is_file()
    assert writes == [first_root, second_root], "Replacement was created before cleanup resolved"
    assert cleanup_calls == [first_root, first_root]
    store.Close()


def test_ProcessBankTrustOwnerUsesTheSameExplicitPath() -> None:
    """Keep the legacy request helper behind the registered process owner."""

    _bank_trust._PROCESS_BANK_TRUST.Close()

    with warnings.catch_warnings():
        warnings.simplefilter("error", ResourceWarning)
        directory = broker._BankTrustDirectory()
        root = Path(directory.name)
        assert broker._BankTrustDirectory() is directory and root.is_dir()
        _bank_trust._PROCESS_BANK_TRUST.Close()
        del directory
        gc.collect()

    assert not root.exists(), "The process owner did not close its CA directory"


def test_ProcessBankTrustOwnerSurvivesLegacyModuleReload() -> None:
    """Reload legacy code without registering or retaining another CA owner."""

    _bank_trust._PROCESS_BANK_TRUST.Close()
    store = _bank_trust._PROCESS_BANK_TRUST
    directory = broker._BankTrustDirectory()
    root = Path(directory.name)
    registrations = atexit._ncallbacks()
    reloaded = importlib.reload(broker)

    assert _bank_trust._PROCESS_BANK_TRUST is store
    assert reloaded._BankTrustDirectory() is directory
    assert Path(reloaded._BankTrustDirectory().name) == root and root.is_dir()
    assert atexit._ncallbacks() == registrations, "Reload registered another process cleanup callback"

    store.Close()
    assert not root.exists(), "Reloaded legacy code retained another CA directory"


def test_ProcessBankTrustOwnerClosesBeforeInterpreterShutdownFinalizers() -> None:
    """Exit without implicit cleanup warnings or retained process-owned CA material."""

    child = subprocess.run(
        [
            sys.executable,
            "-W",
            "error::ResourceWarning",
            "-c",
            (
                "from pathlib import Path; "
                "from tksbrokerapi import _bank_trust; "
                "directory = _bank_trust.BankTrustDirectory(); "
                "path = Path(directory.name); "
                "assert path.joinpath('ca.pem').is_file(); "
                "print(path, flush=True)"
            ),
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert child.returncode == 0 and not child.stderr, "Process cleanup emitted a warning or traceback"
    root = Path(child.stdout.strip())
    assert root.name.startswith("tksbrokerapi-ca-") and not root.exists(), "Process exit retained CA material"
