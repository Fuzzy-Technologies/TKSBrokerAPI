"""Join reconciled Deals events to explicit chart intervals and measure native trading P/L offline."""

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Context, Decimal, Inexact, InvalidOperation, Overflow, localcontext
from typing import cast

from tksbrokerapi.connectors.contract import InstrumentRef
from tksbrokerapi.cost_basis import BasisMethod, ReplayCostBasis, UnresolvedBasis
from tksbrokerapi.cost_evidence import Evidence, EvidenceScope
from tksbrokerapi.domain.money import Money
from tksbrokerapi.domain.rounding import CurrencyRule
from tksbrokerapi.execution_evidence import _InstrumentEvidence
from tksbrokerapi.ledger import (
    LEDGER_PRECISION,
    Ledger,
    MeasurePerformance,
    Movement,
    PostingKind,
    UnresolvedHistory,
)
from tksbrokerapi.projections import Projection, QueryLedgerDeals


def _Instant(value: datetime) -> datetime:
    """Reject skipped local times and preserve both instants in a repeated hour."""

    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Deals timestamps require an explicit offset")

    instant = value.astimezone(UTC)

    if instant.astimezone(value.tzinfo).replace(tzinfo=None) != value.replace(tzinfo=None):
        raise ValueError("nonexistent local Deals time")

    canonical = datetime.fromisoformat(instant.isoformat()).replace(fold=0)

    if instant != canonical:
        raise ValueError("Deals timestamps must be representable at microsecond precision")

    return canonical


@dataclass(frozen=True, slots=True)
class DealInterval:
    """A supplied half-open chart interval with its original, possibly sparse index."""

    index: int | str
    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        """Preserve provider indexes and normalize explicit bounds without inferring a duration."""

        if type(self.index) is not int and not (
            type(self.index) is str and self.index and self.index == self.index.strip()
        ):
            raise ValueError("expected an integer or canonical text bar index")

        object.__setattr__(self, "start", _Instant(self.start))
        object.__setattr__(self, "end", _Instant(self.end))

        if self.end <= self.start:
            raise ValueError("a chart interval must have positive duration")


@dataclass(frozen=True, slots=True)
class DealsMark:
    """Gross current cash value of exactly the remaining units, including any bond accrual."""

    instrument: InstrumentRef
    units: int
    value: Money


@dataclass(frozen=True, slots=True, kw_only=True)
class DealsSeriesInput:
    """One position and valuation. Confirm complete history only for continuous coverage from flat.

    Supply the observed remaining units independently. The caller binds the ledger
    to the provider and environment and selects the corresponding candle stream.
    """

    scope: EvidenceScope
    instrument: InstrumentRef
    currency: str
    expected_units: int
    history_complete: bool
    mark: Evidence[DealsMark] | None = None
    basis_method: BasisMethod = BasisMethod.FIFO
    bars: tuple[DealInterval, ...] = ()
    bar_source: str | None = None

    def __post_init__(self) -> None:
        """Reject ambiguous custody, currency and bar membership even for empty histories."""

        if not isinstance(self.scope, EvidenceScope) or type(self.history_complete) is not bool:
            raise TypeError("expected an evidence scope and a boolean history declaration")

        _InstrumentEvidence(self.instrument, self.scope.account.provider)

        if type(self.expected_units) is not int or self.expected_units < 0:
            raise ValueError("expected a nonnegative whole-unit position")

        if Money(0, self.currency).currency != self.currency:
            raise ValueError("use the uppercase native currency")

        if not isinstance(self.basis_method, BasisMethod):
            raise TypeError("expected an explicit cost-basis method")

        if not isinstance(self.bars, tuple) or not all(isinstance(bar, DealInterval) for bar in self.bars):
            raise TypeError("expected immutable chart intervals")

        if (self.bars or self.bar_source is not None) and (
            not isinstance(self.bar_source, str) or not self.bar_source.strip()
        ):
            raise ValueError("identify the chart source")

        if len({bar.index for bar in self.bars}) != len(self.bars):
            raise ValueError("bar indexes must be unique")

        if any(left.end > right.start for left, right in zip(self.bars, self.bars[1:])):
            raise ValueError("expected ordered, non-overlapping chart intervals")


def _Mark(request: DealsSeriesInput) -> Decimal | None:
    """Accept an exact current mark. Never substitute the most recent fill or bar."""

    mark = request.mark

    if mark is not None:
        if not isinstance(mark, Evidence) or mark.scope.account != request.scope.account:
            raise ValueError("current value belongs to another account scope")

        stamp = _Instant(mark.scope.observed_at)
        cutoff = _Instant(request.scope.observed_at)

        if stamp > cutoff or (request.scope.revision is not None and mark.scope.revision != request.scope.revision):
            raise ValueError("mark evidence disagrees with valuation")

        value = mark.value

        if value is not None:
            provider = request.scope.account.provider

            if (
                not isinstance(value, DealsMark) or stamp != cutoff
                or _InstrumentEvidence(value.instrument, provider) != _InstrumentEvidence(request.instrument, provider)
                or type(value.units) is not int or value.units != request.expected_units
                or not isinstance(value.value, Money) or value.value.currency != request.currency
                or value.value.amount < 0 or (not value.units and value.value.amount)
            ):
                raise ValueError("inconsistent current position value")

            return value.value.amount

    return None if request.expected_units else Decimal(0)


def _Select(ledger: Ledger, request: DealsSeriesInput) -> list[tuple[int, Movement]]:
    """Select one native identity and reject cross-order reuse of its source evidence."""

    namespace, key, aliases = _InstrumentEvidence(request.instrument, request.scope.account.provider)
    known = dict(aliases)
    known[namespace] = request.instrument.primary.value
    sources: dict[str, tuple[str, PostingKind, str | None]] = {}
    foreign: set[str] = set()
    other_keys: set[tuple[str, str]] = set()
    unqualified: set[str] = set()
    rows: list[tuple[int, Movement]] = []

    for index, row in enumerate(ledger.movements):
        event = row.posting

        if event.instrument_id != key:
            if event.instrument_namespace is None:
                unqualified.add(event.instrument_id)

            else:
                name = event.instrument_namespace
                other_keys.add((name, event.instrument_id.removeprefix(f"{name}:")))
                other_keys.update(event.instrument_aliases)

            foreign.update(row.source_ids)
            continue

        if event.instrument_namespace != namespace or row.currency != request.currency:
            raise UnresolvedHistory("inconsistent instrument namespace or currency")

        if _Instant(event.occurred_at) > _Instant(request.scope.observed_at):
            raise UnresolvedHistory("selected evidence postdates valuation")

        for name, value in event.instrument_aliases:
            if known.setdefault(name, value) != value:
                raise UnresolvedHistory("conflicting instrument aliases")

        # A parent operation can identify split fills. A posted fee needs its own source.
        owner = event.order_key, event.kind, event.event_key if event.kind is PostingKind.FEE else None

        for source in row.source_ids:
            if sources.setdefault(source, owner) != owner:
                raise UnresolvedHistory("source evidence crosses orders, sides or fees")

        rows.append((index, row))

    if not foreign.isdisjoint(sources):
        raise UnresolvedHistory("source evidence crosses instruments")

    if not other_keys.isdisjoint(known.items()) or any(
        value in unqualified or f"{name}:{value}" in unqualified for name, value in known.items()
    ):
        raise UnresolvedHistory("primary or alias also identifies another instrument")

    return sorted(rows, key=lambda pair: (_Instant(pair[1].posting.occurred_at), pair[0]))


def _Summary(
    ledger: Ledger, request: DealsSeriesInput, rows: list[tuple[int, Movement]], mark: Decimal | None,
) -> dict[str, object]:
    """Reconcile trading cash and a gross position mark against all acquisition outlays."""

    buys = sells = units = 0
    purchase = sale = Decimal(0)
    fees: dict[str, Decimal] = {}
    sides: dict[str, PostingKind] = {}
    reasons = []
    basis_reasons = []
    previous = None
    available = 0

    for _, row in rows:
        event = row.posting
        order = event.order_key

        if event.kind is PostingKind.FEE:
            fees[order] = fees.get(order, Decimal(0)) - row.amount
            continue

        sides[order] = event.kind
        instant = _Instant(event.occurred_at)

        if previous != instant:
            previous = instant
            available = units

        if event.kind is PostingKind.BUY:
            buys += event.units
            units += event.units
            purchase -= row.amount

        else:
            sells += event.units
            units -= event.units
            sale += row.amount
            available -= event.units

            if available < 0 and "unverified_long_history" not in reasons:
                reasons.append("unverified_long_history")

    if not request.history_complete:
        reasons.append("incomplete_history")

    if request.expected_units != units:
        reasons.append("custody_mismatch")

    missing = tuple(sorted(sides.keys() - fees.keys()))
    orphan = tuple(sorted(fees.keys() - sides.keys()))

    if missing:
        reasons.append("missing_posted_fee")

    if orphan:
        reasons.append("unmatched_fee")

    entry = proceeds = performance = None
    sold_basis = remaining_basis = realized = unrealized = None

    if not reasons and buys:
        entry = purchase + sum((fees[key] for key, side in sides.items() if side is PostingKind.BUY), Decimal(0))
        proceeds = sale - sum((fees[key] for key, side in sides.items() if side is PostingKind.SELL), Decimal(0))

        namespace, instrument_id, _ = _InstrumentEvidence(request.instrument, request.scope.account.provider)

        try:
            replay = ReplayCostBasis(
                ledger, instrument_id, request.currency, method=request.basis_method,
                quantum=Decimal("1e-9"), expected_units=request.expected_units,
                history_complete=request.history_complete, instrument_namespace=namespace,
            )
        except UnresolvedBasis:
            basis_reasons.append("unresolved_cost_basis")
        else:
            sold_basis = sum((
                exit.totals.clean_cost + exit.totals.fee + exit.totals.accrued_interest
                for exit in replay.exits
            ), Decimal(0))
            totals = replay.book.totals
            remaining_basis = totals.clean_cost + totals.fee + totals.accrued_interest
            realized = proceeds - sold_basis

        if mark is None:
            reasons.append("missing_current_value")

        else:
            performance = MeasurePerformance(request.currency, entry, proceeds + mark)

            if realized is not None and remaining_basis is not None:
                unrealized = mark - remaining_basis

                if realized + unrealized != performance.profit_loss:
                    raise UnresolvedHistory("cost-basis split does not reconcile to current profit")

    basis_status = (
        "empty" if not buys else "incomplete" if realized is None
        else "partial" if unrealized is None else "ok"
    )

    return {
        "status": "incomplete" if reasons else "ok" if buys else "empty",
        "reasons": tuple(reasons),
        "missing_fee_orders": missing,
        "unmatched_fee_orders": orphan,
        "buy_units": buys,
        "sell_units": sells,
        "ledger_units": units,
        "purchase_cash": purchase,
        "sale_cash": sale,
        "acquisition_outlay": entry,
        "net_sale_cash": proceeds,
        "current_value": mark,
        "cost_basis_method": request.basis_method,
        "cost_basis_status": basis_status,
        "cost_basis_reasons": tuple(basis_reasons),
        "realized_basis": sold_basis,
        "remaining_basis": remaining_basis,
        "realized_profit_loss": realized,
        "unrealized_profit_loss": unrealized,
        "current_profit_loss": performance.profit_loss if performance else None,
        "return_percent": performance.return_percent if performance else None,
        "return_denominator": "acquisition_outlay",
    }


def QueryDealsSeries(ledger: Ledger, request: DealsSeriesInput) -> Projection:
    """Build the immutable deals.series v1 projection with no reads, writes or rendering.

    All cash values are in major units of the selected currency. A fee is an
    independent posting, never a marker. An execution in a chart gap stays
    visible with a null bar index. Contradictions raise before data is returned.
    """

    if not isinstance(request, DealsSeriesInput) or not isinstance(ledger, Ledger):
        raise TypeError("expected a reconciled ledger and Deals series input")

    scope = request.scope

    if ledger.account_id != scope.account.account_id:
        raise UnresolvedHistory("ledger account differs from the requested scope")

    deals = QueryLedgerDeals(ledger)
    operations = cast(tuple[Mapping[str, object], ...], deals.data["operations"])
    rows = _Select(ledger, request)
    starts = [bar.start for bar in request.bars]
    members: dict[int | str, list[int]] = defaultdict(list)
    executions: list[dict[str, object]] = []
    charges: list[dict[str, object]] = []
    fee_ids: dict[str, list[str]] = defaultdict(list)

    for index, row in rows:
        if row.posting.kind is PostingKind.FEE:
            fee_ids[row.posting.order_key].append(cast(str, operations[index]["source_id"]))

    for index, row in rows:
        event = row.posting
        instant = _Instant(event.occurred_at)
        item = {
            **operations[index],
            "ledger_index": index,
            "occurred_at": instant,
            "currency": row.currency,
            "instrument_namespace": event.instrument_namespace,
            "instrument_aliases": event.instrument_aliases,
        }

        if event.kind is PostingKind.FEE:
            charges.append(item)
            continue

        ordinal = bisect_right(starts, instant) - 1
        bar = request.bars[ordinal] if ordinal >= 0 and instant < request.bars[ordinal].end else None

        if bar is not None:
            members[bar.index].append(len(executions))

        executions.append({
            **item,
            "signed_units": event.units if event.kind is PostingKind.BUY else -event.units,
            "bar_index": bar.index if bar else None,
            "order_fee_ids": fee_ids.get(event.order_key),
        })

    with localcontext(Context(prec=LEDGER_PRECISION, traps=[Inexact, InvalidOperation, Overflow])):
        summary = _Summary(ledger, request, rows, _Mark(request))

    namespace, key, aliases = _InstrumentEvidence(request.instrument, scope.account.provider)
    mark = request.mark
    rounded_amounts = {
        name: cast(Decimal | None, summary[name]) for name in (
            "purchase_cash", "sale_cash", "acquisition_outlay", "net_sale_cash", "current_value",
            "realized_basis", "remaining_basis", "realized_profit_loss", "unrealized_profit_loss",
            "current_profit_loss",
        )
    }

    return Projection("deals.series", {
        "schema_version": 1,
        "provider": scope.account.provider,
        "environment": scope.account.environment,
        "account_id": ledger.account_id,
        "source": scope.source,
        "revision": scope.revision,
        "observed_at": _Instant(scope.observed_at),
        "instrument_id": key,
        "instrument_namespace": namespace,
        "instrument_aliases": aliases,
        "currency": request.currency,
        "expected_units": request.expected_units,
        "history_complete": request.history_complete,
        "mark": {
            "status": mark.status,
            "source": mark.scope.source,
            "revision": mark.scope.revision,
            "observed_at": _Instant(mark.scope.observed_at),
            "reason": mark.reason,
            "confidence": mark.confidence,
        } if mark is not None else None,
        "summary": summary,
        "rounded": CurrencyRule(request.currency).Results(rounded_amounts),
        "executions": executions,
        "fees": charges,
        "bar_source": request.bar_source,
        "bars": tuple({
            "index": bar.index, "start": bar.start, "end": bar.end,
            "execution_indices": members[bar.index],
        } for bar in request.bars),
    })
