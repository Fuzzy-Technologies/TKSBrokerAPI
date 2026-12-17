"""Reconcile normalized execution cash movements for a single provider account.

The connector must resolve each fill to a stable execution identity and each
fee to a charge identity under the same logical order. Raw operation IDs can
change between reads. Neither a price/quantity match nor a fresh operation ID
proves identity. Ambiguous history cannot produce authoritative totals.

All ledger amounts are signed major currency units. The fee stream contains
posted costs only. Estimates, account marks and today's lot size are outside
the replay input. An empty successful query produces an empty ledger.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    Inexact,
    InvalidOperation,
    Overflow,
)
from enum import StrEnum
from fractions import Fraction
from itertools import pairwise
from typing import TypeGuard

LEDGER_PRECISION = 80


class UnresolvedHistory(ValueError):
    """Raised when a financial history cannot safely be reconciled."""


class PostingKind(StrEnum):
    """Economic events with an explicit sign convention."""

    BUY = "buy"
    SELL = "sell"
    FEE = "broker_fee"


@dataclass(frozen=True, slots=True)
class Posting:
    """One posted execution or charge in a provider-scoped account.

    For a bond, accrued_interest is an unsigned total in the payment currency.
    The connector must state whether payment already includes that amount.
    It must supply a separate fee row even for a confirmed zero charge.
    """

    account_id: str
    order_key: str
    event_key: str
    operation_id: str = field(compare=False)
    instrument_id: str
    occurred_at: datetime
    kind: PostingKind
    currency: str
    payment: Decimal
    units: int = 0
    accrued_interest: Decimal = Decimal(0)
    accrued_in_payment: bool | None = None
    instrument_namespace: str | None = None
    instrument_aliases: tuple[tuple[str, str], ...] = ()

    def NativeInstrument(self, namespace: str) -> str | None:
        """Return one provider-native value only when its namespace is evidenced."""

        _CheckIdentity(namespace, "requested instrument namespace")

        if self.instrument_namespace is None:
            return None

        if namespace == self.instrument_namespace:
            return self.instrument_id.removeprefix(f"{namespace}:")

        return dict(self.instrument_aliases).get(namespace)


@dataclass(frozen=True, slots=True)
class LotPeriod:
    """Authoritative instrument terms for a half-open interval of execution times."""

    instrument_id: str
    start: datetime
    end: datetime
    lot_size: int
    instrument_namespace: str | None = None
    instrument_aliases: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class Movement:
    """One canonical event with its complete audit trail and signed components."""

    posting: Posting
    source_ids: tuple[str, ...]
    clean: Decimal
    accrued: Decimal
    amount: Decimal
    lot_size: int | None

    @property
    def currency(self) -> str:
        """Expose the denomination alongside the signed amount for deal projections."""

        return self.posting.currency

    @property
    def Lots(self) -> Fraction | None:
        """Compute the historical lot count only from effective terms."""

        return None if self.lot_size is None else Fraction(self.posting.units, self.lot_size)


@dataclass(frozen=True, slots=True)
class CurrencyTotal:
    """Native cash totals. A missing fee observation differs from a posted zero."""

    currency: str
    clean: Decimal
    accrued: Decimal
    posted_fees: Decimal | None
    amount: Decimal


@dataclass(frozen=True, slots=True)
class Ledger:
    """Immutable postings and per-currency cash movements in deterministic order."""

    account_id: str
    movements: tuple[Movement, ...]
    totals: tuple[CurrencyTotal, ...]

    def CheckCash(self) -> None:
        """Check the account, signed components and totals in one pass over normalized movements.

        This validates internal consistency before reporting. It cannot certify
        that a provider supplied every event or the correct historical terms.
        """

        _CheckIdentity(self.account_id, "account")

        if type(self.movements) is not tuple or type(self.totals) is not tuple:
            raise UnresolvedHistory("ledger requires immutable movements and totals")

        context = _ExactContext()
        totals: dict[str, CurrencyTotal] = {}
        instruments: dict[str, tuple[str, str | None, tuple[tuple[str, str], ...]]] = {}
        sides: dict[str, PostingKind] = {}
        seen: set[tuple[str, PostingKind, str]] = set()

        for movement in self.movements:
            if not isinstance(movement, Movement):
                raise UnresolvedHistory("invalid ledger movement")

            posting = movement.posting
            key = _PostingKey(posting, self.account_id, instruments, sides)

            if key in seen:
                raise UnresolvedHistory("reconciled movements must have unique event identities")

            seen.add(key)
            _UTC(posting.occurred_at)

            if type(movement.source_ids) is not tuple or posting.operation_id not in movement.source_ids:
                raise UnresolvedHistory("missing posting evidence")

            for source in movement.source_ids:
                _CheckIdentity(source, "source")

            if len(set(movement.source_ids)) != len(movement.source_ids):
                raise UnresolvedHistory("duplicate posting evidence")

            if movement.lot_size is not None and (
                type(movement.lot_size) is not int or movement.lot_size < 1 or posting.kind is PostingKind.FEE
            ):
                raise UnresolvedHistory("invalid historical lot size")

            amounts = movement.clean, movement.accrued, movement.amount

            if not all(_Amount(value) for value in amounts) or amounts != _ApplyCash(posting, totals, context):
                raise UnresolvedHistory("ledger movement disagrees with posted cash")

        for total in self.totals:
            if not isinstance(total, CurrencyTotal) or not all(
                _Amount(value) for value in (total.clean, total.accrued, total.amount)
            ) or (total.posted_fees is not None and not _Amount(total.posted_fees)):
                raise UnresolvedHistory("invalid ledger cash totals")

        if self.totals != tuple(totals[key] for key in sorted(totals)):
            raise UnresolvedHistory("ledger totals disagree with posted cash")

    def ConvertCash(self, target: str, rates: Mapping[tuple[str, str], Decimal]) -> Decimal:
        """Convert signed net cash using direct target units per source unit at one valuation time."""

        _CheckCurrency(target)
        self.CheckCash()
        context = _ExactContext()
        result = Decimal(0)

        for total in self.totals:
            rate = Decimal(1) if total.currency == target else rates.get((total.currency, target))

            if not _Amount(rate) or rate <= 0:
                raise UnresolvedHistory(f"missing positive {total.currency}/{target} conversion rate")

            result = context.add(result, context.multiply(total.amount, rate))

        return result


@dataclass(frozen=True, slots=True)
class Performance:
    """Monetary gain and percentage return on a separately supplied cost basis."""

    currency: str
    profit_loss: Decimal
    return_percent: Decimal | None


def MeasurePerformance(currency: str, cost: Decimal, value: Decimal) -> Performance:
    """Calculate gain in currency and return in percentage points, without mutating postings.

    The caller supplies cost and value in the same currency. A zero cost has
    no percentage return. Only the ratio rounds, to 34 significant digits.
    """

    _CheckCurrency(currency)

    if not _Amount(cost) or cost < 0 or not _Amount(value):
        raise ValueError("use a nonnegative cost basis and finite decimal values")

    context = _ExactContext()
    gain = context.subtract(value, cost)
    ratio = Context(prec=34, rounding=ROUND_HALF_EVEN)
    percent = ratio.divide(context.multiply(gain, Decimal(100)), cost) if cost else None

    return Performance(currency, gain, percent)


def _ExactContext() -> Context:
    """Reject precision loss instead of rounding a signed cash movement."""

    return Context(prec=LEDGER_PRECISION, traps=[Inexact, InvalidOperation, Overflow])


def _Amount(value: object) -> TypeGuard[Decimal]:
    """Reject missing, inexact or non-finite amounts."""

    return isinstance(value, Decimal) and value.is_finite()


def _CheckCurrency(currency: str) -> None:
    """Require provider-normalized three-letter currency codes."""

    if not (
        isinstance(currency, str) and len(currency) == 3 and currency.isascii()
        and currency.isalpha() and currency.isupper()
    ):
        raise ValueError("expected an uppercase currency code")


def _UTC(value: datetime) -> datetime:
    """Require absolute execution times even at local daylight-saving transitions."""

    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise UnresolvedHistory("ledger timestamps must include an offset")

    return value.astimezone(UTC)


def _CheckIdentity(key: object, field_name: str) -> None:
    """Reject ambiguous scope keys instead of silently normalizing provider IDs."""

    if not isinstance(key, str) or not key or key != key.strip():
        raise UnresolvedHistory(f"missing or padded {field_name} identity")


def _CheckInstrumentIdentity(
    instrument_id: str,
    namespace: str | None,
    aliases: tuple[tuple[str, str], ...],
    field_name: str,
) -> None:
    """Validate one immutable native identity and its unambiguous aliases."""

    _CheckIdentity(instrument_id, field_name)

    if type(aliases) is not tuple:
        raise UnresolvedHistory("instrument aliases must be immutable")

    if namespace is None:
        if aliases:
            raise UnresolvedHistory("instrument aliases require a primary namespace")

        return

    _CheckIdentity(namespace, f"{field_name} namespace")

    if not instrument_id.startswith(f"{namespace}:") or instrument_id == f"{namespace}:":
        raise UnresolvedHistory(f"{field_name} must retain its primary namespace")

    namespaces = {namespace}

    for alias in aliases:
        if not isinstance(alias, tuple) or len(alias) != 2:
            raise UnresolvedHistory("invalid instrument alias")

        alias_namespace, value = alias
        _CheckIdentity(alias_namespace, "instrument alias namespace")
        _CheckIdentity(value, "instrument alias")

        if alias_namespace in namespaces:
            raise UnresolvedHistory("instrument identifier namespaces must be unique")

        namespaces.add(alias_namespace)


def _CheckPosting(posting: Posting, account_id: str) -> None:
    """Validate identities, payment signs and accrued-interest semantics."""

    if not isinstance(posting, Posting) or posting.account_id != account_id:
        raise UnresolvedHistory("posting does not belong to this account")

    _CheckIdentity(posting.order_key, "order")
    _CheckIdentity(posting.event_key, "event")
    _CheckInstrumentIdentity(
        posting.instrument_id,
        posting.instrument_namespace,
        posting.instrument_aliases,
        "instrument",
    )
    _CheckIdentity(posting.operation_id, "source")
    _CheckCurrency(posting.currency)

    if not isinstance(posting.kind, PostingKind) or not _Amount(posting.payment):
        raise ValueError("a posted movement requires a kind and a finite signed payment")

    if type(posting.units) is not int or not _Amount(posting.accrued_interest) or posting.accrued_interest < 0:
        raise ValueError("invalid units or accrued interest")

    if posting.accrued_in_payment is not None and type(posting.accrued_in_payment) is not bool:
        raise UnresolvedHistory("accrued interest treatment must be boolean when supplied")

    if posting.kind is PostingKind.FEE:
        if posting.units or posting.accrued_interest or posting.payment > 0:
            raise ValueError("a broker charge must be nonpositive and carry no units or accrued interest")

        return

    if posting.units <= 0 or (posting.kind is PostingKind.BUY and posting.payment >= 0) or (
        posting.kind is PostingKind.SELL and posting.payment <= 0
    ):
        raise ValueError("execution needs positive units and a payment signed by side")

    if posting.accrued_interest:
        if posting.accrued_in_payment is None:
            raise UnresolvedHistory("unknown treatment of accrued interest in executed payment")

        if posting.accrued_in_payment and posting.payment.copy_abs() < posting.accrued_interest:
            raise ValueError("accrued interest exceeds gross consideration")


def _PostingKey(
    posting: Posting,
    account_id: str,
    instruments: dict[str, tuple[str, str | None, tuple[tuple[str, str], ...]]],
    sides: dict[str, PostingKind],
) -> tuple[str, PostingKind, str]:
    """Apply the same order identity constraints to raw events and reconstructed movements."""

    _CheckPosting(posting, account_id)

    instrument = posting.instrument_id, posting.instrument_namespace, posting.instrument_aliases

    if instruments.setdefault(posting.order_key, instrument) != instrument:
        raise UnresolvedHistory("the same order refers to multiple instruments")

    if posting.kind is not PostingKind.FEE and sides.setdefault(posting.order_key, posting.kind) != posting.kind:
        raise UnresolvedHistory("the same order cannot be both a purchase and a sale")

    return posting.order_key, posting.kind, posting.event_key


def _CheckedLotPeriods(periods: Iterable[LotPeriod]) -> tuple[LotPeriod, ...]:
    """Collapse identical UTC terms and reject overlaps even outside the observed fills."""

    identities: dict[tuple[str, str | None], set[LotPeriod]] = {}
    result: list[LotPeriod] = []

    for period in periods:
        if not isinstance(period, LotPeriod):
            raise UnresolvedHistory("expected a historical lot period")

        _CheckInstrumentIdentity(
            period.instrument_id,
            period.instrument_namespace,
            period.instrument_aliases,
            "lot instrument",
        )
        start, end = _UTC(period.start), _UTC(period.end)

        if type(period.lot_size) is not int or period.lot_size <= 0 or start >= end:
            raise ValueError("a lot period needs positive size and increasing boundaries")

        identity = period.instrument_id, period.instrument_namespace
        terms = identities.setdefault(identity, set())
        normalized = replace(period, start=start, end=end)

        if normalized not in terms:
            terms.add(normalized)
            result.append(normalized)

    for terms in identities.values():
        ordered = sorted(terms, key=lambda row: (row.start, row.end))

        for previous, current in pairwise(ordered):
            if current.start < previous.end:
                raise UnresolvedHistory("overlapping historical lot terms")

    return tuple(result)


def _LotSize(posting: Posting, terms: tuple[LotPeriod, ...]) -> int | None:
    """Resolve the effective lot from validated terms without rewriting trade units."""

    if posting.kind is PostingKind.FEE:
        return None

    for row in terms:
        if (
            row.instrument_id == posting.instrument_id
            and row.instrument_namespace == posting.instrument_namespace
            and row.instrument_aliases == posting.instrument_aliases
            and row.start <= posting.occurred_at < row.end
        ):
            return row.lot_size

    return None


def _ApplyCash(
    event: Posting, totals: dict[str, CurrencyTotal], context: Context,
) -> tuple[Decimal, Decimal, Decimal]:
    """Accumulate exactly one signed posting and return its clean, accrued and net cash."""

    currency = event.currency
    zero = Decimal(0)
    total = totals.get(currency, CurrencyTotal(currency, zero, zero, None, zero))
    fees = total.posted_fees
    accrued = event.accrued_interest.copy_negate() if event.kind is PostingKind.BUY else event.accrued_interest

    if event.kind is PostingKind.FEE:
        clean = zero
        amount = event.payment
        fees = context.add(fees if fees is not None else zero, amount)

    else:
        clean = context.subtract(event.payment, accrued) if event.accrued_in_payment else event.payment
        amount = context.add(clean, accrued)

    totals[currency] = CurrencyTotal(
        currency, context.add(total.clean, clean), context.add(total.accrued, accrued),
        fees, context.add(total.amount, amount),
    )

    return clean, accrued, amount


def ReconcileLedger(
    account_id: str, postings: Iterable[Posting], *, lot_history: Iterable[LotPeriod] = (),
) -> Ledger:
    """Combine overlapping windows, rejecting incomplete identities and contradictory postings."""

    _CheckIdentity(account_id, "account")

    for rows, name in ((postings, "postings"), (lot_history, "lot periods")):
        if not isinstance(rows, Iterable) or isinstance(rows, (Mapping, str, bytes, bytearray, memoryview)):
            raise UnresolvedHistory(f"expected a stream of normalized {name}")

    terms = _CheckedLotPeriods(lot_history)
    instruments: dict[str, tuple[str, str | None, tuple[tuple[str, str], ...]]] = {}
    sides: dict[str, PostingKind] = {}
    events: dict[tuple[str, PostingKind, str], Posting] = {}
    evidence: dict[tuple[str, PostingKind, str], set[str]] = {}

    for posting in postings:
        key = _PostingKey(posting, account_id, instruments, sides)
        posting = replace(posting, occurred_at=_UTC(posting.occurred_at))
        previous = events.get(key)

        if previous is not None and posting != previous:
            raise UnresolvedHistory("inconsistent evidence for the same execution or charge")

        if previous is None or posting.operation_id < previous.operation_id:
            events[key] = posting

        evidence.setdefault(key, set()).add(posting.operation_id)

    context = _ExactContext()
    movements = []
    totals: dict[str, CurrencyTotal] = {}

    for key in sorted(events, key=lambda key: (_UTC(events[key].occurred_at), key)):
        event = events[key]
        clean, accrued, amount = _ApplyCash(event, totals, context)
        movements.append(Movement(event, tuple(sorted(evidence[key])), clean, accrued, amount, _LotSize(event, terms)))

    return Ledger(account_id, tuple(movements), tuple(totals[key] for key in sorted(totals)))
