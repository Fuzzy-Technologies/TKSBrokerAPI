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
from datetime import UTC, datetime, timezone
from decimal import Decimal
from enum import Enum, auto
from math import isfinite
from threading import Event, Lock
from time import monotonic, sleep
from zoneinfo import ZoneInfo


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
    currency: str | None = None
    valid_until: datetime | None = None
    verified_ids: frozenset[str] | None = None  # Settled fills with individually confirmed fees.


@dataclass(frozen=True, slots=True)
class OrderFunding:
    """Trusted, read-only requirements for one immutable purchase instruction.

    Bind the original order by identity. The session must supply a conservative
    total cash debit including fees, taxes and accrued interest as applicable,
    plus separate incremental collateral for futures. Use major currency units.
    An indicative price or unbounded market estimate is insufficient. The
    gate trusts this conversion. Native quotes may be in points or percent,
    so it cannot infer a cash debit by multiplying the limit by the lot size.
    """

    order: object
    account: str
    revision: int
    currency: str
    cash: Decimal
    valid_until: datetime
    collateral: Decimal | None = None


class RateLimited(RuntimeError):
    """The positions reader encountered HTTP 429 with a minimum retry delay."""

    def __init__(self, retry_after: float) -> None:
        """Preserve the minimum delay without storing raw provider data."""

        super().__init__("positions read rate limited")
        self.retry_after = retry_after


def _Amount(value: object) -> bool:
    """Require a known, exact and nonnegative amount. Zero is valid evidence."""

    return type(value) is Decimal and value.is_finite() and value >= 0


def _Currency(value: object) -> bool:
    """Accept only normalized three-letter currency codes for a strict session."""

    return type(value) is str and len(value) == 3 and value.isascii() and value.isalpha() and value.isupper()


def _PositionsSnapshot(value: object) -> Positions | None:
    """Detach one exact evidence value and reject caller-controlled scalar subclasses."""

    if type(value) is not Positions:
        return None

    account = value.account
    generation = value.generation
    available = value.available
    blocked = value.blocked
    collateral = value.collateral
    reconciled = value.reconciled
    revision = value.revision
    currency = value.currency
    valid_until = value.valid_until
    verified_ids = value.verified_ids

    if (
        type(account) is not str
        or type(generation) is not int
        or (available is not None and type(available) is not Decimal)
        or (blocked is not None and type(blocked) is not Decimal)
        or (collateral is not None and type(collateral) is not Decimal)
        or type(reconciled) is not bool
        or (revision is not None and type(revision) is not int)
        or (currency is not None and type(currency) is not str)
        or (
            verified_ids is not None
            and (
                type(verified_ids) is not frozenset
                or any(type(identity) is not str for identity in verified_ids)
            )
        )
    ):
        return None

    if valid_until is not None:
        if (
            type(valid_until) is not datetime
            or type(valid_until.tzinfo) not in (timezone, ZoneInfo)
            or valid_until.utcoffset() is None
        ):
            return None

        try:
            valid_until = valid_until.astimezone(UTC)

        except (OSError, OverflowError, TypeError, ValueError):
            return None

    return Positions(
        account,
        generation,
        available,
        blocked,
        collateral,
        reconciled,
        revision,
        currency,
        valid_until,
        None if verified_ids is None else frozenset(verified_ids),
    )


def _Current(expiry: datetime | None, now: datetime | None) -> bool:
    """Use absolute instants, including across daylight-saving transitions."""

    return (
        isinstance(now, datetime) and now.utcoffset() is not None
        and isinstance(expiry, datetime) and expiry.utcoffset() is not None
        and now.astimezone(UTC) < expiry.astimezone(UTC)
    )


def _ExecutionIds(executions: object, filled_lots: int) -> set[str] | None:
    """Check individual execution identities and quantities against the aggregate fill."""

    if type(executions) is not tuple or not executions or type(filled_lots) is not int:
        return None

    identities: set[str] = set()
    total = 0

    for row in executions:
        if type(row) is not tuple or len(row) != 2:
            return None

        identity, lots = row

        if (
            type(identity) is not str or not identity or identity.strip() != identity or identity in identities
            or type(lots) is not int or lots <= 0
        ):
            return None

        total += lots
        identities.add(identity)

    return identities if total == filled_lots else None


class _FillBreakdown(Enum):
    """Evidence for the individual matches behind a confirmed aggregate fill."""

    MISSING = auto()
    INVALID = auto()
    COMPLETE = auto()


def _ClassifyExecutions(
    executions: object, filled_lots: int, *, order_id: str | None, request_ids: set[str],
) -> tuple[_FillBreakdown, set[str]]:
    """Separate absent matches from malformed rows and conflicting identities."""

    if order_id is not None and type(order_id) is not str:
        return _FillBreakdown.INVALID, set()

    if executions is None:
        return _FillBreakdown.MISSING, set()

    ids = _ExecutionIds(executions, filled_lots)

    if ids is None or order_id in ids or not ids.isdisjoint(request_ids):
        return _FillBreakdown.INVALID, set()

    return _FillBreakdown.COMPLETE, ids


class BuyingPowerGate:
    """Share one account's invalidation, bounded reads and exclusive dispatch decision."""

    def __init__(
        self, account: str, read: Callable[[str, int, float], Positions], *,
        futures: bool = False, timeout: float = 3, interval: float = 0.25, attempts: int = 4,
        clock: Callable[[], float] = monotonic, wait: Callable[[float], None] = sleep,
        require_funding: bool = False,
    ) -> None:
        """Bind a scoped reader. Require funding for every buy, including the first, in strict sessions.

        The default preserves the fill barrier for existing adapters. It does
        not check affordability. Use require_funding=True with a reader that
        certifies currency and expiry from independent settlement evidence.
        """

        if type(account) is not str or not account.strip() or account.strip() != account:
            raise ValueError("account scope must be explicit")

        if type(futures) is not bool or type(require_funding) is not bool or type(attempts) is not int or attempts < 1:
            raise ValueError("invalid collateral requirement or read budget")

        for value in (timeout, interval):
            if type(value) not in (int, float) or not isfinite(value) or value <= 0:
                raise ValueError("read timing must be positive and finite")

        self._account = account
        self._read = read
        self._futures = futures
        self._require_funding = require_funding
        self._positions: Positions | None = None
        self._currency: str | None = None
        self._timeout = timeout
        self._interval = interval
        self._attempts = attempts
        self._clock = clock
        self._wait = wait
        self._lock = Lock()
        self._generation = 0
        self._revision = 0  # Fills and accepted stops can both change reservations.
        self._covered = -1 if require_funding else 0
        self._reading: Event | None = None
        self._retry_at = 0.0
        self._writing = False
        self._dispatch_time: datetime | None = None
        self._halted = False
        self._unreconciled_fill = False
        self._requests: set[str] = set()
        self._executions: set[str] = set()

    @property
    def Account(self) -> str:
        """Return the account scope bound to this provider session."""

        return self._account

    @property
    def Generation(self) -> int:
        """Return the latest local fill watermark."""

        with self._lock:
            return self._generation

    @property
    def RequiresFunding(self) -> bool:
        """Return the immutable purchase policy shared by all batches in this session."""

        return self._require_funding

    @property
    def Current(self) -> bool:
        """Report revision coverage. Purchase requirements are checked separately at dispatch."""

        with self._lock:
            return self._covered == self._revision

    @property
    def Halted(self) -> bool:
        """Keep uncertain execution and protection failures separate from freshness."""

        with self._lock:
            return self._halted or self._writing

    def CheckReadiness(self, now: Callable[[], datetime]) -> bool:
        """Retire expired account coverage without polling or authorizing a purchase.

        Check the batch clock only when the cached observation has a deadline.
        A new fill, reservation or dispatch during that check takes precedence.
        """

        with self._lock:
            if self._halted or self._writing or self._covered != self._revision:
                return False

            row = self._positions

            if row is None or row.valid_until is None:
                return True

        # Neither the injected clock nor timezone callbacks may run under the account lock.
        try:
            current = _Current(row.valid_until, now())

        except (OSError, OverflowError, RuntimeError, TypeError, ValueError):
            current = False

        with self._lock:
            if row is not self._positions or self._covered != self._revision:
                return False

            if not current:
                self._covered = -1

            return current and not self._halted and not self._writing

    def Invalidate(
        self, *, account: str | None = None, executions: tuple[tuple[str, int], ...] | None = None,
        filled_lots: int = 1, order_id: str | None = None, fee_currency: str | None = None,
    ) -> int:
        """Record one fill notification, including all matches under a single receipt.

        In strict mode supply the scoped account and unique (execution ID, lots)
        pairs. Advance both counters once per match, under the same lock. An
        accepted stop separately advances only the reservation revision.
        Strict reconciliation covers one currency. An explicit charge in a
        different currency cannot be folded into this account balance.
        Missing or conflicting identities preserve the fill but halt writes.
        Never replay an order to recover its IDs. Reconcile the original order
        and outstanding stops externally before starting a new settled session.
        Late fee evidence alone can be retried through Refresh in this session.
        """

        generation, _ = self._RecordFill(
            account=account, executions=executions, filled_lots=filled_lots, order_id=order_id, fee_currency=fee_currency,
        )

        return generation

    def _RecordFill(
        self, *, account: str | None, executions: object, filled_lots: int, order_id: str | None, fee_currency: str | None,
    ) -> tuple[int, _FillBreakdown]:
        """Invalidate balances and classify scoped evidence under the same account lock."""

        with self._lock:
            breakdown = _FillBreakdown.MISSING
            count = 1

            if self._require_funding:
                if account == self._account:
                    breakdown, observed = self._TrackFillBreakdown(executions, filled_lots, order_id)
                    count = max(1, observed)

                else:
                    breakdown = _FillBreakdown.INVALID

                if breakdown is not _FillBreakdown.COMPLETE:
                    self._halted = True
                    self._unreconciled_fill = True

                if fee_currency is not None:
                    if not _Currency(fee_currency) or self._currency not in (None, fee_currency):
                        self._halted = True
                        self._unreconciled_fill = True
                        breakdown = _FillBreakdown.INVALID

                    else:
                        self._currency = fee_currency

            self._generation += count
            self._revision += count

            return self._generation, breakdown

    def _TrackFillBreakdown(
        self, executions: object, filled_lots: int, order_id: str | None,
    ) -> tuple[_FillBreakdown, int]:
        """Track execution IDs across the account's orders while the caller holds the lock."""

        breakdown, ids = _ClassifyExecutions(executions, filled_lots, order_id=order_id, request_ids=self._requests)

        if not ids.isdisjoint(self._executions):
            return _FillBreakdown.INVALID, 0

        self._executions.update(ids)

        return breakdown, len(ids)

    def _ObserveFillBreakdown(self, executions: object, filled_lots: int, order_id: str | None) -> _FillBreakdown:
        """Validate detail on a shared gate after a legacy adapter's fill notification."""

        with self._lock:
            breakdown, _ = self._TrackFillBreakdown(executions, filled_lots, order_id)

            if breakdown is not _FillBreakdown.COMPLETE:
                self._unreconciled_fill = True
                self._covered = -1

            return breakdown

    def _Matches(self, row: Positions, generation: int) -> bool:
        """Reject foreign, stale, future, incomplete and provisional snapshots."""

        return (
            not self._unreconciled_fill and isinstance(row, Positions) and row.account == self._account
            and type(row.generation) is int and row.generation == generation
            # The fill count alone cannot distinguish reservations before and after a stop.
            and (
                (row.revision is None and generation == self._revision)
                or (type(row.revision) is int and row.revision == self._revision)
            )
            and (
                not self._require_funding or (
                    type(row.verified_ids) is frozenset and len(row.verified_ids) == generation
                    and row.verified_ids == self._executions
                    and row.revision is not None and isinstance(row.valid_until, datetime)
                    and _Currency(row.currency) and self._currency in (None, row.currency)
                )
            )
            and row.reconciled is True and _Amount(row.available) and _Amount(row.blocked)
            and (_Amount(row.collateral) or (row.collateral is None and not self._futures))
        )

    def _Poll(self, deadline: float) -> bool:
        """Share the next allowed read across refreshes after throttling or stale evidence."""

        for _ in range(self._attempts):
            now = self._clock()
            delay = max(0, self._retry_at - now)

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

                self._retry_at = self._clock() + max(delay, self._interval)
                continue

            except (OSError, RuntimeError, ValueError):
                return False

            # Do not retain an object owned by the injected reader.  Rebuild
            # its complete scalar boundary before any scope comparison so a
            # forged equality method cannot impersonate this account.
            snapshot = _PositionsSnapshot(row)
            observed_at = self._clock()

            if snapshot is not None and observed_at < deadline:
                with self._lock:
                    if revision == self._revision and self._Matches(snapshot, generation):
                        self._positions = snapshot
                        self._currency = snapshot.currency
                        self._covered = revision

                        return True

            # A second batch can take over immediately after the final failed attempt.
            self._retry_at = observed_at + self._interval

        return False

    def Refresh(self) -> bool:
        """Coalesce concurrent readers. An intervening fill invalidates an in-flight reply."""

        deadline = self._clock() + self._timeout

        with self._lock:
            if self._unreconciled_fill:
                return False

            if self._covered == self._revision:
                return True

            event = self._reading
            owner = event is None

            if event is None:
                self._reading = event = Event()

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

            if side == "buy" and self._require_funding:
                # A rejected purchase need not advance the fill revision. Its
                # snapshot must not automatically fund a different order.
                self._covered = -1

        if side == "buy" and not self.Refresh():
            raise RuntimeError("buying power unresolved")

        with self._lock:
            if self._writing or self._halted or keys & self._requests:
                raise RuntimeError("account paused or request already submitted")

            if side == "buy" and self._revision != self._covered:
                raise RuntimeError("buying power changed before submission")

            self._writing = True

    def _Affordable(
        self, row: Positions | None, order: object, funding: OrderFunding | None, now: datetime | None,
    ) -> bool:
        """Compare exact cash and collateral independently at the final dispatch boundary."""

        if (
            row is None or order is None or not isinstance(funding, OrderFunding) or funding.order is not order
            or funding.account != self._account or type(funding.revision) is not int
            or funding.revision != row.revision or funding.currency != row.currency
            or not _Current(funding.valid_until, now)
            or row.available is None or not _Amount(funding.cash) or funding.cash > row.available
        ):
            return False

        if self._futures:
            return (
                row.collateral is not None and funding.collateral is not None
                and _Amount(funding.collateral) and 0 < funding.collateral <= row.collateral
            )

        return funding.collateral is None and funding.cash > 0

    def CommitOrder(
        self, side: str, keys: set[str], *, order: object, funding: OrderFunding | None, now: datetime,
    ) -> None:
        """Preserve the two-argument Commit hook for existing fill-only account adapters."""

        if self._require_funding:
            self.Commit(side, keys, order=order, funding=funding, now=now)

            return

        if funding is not None:
            raise ValueError("order funding requires a purchase and a strict gate")

        # Begin owns the exclusive dispatch until Finish. Bind the clock only
        # for this call so old overrides can delegate even with expiring reads.
        self._dispatch_time = now

        try:
            self.Commit(side, keys)

        finally:
            self._dispatch_time = None

    def Commit(
        self, side: str, keys: set[str], *, order: object = None,
        funding: OrderFunding | None = None, now: datetime | None = None,
    ) -> None:
        """Commit the request IDs only after both legs have passed time-sensitive checks."""

        if now is None:
            now = self._dispatch_time

        strict = side == "buy" and self._require_funding
        row = self._positions
        # A timezone implementation can call user code. Validate outside the
        # lock, then require the exact same observation at the commit point.
        expired = (
            side == "buy" and row is not None and row.valid_until is not None
            and not _Current(row.valid_until, now)
        )
        affordable = strict and self._Affordable(row, order, funding, now)

        with self._lock:
            if not self._writing or self._halted or keys & self._requests:
                raise RuntimeError("account paused or request already submitted")

            if side == "buy" and self._revision != self._covered:
                raise RuntimeError("buying power changed during order validation")

            if side == "buy" and (expired or row is not self._positions):
                self._covered = -1

                raise RuntimeError("buying power expired or unresolved")

            if strict:
                if not affordable:
                    self._covered = -1

                    raise RuntimeError("order funding unresolved or insufficient")

            elif funding is not None:
                raise ValueError("order funding requires a purchase and a strict gate")

            self._requests.update(keys)

    def Finish(self, *, halt: bool, protection_accepted: bool = False) -> None:
        """Release one dispatch without clearing a prior execution or protection failure."""

        with self._lock:
            if protection_accepted:
                # Retire reads started before acknowledgement without counting another fill.
                self._revision += 1

            self._halted = self._halted or halt
            self._writing = False
