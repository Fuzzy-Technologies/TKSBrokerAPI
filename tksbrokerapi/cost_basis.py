"""Allocate immutable acquisition evidence to partial exits.

The engine consumes a reconciled :class:`~tksbrokerapi.ledger.Ledger` and
never reads a broker.  Instrument quantities are individual units, not lots;
the historical lot size is retained only as evidence.  All monetary splits
use a declared settlement quantum or the versioned currency unit and retain every remainder in a
deterministic slice instead of rounding it away.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Context, Decimal, Inexact, InvalidOperation, Overflow
from enum import StrEnum

from tksbrokerapi.domain.rounding import CurrencyRule
from tksbrokerapi.ledger import Ledger, Movement, PostingKind


class UnresolvedBasis(ValueError):
    """Raised when acquisition evidence cannot support an allocation."""


class BasisMethod(StrEnum):
    """Supported acquisition-cost conventions."""

    FIFO = "fifo"
    AVERAGE = "average"


@dataclass(frozen=True, slots=True)
class CashReceipt:
    """Income and returned principal attributable to units held at ``occurred_at``."""

    account_id: str
    instrument_id: str
    event_key: str
    source_ids: tuple[str, ...]
    occurred_at: datetime
    currency: str
    income: Decimal = Decimal(0)
    returned_principal: Decimal = Decimal(0)
    instrument_namespace: str | None = None


@dataclass(frozen=True, slots=True)
class AllocatedReceipt:
    """The exact part of a receipt carried by one acquisition slice."""

    event_key: str
    source_ids: tuple[str, ...]
    occurred_at: datetime
    income: Decimal
    returned_principal: Decimal


@dataclass(frozen=True, slots=True)
class BasisSlice:
    """A remaining or selected part of one acquisition fill or explicit average pool."""

    acquisition_key: str
    occurred_at: datetime
    source_ids: tuple[str, ...]
    units: int
    clean_cost: Decimal
    fee: Decimal
    fee_source_ids: tuple[str, ...]
    accrued_interest: Decimal
    lot_size: int | None
    acquisition_dates: tuple[date, ...]
    receipts: tuple[AllocatedReceipt, ...] = ()


@dataclass(frozen=True, slots=True)
class BasisTotals:
    """Native-currency totals for exactly the represented units."""

    units: int
    clean_cost: Decimal
    fee: Decimal
    accrued_interest: Decimal
    income: Decimal
    returned_principal: Decimal


@dataclass(frozen=True, slots=True)
class AcquisitionBook:
    """Current immutable acquisition layers after replaying confirmed exits."""

    account_id: str
    instrument_id: str
    currency: str
    method: BasisMethod
    quantum: Decimal
    slices: tuple[BasisSlice, ...]
    as_of: datetime | None
    instrument_namespace: str | None = None

    @property
    def totals(self) -> BasisTotals:
        """Sum the current layers without changing their audit trail."""

        return _Totals(self.slices)


@dataclass(frozen=True, slots=True)
class BasisAllocation:
    """Selected exit basis and the immutable remainder after that selection."""

    account_id: str
    instrument_id: str
    currency: str
    method: BasisMethod
    selected: tuple[BasisSlice, ...]
    remaining: AcquisitionBook
    instrument_namespace: str | None = None

    @property
    def totals(self) -> BasisTotals:
        """Sum only the units selected for this exit."""

        return _Totals(self.selected)


@dataclass(frozen=True, slots=True)
class FxRateEvidence:
    """Direct target units per one source unit on an explicit economic date."""

    base_currency: str
    quote_currency: str
    effective_date: date
    source: str
    rate: Decimal


@dataclass(frozen=True, slots=True)
class BasisConversion:
    """A converted result, or the exact missing component dates preventing it."""

    allocation: BasisAllocation
    target_currency: str
    totals: BasisTotals | None
    missing: tuple[tuple[str, str, date], ...]
    unavailable_reason: str | None = None


@dataclass(frozen=True, slots=True)
class BasisExit:
    """Acquisition slices selected by one confirmed sale during ledger replay."""

    order_key: str
    event_key: str
    occurred_at: datetime
    source_ids: tuple[str, ...]
    units: int
    selected: tuple[BasisSlice, ...]

    @property
    def totals(self) -> BasisTotals:
        """Sum the exact acquisition components attributed to this sale."""

        return _Totals(self.selected)


@dataclass(frozen=True, slots=True)
class BasisReplay:
    """Current acquisition book and every confirmed exit selected on the way."""

    book: AcquisitionBook
    exits: tuple[BasisExit, ...]


def _Amount(value: object) -> bool:
    """Return whether ``value`` is a finite decimal amount."""

    return isinstance(value, Decimal) and value.is_finite()


def _ExactContext() -> Context:
    """Create the high-precision decimal context used for exact evidence math."""

    return Context(prec=80, traps=[Inexact, InvalidOperation, Overflow])


def _Sum(values: Iterable[Decimal]) -> Decimal:
    """Sum decimal evidence under the module's exact arithmetic context."""

    context = _ExactContext()
    result = Decimal(0)
    for value in values:
        result = context.add(result, value)
    return result


def _Currency(value: str) -> bool:
    """Return whether ``value`` is a normalized three-letter currency code."""

    return isinstance(value, str) and len(value) == 3 and value.isascii() and value.isalpha() and value.isupper()


def _UTC(value: datetime) -> datetime:
    """Normalize an offset-aware timestamp to UTC or reject ambiguous time."""

    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise UnresolvedBasis("basis timestamps must include an offset")
    return value.astimezone(UTC)


def _CheckQuantum(value: Decimal) -> None:
    """Require a positive decimal power of ten as the currency quantum."""

    if not _Amount(value) or value <= 0 or value.normalize().as_tuple().digits != (1,):
        raise ValueError("currency quantum must be a positive decimal power of ten")


def _MinorUnits(value: Decimal, quantum: Decimal) -> int:
    """Convert a nonnegative amount to exact integer minor units."""

    if not _Amount(value) or value < 0:
        raise ValueError("basis components must be finite and nonnegative")
    integral = _ExactContext().divide(value, quantum)
    if integral != integral.to_integral_value():
        raise UnresolvedBasis("a cash component is not representable in the declared currency quantum")
    return int(integral)


def _Apportion(value: Decimal, weights: tuple[int, ...], quantum: Decimal) -> tuple[Decimal, ...]:
    """Split integer minor units by largest remainder with stable tie-breaking."""

    if not weights or any(type(weight) is not int or weight < 0 for weight in weights) or not sum(weights):
        raise ValueError("apportionment requires positive integer weight")
    minor, total = _MinorUnits(value, quantum), sum(weights)
    quotients = [minor * weight // total for weight in weights]
    remainder = minor - sum(quotients)
    order = sorted(range(len(weights)), key=lambda index: (-(minor * weights[index] % total), index))
    for index in order[:remainder]:
        quotients[index] += 1
    context = _ExactContext()
    return tuple(context.multiply(part, quantum) for part in quotients)


def _Take(value: Decimal, units: int, total_units: int, quantum: Decimal) -> tuple[Decimal, Decimal]:
    """Split an amount between selected and remaining instrument units."""

    selected, remaining = _Apportion(value, (units, total_units - units), quantum)
    return selected, remaining


def _SplitReceipt(
    receipt: AllocatedReceipt, units: int, total_units: int, quantum: Decimal,
) -> tuple[AllocatedReceipt, AllocatedReceipt]:
    """Split one allocated receipt between selected and remaining units."""

    income, other_income = _Take(receipt.income, units, total_units, quantum)
    principal, other_principal = _Take(receipt.returned_principal, units, total_units, quantum)
    return replace(receipt, income=income, returned_principal=principal), replace(
        receipt, income=other_income, returned_principal=other_principal,
    )


def _SplitSlice(row: BasisSlice, units: int, quantum: Decimal) -> tuple[BasisSlice, BasisSlice | None]:
    """Take exact units from one basis slice and preserve any remainder."""

    if type(units) is not int or not 0 < units <= row.units:
        raise ValueError("slice selection requires available positive units")
    if units == row.units:
        return row, None
    clean, clean_left = _Take(row.clean_cost, units, row.units, quantum)
    fee, fee_left = _Take(row.fee, units, row.units, quantum)
    accrued, accrued_left = _Take(row.accrued_interest, units, row.units, quantum)
    selected_receipts, remaining_receipts = [], []
    for receipt in row.receipts:
        selected_receipt, remaining_receipt = _SplitReceipt(receipt, units, row.units, quantum)
        selected_receipts.append(selected_receipt)
        remaining_receipts.append(remaining_receipt)
    selected_slice = replace(
        row, units=units, clean_cost=clean, fee=fee, accrued_interest=accrued,
        receipts=tuple(selected_receipts),
    )
    remaining_slice = replace(
        row, units=row.units - units, clean_cost=clean_left, fee=fee_left,
        accrued_interest=accrued_left, receipts=tuple(remaining_receipts),
    )
    return selected_slice, remaining_slice


def _UnitSelection(slices: tuple[BasisSlice, ...], units: int, method: BasisMethod) -> tuple[int, ...]:
    """Choose unit counts from each slice according to the basis method."""

    if method is BasisMethod.FIFO:
        left, selected = units, []
        for row in slices:
            take = min(row.units, left)
            selected.append(take)
            left -= take
        return tuple(selected)

    total = sum(row.units for row in slices)
    floors = [units * row.units // total for row in slices]
    left = units - sum(floors)
    order = sorted(
        range(len(slices)), key=lambda index: (-(units * slices[index].units % total), slices[index].occurred_at, index),
    )
    for index in order:
        if not left:
            break
        if floors[index] < slices[index].units:
            floors[index] += 1
            left -= 1
    return tuple(floors)


def _AllocateSlices(
    slices: tuple[BasisSlice, ...], units: int, method: BasisMethod, quantum: Decimal,
) -> tuple[tuple[BasisSlice, ...], tuple[BasisSlice, ...]]:
    """Allocate selected units and return immutable selected and remaining slices."""

    available = sum(row.units for row in slices)
    if type(units) is not int or units <= 0:
        raise ValueError("exit units must be a positive integer")
    if units > available:
        raise UnresolvedBasis(f"insufficient units: requested {units}, available {available}")
    counts = _UnitSelection(slices, units, method)

    if method is BasisMethod.AVERAGE:
        return _AllocateAverage(slices, counts, units, available, quantum)

    selected, remaining = [], []
    for row, count in zip(slices, counts, strict=True):
        if not count:
            remaining.append(row)
            continue
        chosen, rest = _SplitSlice(row, count, quantum)
        selected.append(chosen)
        if rest is not None:
            remaining.append(rest)
    return tuple(selected), tuple(remaining)


def _Distribute(value: Decimal, weights: tuple[int, ...], quantum: Decimal) -> tuple[Decimal, ...]:
    """Return zeroes for an empty side, otherwise perform exact apportionment."""

    return tuple(Decimal(0) for _ in weights) if not sum(weights) else _Apportion(value, weights, quantum)


def _ReceiptComponent(
    evidence: list[AllocatedReceipt | None],
    name: str,
    chosen_total: int,
    eligible_total: int,
    selected_eligible: tuple[int, ...],
    remaining_eligible: tuple[int, ...],
    quantum: Decimal,
) -> tuple[tuple[Decimal, ...], tuple[Decimal, ...]]:
    """Distribute one receipt component across selected and remaining layers."""

    total = _Sum(getattr(item, name) for item in evidence if item is not None)
    chosen, left = _Take(total, chosen_total, eligible_total, quantum) if chosen_total else (Decimal(0), total)
    return _Distribute(chosen, selected_eligible, quantum), _Distribute(left, remaining_eligible, quantum)


def _AllocateAverage(
    slices: tuple[BasisSlice, ...], counts: tuple[int, ...], units: int, available: int, quantum: Decimal,
) -> tuple[tuple[BasisSlice, ...], tuple[BasisSlice, ...]]:
    """Pool native cost, then assign one average basis to every selected unit."""

    remaining_counts = tuple(row.units - count for row, count in zip(slices, counts, strict=True))

    def components(name: str) -> tuple[tuple[Decimal, ...], tuple[Decimal, ...]]:
        """Pool and redistribute one native-cost component by selected units."""

        total = _Sum(getattr(row, name) for row in slices)
        selected_total, remaining_total = _Take(total, units, available, quantum)
        return _Distribute(selected_total, counts, quantum), _Distribute(remaining_total, remaining_counts, quantum)

    selected_clean, remaining_clean = components("clean_cost")
    selected_fee, remaining_fee = components("fee")
    selected_accrued, remaining_accrued = components("accrued_interest")
    pooled_sources = tuple(sorted({source for row in slices for source in row.source_ids}))
    pooled_fee_sources = tuple(sorted({source for row in slices for source in row.fee_source_ids}))
    pooled_dates = tuple(sorted({value for row in slices for value in row.acquisition_dates}))
    pooled_key = "average:" + "|".join(sorted({row.acquisition_key for row in slices}))
    selected_receipts: list[list[AllocatedReceipt]] = [[] for _ in slices]
    remaining_receipts: list[list[AllocatedReceipt]] = [[] for _ in slices]
    receipt_keys = sorted({receipt.event_key for row in slices for receipt in row.receipts})

    for key in receipt_keys:
        evidence: list[AllocatedReceipt | None] = [
            next((item for item in row.receipts if item.event_key == key), None) for row in slices
        ]
        sample = next(item for item in evidence if item is not None)
        eligible = tuple(row.units if item is not None else 0 for row, item in zip(slices, evidence, strict=True))
        selected_eligible = tuple(count if item is not None else 0 for count, item in zip(counts, evidence, strict=True))
        remaining_eligible = tuple(
            count if item is not None else 0 for count, item in zip(remaining_counts, evidence, strict=True)
        )
        eligible_total = sum(eligible)
        chosen_total = sum(selected_eligible)

        selected_income, remaining_income = _ReceiptComponent(
            evidence, "income", chosen_total, eligible_total, selected_eligible, remaining_eligible, quantum,
        )
        selected_principal, remaining_principal = _ReceiptComponent(
            evidence, "returned_principal", chosen_total, eligible_total,
            selected_eligible, remaining_eligible, quantum,
        )
        for index in range(len(slices)):
            if selected_eligible[index]:
                selected_receipts[index].append(replace(
                    sample, income=selected_income[index], returned_principal=selected_principal[index],
                ))
            if remaining_eligible[index]:
                remaining_receipts[index].append(replace(
                    sample, income=remaining_income[index], returned_principal=remaining_principal[index],
                ))

    selected, remaining = [], []
    for index, row in enumerate(slices):
        if counts[index]:
            selected.append(replace(
                row, acquisition_key=pooled_key, source_ids=pooled_sources, fee_source_ids=pooled_fee_sources,
                acquisition_dates=pooled_dates,
                units=counts[index], clean_cost=selected_clean[index], fee=selected_fee[index],
                accrued_interest=selected_accrued[index], receipts=tuple(selected_receipts[index]),
            ))
        if remaining_counts[index]:
            remaining.append(replace(
                row, acquisition_key=pooled_key, source_ids=pooled_sources, fee_source_ids=pooled_fee_sources,
                acquisition_dates=pooled_dates,
                units=remaining_counts[index], clean_cost=remaining_clean[index], fee=remaining_fee[index],
                accrued_interest=remaining_accrued[index], receipts=tuple(remaining_receipts[index]),
            ))
    return tuple(selected), tuple(remaining)


def _Totals(slices: tuple[BasisSlice, ...]) -> BasisTotals:
    """Sum native basis and receipt components for a slice collection."""

    receipts = tuple(receipt for row in slices for receipt in row.receipts)
    return BasisTotals(
        sum(row.units for row in slices), _Sum(row.clean_cost for row in slices),
        _Sum(row.fee for row in slices), _Sum(row.accrued_interest for row in slices),
        _Sum(row.income for row in receipts), _Sum(row.returned_principal for row in receipts),
    )


def _CheckReceipt(
    receipt: CashReceipt,
    ledger: Ledger,
    instrument_id: str,
    instrument_namespace: str | None,
    currency: str,
) -> CashReceipt:
    """Validate and normalize receipt evidence against the ledger scope."""

    if not isinstance(receipt, CashReceipt) or receipt.account_id != ledger.account_id:
        raise UnresolvedBasis("receipt does not belong to this account")
    if (
        receipt.instrument_id != instrument_id
        or receipt.instrument_namespace != instrument_namespace
        or receipt.currency != currency
    ):
        raise UnresolvedBasis("receipt instrument or currency does not match the basis")
    if (
        not isinstance(receipt.event_key, str) or not receipt.event_key.strip()
        or not isinstance(receipt.source_ids, tuple) or not receipt.source_ids
        or any(not isinstance(item, str) or not item.strip() for item in receipt.source_ids)
    ):
        raise UnresolvedBasis("receipt requires stable event and source identities")
    if not _Amount(receipt.income) or not _Amount(receipt.returned_principal) or min(
        receipt.income, receipt.returned_principal,
    ) < 0:
        raise ValueError("receipt components must be nonnegative finite decimals")
    return replace(receipt, occurred_at=_UTC(receipt.occurred_at), source_ids=tuple(sorted(set(receipt.source_ids))))


def _PostingNamespace(movement: Movement) -> str | None:
    """Read an optional native namespace without depending on a later ledger schema."""

    value = getattr(movement.posting, "instrument_namespace", None)
    if value is not None and (not isinstance(value, str) or not value.strip()):
        raise UnresolvedBasis("posting instrument namespace is invalid")
    return value


def _PostingAliases(movement: Movement) -> tuple[tuple[str, str], ...]:
    """Read optional native aliases while accepting legacy postings without them."""

    value = getattr(movement.posting, "instrument_aliases", ())
    if not isinstance(value, tuple) or any(
        not isinstance(alias, tuple)
        or len(alias) != 2
        or not all(
            isinstance(item, str) and item and item.strip() == item
            for item in alias
        )
        for alias in value
    ):
        raise UnresolvedBasis("posting instrument aliases are invalid")
    if len({namespace for namespace, _ in value}) != len(value):
        raise UnresolvedBasis("posting instrument aliases are ambiguous")

    return tuple(sorted(value))


def _CheckAliasContinuity(movements: tuple[Movement, ...]) -> None:
    """Reject conflicting explicit native aliases across one acquisition history."""

    known: dict[str, str] = {}
    for movement in movements:
        primary_namespace = _PostingNamespace(movement)
        for namespace, native_id in _PostingAliases(movement):
            if namespace == primary_namespace:
                raise UnresolvedBasis("an instrument alias duplicates its primary namespace")
            previous = known.setdefault(namespace, native_id)
            if previous != native_id:
                raise UnresolvedBasis("instrument aliases conflict across acquisition history")


def _AttachReceipt(
    slices: tuple[BasisSlice, ...], receipt: CashReceipt, quantum: Decimal,
) -> tuple[BasisSlice, ...]:
    """Attach one receipt to held slices using exact unit apportionment."""

    if not slices:
        raise UnresolvedBasis("a receipt has no attributable held units")
    weights = tuple(row.units for row in slices)
    incomes = _Apportion(receipt.income, weights, quantum)
    principals = _Apportion(receipt.returned_principal, weights, quantum)
    result = []
    for row, income, principal in zip(slices, incomes, principals, strict=True):
        allocated = AllocatedReceipt(
            receipt.event_key, receipt.source_ids, receipt.occurred_at, income, principal,
        )
        result.append(replace(row, receipts=(*row.receipts, allocated)))
    return tuple(result)


def _BuySlice(
    movement: Movement, fee: Decimal, fee_source_ids: tuple[str, ...], quantum: Decimal,
) -> BasisSlice:
    """Build one validated acquisition slice from a reconciled buy movement."""

    row = BasisSlice(
        movement.posting.event_key, movement.posting.occurred_at, movement.source_ids,
        movement.posting.units, movement.clean.copy_abs(), fee, fee_source_ids,
        movement.accrued.copy_abs(), movement.lot_size,
        acquisition_dates=(movement.posting.occurred_at.date(),),
    )
    for value in (row.clean_cost, row.fee, row.accrued_interest):
        _MinorUnits(value, quantum)
    return row


def _BuildAcquisitionBook(
    ledger: Ledger,
    instrument_id: str,
    currency: str,
    *,
    method: BasisMethod = BasisMethod.FIFO,
    quantum: Decimal | None = None,
    receipts: Iterable[CashReceipt] = (),
    as_of: datetime | None = None,
    expected_units: int | None = None,
    history_complete: bool = True,
    instrument_namespace: str | None = None,
    replayed_exits: list[BasisExit] | None = None,
) -> AcquisitionBook:
    """Replay confirmed buys, sells and receipts into current acquisition layers.

    Pass the settlement quantum when it differs from the currency minor unit.
    A split must conserve posted amounts. Unrepresentable evidence is rejected.

    ``expected_units`` is an independent custody observation.  A mismatch
    exposes transfers without basis, unmatched corrections or incomplete
    history instead of inventing a zero-cost layer.  Same-time postings keep
    the canonical ledger order; a receipt at that instant follows all of them.
    """

    if not isinstance(ledger, Ledger) or not ledger.account_id.strip():
        raise TypeError("expected a reconciled ledger")
    if not isinstance(instrument_id, str) or not instrument_id.strip() or not _Currency(currency):
        raise ValueError("instrument identity and normalized currency are required")
    if instrument_namespace is not None and (
        not isinstance(instrument_namespace, str) or not instrument_namespace.strip()
    ):
        raise ValueError("instrument namespace must be a nonempty string")
    if instrument_namespace is not None and not instrument_id.startswith(f"{instrument_namespace}:"):
        raise ValueError("instrument identity must retain its native namespace")
    if not isinstance(method, BasisMethod):
        raise TypeError("expected a basis method")
    if quantum is None:
        quantum = CurrencyRule(currency).MinorUnit

        if quantum is None:
            raise UnresolvedBasis("unknown currency unit requires an explicit settlement quantum")

    _CheckQuantum(quantum)
    if not history_complete:
        raise UnresolvedBasis("cost-basis history is explicitly incomplete")
    boundary = _UTC(as_of) if as_of is not None else None
    candidates = tuple(
        row for row in ledger.movements
        if row.posting.instrument_id == instrument_id and (boundary is None or row.posting.occurred_at <= boundary)
    )
    namespaces = {_PostingNamespace(row) for row in candidates}
    if instrument_namespace is None:
        if len(namespaces) > 1:
            raise UnresolvedBasis("instrument identity is ambiguous across native namespaces")
        resolved_namespace = next(iter(namespaces), None)
    else:
        resolved_namespace = instrument_namespace

    normalized_receipts = tuple(
        _CheckReceipt(row, ledger, instrument_id, resolved_namespace, currency) for row in receipts
    )
    identities: dict[str, CashReceipt] = {}
    for row in normalized_receipts:
        previous = identities.get(row.event_key)
        if previous is not None and previous != row:
            raise UnresolvedBasis("conflicting evidence for the same receipt")
        identities[row.event_key] = row

    movements = tuple(
        row for row in candidates if _PostingNamespace(row) == resolved_namespace
    )
    _CheckAliasContinuity(movements)
    if any(
        row.posting.kind is not PostingKind.FEE and row.posting.currency != currency
        for row in movements
    ):
        raise UnresolvedBasis("an execution uses another currency")
    order_sides: dict[str, PostingKind] = {}
    for movement in movements:
        if movement.posting.kind is not PostingKind.FEE:
            order_sides[movement.posting.order_key] = movement.posting.kind
    fees: dict[str, Decimal] = {}
    fee_sources: dict[str, set[str]] = {}
    for movement in movements:
        if movement.posting.kind is PostingKind.FEE and order_sides.get(movement.posting.order_key) is PostingKind.BUY:
            if movement.posting.currency != currency:
                raise UnresolvedBasis("an acquisition fee uses another currency")
            fees[movement.posting.order_key] = _ExactContext().add(
                fees.get(movement.posting.order_key, Decimal(0)), movement.amount.copy_abs(),
            )
            fee_sources.setdefault(movement.posting.order_key, set()).update(movement.source_ids)

    buys_by_order: dict[str, tuple[Movement, ...]] = {}
    for movement in movements:
        if movement.posting.kind is PostingKind.BUY:
            buys_by_order.setdefault(movement.posting.order_key, ())
            buys_by_order[movement.posting.order_key] += (movement,)
    # Only buys enter this map. The ledger scopes their native fill IDs to each order.
    allocated_fees: dict[tuple[str, str], Decimal] = {}
    for order, rows in buys_by_order.items():
        if order not in fees:
            raise UnresolvedBasis(f"missing posted acquisition fee evidence for order {order}")
        parts = _Apportion(fees.get(order, Decimal(0)), tuple(row.posting.units for row in rows), quantum)
        for buy, part in zip(rows, parts, strict=True):
            allocated_fees[order, buy.posting.event_key] = part

    events: list[tuple[datetime, int, int, str, Movement | CashReceipt]] = []
    events.extend(
        (movement.posting.occurred_at, 0, ordinal, movement.posting.event_key, movement)
        for ordinal, movement in enumerate(movements)
    )
    events.extend(
        (row.occurred_at, 1, 0, row.event_key, row) for row in identities.values()
        if boundary is None or row.occurred_at <= boundary
    )
    slices: tuple[BasisSlice, ...] = ()
    for _, _, _, _, event in sorted(events, key=lambda item: item[:4]):
        if isinstance(event, CashReceipt):
            slices = _AttachReceipt(slices, event, quantum)
        elif event.posting.kind is PostingKind.BUY:
            if event.posting.currency != currency:
                raise UnresolvedBasis("an acquisition uses another currency")
            slices = (*slices, _BuySlice(
                event, allocated_fees[event.posting.order_key, event.posting.event_key],
                tuple(sorted(fee_sources[event.posting.order_key])), quantum,
            ))
        elif event.posting.kind is PostingKind.SELL:
            selected, slices = _AllocateSlices(slices, event.posting.units, method, quantum)
            if replayed_exits is not None:
                replayed_exits.append(BasisExit(
                    event.posting.order_key, event.posting.event_key, event.posting.occurred_at,
                    event.source_ids, event.posting.units, selected,
                ))

    actual = sum(row.units for row in slices)
    if expected_units is not None and (type(expected_units) is not int or expected_units < 0):
        raise ValueError("expected units must be a nonnegative integer")
    if expected_units is not None and expected_units != actual:
        raise UnresolvedBasis(f"custody reports {expected_units} units but history supports {actual}")
    return AcquisitionBook(
        ledger.account_id, instrument_id, currency, method, quantum, slices, boundary,
        resolved_namespace,
    )


def BuildAcquisitionBook(
    ledger: Ledger,
    instrument_id: str,
    currency: str,
    *,
    method: BasisMethod = BasisMethod.FIFO,
    quantum: Decimal | None = None,
    receipts: Iterable[CashReceipt] = (),
    as_of: datetime | None = None,
    expected_units: int | None = None,
    history_complete: bool = True,
    instrument_namespace: str | None = None,
) -> AcquisitionBook:
    """Replay confirmed evidence and return only the remaining acquisition book.

    Instrument quantities are units. ``quantum`` identifies the smallest
    representable posted amount used to apportion indivisible remainders.
    ``expected_units`` independently checks custody, while incomplete history
    and missing acquisition charges fail without inventing a basis.
    """

    return _BuildAcquisitionBook(
        ledger, instrument_id, currency, method=method, quantum=quantum, receipts=receipts,
        as_of=as_of, expected_units=expected_units, history_complete=history_complete,
        instrument_namespace=instrument_namespace,
    )


def ReplayCostBasis(
    ledger: Ledger,
    instrument_id: str,
    currency: str,
    *,
    method: BasisMethod = BasisMethod.FIFO,
    quantum: Decimal | None = None,
    receipts: Iterable[CashReceipt] = (),
    as_of: datetime | None = None,
    expected_units: int | None = None,
    history_complete: bool = True,
    instrument_namespace: str | None = None,
) -> BasisReplay:
    """Return the remaining book and the basis selected for each confirmed sale.

    The replay uses the same validation, fee attribution and FIFO or average
    policy as :func:`BuildAcquisitionBook`; it only retains the selected exit
    slices as additional immutable evidence.
    """

    exits: list[BasisExit] = []
    book = _BuildAcquisitionBook(
        ledger, instrument_id, currency, method=method, quantum=quantum, receipts=receipts,
        as_of=as_of, expected_units=expected_units, history_complete=history_complete,
        instrument_namespace=instrument_namespace, replayed_exits=exits,
    )
    return BasisReplay(book, tuple(exits))


def AllocateCostBasis(book: AcquisitionBook, units: int) -> BasisAllocation:
    """Select units for one exit and return both the exact basis and remainder."""

    if not isinstance(book, AcquisitionBook):
        raise TypeError("expected an acquisition book")
    selected, remaining = _AllocateSlices(book.slices, units, book.method, book.quantum)
    return BasisAllocation(
        book.account_id, book.instrument_id, book.currency, book.method, selected,
        replace(book, slices=remaining), book.instrument_namespace,
    )


def ConvertCostBasis(
    allocation: BasisAllocation,
    target_currency: str,
    rates: Mapping[tuple[str, str, date], FxRateEvidence],
) -> BasisConversion:
    """Convert each acquisition and receipt at its own explicit economic date.

    Missing or reverse-only FX evidence withholds all converted totals while
    preserving the complete native allocation in the returned object.
    """

    if not isinstance(allocation, BasisAllocation) or not _Currency(target_currency):
        raise ValueError("expected a basis allocation and normalized target currency")
    if (
        not isinstance(allocation.remaining, AcquisitionBook) or not isinstance(allocation.selected, tuple)
        or not allocation.selected or not all(isinstance(row, BasisSlice) for row in allocation.selected)
        or not isinstance(allocation.remaining.slices, tuple)
        or not all(isinstance(row, BasisSlice) for row in allocation.remaining.slices)
    ):
        return BasisConversion(allocation, target_currency, None, (), "incoherent_allocation")
    if (
        not isinstance(allocation.method, BasisMethod)
        or (
            allocation.account_id, allocation.instrument_id, allocation.instrument_namespace,
            allocation.currency, allocation.method
        ) != (
            allocation.remaining.account_id, allocation.remaining.instrument_id,
            allocation.remaining.instrument_namespace,
            allocation.remaining.currency, allocation.remaining.method,
        )
    ):
        return BasisConversion(allocation, target_currency, None, (), "incoherent_allocation")
    all_slices = (*allocation.selected, *allocation.remaining.slices)
    keys = {row.acquisition_key for row in all_slices}
    if (
        any(not isinstance(key, str) or not key for key in keys)
        or allocation.method is BasisMethod.FIFO and any(key.startswith("average:") for key in keys)
        or allocation.method is BasisMethod.AVERAGE and (
            len(keys) != 1 or not next(iter(keys)).startswith("average:")
        )
    ):
        return BasisConversion(allocation, target_currency, None, (), "incoherent_allocation")
    if any(
        not isinstance(row.acquisition_dates, tuple) or not row.acquisition_dates
        or any(type(value) is not date for value in row.acquisition_dates)
        or len(set(row.acquisition_dates)) != len(row.acquisition_dates)
        or row.occurred_at.date() not in row.acquisition_dates
        or allocation.method is BasisMethod.FIFO and row.acquisition_dates != (row.occurred_at.date(),)
        for row in allocation.selected
    ):
        return BasisConversion(allocation, target_currency, None, (), "invalid_acquisition_dates")
    if (
        allocation.method is BasisMethod.AVERAGE and allocation.currency != target_currency
    ):
        return BasisConversion(
            allocation, target_currency, None, (), "average_basis_fx_unsupported",
        )
    missing: set[tuple[str, str, date]] = set()

    def rate(at: datetime) -> Decimal | None:
        """Resolve one direct dated FX rate and record unavailable evidence."""

        if allocation.currency == target_currency:
            return Decimal(1)
        key = (allocation.currency, target_currency, at.date())
        evidence = rates.get(key)
        if not isinstance(evidence, FxRateEvidence) or (
            evidence.base_currency, evidence.quote_currency, evidence.effective_date
        ) != key or not isinstance(evidence.source, str) or not evidence.source.strip() or (
            not _Amount(evidence.rate) or evidence.rate <= 0
        ):
            missing.add(key)
            return None
        return evidence.rate

    clean = fee = accrued = income = principal = Decimal(0)
    context = _ExactContext()
    for row in allocation.selected:
        acquisition_rate = rate(row.occurred_at)
        if acquisition_rate is not None:
            clean = context.add(clean, context.multiply(row.clean_cost, acquisition_rate))
            fee = context.add(fee, context.multiply(row.fee, acquisition_rate))
            accrued = context.add(accrued, context.multiply(row.accrued_interest, acquisition_rate))
        for receipt in row.receipts:
            receipt_rate = rate(receipt.occurred_at)
            if receipt_rate is not None:
                income = context.add(income, context.multiply(receipt.income, receipt_rate))
                principal = context.add(principal, context.multiply(receipt.returned_principal, receipt_rate))
    totals = None if missing else BasisTotals(allocation.totals.units, clean, fee, accrued, income, principal)
    reason = "missing_rates" if missing else None
    return BasisConversion(allocation, target_currency, totals, tuple(sorted(missing)), reason)
