"""Explicit, session-owned 2.x client lifecycle without legacy import side effects."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from copy import deepcopy
from threading import Event, RLock
from types import TracebackType
from typing import Any, Protocol, Self


class _Session(Protocol):
    """The operation and cleanup methods supplied by a connector session."""

    def Invoke(self, operation: Any, request: Any) -> Any:
        """Invoke a registered operation on the session's immutable account."""

        ...

    def Close(self) -> None:
        """Release resources acquired by the connector factory."""

        ...


class BrokerClient[Session: _Session]:
    """Own one synchronous connector and serialize its operations independently of other clients.

    The factory captures the complete provider configuration once. Neither
    credentials nor mutable request state are copied into the client. A cache
    loader, if supplied, owns its cache policy and receives the open session.
    """

    def __init__(
        self,
        factory: Callable[[], Session],
        *,
        load_instruments: Callable[[Session, bool], dict] | None = None,
    ) -> None:
        """Record dependencies without invoking the factory or reading the catalogue."""

        self._factory = factory
        self._loader = load_instruments
        self._session: Session | None = None
        self._gate = RLock()
        self._stopping = Event()
        self._busy = False
        self._defer_close = False
        self._entered = False
        self._cleanup_failed = False

    @contextmanager
    def _Exclusive(self) -> Iterator[None]:
        """Run one lifecycle transition or call, refusing new work once closing begins."""

        if self._stopping.is_set():
            raise RuntimeError("Broker client is closed")

        with self._gate:
            if self._stopping.is_set():
                raise RuntimeError("Broker client is closed")

            if self._busy:
                raise RuntimeError("Nested broker operations require a separate client")

            self._busy = True

            try:
                yield

            finally:
                self._busy = False

                if self._defer_close:
                    self._Release(deferred=True)

    def Connect(self) -> Self:
        """Acquire the connector once. A failed factory can be retried by an explicit call."""

        with self._Exclusive():
            if self._session is None:
                session = self._factory()

                if session is None:
                    raise TypeError("The connector factory must return an open session")

                self._session = session

            if self._stopping.is_set():
                raise RuntimeError("Broker client closed during connection")

        return self

    def _Connected(self) -> Session:
        """Require initial connection instead of implicitly opening a broker account."""

        if self._session is None:
            raise RuntimeError("Connect by entering a with block before using the broker client")

        return self._session

    def Invoke(self, operation: Any, request: Any) -> Any:
        """Pass request-local arguments to the selected connector exactly once."""

        with self._Exclusive():
            return self._Connected().Invoke(operation, request)

    def LoadInstruments(self, *, force: bool = False) -> dict:
        """Explicitly read or refresh the catalogue and return a caller-owned snapshot."""

        with self._Exclusive():
            session = self._Connected()

            if self._loader is None:
                raise RuntimeError("No instrument loader is configured")

            if type(force) is not bool:
                raise TypeError("The catalogue refresh flag must be a boolean")

            return deepcopy(self._loader(session, force))

    @property
    def CleanupFailed(self) -> bool:
        """Expose a deferred cleanup failure without replacing a provider receipt."""

        return self._cleanup_failed

    def _Release(self, *, deferred: bool = False) -> None:
        """Detach a connector before cleanup so an error cannot cause a second close."""

        session, self._session = self._session, None

        if session is not None:
            try:
                session.Close()

            except Exception:
                self._cleanup_failed = True

                if not deferred:
                    raise

    def Close(self) -> None:
        """Stop admission, let an in-flight call finish and release the owned session once."""

        self._stopping.set()

        with self._gate:
            if self._busy:
                # A callback in the active thread must finish before its own session can close.
                self._defer_close = True

            else:
                self._Release()

    def __enter__(self) -> Self:
        """Explicitly connect at the application context boundary."""

        with self._gate:
            if self._entered:
                raise RuntimeError("Broker client context cannot be nested")

            self.Connect()
            self._entered = True

            return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None,
    ) -> None:
        """Release the session even when the caller fails."""

        try:
            self.Close()

        except Exception:
            if exc is None:
                raise

            exc.add_note("Connector cleanup also failed")
