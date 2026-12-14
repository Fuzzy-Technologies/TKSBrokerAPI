"""Scoped, allowlisted request diagnostics for embeddable 2.x clients."""

import logging
from collections.abc import Callable
from logging.handlers import MemoryHandler, RotatingFileHandler
from threading import Condition, get_ident
from types import TracebackType
from typing import Self, TextIO
from uuid import UUID, uuid4

from tksbrokerapi.configuration import Settings


def _Status(value: object) -> int | None:
    """Keep only an actual HTTP status, including from a falsey Requests response."""

    return value if type(value) is int and 100 <= value < 600 else None


class RequestFailure(RuntimeError):
    """A public diagnostic containing no request, broker body or exception chain."""

    def __init__(self, status_code: int | None, request_id: UUID) -> None:
        """Prepare the safe error for a report or the console."""

        if type(request_id) is not UUID:
            raise ValueError("Expected a local correlation UUID")

        self.status_code = _Status(status_code)
        self.request_id = request_id
        reason = f"HTTP {self.status_code}" if self.status_code else "no HTTP status"

        super().__init__(f"Request failed ({reason}) request={request_id.hex}")

    def Report(self) -> dict[str, int | str | None]:
        """Return the allowlisted diagnostic fields for generated reports."""

        return {"status_code": self.status_code, "request_id": self.request_id.hex}


class Diagnostics:
    """Write structured, credential-free events without installing a process-wide logger."""

    def __init__(self, settings: Settings | None = None, *, stream: TextIO | None = None) -> None:
        """Use a borrowed console and an optional owned, rotating file handler."""

        settings = settings or Settings()
        self._condition = Condition()
        self._active: dict[int, int] = {}
        self._closing = False
        self._closed = False
        self._level = {"quiet": logging.CRITICAL + 1, "info": logging.INFO, "debug": logging.DEBUG}[settings.log_level]
        self._console = logging.StreamHandler(stream)
        self._file = None
        self._buffer = None

        if settings.log_file is not None and settings.log_level != "quiet":
            self._file = RotatingFileHandler(
                settings.log_file, encoding="utf-8", maxBytes=settings.max_bytes, backupCount=settings.backups, delay=True,
            )
            self._buffer = MemoryHandler(settings.buffer_capacity, flushLevel=logging.ERROR, target=self._file)

    def _Emit(self, level: int, message: str, request_id: UUID) -> None:
        """Serialize console and file writes in the same order across callers."""

        with self._condition:
            if self._closing and get_ident() not in self._active:
                raise RuntimeError("Diagnostics are closed")

            if level < self._level:
                return

            record = logging.LogRecord("tksbrokerapi", level, "", 0, f"{message} request={request_id.hex}", (), None)
            self._console.handle(record)

            if self._buffer is not None:
                self._buffer.handle(record)

    def Response(self, status_code: int, request_id: UUID) -> None:
        """Record a status and a local correlation ID without accepting arbitrary messages."""

        if _Status(status_code) is None or type(request_id) is not UUID:
            raise ValueError("Expected an HTTP status and a local UUID")

        level = logging.INFO if 200 <= status_code < 300 else logging.ERROR
        self._Emit(level, f"HTTP response {status_code}", request_id)

    def Call[T](self, operation: Callable[[], T]) -> T:
        """Wrap a public call after retry decisions. Never log the arguments, result or raw exception."""

        owner = get_ident()

        with self._condition:
            if self._closing:
                raise RuntimeError("Diagnostics are closed")

            self._active[owner] = self._active.get(owner, 0) + 1

        try:
            return self._Observe(operation, uuid4())

        finally:
            with self._condition:
                self._active[owner] -= 1

                if self._active[owner] == 0:
                    del self._active[owner]

                if not self._active:
                    self._condition.notify_all()

                    if self._closing:
                        self._CloseHandlers()

    def _Observe[T](self, operation: Callable[[], T], request_id: UUID) -> T:
        """Record one admitted operation while shutdown waits for its outcome."""

        self._Emit(logging.DEBUG, "Request started", request_id)

        try:
            result = operation()

        except Exception as error:  # noqa: BLE001 - the public boundary sanitizes failures from any provider.
            status = _Status(getattr(error, "status_code", None))

            if status is None:
                status = _Status(getattr(getattr(error, "response", None), "status_code", None))

        else:
            self._Emit(logging.INFO, "Request completed", request_id)

            return result

        failure = RequestFailure(status, request_id)
        self._Emit(logging.ERROR, f"Request failed (HTTP {status})" if status else "Request failed (no HTTP status)", request_id)

        raise failure

    def Flush(self) -> None:
        """Drain all buffered records before returning to the host."""

        with self._condition:
            self._console.flush()

            if self._buffer is not None:
                self._buffer.flush()

    def _CloseHandlers(self) -> None:
        """Close idle sinks under the lifecycle lock, exactly once."""

        if self._closed:
            return

        self.Flush()
        self._closed = True
        self._console.close()

        if self._buffer is not None:
            self._buffer.close()
            self._file.close()

    def Close(self) -> None:
        """Stop admission, let in-flight calls finish, then drain pending records."""

        with self._condition:
            self._closing = True

            # A callback cannot wait for itself. Its finalizer closes the last batch.
            if get_ident() in self._active:
                return

            self._condition.wait_for(lambda: not self._active)
            self._CloseHandlers()

    def __enter__(self) -> Self:
        """Scope diagnostics to a host-managed context."""

        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None,
    ) -> None:
        """Drain partial writes on normal or exceptional shutdown."""

        self.Close()
