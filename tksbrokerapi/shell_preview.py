"""Build the same immutable, credential-free order review for REPL and TUI hosts.

The selected session supplies one coherent observation. Only its public
projection is for display. A preview never calls a connector or grants access.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, Inexact, localcontext

from tksbrokerapi.connectors.contract import AccountRef
from tksbrokerapi.domain.money import CleanBondValue, Money, OrderCharges, Quotation
from tksbrokerapi.execution import InstrumentTerms, OrderIntent, ValidateOrder
from tksbrokerapi.projections import Projection


@dataclass(frozen=True, slots=True, repr=False)
class Cancellation:
    """Identify one still-open order and its latest observed remaining size in lots."""

    account: AccountRef
    instrument_id: str
    request_id: str
    order_id: str
    remaining_lots: int
    order_revision: int


@dataclass(frozen=True, slots=True, repr=False)
class ReviewSnapshot:
    """Capture one authorized selection with a unique session ID and monotone revision.

    Supply a fresh native price estimate for market/stop orders or the exact
    requested limit otherwise. Fees and accrued interest are totals, nominal
    is per bond. The provider adapter must mark ambiguous lookups incomplete.
    """

    account: AccountRef
    session_id: str
    revision: int
    observed_at: datetime
    valid_until: datetime
    complete: bool
    terms: InstrumentTerms
    action: OrderIntent | Cancellation
    price: Quotation | None = None
    charges: OrderCharges | None = None
    nominal: Money | None = None
    protection: OrderIntent | None = None


@dataclass(frozen=True, slots=True)
class OrderPreview:
    """Keep the original confirmation evidence private to the terminal controller."""

    snapshot: ReviewSnapshot = field(repr=False)
    display: Projection

    def RequireCurrent(self, current: ReviewSnapshot, now: datetime) -> None:
        """Revalidate all inputs and recompute the display before confirmation."""

        if PreviewOrder(current, now) != self:
            raise ValueError("review changed, preview again")


def _Key(value: str) -> str:
    """Reject ambiguous identities and control characters without echoing input."""

    if type(value) is not str or not value or value.strip() != value or not value.isprintable():
        raise ValueError("expected an explicit identifier")

    return value


def _Instant(value: datetime) -> datetime:
    """Compare real instants across clocks and daylight-saving transitions."""

    if type(value) is not datetime or value.utcoffset() is None:
        raise ValueError("expected an aware observation time")

    return value.astimezone(UTC)


def _Clean(snapshot: ReviewSnapshot, price: Quotation, units: int) -> Money:
    """Convert native prices to clean settlement amounts without ambient rounding."""

    if type(snapshot.nominal) is Money:
        return CleanBondValue(price, snapshot.nominal, units=units)

    if snapshot.nominal is not None or price.value <= 0:
        raise ValueError("invalid nominal or price")

    with localcontext() as context:
        context.prec = len(price.value.as_tuple().digits) + len(str(units))
        context.traps[Inexact] = True
        return Money(price.value * units, price.unit)


def _Submission(snapshot: ReviewSnapshot, order: OrderIntent, now: datetime) -> dict[str, object]:
    """Apply the shared tick/lot/expiry policy and keep native stop units visible."""

    ValidateOrder(order, snapshot.terms, now)
    _Key(order.request_id)
    price, charges = snapshot.price, snapshot.charges

    if (
        type(price) is not Quotation or type(charges) is not OrderCharges
        or charges.estimated_fee is None or charges.posted_fee is not None
        or (order.limit is not None and price.value != order.limit)
        or (snapshot.nominal is None) != (charges.accrued_interest is None)
    ):
        raise ValueError("missing or inconsistent settlement evidence")

    units = order.lots * order.lot_size
    clean = _Clean(snapshot, price, units)
    interest = charges.accrued_interest

    if interest is not None and interest.currency != clean.currency:
        raise ValueError("accrued interest currency mismatch")

    stop = snapshot.protection

    if stop is not None:
        ValidateOrder(stop, snapshot.terms, now)

        if (
            stop.side == order.side or stop.lots != order.lots or stop.trigger is None
            or _Key(stop.request_id) == order.request_id
        ):
            raise ValueError("invalid protective stop")

    return {
        "action": "submit", "side": order.side, "kind": order.kind, "lots": order.lots, "units": units,
        "price": price.value, "price_unit": price.unit, "estimated_price": order.limit is None,
        "limit": order.limit, "trigger": order.trigger, "expires_at": order.expires_at,
        "clean": clean.amount, "currency": clean.currency, "interest": interest.amount if interest else None,
        "estimated_fee": charges.estimated_fee.amount, "fee_currency": charges.estimated_fee.currency,
        "protection": None if stop is None else {
            "side": stop.side, "kind": stop.kind, "lots": stop.lots, "trigger": stop.trigger,
            "limit": stop.limit, "price_unit": price.unit, "expires_at": stop.expires_at,
        },
    }


def PreviewOrder(snapshot: ReviewSnapshot, now: datetime) -> OrderPreview:
    """Return a review or reject stale, inconsistent or incomplete evidence locally."""

    if (
        type(snapshot) is not ReviewSnapshot or snapshot.complete is not True
        or type(snapshot.account) is not AccountRef or type(snapshot.terms) is not InstrumentTerms
        or type(snapshot.revision) is not int or snapshot.revision < 0
        or not _Instant(snapshot.observed_at) <= _Instant(now) < _Instant(snapshot.valid_until)
        or _Instant(snapshot.terms.valid_until) <= _Instant(now)
    ):
        raise ValueError("stale or incomplete order snapshot")

    _Key(snapshot.session_id)
    account, action, terms = snapshot.account, snapshot.action, snapshot.terms
    key = _Key(account.account_id)
    masked = "***" + (key[-3:] if len(key) > 3 and key.isascii() else "")
    fields: dict[str, object] = {
        "provider": _Key(account.provider), "environment": account.environment.value, "account": masked,
        "revision": snapshot.revision, "observed_at": snapshot.observed_at,
        "instrument": _Key(terms.instrument_id), "lot_size": terms.lot_size,
    }

    if type(action) is OrderIntent:
        fields.update(_Submission(snapshot, action, now))

    elif type(action) is Cancellation:
        if (
            action.account != account or action.instrument_id != terms.instrument_id
            or type(terms.lot_size) is not int or terms.lot_size < 1
            or type(action.remaining_lots) is not int or action.remaining_lots < 1
            or type(action.order_revision) is not int or action.order_revision < 0
            or any(value is not None for value in (snapshot.price, snapshot.charges, snapshot.nominal, snapshot.protection))
            or _Key(action.request_id) == _Key(action.order_id)
        ):
            raise ValueError("invalid cancellation evidence")

        fields.update(
            action="cancel", order_id=action.order_id, order_revision=action.order_revision,
            remaining_lots=action.remaining_lots, remaining_units=action.remaining_lots * terms.lot_size,
        )

    else:
        raise ValueError("unsupported action")

    return OrderPreview(snapshot, Projection("order-preview", fields))
