"""Coordinate one atomic, UTC-day instrument catalogue per cache path.

Use one writable local path per provider and environment. Each worker owns a
client and shares only the JSON file and its persistent sibling lock. An empty
lock file denotes a committed revision. Nonempty means the previous refresh
has not completed. Never remove this file while clients can be active.

An explicit refresh rechecks intraday changes. Readers reuse a complete
catalogue until its UTC date changes or another worker replaces it. A failed
refresh suppresses new attempts for five seconds and blocks stale sizing.
"""

import errno
import json
import os
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic, sleep, time

from tksbrokerapi.TKSEnums import TKS_INSTRUMENTS

if os.name == "nt":
    import msvcrt

else:
    import fcntl


LOCK_TIMEOUT = 30
LOCK_POLL_INTERVAL = 0.05
REFRESH_COOLDOWN = 5


def _Catalogue(data: dict) -> dict:
    """Validate the cache shape and fill sections omitted by older dumps."""

    if not isinstance(data, dict) or not data or data.keys() - set(TKS_INSTRUMENTS):
        raise ValueError("Invalid instrument catalogue sections")

    for section in data.values():
        if not isinstance(section, dict):
            raise TypeError("Invalid instrument catalogue section")

        for ticker, instrument in section.items():
            if (not isinstance(ticker, str) or not ticker.strip() or not isinstance(instrument, dict)
                    or instrument.get("ticker", ticker) != ticker):
                raise ValueError("Invalid instrument catalogue entry")

            # Minimal legacy entries can lack IDs. Never invent a lot for an identified instrument.
            identified = "figi" in instrument or "uid" in instrument
            lot = instrument.get("lot", None if identified else 1)
            step = instrument.get("step", 0)

            if type(lot) is not int or lot <= 0 or type(step) not in (int, float) or not isfinite(step) or step < 0:
                raise ValueError("Invalid instrument sizing data")

    if not any(data.values()):
        raise ValueError("Instrument catalogue is empty")

    return {section: data.get(section, {}) for section in TKS_INSTRUMENTS}


def _IsFresh(revision: os.stat_result | None) -> bool:
    """Use a complete UTC date and reject timestamps in the future."""

    now = time()
    today = datetime.fromtimestamp(now, UTC).date()

    return bool(revision and revision.st_mtime <= now and
                datetime.fromtimestamp(revision.st_mtime, UTC).date() == today)


def _Revision(stat: os.stat_result | None) -> tuple | None:
    """Compare file identity and high-resolution revision across replacements."""

    return (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size) if stat else None


class InstrumentCache:
    """Share catalogues through a stable native lock and a JSON snapshot."""

    def __init__(self, path: str) -> None:
        """Resolve path aliases and keep the lock inode stable across writes."""

        self.path = Path(path).resolve()
        self._lock_path = self.path.with_name(f"{self.path.name}.lock")
        self._revision = None
        self._catalogue = None

    @contextmanager
    def _Lock(self):
        """Wait a bounded time for ownership, which the OS releases on exit."""

        deadline = monotonic() + LOCK_TIMEOUT

        with open(self._lock_path, "a+b", buffering=0) as lock:
            while True:
                try:
                    if os.name == "nt":
                        lock.seek(0)
                        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)

                    else:
                        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

                    break

                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EAGAIN):
                        raise

                    remaining = deadline - monotonic()

                    if remaining <= 0:
                        raise TimeoutError("Timed out waiting for instrument cache refresh") from error

                    sleep(min(LOCK_POLL_INTERVAL, remaining))

            yield lock

    def _Stat(self) -> os.stat_result | None:
        """Distinguish an absent cache from filesystem errors."""

        try:
            return self.path.stat()

        except FileNotFoundError:
            return None

    def _RefreshPending(self) -> bool:
        """Detect an active or failed refresh before reusing local data."""

        try:
            return self._lock_path.stat().st_size != 0

        except FileNotFoundError:
            return False

    def _Read(self) -> dict | None:
        """Read an intact legacy dump, or signal that refresh is required."""

        try:
            with self.path.open(encoding="utf-8") as source:
                return _Catalogue(json.load(source))

        except (FileNotFoundError, ValueError, TypeError, RecursionError, OverflowError):
            return None

    def _Write(self, payload: str, modified_ns: int | None = None) -> None:
        """Flush a private file before replacing the public JSON name."""

        temporary_path = None

        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                    prefix=f".{self.path.name}.", suffix=".tmp", delete=False) as temporary:
                temporary_path = Path(temporary.name)
                temporary.write(payload)
                temporary.flush()
                os.fsync(temporary.fileno())

            if modified_ns is not None:
                os.utime(temporary_path, ns=(modified_ns, modified_ns))

            os.replace(temporary_path, self.path)

        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def Load(self, fetch: Callable[[], dict], force: bool = False) -> dict:
        """Reuse a fresh cache or let one owner fetch and publish a new snapshot."""

        # Concurrent constructors may share their first forced fetch. Explicit
        # refreshes of an existing client must observe later broker changes.
        initializing = self._revision is None
        observed_revision = _Revision(self._Stat())

        with self._Lock() as lock:
            current = self._Stat()
            revision = _Revision(current)
            attempt = os.fstat(lock.fileno())
            reuse = not force or (initializing and revision != observed_revision)

            if reuse and not attempt.st_size and _IsFresh(current):
                if revision == self._revision:
                    return self._catalogue

                catalogue = self._Read()

                if catalogue is not None:
                    self._revision, self._catalogue = revision, catalogue

                    return catalogue

            if attempt.st_size and abs(time() - attempt.st_mtime) < REFRESH_COOLDOWN:
                raise RuntimeError("Instrument cache refresh failed or was interrupted recently")

            # Keep the attempt visible until a complete replacement is published.
            lock.truncate(1)
            os.utime(self._lock_path, None)

            try:
                catalogue = _Catalogue(fetch())
                self._Write(json.dumps(catalogue, indent=4, allow_nan=False))

            except Exception:
                os.utime(self._lock_path, None)

                raise

            lock.truncate(0)
            self._revision, self._catalogue = _Revision(self._Stat()), catalogue

            return catalogue

    def Save(self, catalogue: dict, source: "InstrumentCache") -> str:
        """Write the current catalogue without refreshing its broker timestamp."""

        observed = _Revision(self._Stat())

        with self._Lock():
            current = _Revision(self._Stat())
            modified_ns = source._revision[2] if source._revision else None

            if (self._RefreshPending() or current != observed or source._RefreshPending()
                    or _Revision(source._Stat()) != source._revision or catalogue is not source._catalogue
                    or (current and modified_ns is not None and current[2] > modified_ns)):
                raise RuntimeError("Instrument cache has changed. Please reload before saving")

            payload = json.dumps(_Catalogue(catalogue), indent=4, allow_nan=False)
            self._Write(payload, modified_ns)
            self._revision, self._catalogue = _Revision(self._Stat()), catalogue

            return payload
