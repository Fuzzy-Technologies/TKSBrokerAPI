"""Normalize T-Invest bond event calendars without broker I/O or exercise policy.

The three provider reads have intentionally different semantics. Coupons and
bond events describe issuer obligations. Accrued-interest rows are observations
of a quoted value and never establish either a contractual cash flow or a cash
receipt. Actual issuer execution dates also do not prove a personal receipt.

The public decoders accept captured REST responses so callers can archive and
replay the same evidence offline. ``ReconcileBondSchedule`` creates the narrow
schedule consumed by :mod:`tksbrokerapi.bond_cashflows`; it keeps calls,
conversions, execution states and conflicts in the returned evidence rather
than silently turning them into projected payments.
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Final, Protocol

from tksbrokerapi.bond_cashflows import BondPayment, BondSchedule, PaymentKind
from tksbrokerapi.connectors.contract import (
    Capability,
    ConnectorSession,
    InstrumentRef,
    Operation,
    SessionConfig,
)
from tksbrokerapi.connectors.tinvest.portfolio import _ValidateEndpoint
from tksbrokerapi.domain.money import Money

type Row = Mapping[str, object]
type _ObligationKey = tuple[str, int] | tuple[date, date]

_NANOS = 1_000_000_000
_PRINCIPAL_OPERATIONS = frozenset({"CA", "OA", "CM", "OM"})
_PROVIDER = "t-invest"
_PREFIX = "tinkoff.public.invest.api.contract.v1.InstrumentsService/"
_COUPONS_ROUTE = _PREFIX + "GetBondCoupons"
_EVENTS_ROUTE = _PREFIX + "GetBondEvents"
_ACCRUED_ROUTE = _PREFIX + "GetAccruedInterests"
_WIRE_IDENTIFIERS = frozenset({"figi", "instrument_uid"})
_UTC_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6}0{0,3})?(?:Z|[+-]00:00)"
)


@dataclass(frozen=True, slots=True)
class BondEvidenceWindow:
    """One provider-scoped instrument and a closed UTC evidence interval."""

    instrument: InstrumentRef
    start_at: datetime
    end_at: datetime
    currency: str

    def __post_init__(self) -> None:
        """Reject mutable, foreign or ambiguous request scope before dispatch."""

        if not isinstance(self.instrument, InstrumentRef):
            raise TypeError("bond evidence requires an instrument reference")

        if (
            self.instrument.provider != _PROVIDER
            or self.instrument.primary.namespace not in _WIRE_IDENTIFIERS
            or self.instrument.primary.value != self.instrument.primary.value.strip()
        ):
            raise ValueError("expected a T-Invest bond UID or FIGI")

        if any(alias.value != alias.value.strip() for alias in self.instrument.aliases):
            raise ValueError("bond evidence aliases must be canonical")

        aliases = tuple(alias.value for alias in self.instrument.aliases)

        if (
            self.instrument.primary.value in aliases
            or len(set(aliases)) != len(aliases)
        ):
            raise ValueError("bond evidence aliases must identify one unique scope")

        for value in (self.start_at, self.end_at):
            if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
                raise ValueError("bond evidence window must use aware UTC timestamps")

        # A zero-offset repeated hour can compare unequal to the same wire instant in UTC.
        object.__setattr__(self, "start_at", self.start_at.astimezone(UTC))
        object.__setattr__(self, "end_at", self.end_at.astimezone(UTC))

        if self.start_at >= self.end_at:
            raise ValueError("bond evidence window must have positive duration")

        object.__setattr__(self, "currency", Money(0, self.currency).currency)

    @property
    def instrument_id(self) -> str:
        """Return the exact identifier sent to all three provider reads."""

        return self.instrument.primary.value

    @property
    def accepted_ids(self) -> tuple[str, ...]:
        """Return trusted aliases that a provider row may report for this issue."""

        return tuple(identifier.value for identifier in self.instrument.aliases)

    def Body(self) -> dict[str, str]:
        """Encode one identical request scope for each REST operation."""

        return {
            "instrumentId": self.instrument_id,
            "from": _WireTimestamp(self.start_at),
            "to": _WireTimestamp(self.end_at),
        }


@dataclass(frozen=True, slots=True)
class TInvestCouponEvidence:
    """One coupon calendar row, preserving provider dates and classification."""

    instrument_id: str
    coupon_number: int
    payment_at: datetime
    record_at: datetime | None
    amount: Money | None
    coupon_type: str | None
    period_start: datetime | None
    period_end: datetime | None
    period_days: int | None


@dataclass(frozen=True, slots=True)
class TInvestBondEventEvidence:
    """One issuer event. Execution is evidence, not an account receipt."""

    instrument_id: str
    event_number: int
    event_type: str
    event_at: datetime
    record_at: datetime | None
    rate_at: datetime | None
    scheduled_payment_at: datetime | None
    actual_payment_at: datetime | None
    default_at: datetime | None
    execution: str | None
    operation_type: str | None
    payment_per_bond: Money | None
    aggregate_payment: Money | None
    event_volume: Decimal | None
    value: Decimal | None
    note: str | None
    conversion_instrument_id: str | None
    coupon_start: datetime | None
    coupon_end: datetime | None
    coupon_period_days: int | None
    coupon_rate_pct: Decimal | None


@dataclass(frozen=True, slots=True)
class TInvestAccruedInterestEvidence:
    """A dated provider observation; currency is supplied by the bond terms."""

    instrument_id: str
    observed_at: datetime
    value: Decimal
    value_percent: Decimal
    nominal: Decimal
    currency: str

    @property
    def amount(self) -> Money:
        """Expose the quoted accrual as money only with explicit bond currency."""

        return Money(self.value, self.currency)


@dataclass(frozen=True, slots=True)
class BondEvidenceConflict:
    """Two provider rows that cannot identify one economic obligation."""

    payment_date: date | None
    kind: str
    reason: str


@dataclass(frozen=True, slots=True)
class TInvestBondEvidence:
    """A replayable provider snapshot and its conservative cash-flow schedule."""

    schedule: BondSchedule
    coupons: tuple[TInvestCouponEvidence, ...]
    events: tuple[TInvestBondEventEvidence, ...]
    accrued_interests: tuple[TInvestAccruedInterestEvidence, ...]
    conflicts: tuple[BondEvidenceConflict, ...]
    unavailable_reads: tuple[str, ...]

    @property
    def complete(self) -> bool:
        """Require every read and no conflicting economic event."""

        return not self.conflicts and not self.unavailable_reads


READ_BOND_COUPONS: Final[
    Operation[BondEvidenceWindow, tuple[TInvestCouponEvidence, ...]]
] = Operation("read_bond_coupons", Capability.INSTRUMENTS)
READ_BOND_EVENTS: Final[
    Operation[BondEvidenceWindow, tuple[TInvestBondEventEvidence, ...]]
] = Operation("read_bond_events", Capability.INSTRUMENTS)
READ_ACCRUED_INTERESTS: Final[
    Operation[BondEvidenceWindow, tuple[TInvestAccruedInterestEvidence, ...]]
] = Operation("read_bond_accrued_interests", Capability.INSTRUMENTS)


class TInvestBondEvidenceTransport(Protocol):
    """A configured read-only transport whose failures remain caller-visible."""

    def Post(self, url: str, body: Mapping[str, str]) -> Mapping[str, object]:
        """Send one JSON request in the session's configured environment."""

        ...

    def Close(self) -> None:
        """Release the owned transport without submitting a trading operation."""

        ...


def _WireTimestamp(value: datetime) -> str:
    """Encode a validated UTC instant without changing its precision."""

    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _Text(row: Row, field: str, *, required: bool = False) -> str | None:
    """Preserve absent optional strings and reject whitespace aliases."""

    value = row.get(field)

    if value in (None, "") and not required:
        return None

    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"invalid T-Invest {field}")

    return value


def _Count(row: Row, field: str, *, required: bool = False) -> int | None:
    """Decode protobuf int strings without accepting booleans or signs as text."""

    value = row.get(field)

    if value is None and not required:
        return None

    if (
        isinstance(value, str)
        and value.isascii()
        and value.isdecimal()
        and len(value) <= 19
    ):
        value = int(value)

    if type(value) is not int or value < 0 or value >= 2**63:
        raise ValueError(f"invalid T-Invest {field}")

    return value


def _Timestamp(row: Row, field: str, *, required: bool = False) -> datetime | None:
    """Keep only UTC instants exactly representable at microsecond precision."""

    value = row.get(field)

    if value in (None, "") and not required:
        return None

    if not isinstance(value, str):
        raise TypeError(f"invalid T-Invest {field}")

    # fromisoformat truncates fractional digits, which can move a row across a closed boundary.
    if _UTC_TIMESTAMP.fullmatch(value):
        try:
            return datetime.fromisoformat(value).astimezone(UTC)

        except ValueError:
            pass

    raise ValueError(f"T-Invest {field} requires an exact UTC timestamp at microsecond precision or coarser")


def _RequireComplete(payload: Row) -> None:
    """Reject explicit errors, partial data and mistyped completion flags at every layer."""

    if "code" in payload or "error" in payload:
        raise RuntimeError("T-Invest returned an error response")

    if (
        payload.get("hasNext", False) is not False
        or payload.get("partial", False) is not False
        or payload.get("isPartial", False) is not False
        or payload.get("isConsistent", True) is not True
        or payload.get("nextPageToken", "") != ""
        or payload.get("nextCursor", "") != ""
    ):
        raise ValueError("T-Invest bond evidence response is incomplete")


def _Decimal(row: Row, field: str, *, required: bool = False) -> Decimal | None:
    """Decode a REST Quotation into exact billionths."""

    payload = row.get(field)

    if payload is None and not required:
        return None

    if not isinstance(payload, Mapping):
        raise TypeError(f"invalid T-Invest {field}")

    _RequireComplete(payload)
    units = payload.get("units")
    nano = payload.get("nano")

    if (
        isinstance(units, str)
        and units.removeprefix("-").isascii()
        and units.removeprefix("-").isdecimal()
    ):
        units = int(units)

    if (
        type(units) is not int
        or type(nano) is not int
        or not -(2**63) <= units < 2**63
        or not -_NANOS < nano < _NANOS
        or units * nano < 0
    ):
        raise ValueError(f"invalid T-Invest {field}")

    return Decimal(f"{units * _NANOS + nano}e-9")


def _Money(row: Row, field: str) -> Money | None:
    """Decode MoneyValue while keeping an omitted future amount unknown."""

    payload = row.get(field)

    if payload is None:
        return None

    if not isinstance(payload, Mapping):
        raise TypeError(f"invalid T-Invest {field}")

    currency = _Text(payload, "currency", required=True)
    amount = _Decimal(row, field, required=True)
    assert currency is not None and amount is not None

    if amount < 0:
        raise ValueError(f"T-Invest {field} must be nonnegative")

    return Money(amount, currency)


def _Rows(payload: object, field: str) -> list[Row]:
    """Reject error envelopes and distinguish a valid empty response."""

    if not isinstance(payload, Mapping):
        raise TypeError("T-Invest response must be an object")

    _RequireComplete(payload)
    rows = payload.get(field)

    if not isinstance(rows, list):
        raise TypeError(f"T-Invest response must include a {field} list")

    for row in rows:
        if not isinstance(row, Mapping):
            raise TypeError(f"T-Invest response must include a {field} list")

        _RequireComplete(row)

    return rows


def _Identity(
    row: Row, field: str, expected: str, accepted_ids: tuple[str, ...] = ()
) -> str:
    """Canonicalize a trusted alias while rejecting a foreign instrument."""

    observed = _Text(row, field)

    if observed is not None and observed not in (expected, *accepted_ids):
        raise ValueError("T-Invest bond evidence belongs to another instrument")

    return expected


def _ValidateIdentifierScope(
    instrument_id: str, accepted_ids: tuple[str, ...]
) -> None:
    """Require one canonical identifier and an immutable set of canonical aliases."""

    if (
        not isinstance(instrument_id, str)
        or not instrument_id
        or instrument_id != instrument_id.strip()
    ):
        raise ValueError("instrument_id is required")

    if (
        not isinstance(accepted_ids, tuple)
        or any(
            not isinstance(value, str) or not value or value != value.strip()
            for value in accepted_ids
        )
        or len(set(accepted_ids)) != len(accepted_ids)
        or instrument_id in accepted_ids
    ):
        raise ValueError("accepted_ids must be immutable canonical aliases")


def DecodeBondCoupons(
    payload: object,
    *,
    instrument_id: str,
    accepted_ids: tuple[str, ...] = (),
) -> tuple[TInvestCouponEvidence, ...]:
    """Decode ``GetBondCoupons`` and retain explicit zero and unknown amounts."""

    _ValidateIdentifierScope(instrument_id, accepted_ids)

    result = []

    for row in _Rows(payload, "events"):
        payment = _Timestamp(row, "couponDate", required=True)
        number = _Count(row, "couponNumber", required=True)
        assert payment is not None and number is not None
        result.append(
            TInvestCouponEvidence(
                _Identity(row, "figi", instrument_id, accepted_ids),
                number,
                payment,
                _Timestamp(row, "fixDate"),
                _Money(row, "payOneBond"),
                _Text(row, "couponType"),
                _Timestamp(row, "couponStartDate"),
                _Timestamp(row, "couponEndDate"),
                _Count(row, "couponPeriod"),
            )
        )

    return tuple(sorted(result, key=lambda item: (item.payment_at, item.coupon_number)))


def DecodeBondEvents(
    payload: object,
    *,
    instrument_id: str,
    accepted_ids: tuple[str, ...] = (),
) -> tuple[TInvestBondEventEvidence, ...]:
    """Decode an unfiltered ``GetBondEvents`` response, retaining novel codes."""

    _ValidateIdentifierScope(instrument_id, accepted_ids)

    result = []

    for row in _Rows(payload, "events"):
        number = _Count(row, "eventNumber", required=True)
        kind = _Text(row, "eventType", required=True)
        event_at = _Timestamp(row, "eventDate", required=True)
        assert number is not None and kind is not None and event_at is not None
        result.append(
            TInvestBondEventEvidence(
                _Identity(row, "instrumentId", instrument_id, accepted_ids),
                number,
                kind,
                event_at,
                _Timestamp(row, "fixDate"),
                _Timestamp(row, "rateDate"),
                _Timestamp(row, "payDate"),
                _Timestamp(row, "realPayDate"),
                _Timestamp(row, "defaultDate"),
                _Text(row, "execution"),
                _Text(row, "operationType"),
                _Money(row, "payOneBond"),
                _Money(row, "moneyFlowVal"),
                _Decimal(row, "eventTotalVol"),
                _Decimal(row, "value"),
                _Text(row, "note"),
                _Text(row, "convertToFinToolId"),
                _Timestamp(row, "couponStartDate"),
                _Timestamp(row, "couponEndDate"),
                _Count(row, "couponPeriod"),
                _Decimal(row, "couponInterestRate"),
            )
        )

    return tuple(
        sorted(
            result, key=lambda item: (item.event_at, item.event_type, item.event_number)
        )
    )


def DecodeAccruedInterests(
    payload: object,
    *,
    instrument_id: str,
    currency: str,
) -> tuple[TInvestAccruedInterestEvidence, ...]:
    """Decode ``GetAccruedInterests`` without pretending its rows are daily."""

    _ValidateIdentifierScope(instrument_id, ())

    result = []

    for row in _Rows(payload, "accruedInterests"):
        observed = _Timestamp(row, "date", required=True)
        value = _Decimal(row, "value", required=True)
        value_percent = _Decimal(row, "valuePercent", required=True)
        nominal = _Decimal(row, "nominal", required=True)
        assert (
            observed is not None
            and value is not None
            and value_percent is not None
            and nominal is not None
        )

        if nominal <= 0:
            raise ValueError("T-Invest accrued-interest nominal must be positive")

        result.append(
            TInvestAccruedInterestEvidence(
                instrument_id,
                observed,
                value,
                value_percent,
                nominal,
                Money(0, currency).currency,
            )
        )

    return tuple(sorted(result, key=lambda item: item.observed_at))


def _MergeCoupon(left: BondPayment, right: BondPayment) -> BondPayment | None:
    """Combine compatible coupon sources without treating missing data as a revision."""

    if (
        left.payment_date != right.payment_date
        or left.kind != "coupon"
        or right.kind != "coupon"
    ):
        return None

    for first, second in (
        (left.amount, right.amount),
        (left.record_date, right.record_date),
        (left.reset_date, right.reset_date),
    ):
        if first is not None and second is not None and first != second:
            return None

    return replace(
        left,
        amount=left.amount or right.amount,
        record_date=left.record_date or right.record_date,
        reset_date=left.reset_date or right.reset_date,
    )


def ReconcileBondSchedule(
    *,
    instrument_id: str,
    nominal: Money,
    opening_date: date,
    observed_on: date,
    maturity: date | None,
    covered_through: date,
    coupons: tuple[TInvestCouponEvidence, ...] | None,
    events: tuple[TInvestBondEventEvidence, ...] | None,
    accrued_interests: tuple[TInvestAccruedInterestEvidence, ...] | None,
) -> TInvestBondEvidence:
    """Build a conservative schedule from independently replayable provider reads.

    ``None`` means that a read was unavailable. An empty tuple means the provider
    returned a valid empty response. Calls, puts, conversions and unfamiliar
    events stay in ``events`` for an explicit downstream scenario. Only MTY
    operation codes documented as amortization or redemption create principal
    legs. A repeated number within a source or a shared coupon period can
    identify competing payment dates. Preserve all revisions in the evidence,
    and withhold the disputed payments. Other conflicts retain the first
    diagnostic observation. Never value incomplete evidence as final.
    """

    if not isinstance(nominal, Money) or nominal.amount <= 0:
        raise ValueError("a positive nominal is required")

    for day in (opening_date, observed_on, covered_through):
        if type(day) is not date:
            raise TypeError("bond schedule dates must be dates")

    if maturity is not None and type(maturity) is not date:
        raise TypeError("maturity must be a date or None")

    if not opening_date <= observed_on <= covered_through:
        raise ValueError("bond evidence dates are outside the covered interval")

    if maturity is not None and not opening_date < maturity <= covered_through:
        raise ValueError("maturity is outside the covered interval")

    for collection, expected in (
        (coupons, TInvestCouponEvidence),
        (events, TInvestBondEventEvidence),
        (accrued_interests, TInvestAccruedInterestEvidence),
    ):
        if collection is not None and (
            not isinstance(collection, tuple)
            or any(not isinstance(item, expected) for item in collection)
        ):
            raise TypeError("provider evidence must be immutable typed tuples")

    available_coupons = coupons or ()
    available_events = events or ()
    available_accruals = accrued_interests or ()
    unavailable = tuple(
        name
        for name, value in (
            ("GetBondCoupons", coupons),
            ("GetBondEvents", events),
            ("GetAccruedInterests", accrued_interests),
        )
        if value is None
    )
    conflicts = []
    selected: dict[tuple[date, PaymentKind], BondPayment] = {}
    due_dates: dict[_ObligationKey, date] = {}
    disputed: set[tuple[date, PaymentKind]] = set()

    def Add(
        payment: BondPayment, origin: str, number: int,
        start: datetime | None = None, end: datetime | None = None,
    ) -> None:
        """Keep one economic leg per date/kind while exposing revisions."""

        # Validate every revision before choosing a diagnostic row. Otherwise
        # a valid first report can mask a later payment in another currency.
        if not opening_date < payment.payment_date <= covered_through:
            raise ValueError("provider payment is outside schedule coverage")

        if maturity is not None and payment.payment_date > maturity:
            raise ValueError("provider payment follows maturity")

        if payment.amount is not None and (
            payment.amount.currency != nominal.currency
            or payment.amount.amount < 0
            or (payment.kind == "principal" and not payment.amount.amount)
        ):
            raise ValueError("provider payment has incompatible money evidence")

        key = payment.payment_date, payment.kind
        # A shared pair of UTC calendar dates raises a possible duplicate
        # across independent number spaces. Retain the exact source instants.
        identities: list[_ObligationKey] = [(origin, number)]

        if start is not None and end is not None:
            if start.utcoffset() != timedelta(0) or end.utcoffset() != timedelta(0):
                raise ValueError("coupon period bounds must be aware UTC timestamps")

            if start.date() < end.date():
                identities.append((start.date(), end.date()))

        for identity in identities:
            first = due_dates.setdefault(identity, payment.payment_date)

            if first != payment.payment_date:
                disputed.add((first, payment.kind))
                disputed.add(key)

        previous = selected.get(key)

        if previous is None:
            selected[key] = payment
        elif previous == payment:
            return
        elif (
            payment.kind == "coupon"
            and (merged := _MergeCoupon(previous, payment)) is not None
        ):
            selected[key] = merged
        else:
            conflicts.append(
                BondEvidenceConflict(
                    payment.payment_date, payment.kind, f"conflicting_{origin}"
                )
            )

    for coupon in available_coupons:
        if coupon.instrument_id != instrument_id:
            raise ValueError("coupon evidence belongs to another instrument")

        Add(
            BondPayment(
                coupon.payment_at.date(),
                coupon.amount,
                "coupon",
                record_date=coupon.record_at.date() if coupon.record_at else None,
            ),
            "coupon_revision",
            coupon.coupon_number,
            coupon.period_start,
            coupon.period_end,
        )

    for event in available_events:
        if event.instrument_id != instrument_id:
            raise ValueError("event evidence belongs to another instrument")

        payment_at = event.scheduled_payment_at

        if event.event_type == "EVENT_TYPE_CPN" and payment_at is None:
            conflicts.append(
                BondEvidenceConflict(None, "coupon", "missing_scheduled_payment_date")
            )

        elif event.event_type == "EVENT_TYPE_CPN":
            assert payment_at is not None
            Add(
                BondPayment(
                    payment_at.date(),
                    event.payment_per_bond,
                    "coupon",
                    record_date=event.record_at.date() if event.record_at else None,
                    reset_date=(
                        event.rate_at.date()
                        if event.rate_at is not None and event.payment_per_bond is None
                        else None
                    ),
                ),
                "coupon_event",
                event.event_number,
                event.coupon_start,
                event.coupon_end,
            )

        elif (
            event.event_type == "EVENT_TYPE_MTY"
            and event.operation_type in _PRINCIPAL_OPERATIONS
        ):
            if payment_at is None:
                conflicts.append(
                    BondEvidenceConflict(
                        None, "principal", "missing_scheduled_payment_date"
                    )
                )
                continue

            if event.payment_per_bond is None:
                conflicts.append(
                    BondEvidenceConflict(
                        payment_at.date(), "principal", "missing_principal_amount"
                    )
                )

            Add(
                BondPayment(
                    payment_at.date(),
                    event.payment_per_bond,
                    "principal",
                    record_date=event.record_at.date() if event.record_at else None,
                ),
                "principal_event",
                event.event_number,
            )

    seen_accruals: dict[datetime, TInvestAccruedInterestEvidence] = {}

    for accrued in available_accruals:
        if (
            accrued.instrument_id != instrument_id
            or accrued.currency != nominal.currency
        ):
            raise ValueError("accrued-interest evidence has incompatible scope")

        if not opening_date <= accrued.observed_at.date() <= covered_through:
            raise ValueError("accrued-interest evidence is outside schedule coverage")

        previous = seen_accruals.setdefault(accrued.observed_at, accrued)

        if previous != accrued:
            conflicts.append(
                BondEvidenceConflict(
                    accrued.observed_at.date(),
                    "accrued_interest",
                    "conflicting_accrued_revision",
                )
            )

    for day, kind in sorted(disputed):
        conflicts.append(BondEvidenceConflict(day, kind, "conflicting_payment_date"))
        selected[day, kind] = BondPayment(day, None, kind, date_disputed=True)

    source = f"t-invest/{instrument_id}/bond-evidence-v1"
    schedule = BondSchedule(
        source=source,
        observed_on=observed_on,
        opening_date=opening_date,
        nominal=nominal,
        maturity=maturity,
        covered_through=covered_through,
        payments=tuple(
            sorted(selected.values(), key=lambda item: (item.payment_date, item.kind))
        ),
    )
    return TInvestBondEvidence(
        schedule,
        available_coupons,
        available_events,
        available_accruals,
        tuple(conflicts),
        unavailable,
    )


def _CheckWindowScope(session: ConnectorSession, window: BondEvidenceWindow) -> None:
    """Keep replay and dispatched reads inside one provider and session scope."""

    if not isinstance(session, ConnectorSession):
        raise TypeError("bond evidence requires a connector session")

    if not isinstance(window, BondEvidenceWindow):
        raise TypeError("expected a bond evidence window")

    if (
        session.Config.account.provider != _PROVIDER
        or window.instrument.provider != session.Config.account.provider
    ):
        raise ValueError("bond evidence does not match the connector provider")


def _WithinWindow(window: BondEvidenceWindow, value: object) -> bool:
    """Accept only aware UTC evidence inside the declared closed interval."""

    return (
        isinstance(value, datetime)
        and value.utcoffset() == timedelta(0)
        and window.start_at <= value <= window.end_at
    )


def _CheckCoupons(
    window: BondEvidenceWindow,
    evidence: tuple[TInvestCouponEvidence, ...],
) -> tuple[TInvestCouponEvidence, ...]:
    """Validate replayed or dispatched coupons against the exact request window."""

    if not isinstance(evidence, tuple) or any(
        not isinstance(item, TInvestCouponEvidence) for item in evidence
    ):
        raise TypeError("coupon evidence must be an immutable typed tuple")

    if any(
        item.instrument_id != window.instrument_id
        or not _WithinWindow(window, item.payment_at)
        for item in evidence
    ):
        raise ValueError("coupon evidence is outside the requested scope")

    return evidence


def _CheckEvents(
    window: BondEvidenceWindow,
    evidence: tuple[TInvestBondEventEvidence, ...],
) -> tuple[TInvestBondEventEvidence, ...]:
    """Validate replayed or dispatched events against the exact request window."""

    if not isinstance(evidence, tuple) or any(
        not isinstance(item, TInvestBondEventEvidence) for item in evidence
    ):
        raise TypeError("bond event evidence must be an immutable typed tuple")

    if any(
        item.instrument_id != window.instrument_id
        or not _WithinWindow(window, item.event_at)
        for item in evidence
    ):
        raise ValueError("bond event evidence is outside the requested scope")

    return evidence


def _CheckAccruedInterests(
    window: BondEvidenceWindow,
    evidence: tuple[TInvestAccruedInterestEvidence, ...],
) -> tuple[TInvestAccruedInterestEvidence, ...]:
    """Validate replayed or dispatched accruals against the exact request window."""

    if not isinstance(evidence, tuple) or any(
        not isinstance(item, TInvestAccruedInterestEvidence) for item in evidence
    ):
        raise TypeError("accrued-interest evidence must be an immutable typed tuple")

    if any(
        item.instrument_id != window.instrument_id
        or item.currency != window.currency
        or not _WithinWindow(window, item.observed_at)
        for item in evidence
    ):
        raise ValueError("accrued-interest evidence is outside the requested scope")

    return evidence


def _MergeWindowPages[EvidenceT](
    windows: tuple[BondEvidenceWindow, ...],
    pages: tuple[tuple[EvidenceT, ...], ...],
    check: Callable[
        [BondEvidenceWindow, tuple[EvidenceT, ...]], tuple[EvidenceT, ...]
    ],
    key: Callable[[EvidenceT], tuple[object, ...]],
) -> tuple[EvidenceT, ...]:
    """Merge closed adjacent windows without hiding gaps, retries or revisions.

    Every adjacent pair must share exactly one boundary instant. This permits
    the provider's closed-window overlap while rejecting both gaps and broader
    overlaps. Equal repeated rows are one observation; differing revisions are
    retained for the schedule reconciler. The helper is deliberately offline:
    a missing or invalid page raises before any result is returned, and callers
    must retry the same immutable window explicitly rather than widening it.
    """

    if not isinstance(windows, tuple) or not windows or any(
        not isinstance(window, BondEvidenceWindow) for window in windows
    ):
        raise TypeError("bond evidence windows must be a nonempty immutable tuple")

    if not isinstance(pages, tuple) or len(pages) != len(windows):
        raise ValueError("each bond evidence window requires one replay page")

    first = windows[0]

    for left, right in pairwise(windows):
        if (
            right.instrument != first.instrument
            or right.currency != first.currency
        ):
            raise ValueError("bond evidence windows must retain one scope")

        if right.start_at != left.end_at:
            raise ValueError(
                "bond evidence windows must meet at one exact closed boundary"
            )

    merged: list[EvidenceT] = []

    for window, page in zip(windows, pages, strict=True):
        if not isinstance(page, tuple):
            raise TypeError("bond evidence replay pages must be immutable tuples")

        for item in check(window, page):
            if item not in merged:
                merged.append(item)

    return tuple(sorted(merged, key=key))


def MergeBondCouponWindows(
    windows: tuple[BondEvidenceWindow, ...],
    pages: tuple[tuple[TInvestCouponEvidence, ...], ...],
) -> tuple[TInvestCouponEvidence, ...]:
    """Replay adjacent coupon windows, removing only equal typed rows."""

    return _MergeWindowPages(
        windows,
        pages,
        _CheckCoupons,
        lambda item: (item.payment_at, item.coupon_number),
    )


def MergeBondEventWindows(
    windows: tuple[BondEvidenceWindow, ...],
    pages: tuple[tuple[TInvestBondEventEvidence, ...], ...],
) -> tuple[TInvestBondEventEvidence, ...]:
    """Replay adjacent event windows while preserving differing revisions."""

    return _MergeWindowPages(
        windows,
        pages,
        _CheckEvents,
        lambda item: (item.event_at, item.event_type, item.event_number),
    )


def MergeAccruedInterestWindows(
    windows: tuple[BondEvidenceWindow, ...],
    pages: tuple[tuple[TInvestAccruedInterestEvidence, ...], ...],
) -> tuple[TInvestAccruedInterestEvidence, ...]:
    """Replay adjacent accrual windows without inventing a daily series."""

    return _MergeWindowPages(
        windows,
        pages,
        _CheckAccruedInterests,
        lambda item: (item.observed_at,),
    )


def ReadBondCoupons(
    session: ConnectorSession,
    window: BondEvidenceWindow,
    *,
    evidence: tuple[TInvestCouponEvidence, ...] | None = None,
) -> tuple[TInvestCouponEvidence, ...]:
    """Use supplied coupons offline, or perform exactly one selected provider read."""

    _CheckWindowScope(session, window)

    if evidence is None:
        evidence = session.Invoke(READ_BOND_COUPONS, window)

    return _CheckCoupons(window, evidence)


def ReadBondEvents(
    session: ConnectorSession,
    window: BondEvidenceWindow,
    *,
    evidence: tuple[TInvestBondEventEvidence, ...] | None = None,
) -> tuple[TInvestBondEventEvidence, ...]:
    """Use supplied events offline, or perform exactly one unfiltered provider read."""

    _CheckWindowScope(session, window)

    if evidence is None:
        evidence = session.Invoke(READ_BOND_EVENTS, window)

    return _CheckEvents(window, evidence)


def ReadAccruedInterests(
    session: ConnectorSession,
    window: BondEvidenceWindow,
    *,
    evidence: tuple[TInvestAccruedInterestEvidence, ...] | None = None,
) -> tuple[TInvestAccruedInterestEvidence, ...]:
    """Use supplied accruals offline, or perform exactly one selected provider read."""

    _CheckWindowScope(session, window)

    if evidence is None:
        evidence = session.Invoke(READ_ACCRUED_INTERESTS, window)

    return _CheckAccruedInterests(window, evidence)


def OpenTInvestBondEvents(
    config: SessionConfig,
    transport_factory: Callable[[SessionConfig], TInvestBondEvidenceTransport],
) -> ConnectorSession:
    """Bind three bounded read operations without catalogue loads or trading access."""

    if not isinstance(config, SessionConfig):
        raise TypeError("expected a connector session configuration")

    if config.account.provider != _PROVIDER:
        raise ValueError("expected a T-Invest session")

    _ValidateEndpoint(config)
    base = config.endpoint.rstrip("/") + "/"
    transport = transport_factory(config)

    def Coupons(window: BondEvidenceWindow) -> tuple[TInvestCouponEvidence, ...]:
        """Dispatch one exact coupon window and validate the returned coverage."""

        _CheckWindowScope(session, window)
        payload = transport.Post(base + _COUPONS_ROUTE, window.Body())
        evidence = DecodeBondCoupons(
            payload,
            instrument_id=window.instrument_id,
            accepted_ids=window.accepted_ids,
        )

        return _CheckCoupons(window, evidence)

    def Events(window: BondEvidenceWindow) -> tuple[TInvestBondEventEvidence, ...]:
        """Dispatch one unfiltered event window and retain every reported type."""

        _CheckWindowScope(session, window)
        payload = transport.Post(base + _EVENTS_ROUTE, window.Body())
        evidence = DecodeBondEvents(
            payload,
            instrument_id=window.instrument_id,
            accepted_ids=window.accepted_ids,
        )

        return _CheckEvents(window, evidence)

    def Accrued(
        window: BondEvidenceWindow,
    ) -> tuple[TInvestAccruedInterestEvidence, ...]:
        """Dispatch one accrual window using the explicit bond denomination."""

        _CheckWindowScope(session, window)
        payload = transport.Post(base + _ACCRUED_ROUTE, window.Body())
        evidence = DecodeAccruedInterests(
            payload,
            instrument_id=window.instrument_id,
            currency=window.currency,
        )

        return _CheckAccruedInterests(window, evidence)

    session = ConnectorSession(
        config,
        (
            READ_BOND_COUPONS.Bind(Coupons),
            READ_BOND_EVENTS.Bind(Events),
            READ_ACCRUED_INTERESTS.Bind(Accrued),
        ),
        close=transport.Close,
    )

    return session
