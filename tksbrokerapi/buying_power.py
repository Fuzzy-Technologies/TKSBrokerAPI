"""One buying-power barrier per provider, environment and account.

All batches for the same session share this object. The generation is a local
fill watermark, independent of order IDs and receipt revisions. The injected
reader reconciles GetPositions funds and blocked amounts with ALL fills through
that watermark and obtains futures collateral separately when required. An
echoed generation without reconciliation evidence cannot authorize a purchase.
The reader must check current reservations even for a repeated generation,
as accepting protection can change blocked amounts without another fill.
No portfolio rebuilding, polling thread or live adapter is installed here.
"""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from math import isfinite
from threading import Event, Lock
from time import monotonic, sleep


@dataclass(frozen=True, slots=True)
class Positions:
    """A normalized same-currency read with explicit coverage of the account fill history."""

    account: str
    generation: int
    available: Decimal | None
    blocked: Decimal | None
    collateral: Decimal | None = None
    reconciled: bool = False
    revision: int | None = None  # Required after the first accepted stop in this session.


class RateLimited(RuntimeError):
    """The positions reader encountered HTTP 429 with a minimum retry delay."""

    def __init__(self, retry_after: float) -> None:
        """Preserve the minimum delay without storing raw provider data."""

        super().__init__("positions read rate limited")
        self.retry_after = retry_after


def _Amount(value: object) -> bool:
    """Require a known, exact and nonnegative amount. Zero is valid evidence."""

    return isinstance(value, Decimal) and value.is_finite() and value >= 0


class BuyingPowerGate:
    """Share one account's invalidation, bounded reads and exclusive dispatch decision."""

    def __init__(
        self, account: str, read: Callable[[str, int, float], Positions], *,
        futures: bool = False, timeout: float = 3, interval: float = 0.25, attempts: int = 4,
        clock: Callable[[], float] = monotonic, wait: Callable[[float], None] = sleep,
    ) -> None:
        """Bind one scoped positions reader that observes the remaining timeout."""

        if not isinstance(account, str) or not account.strip() or account.strip() != account:
            raise ValueError("account scope must be explicit")

        if type(futures) is not bool or type(attempts) is not int or attempts < 1:
            raise ValueError("invalid collateral requirement or read budget")

        for value in (timeout, interval):
            if type(value) not in (int, float) or not isfinite(value) or value <= 0:
                raise ValueError("read timing must be positive and finite")

        self._account = account
        self._read = read
        self._futures = futures
        self._timeout = timeout
        self._interval = interval
        self._attempts = attempts
        self._clock = clock
        self._wait = wait
        self._lock = Lock()
        self._generation = 0
        self._revision = 0  # Fills and accepted stops can both change reservations.
        self._covered = 0
        self._reading: Event | None = None
        self._retry_at = 0.0
        self._writing = False
        self._halted = False
        self._requests: set[str] = set()

    @property
    def Generation(self) -> int:
        """Return the latest local fill watermark."""

        with self._lock:
            return self._generation

    @property
    def Current(self) -> bool:
        """Report freshness independently of any protection failure."""

        with self._lock:
            return self._covered == self._revision

    @property
    def Halted(self) -> bool:
        """Keep uncertain execution and protection failures separate from freshness."""

        with self._lock:
            return self._halted or self._writing

    def Invalidate(self) -> int:
        """Record one full or partial fill, including events from other instruments."""

        with self._lock:
            self._generation += 1
            self._revision += 1

            return self._generation

    def _Matches(self, row: Positions, generation: int) -> bool:
        """Reject foreign, stale, future, incomplete and provisional snapshots."""

        return (
            isinstance(row, Positions) and row.account == self._account
            and type(row.generation) is int and row.generation == generation
            # The fill count alone cannot distinguish reservations before and after a stop.
            and (
                (row.revision is None and generation == self._revision)
                or (type(row.revision) is int and row.revision == self._revision)
            )
            and row.reconciled is True and _Amount(row.available) and _Amount(row.blocked)
            and (_Amount(row.collateral) or (row.collateral is None and not self._futures))
        )

    def _Poll(self, deadline: float) -> bool:
        """Read only positions evidence and respect the shared rate-limit deadline."""

        for attempt in range(self._attempts):
            now = self._clock()
            delay = max(self._interval if attempt else 0, self._retry_at - now)

            if now + delay >= deadline:
                return False

            if delay > 0:
                self._wait(delay)

                if self._clock() <= now or self._clock() < self._retry_at:
                    return False

            remaining = deadline - self._clock()

            if remaining <= 0:
                return False

            with self._lock:
                generation = self._generation
                revision = self._revision

            try:
                row = self._read(self._account, generation, remaining)

            except RateLimited as error:
                delay = error.retry_after

                if type(delay) not in (float, int) or delay < 0:
                    return False

                if delay > 10 ** 20 or not isfinite(delay):
                    # An excessive server delay cannot authorize an early retry.
                    self._retry_at = float("inf")

                    return False

                self._retry_at = self._clock() + delay
                continue

            except (OSError, RuntimeError, ValueError):
                return False

            if self._clock() >= deadline:
                return False

            with self._lock:
                if revision == self._revision and self._Matches(row, generation):
                    self._covered = revision

                    return True

        return False

    def Refresh(self) -> bool:
        """Coalesce concurrent readers. An intervening fill invalidates an in-flight reply."""

        deadline = self._clock() + self._timeout

        with self._lock:
            if self._covered == self._revision:
                return True

            owner = self._reading is None

            if owner:
                self._reading = Event()

            event = self._reading

        if not owner:
            return event.wait(self._timeout) and self._clock() < deadline and self.Current

        try:
            return self._Poll(deadline)

        finally:
            with self._lock:
                self._reading = None
                event.set()

    def Begin(self, side: str, keys: set[str]) -> None:
        """Atomically claim an account dispatch after a final freshness check."""

        with self._lock:
            if self._writing or self._halted or keys & self._requests:
                raise RuntimeError("account paused or request already submitted")

        if side == "buy" and not self.Refresh():
            raise RuntimeError("buying power unresolved")

        with self._lock:
            if self._writing or self._halted or keys & self._requests:
                raise RuntimeError("account paused or request already submitted")

            if side == "buy" and self._revision != self._covered:
                raise RuntimeError("buying power changed before submission")

            self._writing = True

    def Commit(self, side: str, keys: set[str]) -> None:
        """Commit the request IDs only after both legs have passed time-sensitive checks."""

        with self._lock:
            if not self._writing or self._halted or keys & self._requests:
                raise RuntimeError("account paused or request already submitted")

            if side == "buy" and self._revision != self._covered:
                raise RuntimeError("buying power changed during order validation")

            self._requests.update(keys)

    def Finish(self, *, halt: bool, protection_accepted: bool = False) -> None:
        """Release one dispatch without clearing a prior execution or protection failure."""

        with self._lock:
            if protection_accepted:
                # Retire reads started before acknowledgement without counting another fill.
                self._revision += 1

            self._halted = self._halted or halt
            self._writing = False
