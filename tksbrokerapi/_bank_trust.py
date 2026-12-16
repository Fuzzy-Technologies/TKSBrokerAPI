"""Deterministic process ownership for the legacy T-Invest CA bundle."""

from __future__ import annotations

import atexit
from collections.abc import Callable
from tempfile import TemporaryDirectory
from threading import Lock

from tksbrokerapi._certificates import WriteBankTrustBundle


class BankTrustStore:
    """Own one reusable CA directory until explicit process cleanup."""

    def __init__(self, write_bundle: Callable[[str], str] = WriteBankTrustBundle) -> None:
        """Start without filesystem state and serialize creation and cleanup."""

        self._directory: TemporaryDirectory[str] | None = None
        self._cleanup_pending = False
        self._lock = Lock()
        self._write_bundle = write_bundle

    def _CleanupPending(self) -> None:
        """Release owned state, retaining it unchanged when cleanup fails."""

        directory = self._directory

        if directory is None:
            self._cleanup_pending = False

            return

        directory.cleanup()
        self._directory = None
        self._cleanup_pending = False

    def Directory(self) -> TemporaryDirectory[str]:
        """Return complete CA material after resolving any earlier cleanup failure."""

        with self._lock:
            if self._cleanup_pending:
                self._CleanupPending()

            if self._directory is None:
                # Disable the weakref finalizer: it is registered after the process
                # callback and would otherwise run first during interpreter shutdown.
                directory = TemporaryDirectory(prefix="tksbrokerapi-ca-", delete=False)
                self._directory = directory
                self._cleanup_pending = True

                try:
                    self._write_bundle(directory.name)

                except BaseException as error:
                    try:
                        self._CleanupPending()

                    except BaseException as cleanup_error:
                        error.add_note(
                            "Bank trust cleanup also failed with "
                            f"{type(cleanup_error).__name__}; cleanup remains pending."
                        )

                    raise

                self._cleanup_pending = False

            return self._directory

    def Close(self) -> None:
        """Release owned state, retaining it for a serialized retry on failure."""

        with self._lock:
            if self._directory is not None:
                self._cleanup_pending = True
                self._CleanupPending()


_PROCESS_BANK_TRUST = BankTrustStore()
atexit.register(_PROCESS_BANK_TRUST.Close)


def BankTrustDirectory() -> TemporaryDirectory[str]:
    """Return the one process-owned CA directory used by legacy requests."""

    return _PROCESS_BANK_TRUST.Directory()
