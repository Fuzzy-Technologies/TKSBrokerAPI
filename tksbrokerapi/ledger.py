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


@dataclass(frozen=True, slots=True)
class LotPeriod:
    """Authoritative instrument terms for a half-open interval of execution times."""

    instrument_id: str
    start: datetime
    end: datetime
    lot_size: int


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

    def ConvertCash(self, target: str, rates: Mapping[tuple[str, str], Decimal]) -> Decimal:
        """Convert signed net cash using direct target units per source unit at one valuation time."""

        _CheckCurrency(target)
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

    return Context(prec=80, traps=[Inexact, InvalidOperation, Overflow])


def _Amount(value: object) -> bool:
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


def _CheckPosting(posting: Posting, account_id: str) -> None:
    """Validate identities, payment signs and accrued-interest semantics."""

    if not isinstance(posting, Posting) or posting.account_id != account_id:
        raise UnresolvedHistory("posting does not belong to this account")

    for key in (posting.order_key, posting.event_key, posting.instrument_id, posting.operation_id):
        if not isinstance(key, str) or not key or key != key.strip():
            raise UnresolvedHistory("missing order, event, instrument or source identity")

    _CheckCurrency(posting.currency)

    if not isinstance(posting.kind, PostingKind) or not _Amount(posting.payment):
        raise ValueError("a posted movement requires a kind and a finite signed payment")

    if type(posting.units) is not int or not _Amount(posting.accrued_interest) or posting.accrued_interest < 0:
        raise ValueError("invalid units or accrued interest")

    if posting.kind is PostingKind.FEE:
        if posting.units or posting.accrued_interest or posting.payment > 0:
            raise ValueError("a broker charge must be nonpositive and carry no units or accrued interest")

        return

    if posting.units <= 0 or (posting.kind is PostingKind.BUY and posting.payment >= 0) or (
        posting.kind is PostingKind.SELL and posting.payment <= 0
    ):
        raise ValueError("execution needs positive units and a payment signed by side")

    if posting.accrued_interest:
        if type(posting.accrued_in_payment) is not bool:
            raise UnresolvedHistory("unknown treatment of accrued interest in executed payment")

        if posting.accrued_in_payment and posting.payment.copy_abs() < posting.accrued_interest:
            raise ValueError("accrued interest exceeds gross consideration")


def _LotSize(posting: Posting, terms: tuple[LotPeriod, ...]) -> int | None:
    """Resolve the effective lot without rewriting trade units or guessing from current terms."""

    if posting.kind is PostingKind.FEE:
        return None

    sizes = {
        row.lot_size for row in terms
        if row.instrument_id == posting.instrument_id and _UTC(row.start) <= _UTC(posting.occurred_at) < _UTC(row.end)
    }

    if len(sizes) > 1:
        raise UnresolvedHistory("conflicting historical lot terms")

    return next(iter(sizes), None)


def ReconcileLedger(
    account_id: str, postings: Iterable[Posting], *, lot_history: Iterable[LotPeriod] = (),
) -> Ledger:
    """Combine overlapping windows, rejecting incomplete identities and contradictory postings."""

    if not isinstance(account_id, str) or not account_id.strip():
        raise ValueError("an account scope is required")

    if not isinstance(postings, Iterable) or isinstance(postings, (Mapping, str, bytes, bytearray, memoryview)):
        raise UnresolvedHistory("expected a stream of normalized postings")

    terms = tuple(lot_history)

    for period in terms:
        if type(period.lot_size) is not int or period.lot_size <= 0 or _UTC(period.start) >= _UTC(period.end):
            raise ValueError("a lot period needs positive size and increasing boundaries")

    instruments: dict[str, str] = {}
    sides: dict[str, PostingKind] = {}
    events: dict[tuple[str, PostingKind, str], Posting] = {}
    evidence: dict[tuple[str, PostingKind, str], set[str]] = {}

    for posting in postings:
        _CheckPosting(posting, account_id)
        posting = replace(posting, occurred_at=_UTC(posting.occurred_at))

        if instruments.setdefault(posting.order_key, posting.instrument_id) != posting.instrument_id:
            raise UnresolvedHistory("the same order refers to multiple instruments")

        if posting.kind is not PostingKind.FEE and sides.setdefault(posting.order_key, posting.kind) != posting.kind:
            raise UnresolvedHistory("the same order cannot be both a purchase and a sale")

        key = (posting.order_key, posting.kind, posting.event_key)
        previous = events.get(key)

        if previous is not None and posting != previous:
            raise UnresolvedHistory("inconsistent evidence for the same execution or charge")

        if previous is None or posting.operation_id < previous.operation_id:
            events[key] = posting

        evidence.setdefault(key, set()).add(posting.operation_id)

    context = _ExactContext()
    movements = []
    totals: dict[str, CurrencyTotal] = {}
    zero = Decimal(0)

    for key in sorted(events, key=lambda key: (_UTC(events[key].occurred_at), key)):
        event = events[key]
        currency = event.currency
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

        movements.append(Movement(event, tuple(sorted(evidence[key])), clean, accrued, amount, _LotSize(event, terms)))
        totals[currency] = CurrencyTotal(
            currency, context.add(total.clean, clean), context.add(total.accrued, accrued),
            fees, context.add(total.amount, amount),
        )

    return Ledger(account_id, tuple(movements), tuple(totals[key] for key in sorted(totals)))
