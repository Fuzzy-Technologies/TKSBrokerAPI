"""Order validation, fill protection and read-only fee reconciliation for 2.x.

One batch belongs to one account and environment. The caller binds an order
sender and supplies current instrument terms from that session. No live adapter
is enabled here. Without a shared buying-power gate, fills pause the batch.
Automatic liquidation and automatic recovery writes are excluded.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from fractions import Fraction
from math import ceil, isfinite
from threading import Lock
from time import monotonic, sleep

from tksbrokerapi.buying_power import BuyingPowerGate, OrderFunding, _ClassifyExecutions, _FillBreakdown


@dataclass(frozen=True, slots=True)
class InstrumentTerms:
    """Execution terms from an unambiguous lookup in the current session."""

    instrument_id: str
    lot_size: int
    tick: Decimal
    valid_until: datetime
    tradable: bool


@dataclass(frozen=True, slots=True)
class OrderIntent:
    """Immutable instruction in positive signed 64-bit lots and native quotation units."""

    request_id: str
    instrument_id: str
    lot_size: int
    lots: int
    side: str
    kind: str
    limit: Decimal | None = None
    trigger: Decimal | None = None
    expires_at: datetime | None = None


def _Future(value: datetime, now: datetime) -> bool:
    """Require a timezone-aware instant strictly after validation."""

    return isinstance(value, datetime) and value.utcoffset() is not None and value.astimezone(UTC) > now.astimezone(UTC)


def _PositiveDecimal(value: object) -> bool:
    """Keep non-finite prices and binary floating point out of the tick check."""

    return isinstance(value, Decimal) and value.is_finite() and value > 0


def ValidateOrder(order: OrderIntent, terms: InstrumentTerms, now: datetime) -> None:
    """Reject invalid inputs against the selected instrument before any submission."""

    if not isinstance(order, OrderIntent):
        raise TypeError("execution requires an explicit order intent")

    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("execution requires an aware clock")

    if not isinstance(terms, InstrumentTerms) or terms.tradable is not True or not _Future(terms.valid_until, now):
        raise ValueError("missing, stale or non-tradable instrument")

    for key in (order.request_id, order.instrument_id):
        if not isinstance(key, str) or not key or key.strip() != key:
            raise ValueError("request and instrument IDs must be explicit")

    if terms.instrument_id != order.instrument_id or terms.lot_size != order.lot_size:
        raise ValueError("instrument or lot size changed since sizing")

    if any(type(value) is not int or value <= 0 for value in (order.lots, order.lot_size, terms.lot_size)):
        raise ValueError("lots and lot size must be positive integers")

    if order.lots > 2**63 - 1:
        raise ValueError("lots exceed the signed 64-bit order quantity range")

    if order.side not in ("buy", "sell") or order.kind not in ("market", "limit", "stop", "stop_limit"):
        raise ValueError("invalid order side or kind")

    if (order.limit is not None) != (order.kind in ("limit", "stop_limit")):
        raise ValueError("limit price does not match order kind")

    if (order.trigger is not None) != (order.kind in ("stop", "stop_limit")):
        raise ValueError("trigger price does not match order kind")

    if order.expires_at is not None and (order.kind == "market" or not _Future(order.expires_at, now)):
        raise ValueError("invalid order expiration")

    if not _PositiveDecimal(terms.tick):
        raise ValueError("instrument tick must be a positive Decimal")

    for price in (order.limit, order.trigger):
        if price is None:
            continue

        if not _PositiveDecimal(price):
            raise ValueError("price must be a positive Decimal")

        # Bound compact scientific-notation inputs before materializing large integers.
        if max(abs(price.adjusted()), abs(terms.tick.adjusted())) > 1000:
            raise ValueError("price and tick scales are incompatible")

        if (Fraction(price) / Fraction(terms.tick)).denominator != 1:
            raise ValueError("price is off the instrument tick grid")


class FillStatus(StrEnum):
    """The confirmed execution of the primary order, independent of fees."""

    UNKNOWN = "unknown"
    REJECTED = "rejected"
    WORKING = "working"
    PARTIAL = "partial"
    FILLED = "filled"


class ProtectionStatus(StrEnum):
    """Whether an opposite protective stop is confirmed for the filled quantity."""

    NOT_REQUESTED = "not_requested"
    NOT_SENT = "not_sent"
    UNKNOWN = "unknown"
    REJECTED = "rejected"
    ACCEPTED = "accepted"


class FillProtectionPolicy(StrEnum):
    """Whether aggregate-only evidence allows one protective order before pausing."""

    PROTECT_THEN_PAUSE = "protect_then_pause"
    STRICT_HALT = "strict_halt"


_FillProtectionPolicyType = FillProtectionPolicy


def _FillProtectionPolicy(value: FillProtectionPolicy | str) -> FillProtectionPolicy:
    """Reject unsupported policy values before any account or instrument reads."""

    if type(value) not in (str, FillProtectionPolicy):
        raise ValueError("Invalid fill protection policy")

    return FillProtectionPolicy(value)


class FeeStatus(StrEnum):
    """A first observation is provisional until the connector confirms posting."""

    PENDING = "pending"
    UNRESOLVED = "unresolved"
    CONFIRMED = "confirmed"


@dataclass(frozen=True, slots=True)
class Receipt:
    """Adapter acknowledgement. Commission amounts are positive costs in fee_currency.

    Strict sessions require the fill's account and each (execution ID, filled
    lots) pair to reconcile it. Use None for unavailable execution detail. A
    supplied empty tuple cannot confirm any positive fill. The adapter scopes
    the IDs to the session. Revision orders fee observations only.
    """

    request_id: str
    instrument_id: str
    accepted: bool
    order_id: str | None = None
    filled_lots: int = 0
    fee_currency: str | None = None
    estimate: Decimal | None = None
    reported_fee: Decimal | None = None
    revision: int = 0
    account: str | None = None
    executions: tuple[tuple[str, int], ...] | None = None
    side: str | None = None


@dataclass(frozen=True, slots=True)
class FeeObservation:
    """A versioned fee for one broker order. An empty currency marks unusable evidence."""

    order_id: str
    revision: int
    currency: str
    amount: Decimal | None
    posted: bool


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    """Keep both request identities, confirmed quantities and outstanding uncertainty.

    A late observation sets fee_revision_floor for the next timely read. It
    provides no usable fee amount or posting evidence.
    """

    order: OrderIntent
    entry: Receipt | None
    fill: FillStatus
    protection: ProtectionStatus
    stop: OrderIntent | None
    stop_receipt: Receipt | None
    fee_status: FeeStatus = FeeStatus.PENDING
    fee: FeeObservation | None = None
    fee_revision_floor: int | None = None

    @property
    def FilledLots(self) -> int:
        """Count only confirmed fills. An unknown entry keeps all requested lots unresolved."""

        return self.entry.filled_lots if self.entry is not None else 0

    @property
    def UnresolvedLots(self) -> int:
        """Separate the unconfirmed order balance from actual exposure."""

        return 0 if self.fill is FillStatus.REJECTED else self.order.lots - self.FilledLots

    @property
    def ProtectedLots(self) -> int:
        """Count coverage only after a matching stop acknowledgement."""

        return self.FilledLots if self.protection is ProtectionStatus.ACCEPTED else 0

    @property
    def ExposedLots(self) -> int:
        """Return confirmed fills without confirmed protection."""

        return self.FilledLots - self.ProtectedLots


class ExecutionBatch:
    """Guard a single account against accidental continuation after a fill or a lost reply."""

    def __init__(
        self, submit: Callable[[OrderIntent], Receipt], now: Callable[[], datetime], *, gate: BuyingPowerGate | None = None,
        fill_protection_policy: _FillProtectionPolicyType | str = FillProtectionPolicy.PROTECT_THEN_PAUSE,
    ) -> None:
        """Bind the sender, clock and policy before consulting the optional account barrier."""

        self._fill_protection_policy = _FillProtectionPolicy(fill_protection_policy)
        self._gate = gate
        self._submit = submit
        self._now = now
        self._lock = Lock()
        self._paused = False
        self._requests: set[str] = set()

    @property
    def FillProtectionPolicy(self) -> _FillProtectionPolicyType:
        """Return this batch's policy for a fill without individual execution detail."""

        return self._fill_protection_policy

    @property
    def Paused(self) -> bool:
        """Report unresolved execution or protection and retire expired buying power without I/O."""

        return self._paused or (self._gate is not None and not self._gate.CheckReadiness(self._now))

    def _SubmitOnce(self, order: OrderIntent) -> Receipt | None:
        """Treat a lost or inconsistent acknowledgement as unresolved, without retrying."""

        try:
            receipt = self._submit(order)

        except (InvalidOperation, LookupError, OSError, OverflowError, RuntimeError, TypeError, ValueError):
            # A decoder can reject the reply after dispatch. Keep any earlier fill visible.
            return None

        if (
            not isinstance(receipt, Receipt)
            or receipt.request_id != order.request_id
            or receipt.instrument_id != order.instrument_id
            or (receipt.side is not None and receipt.side != order.side)
            or (
                receipt.account is not None and (
                    type(receipt.account) is not str or not receipt.account or receipt.account.strip() != receipt.account
                    or (self._gate is not None and receipt.account != self._gate.Account)
                )
            )
            or type(receipt.accepted) is not bool
            or type(receipt.filled_lots) is not int
            or not 0 <= receipt.filled_lots <= order.lots
            or (
                not receipt.filled_lots and receipt.executions is not None
                and (type(receipt.executions) is not tuple or receipt.executions)
            )
            or (not receipt.accepted and receipt.filled_lots)
            or (
                receipt.filled_lots and self._gate is not None and self._gate.RequiresFunding
                and receipt.account is None
            )
            or (
                receipt.accepted and (
                    not isinstance(receipt.order_id, str) or not receipt.order_id
                    or receipt.order_id.strip() != receipt.order_id
                )
            )
        ):
            return None

        return receipt

    def Execute(
        self, order: OrderIntent, terms: InstrumentTerms, *, protection: OrderIntent | None = None,
        funding: OrderFunding | None = None,
    ) -> ExecutionResult:
        """Validate both legs, check any required purchase funding and protect only the confirmed fill.

        A gate with require_funding=True requires a fresh OrderFunding bound
        to the same order object for every primary buy. A failed check sends
        nothing and leaves the request ID available for a later valid attempt.
        Strict sessions reject a sale with a protective buy before entering.
        Its post-fill quantity and funding revision are unknown at entry.
        """

        now = self._now()
        ValidateOrder(order, terms, now)

        if funding is not None and (self._gate is None or not self._gate.RequiresFunding or order.side != "buy"):
            raise ValueError("order funding requires a purchase and a strict gate")

        keys = {order.request_id}

        if protection is not None:
            ValidateOrder(protection, terms, now)

            if (
                protection.kind not in ("stop", "stop_limit")
                or protection.request_id == order.request_id
                or protection.side == order.side
                or protection.lots != order.lots
            ):
                raise ValueError("invalid protective stop for this order")

            if protection.side == "buy" and self._gate is not None and self._gate.RequiresFunding:
                raise ValueError("a protective buy requires independent post-fill funding")

            keys.add(protection.request_id)

        with self._lock:
            if self._paused or keys & self._requests:
                raise RuntimeError("batch paused or request already submitted")

            # Block re-entry before dispatch. A callback failure must never re-enable writes.
            self._paused = True

        if self._gate is None:
            self._requests.update(keys)
            result, _ = self._Dispatch(order, terms, protection)

            return result

        claimed = False
        protection_accepted = False
        halt = False

        try:
            self._gate.Begin(order.side, keys)
            claimed = True

            # Recheck both legs after waiting for positions and before any mutation.
            now = self._now()
            ValidateOrder(order, terms, now)

            if protection is not None:
                ValidateOrder(protection, terms, now)

            self._gate.CommitOrder(order.side, keys, order=order, funding=funding, now=now)
            halt = True
            self._requests.update(keys)
            result, unreconciled = self._Dispatch(order, terms, protection)
            protection_accepted = result.protection is ProtectionStatus.ACCEPTED
            halt = (
                unreconciled or result.fill in (FillStatus.UNKNOWN, FillStatus.WORKING)
                or result.protection in (ProtectionStatus.UNKNOWN, ProtectionStatus.REJECTED)
                or bool(result.FilledLots and result.protection is ProtectionStatus.NOT_SENT)
            )

            return result

        finally:
            if claimed:
                self._gate.Finish(halt=halt, protection_accepted=protection_accepted)

            with self._lock:
                self._paused = halt

    def _RecordFill(self, receipt: Receipt) -> _FillBreakdown:
        """Invalidate buying power and classify detail before permitting containment."""

        if self._gate is not None and self._gate.RequiresFunding:
            _, breakdown = self._gate._RecordFill(
                account=receipt.account, executions=receipt.executions, filled_lots=receipt.filled_lots,
                order_id=receipt.order_id, fee_currency=receipt.fee_currency,
            )

            return breakdown

        if self._gate is not None:
            self._gate.Invalidate()

            return self._gate._ObserveFillBreakdown(receipt.executions, receipt.filled_lots, receipt.order_id)

        breakdown, _ = _ClassifyExecutions(
            receipt.executions, receipt.filled_lots, order_id=receipt.order_id, request_ids=self._requests,
        )

        return breakdown

    def _Dispatch(
        self, order: OrderIntent, terms: InstrumentTerms, protection: OrderIntent | None,
    ) -> tuple[ExecutionResult, bool]:
        """Submit the primary leg once and invalidate buying power before protecting it."""

        entry = self._SubmitOnce(order)
        unreconciled = False
        stop_receipt = None
        status = ProtectionStatus.NOT_SENT if protection is not None else ProtectionStatus.NOT_REQUESTED

        if entry is None:
            fill = FillStatus.UNKNOWN

        elif not entry.accepted:
            fill = FillStatus.REJECTED

            if self._gate is None:
                with self._lock:
                    self._paused = False

        elif not entry.filled_lots:
            fill = FillStatus.WORKING

        else:
            fill = FillStatus.FILLED if entry.filled_lots == order.lots else FillStatus.PARTIAL

            breakdown = self._RecordFill(entry)
            unreconciled = breakdown is not _FillBreakdown.COMPLETE
            may_protect = breakdown is _FillBreakdown.COMPLETE or (
                breakdown is _FillBreakdown.MISSING
                and self._fill_protection_policy is FillProtectionPolicy.PROTECT_THEN_PAUSE
            )

            if protection is not None and may_protect:
                protection = replace(protection, lots=entry.filled_lots)

                try:
                    ValidateOrder(protection, terms, self._now())

                except ValueError:
                    return ExecutionResult(order, entry, fill, status, protection, None), unreconciled

                stop_receipt = self._SubmitOnce(protection)

                if stop_receipt is not None and (
                    stop_receipt.order_id == entry.order_id
                    or (entry.account is not None and stop_receipt.account not in (None, entry.account))
                ):
                    stop_receipt = None

                if stop_receipt is not None and stop_receipt.filled_lots:
                    self._RecordFill(stop_receipt)

                if stop_receipt is None or stop_receipt.filled_lots:
                    status = ProtectionStatus.UNKNOWN

                else:
                    status = ProtectionStatus.ACCEPTED if stop_receipt.accepted else ProtectionStatus.REJECTED

        return ExecutionResult(order, entry, fill, status, protection, stop_receipt), unreconciled


def ReconcileFee(
    result: ExecutionResult,
    read: Callable[[str, float], FeeObservation | None],
    *,
    timeout: float,
    interval: float,
    clock: Callable[[], float] = monotonic,
    wait: Callable[[float], None] = sleep,
) -> ExecutionResult:
    """Poll a read-only source with a monotonic budget and preserve the original fill.

    The reader is scoped to the same account and must honor the remaining timeout
    passed to it. Only explicit posting evidence can confirm a charge, including
    zero. A reader can signal inconsistent evidence with ValueError. As with
    a failed request, a later call can resume after the last accepted observation.
    """

    if not isfinite(timeout) or timeout < 0 or not isfinite(interval) or interval <= 0:
        raise ValueError("use a finite nonnegative timeout and a positive finite interval")

    entry = result.entry

    if not result.FilledLots or entry is None or not entry.order_id or result.fee_status is FeeStatus.CONFIRMED:
        return result

    started = clock()
    latest = result.fee
    revision = latest.revision if latest is not None else entry.revision
    floor = result.fee_revision_floor

    if type(revision) is not int or revision < 0 or (floor is not None and (type(floor) is not int or floor < 0)):
        return replace(result, fee_status=FeeStatus.UNRESOLVED)

    # Accumulating 0.1-second waits can leave a spurious fraction of a polling slot.
    # Limit reads independently of elapsed time using the configured decimal durations.
    max_reads = ceil(Fraction(str(timeout)) / Fraction(str(interval)))

    for _ in range(max_reads):
        remaining = timeout - (clock() - started)

        if remaining <= 0:
            break

        try:
            observation = read(entry.order_id, remaining)

        except (InvalidOperation, OSError, OverflowError, RuntimeError, ValueError):
            break

        remaining = timeout - (clock() - started)

        if (
            isinstance(observation, FeeObservation)
            and observation.order_id == entry.order_id
            and type(observation.revision) is int
            and observation.revision > revision
            and (floor is None or observation.revision >= floor)
        ):
            if remaining <= 0:
                # Discard both the late payload and older fees. This exact revision
                # can still be established by a fresh read within a later budget.
                return replace(
                    result, fee_status=FeeStatus.UNRESOLVED, fee=None, fee_revision_floor=observation.revision,
                )

            # Revision belongs to the order. A newer currency conflict also retires stale charges.
            revision = observation.revision
            floor = None
            currency = observation.currency
            known_currency = (
                isinstance(currency, str) and len(currency) == 3 and currency.isascii()
                and currency.isalpha() and currency.isupper()
            )
            amount = observation.amount
            valid = (
                known_currency and (entry.fee_currency is None or currency == entry.fee_currency)
                and isinstance(amount, Decimal) and amount.is_finite() and amount >= 0
                and type(observation.posted) is bool
            )
            latest = observation if valid else replace(
                observation, currency=currency if known_currency else "", amount=None, posted=False,
            )

            if valid and observation.posted is True:
                return replace(result, fee_status=FeeStatus.CONFIRMED, fee=observation, fee_revision_floor=None)

        if remaining <= 0:
            break

        before_wait = clock()
        remaining = timeout - (before_wait - started)

        if remaining <= 0:
            break

        wait(min(interval, remaining))

        if clock() <= before_wait:
            break

    return replace(result, fee_status=FeeStatus.UNRESOLVED, fee=latest, fee_revision_floor=floor)
