"""Coordinate one atomic, UTC-day instrument catalogue per cache path.

Use one writable local path per provider and environment. Each worker owns a
client and shares only the JSON file and its persistent sibling lock. An empty
lock file denotes a committed revision. Nonempty means the previous refresh
has not completed. Never remove this file while clients can be active.

An explicit refresh rechecks intraday changes. Readers reuse a complete
catalogue until its UTC date changes or another worker replaces it. A failed
refresh suppresses new attempts for five seconds and blocks stale sizing.
"""

from __future__ import annotations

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

from tksbrokerapi.instrument_identity import BuildCatalogue, InstrumentCatalogue
from tksbrokerapi.TKSEnums import TKS_INSTRUMENTS
from tksbrokerapi.transport_errors import (
    _ParseFiniteFloat,
    _RejectNonJSONNumber,
    _UniqueFields,
)

if os.name == "nt":
    import msvcrt

else:
    import fcntl


LOCK_TIMEOUT = 30
LOCK_POLL_INTERVAL = 0.05
REFRESH_COOLDOWN = 5
CACHE_SCHEMA_VERSION = 2


def _Catalogue(data: dict) -> InstrumentCatalogue:
    """Accept complete snapshots with canonical keys, including reported zero lots."""

    if not isinstance(data, dict) or data.keys() != set(TKS_INSTRUMENTS):
        raise ValueError("Incomplete instrument catalogue sections")

    listing = []

    for group in TKS_INSTRUMENTS:
        entries = data[group]

        if not isinstance(entries, dict):
            raise TypeError("Invalid instrument catalogue section")

        for instrument in entries.values():
            if not isinstance(instrument, dict):
                raise TypeError("Invalid instrument catalogue row")

            lot = instrument.get("lot")
            step = instrument.get("step", 0)

            if type(lot) is not int or lot < 0 or type(step) not in (int, float) or not isfinite(step) or step < 0:
                raise ValueError("Invalid instrument sizing data")

        listing.append((group, list(entries.values())))

    if not any(data.values()):
        raise ValueError("Instrument catalogue is empty")

    if isinstance(data, InstrumentCatalogue):
        data.CheckIdentities()
        return data

    catalogue = BuildCatalogue(listing)

    if catalogue != data:
        raise ValueError("Invalid instrument catalogue keys")

    return catalogue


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

    def __init__(self, path: str, *, scope: str = "") -> None:
        """Bind snapshots to one provider environment and resolve path aliases."""

        if not isinstance(scope, str):
            raise TypeError("Instrument cache scope must be a string")

        self.path = Path(path).resolve()
        self.scope = scope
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

    def _Read(self) -> InstrumentCatalogue | None:
        """Read a complete snapshot for this scope, or require a fresh listing."""

        try:
            with self.path.open(encoding="utf-8") as source:
                payload = json.load(source, object_pairs_hook=_UniqueFields,
                                    parse_constant=_RejectNonJSONNumber, parse_float=_ParseFiniteFloat)

            if (not isinstance(payload, dict) or payload.keys() != {"schema_version", "scope", "catalogue"}
                    or type(payload["schema_version"]) is not int or payload["schema_version"] != CACHE_SCHEMA_VERSION
                    or payload["scope"] != self.scope):
                return None

            return _Catalogue(payload["catalogue"])

        except (FileNotFoundError, ValueError, TypeError, RecursionError, OverflowError):
            return None

    def _Encode(self, catalogue: InstrumentCatalogue) -> str:
        """Encode a validated catalogue in the versioned snapshot format."""

        return json.dumps({"schema_version": CACHE_SCHEMA_VERSION, "scope": self.scope, "catalogue": catalogue},
                          indent=4, allow_nan=False)

    def Serialize(self, catalogue: dict) -> str:
        """Return a validated snapshot for this scope in the disk format."""

        return self._Encode(_Catalogue(catalogue))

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

    def Load(self, fetch: Callable[[], dict], force: bool = False) -> InstrumentCatalogue:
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
                self._Write(self._Encode(catalogue))

            except Exception:
                os.utime(self._lock_path, None)

                raise

            lock.truncate(0)
            self._revision, self._catalogue = _Revision(self._Stat()), catalogue

            return catalogue

    def Save(self, catalogue: dict, source: InstrumentCache) -> str:
        """Write the current catalogue without refreshing its broker timestamp."""

        observed = _Revision(self._Stat())

        with self._Lock():
            current = _Revision(self._Stat())
            modified_ns = source._revision[2] if source._revision else None

            if (self.scope != source.scope or self._RefreshPending() or current != observed or source._RefreshPending()
                    or _Revision(source._Stat()) != source._revision or catalogue is not source._catalogue
                    or (current and modified_ns is not None and current[2] > modified_ns)):
                raise RuntimeError("Instrument cache has changed. Please reload before saving")

            payload = self.Serialize(catalogue)
            self._Write(payload, modified_ns)
            self._revision, self._catalogue = _Revision(self._Stat()), catalogue

            return payload
