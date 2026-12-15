"""Read-only T-Invest cash reconciliation for a single BuyingPowerGate.

GetPositions alone cannot identify settled executions. A trusted session must
supply independent settlement IDs and a common observation revision covering
both fills and changes to reservations. Neither is a field inferred from a
matching balance. If either is unavailable, the gate must remain paused.
This module owns no credentials, network transport, retries or order sender.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from tksbrokerapi.buying_power import Positions, RateLimited
from tksbrokerapi.transport_errors import RateLimitHeaders, TransportError, TransportErrorKind

_SCALE = 1_000_000_000


@dataclass(frozen=True, slots=True)
class CashLedger:
    """Trusted account journal since the initial settled balance, in one currency.

    Each fill event contributes its unique execution ID and signed net change
    in billionths, including posted fees. Unknown amounts must remain absent.
    Start the revision at zero and advance once per fill or accepted stop,
    matching the gate's invalidations. Only a settled journal is admissible.
    For strict funding supply one confirmed fee cost in billionths per ID,
    including a confirmed zero. The net movements already include these fees.
    """

    account: str
    currency: str
    revision: int
    opening_nanos: int
    movements: tuple[tuple[str, int], ...]
    blocked_nanos: int
    fees: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class PositionsEvidence:
    """A GetPositions reply and independent settlement evidence for the same read.

    The session supplies the account, revision and execution IDs independently
    of the gate. A futures session additionally needs separate collateral proof.
    A raw broker response without settlement evidence cannot authorize a buy.
    """

    account: str
    revision: int
    settled_ids: tuple[str, ...]
    payload: Mapping[str, object]
    valid_until: datetime | None = None


@dataclass(frozen=True, slots=True)
class SettlementEvidence:
    """Independently posted net billionths per execution, including confirmed fees.

    The trusted session normalizes a separate settlement source. Never copy
    expected journal amounts or infer a posting from the GetPositions total.
    Fees are nonnegative costs per execution. If only a combined order fee
    is known, withhold evidence until each allocation can be verified.
    """

    account: str
    currency: str
    revision: int
    movements: tuple[tuple[str, int], ...]
    valid_until: datetime
    fees: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class CollateralEvidence:
    """Free collateral in billionths, excluding all cash available for charges.

    The source must deduct existing margin reservations and any overlap
    with the cash balance. If it cannot establish a disjoint allocation,
    it must withhold evidence to prevent double spending a shared pool.
    """

    account: str
    currency: str
    revision: int
    available_nanos: int
    valid_until: datetime


def _Movements(rows: object, generation: int) -> dict[str, int] | None:
    """Require one exact signed net posting per unique execution."""

    if type(rows) is not tuple or len(rows) != generation:
        return None

    result: dict[str, int] = {}

    for row in rows:
        if type(row) is not tuple or len(row) != 2:
            return None

        identity, change = row

        if (
            type(identity) is not str or not identity or identity.strip() != identity
            or identity in result or type(change) is not int
        ):
            return None

        result[identity] = change

    return result


def _Currency(value: object) -> str:
    """Normalize explicit three-letter wire currency codes."""

    if not isinstance(value, str) or not (len(value) == 3 and value.isascii() and value.isalpha()):
        raise ValueError("invalid positions currency")

    return value.upper()


def _MatchesScope(row: Mapping[str, object], account: str) -> bool:
    """Reject explicit errors and conflicting account aliases on consumed records."""

    return (
        row.get("accountId", account) == account and row.get("brokerAccountId", account) == account
        and "code" not in row and "error" not in row
    )


def _Balance(rows: object, currency: str, *, account: str, reserved: bool) -> int:
    """Sum explicit blocked rows but require an unambiguous cash balance."""

    if not isinstance(rows, list):
        raise ValueError("missing positions amounts")

    total = 0
    found = False

    for row in rows:
        if not isinstance(row, Mapping) or not _MatchesScope(row, account):
            raise ValueError("invalid money row")

        code = _Currency(row.get("currency"))
        units = row.get("units")
        nano = row.get("nano")

        if isinstance(units, str) and units.isascii():
            digits = units.removeprefix("-")

            if 1 <= len(digits) <= 19 and digits.isdigit():
                units = int(units)

        if type(units) is not int or not -(2**63) <= units < 2**63:
            raise ValueError("invalid money units")

        if type(nano) is not int or abs(nano) >= _SCALE or units * nano < 0:
            raise ValueError("invalid money billionths")

        amount = units * _SCALE + nano

        if reserved and amount < 0:
            raise ValueError("negative reservation")

        if code == currency:
            if found and not reserved:
                raise ValueError("ambiguous cash balance")

            found = True
            total += amount

    if not found and not reserved:
        raise ValueError("missing account currency")

    return total


class TInvestPositionsReader:
    """Reconcile a scoped journal with one observation per gate attempt.

    Bind a separate reader to each account, currency and session. The source
    must honor the remaining time without retrying. Pass through RateLimited
    or a typed HTTP 429 so the gate can share the delay across refreshes.
    For a gate with require_funding=True, bind a separate settlement source
    and, for futures, a collateral source. These callbacks read independent
    local snapshots without network I/O. Their revisions and expiry times
    come from the trusted session, never from synthetic GetPositions fields.
    Missing evidence cannot authorize a purchase through the strict gate.
    """

    def __init__(
        self, account: str, currency: str, journal: Callable[[], CashLedger],
        read: Callable[[str, float], PositionsEvidence], *,
        settlement: Callable[[], SettlementEvidence] | None = None,
        collateral: Callable[[], CollateralEvidence] | None = None,
    ) -> None:
        """Bind the identity and sources without performing I/O."""

        if not isinstance(account, str) or not account or account.strip() != account:
            raise ValueError("explicit account required")

        self._account = account
        self._currency = _Currency(currency)
        self._journal = journal
        self._read = read
        self._settlement = settlement
        self._collateral = collateral

        if collateral is not None and settlement is None:
            raise ValueError("collateral requires independent settlement evidence")

    def __call__(self, account: str, generation: int, remaining: float) -> Positions:
        """Expose exact available and blocked amounts only after complete reconciliation."""

        pending = Positions(self._account, generation, None, None)

        if account != self._account or type(generation) is not int or generation < 0:
            return pending

        if generation == 0 and self._settlement is None:
            return pending

        try:
            observed = self._read(account, remaining)

        except TransportError as error:
            if error.kind is not TransportErrorKind.RATE_LIMIT or error.status_code != 429:
                raise

            hints = error.rate_limit or RateLimitHeaders()
            reset = hints.reset_after if hints.remaining == 0 else None
            delay = float("inf") if hints.excessive_delay else max(hints.retry_after or 0, reset or 0)

            raise RateLimited(delay) from error

        ledger = self._journal()

        if not isinstance(observed, PositionsEvidence) or not isinstance(ledger, CashLedger):
            return pending

        payload = observed.payload

        if (
            observed.account != account or ledger.account != account or ledger.currency != self._currency
            or type(ledger.revision) is not int or type(observed.revision) is not int
            or observed.revision != ledger.revision
            or observed.revision < generation or type(ledger.opening_nanos) is not int
            or type(ledger.blocked_nanos) is not int or type(observed.settled_ids) is not tuple
            or not isinstance(payload, Mapping) or not _MatchesScope(payload, account)
            or payload.get("hasNext", False) is not False
            or any(payload.get(key, "") != "" for key in ("nextPageToken", "nextCursor"))
            or payload.get("limitsLoadingInProgress") is not False
        ):
            return pending

        movements = _Movements(ledger.movements, generation)

        if (
            movements is None or len(observed.settled_ids) != generation
            or any(type(identity) is not str for identity in observed.settled_ids)
            or set(observed.settled_ids) != movements.keys()
        ):
            return pending

        try:
            total = _Balance(payload.get("money"), self._currency, account=account, reserved=False)
            blocked = _Balance(payload.get("blocked"), self._currency, account=account, reserved=True)

        except ValueError:
            return pending

        if (
            total != ledger.opening_nanos + sum(movements.values())
            or blocked != ledger.blocked_nanos or total < blocked
        ):
            return pending

        expiry = None
        available_collateral = None
        deadlines = [observed.valid_until] if observed.valid_until is not None else []

        if self._settlement is not None:
            settled = self._settlement()
            fees = _Movements(ledger.fees, generation)

            if (
                observed.valid_until is None or not isinstance(settled, SettlementEvidence)
                or settled.account != account or settled.currency != self._currency or type(settled.revision) is not int
                or settled.revision != observed.revision or _Movements(settled.movements, generation) != movements
                or fees is None or fees.keys() != movements.keys() or any(cost < 0 for cost in fees.values())
                or _Movements(settled.fees, generation) != fees
            ):
                return pending

            deadlines.append(settled.valid_until)

            if self._collateral is not None:
                margin = self._collateral()

                if (
                    not isinstance(margin, CollateralEvidence) or margin.account != account
                    or margin.currency != self._currency or type(margin.revision) is not int
                    or margin.revision != observed.revision or type(margin.available_nanos) is not int
                    or margin.available_nanos < 0
                ):
                    return pending

                available_collateral = Decimal(f"{margin.available_nanos}e-9")
                deadlines.append(margin.valid_until)

        for deadline in deadlines:
            if not isinstance(deadline, datetime) or deadline.utcoffset() is None:
                return pending

            instant = deadline.astimezone(UTC)
            expiry = instant if expiry is None else min(expiry, instant)

        return Positions(
            account, generation, Decimal(f"{total - blocked}e-9"), Decimal(f"{blocked}e-9"),
            collateral=available_collateral, reconciled=True, revision=observed.revision,
            currency=self._currency, valid_until=expiry,
            verified_ids=frozenset(movements) if self._settlement is not None else None,
        )
