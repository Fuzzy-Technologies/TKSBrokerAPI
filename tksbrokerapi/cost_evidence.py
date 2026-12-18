"""Normalize read-only cost evidence without pricing or execution side effects.

Broker previews, portfolio marks, current tariff names and posted charges have
different finality.  This module preserves that distinction and the account,
environment, source and observation time of every value.  It owns no network
client and never infers a historical fee from a current tariff.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Context, Decimal, Inexact, InvalidOperation, Overflow
from enum import StrEnum
from typing import Final

from tksbrokerapi.connectors.contract import AccountRef, Capability, Operation
from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney, DecodeQuotation
from tksbrokerapi.domain.money import Money, Quotation


class EvidenceStatus(StrEnum):
    """Availability of one value, distinct from a numeric zero."""

    OBSERVED = "observed"
    UNAVAILABLE = "unavailable"
    UNSUPPORTED = "unsupported"
    STALE = "stale"


class TradeSide(StrEnum):
    """Direction used by a read-only price preview."""

    BUY = "buy"
    SELL = "sell"


class FeeFinality(StrEnum):
    """Semantic stage of a broker fee observation."""

    ESTIMATE = "estimate"
    PROVISIONAL = "provisional"
    POSTED = "posted"


@dataclass(frozen=True, slots=True)
class EvidenceScope:
    """Provenance shared by values from one coherent provider read."""

    account: AccountRef
    source: str
    observed_at: datetime
    revision: str | None = None

    def __post_init__(self) -> None:
        """Require a provider-scoped UTC observation and optional revision."""

        if not isinstance(self.account, AccountRef):
            raise TypeError("cost evidence requires an account scope")

        if not isinstance(self.source, str) or not self.source or self.source != self.source.strip():
            raise ValueError("cost evidence source must be present")

        if not isinstance(self.observed_at, datetime) or self.observed_at.utcoffset() != timedelta(0):
            raise ValueError("cost evidence time must be in UTC")

        if self.revision is not None and (
            not isinstance(self.revision, str) or not self.revision or self.revision != self.revision.strip()
        ):
            raise ValueError("cost evidence revision must be present when supplied")


@dataclass(frozen=True, slots=True)
class Evidence[Value]:
    """One typed value with explicit absence, age and confidence semantics."""

    status: EvidenceStatus
    scope: EvidenceScope
    value: Value | None = None
    confidence: Decimal | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        """Never turn missing evidence into a value or an observed zero."""

        if not isinstance(self.status, EvidenceStatus) or not isinstance(self.scope, EvidenceScope):
            raise TypeError("cost evidence requires a status and scope")

        if self.status is EvidenceStatus.OBSERVED:
            if self.value is None:
                raise ValueError("observed evidence requires a value")
        elif self.value is not None:
            raise ValueError("unavailable, unsupported or stale evidence cannot expose a value")

        if self.confidence is not None and (
            not isinstance(self.confidence, Decimal)
            or not self.confidence.is_finite()
            or not Decimal(0) <= self.confidence <= Decimal(1)
        ):
            raise ValueError("evidence confidence must be a finite value from zero to one")

        if self.reason is not None and (
            not isinstance(self.reason, str) or not self.reason or self.reason != self.reason.strip()
        ):
            raise ValueError("evidence reason must be present when supplied")


@dataclass(frozen=True, slots=True)
class PortfolioCostEvidence:
    """Position marks whose units remain independent and may be unavailable."""

    instrument_id: str
    average_price: Evidence[Money]
    fifo_price: Evidence[Money]
    accrued_interest: Evidence[Money]
    expected_yield: Evidence[Quotation]
    portfolio_percent: Evidence[Quotation]

    def __post_init__(self) -> None:
        """Reject mixed account or observation scope in one position row."""

        if not isinstance(self.instrument_id, str) or not self.instrument_id.strip():
            raise ValueError("portfolio cost evidence requires an instrument ID")

        values = (self.average_price, self.fifo_price, self.accrued_interest, self.expected_yield, self.portfolio_percent)
        if not all(isinstance(value, Evidence) for value in values):
            raise TypeError("portfolio cost fields must be typed evidence")

        scopes = {value.scope for value in values}
        if len(scopes) != 1:
            raise ValueError("portfolio cost fields must share one coherent scope")


@dataclass(frozen=True)
class PreviewRequest:
    """Identity and economics of the order being previewed, never submitted."""

    # Keep the original field order for saved previews. The private selections are local evidence.
    __slots__ = ("instrument_id", "side", "lots", "limit_price", "_exit_context", "_bond_selection")  # noqa: RUF023

    instrument_id: str
    side: TradeSide
    lots: int
    limit_price: Quotation

    def __getstate__(self) -> list[object]:
        """Retain the binding when a previously applied quote is copied."""

        return [getattr(self, name, None) for name in self.__slots__]

    def __setstate__(self, state: list[object]) -> None:
        """Accept snapshots saved before the optional exit bindings were added."""

        if hasattr(self, "instrument_id") or len(state) not in (4, 5, 6):
            raise ValueError("invalid preview request state")

        for name, value in zip(self.__slots__, state):
            object.__setattr__(self, name, value)

        self.__post_init__()

    def __post_init__(self) -> None:
        """Require an explicit positive lot count and positive limit price."""

        if not isinstance(self.instrument_id, str) or not self.instrument_id.strip():
            raise ValueError("preview requires an instrument ID")
        if not isinstance(self.side, TradeSide):
            raise TypeError("preview side must be a TradeSide")
        if type(self.lots) is not int or self.lots <= 0:
            raise ValueError("preview lots must be a positive integer")
        if not isinstance(self.limit_price, Quotation) or self.limit_price.value <= 0:
            raise ValueError("preview limit price must be positive")


@dataclass(frozen=True, slots=True)
class FeeComponent:
    """A diagnostic preview component already represented by the aggregate fee."""

    name: str
    amount: Money

    def __post_init__(self) -> None:
        """Reject negative costs and unnamed provider components."""

        if not isinstance(self.name, str) or not self.name or self.name != self.name.strip():
            raise ValueError("fee component requires a name")
        if not isinstance(self.amount, Money) or self.amount.amount < 0:
            raise ValueError("fee component must be a nonnegative amount")


@dataclass(frozen=True, slots=True)
class OrderPricePreview:
    """Read-only broker preview with its aggregate estimate kept authoritative.

    Components are diagnostic parts of ``estimated_fee``.  They are never added
    to it.  A RUB equivalent or another currency representation belongs in a
    separate provider extension and is not another charge.

    Bond accrual is the unscaled amount as reported. Neither a per-unit basis
    nor an order-wide basis can be inferred from its presence. The optional
    nominal conversion ratio is evidence only and does not change any amount.
    """

    request: PreviewRequest
    scope: EvidenceScope
    clean_amount: Money
    total_amount: Money
    estimated_fee: Money
    components: tuple[FeeComponent, ...] = ()
    accrued_interest: Money | None = None
    nominal_conversion_rate: Quotation | None = None

    def __post_init__(self) -> None:
        """Require nonnegative amounts in one settlement currency."""

        if not isinstance(self.request, PreviewRequest) or not isinstance(self.scope, EvidenceScope):
            raise TypeError("preview requires a request and evidence scope")
        amounts = (self.clean_amount, self.total_amount, self.estimated_fee)
        if not all(isinstance(amount, Money) and amount.amount >= 0 for amount in amounts):
            raise ValueError("preview monetary values must be nonnegative")
        currency = self.total_amount.currency
        if any(amount.currency != currency for amount in amounts):
            raise ValueError("preview amounts must use one settlement currency")
        if self.accrued_interest is not None and (
            not isinstance(self.accrued_interest, Money)
            or self.accrued_interest.amount < 0
            or self.accrued_interest.currency != currency
        ):
            raise ValueError("preview accrued interest must use the settlement currency")

        if self.nominal_conversion_rate is not None and (
            not isinstance(self.nominal_conversion_rate, Quotation)
            or self.nominal_conversion_rate.unit != "ratio"
            or self.nominal_conversion_rate.value <= 0
        ):
            raise ValueError("preview nominal conversion rate must be a positive ratio")

        if not isinstance(self.components, tuple) or not all(isinstance(row, FeeComponent) for row in self.components):
            raise TypeError("preview fee components must be immutable")
        if any(row.amount.currency != currency for row in self.components):
            raise ValueError("preview fee components must use the settlement currency")
        if any(row.amount.amount > self.estimated_fee.amount for row in self.components):
            raise ValueError("preview fee component exceeds the aggregate commission")

    @property
    def EstimatedCharge(self) -> Money:
        """Return the provider aggregate without summing diagnostic components."""

        return self.estimated_fee

    def _BondAccrual(self, units: int) -> Money:
        """Resolve the order-wide accrual from an explicit value and the broker total."""

        accrued = self.accrued_interest

        if accrued is None:
            raise ValueError("a bond preview requires explicit accrued interest")

        context = Context(prec=80, traps=[Inexact, InvalidOperation, Overflow])
        gross = context.subtract(self.total_amount.amount, self.clean_amount.amount)
        fee = self.estimated_fee.amount
        residual = context.add(gross, fee) if self.request.side is TradeSide.SELL else context.subtract(gross, fee)

        if residual == accrued.amount:
            return accrued

        if residual == context.multiply(accrued.amount, Decimal(units)):
            return Money(residual, accrued.currency)

        raise ValueError("bond accrued interest does not reconcile to the preview total")


@dataclass(frozen=True, slots=True)
class TariffEvidence:
    """Current tariff context that is never historical commission evidence."""

    name: str
    scope: EvidenceScope

    def __post_init__(self) -> None:
        """Reject an empty current tariff label."""

        if not isinstance(self.name, str) or not self.name or self.name != self.name.strip():
            raise ValueError("tariff name must be present")
        if not isinstance(self.scope, EvidenceScope):
            raise TypeError("tariff requires evidence scope")


@dataclass(frozen=True, slots=True)
class CommissionEvidence:
    """One versioned fee observation for a logical order."""

    account: AccountRef
    order_key: str
    event_key: str
    revision: int
    amount: Money | None
    finality: FeeFinality
    observed_at: datetime
    replaces: str | None = None

    def __post_init__(self) -> None:
        """Preserve missing, provisional zero and confirmed zero separately."""

        if not isinstance(self.account, AccountRef):
            raise TypeError("commission requires an account scope")
        if any(not isinstance(value, str) or not value or value != value.strip() for value in (self.order_key, self.event_key)):
            raise ValueError("commission requires order and event identities")
        if type(self.revision) is not int or self.revision < 0:
            raise ValueError("commission revision must be a nonnegative integer")
        if self.amount is not None and (not isinstance(self.amount, Money) or self.amount.amount < 0):
            raise ValueError("commission must be an optional nonnegative amount")
        if not isinstance(self.finality, FeeFinality):
            raise TypeError("commission finality must be explicit")
        if self.finality is FeeFinality.POSTED and self.amount is None:
            raise ValueError("posted commission requires an amount, including explicit zero")
        if not isinstance(self.observed_at, datetime) or self.observed_at.utcoffset() != timedelta(0):
            raise ValueError("commission time must be in UTC")
        if self.replaces is not None and (
            not isinstance(self.replaces, str)
            or not self.replaces
            or self.replaces != self.replaces.strip()
            or self.replaces == self.event_key
        ):
            raise ValueError("replacement must identify another event")


@dataclass(frozen=True, slots=True)
class CommissionPage:
    """One cursor page with explicit completion and immutable normalized rows."""

    request_cursor: str | None
    next_cursor: str | None
    has_next: bool
    rows: tuple[CommissionEvidence, ...]

    def __post_init__(self) -> None:
        """Reject a page that cannot prove cursor continuation or completion."""

        if self.request_cursor is not None and (
            not isinstance(self.request_cursor, str)
            or not self.request_cursor
            or self.request_cursor != self.request_cursor.strip()
        ):
            raise ValueError("history request cursor must be present when supplied")
        if type(self.has_next) is not bool or not isinstance(self.rows, tuple):
            raise TypeError("history page requires a completion flag and immutable rows")
        if not all(isinstance(row, CommissionEvidence) for row in self.rows):
            raise TypeError("history page contains invalid commission evidence")
        if self.next_cursor is not None and (
            not isinstance(self.next_cursor, str) or not self.next_cursor or self.next_cursor != self.next_cursor.strip()
        ):
            raise ValueError("history continuation cursor must be present")
        if self.has_next != (self.next_cursor is not None):
            raise ValueError("history page cursor contradicts its completion flag")


def _ValidateCommissionRows(rows: tuple[CommissionEvidence, ...]) -> None:
    """Reject ambiguous revisions and malformed replacement graphs."""

    by_event = {row.event_key: row for row in rows}
    by_revision: set[tuple[str, int]] = set()
    for row in rows:
        revision_key = row.order_key, row.revision
        if revision_key in by_revision:
            raise ValueError("two commission events claim one order revision")
        by_revision.add(revision_key)

    for row in rows:
        path: set[str] = set()
        current = row
        while current.replaces is not None:
            if current.event_key in path:
                raise ValueError("commission replacement graph contains a cycle")
            path.add(current.event_key)
            replaced = by_event.get(current.replaces)
            if replaced is None:
                raise ValueError("replacement refers to an unknown event")
            current = replaced

        if row.replaces is not None:
            replaced = by_event[row.replaces]
            if replaced.order_key != row.order_key or replaced.revision >= row.revision:
                raise ValueError("replacement must advance the same logical order")


@dataclass(frozen=True, slots=True)
class CommissionHistory:
    """Complete replay result with exact overlaps retained as duplicate evidence."""

    account: AccountRef
    rows: tuple[CommissionEvidence, ...]
    duplicate_events: tuple[str, ...]

    def __post_init__(self) -> None:
        """Require an immutable account-scoped result with unique events."""

        if not isinstance(self.account, AccountRef):
            raise TypeError("commission history requires an account scope")
        if not isinstance(self.rows, tuple) or not isinstance(self.duplicate_events, tuple):
            raise TypeError("commission history must be immutable")
        if any(not isinstance(row, CommissionEvidence) or row.account != self.account for row in self.rows):
            raise ValueError("commission history contains foreign or invalid evidence")
        identities = [row.event_key for row in self.rows]
        if len(identities) != len(set(identities)):
            raise ValueError("commission history event identities must be unique")
        _ValidateCommissionRows(self.rows)
        order_currencies: dict[str, set[str]] = {}
        for row in self.rows:
            if row.amount is not None:
                order_currencies.setdefault(row.order_key, set()).add(row.amount.currency)
        if any(len(currencies) != 1 for currencies in order_currencies.values()):
            raise ValueError("commission history changes currency for one order")
        if any(not isinstance(event, str) or event not in identities for event in self.duplicate_events):
            raise ValueError("commission history duplicate evidence must identify a retained event")

    def Latest(self, order_key: str) -> CommissionEvidence | None:
        """Return the newest observation; a posted revision outranks no older row."""

        if not isinstance(order_key, str) or not order_key or order_key != order_key.strip():
            raise ValueError("commission history requires a canonical order key")
        rows = [row for row in self.rows if row.order_key == order_key]
        return max(rows, key=lambda row: row.revision) if rows else None


def ReplayCommissionHistory(account: AccountRef, pages: Iterable[CommissionPage]) -> CommissionHistory:
    """Replay a complete cursor chain and reject contradictory overlaps.

    Exact page overlaps are reported once in ``duplicate_events``.  A new event
    at a newer revision remains distinct, including an explicit replacement.
    Conflicting copies of an event or two events claiming one order revision
    make the history unresolved rather than selecting the last page.
    """

    if not isinstance(account, AccountRef):
        raise TypeError("history requires an account scope")
    pages = tuple(pages)
    if not pages:
        raise ValueError("history replay requires a completed first page")

    cursor: str | None = None
    by_event: dict[str, CommissionEvidence] = {}
    by_revision: dict[tuple[str, int], str] = {}
    order_currencies: dict[str, str] = {}
    duplicates: list[str] = []

    for index, page in enumerate(pages):
        if not isinstance(page, CommissionPage) or page.request_cursor != cursor:
            raise ValueError("history cursor chain is incomplete or out of order")
        if index < len(pages) - 1 and not page.has_next:
            raise ValueError("history contains pages after a completed response")
        if index == len(pages) - 1 and page.has_next:
            raise ValueError("history replay ended before completion")

        for row in page.rows:
            if row.account != account:
                raise ValueError("history row belongs to another account")
            if row.amount is not None:
                previous_currency = order_currencies.setdefault(row.order_key, row.amount.currency)
                if previous_currency != row.amount.currency:
                    raise ValueError("commission history changes currency for one order")
            previous = by_event.get(row.event_key)
            if previous is not None:
                if previous != row:
                    raise ValueError("overlapping history changed an existing event")
                duplicates.append(row.event_key)
                continue
            key = row.order_key, row.revision
            if key in by_revision:
                raise ValueError("two commission events claim one order revision")
            by_event[row.event_key] = row
            by_revision[key] = row.event_key

        cursor = page.next_cursor

    for row in by_event.values():
        path: set[str] = set()
        current = row
        while current.replaces is not None:
            if current.event_key in path:
                raise ValueError("commission replacement graph contains a cycle")
            path.add(current.event_key)
            replaced = by_event.get(current.replaces)
            if replaced is None:
                raise ValueError("replacement refers to an unknown event")
            current = replaced

        if row.replaces is not None:
            replaced = by_event[row.replaces]
            if replaced.order_key != row.order_key or replaced.revision >= row.revision:
                raise ValueError("replacement must advance the same logical order")

    rows = tuple(sorted(by_event.values(), key=lambda row: (row.observed_at, row.order_key, row.revision, row.event_key)))
    return CommissionHistory(account, rows, tuple(duplicates))


def ResolveCommission(
    history: CommissionHistory,
    order_key: str,
    *,
    estimate: Money | None = None,
    scenario_rate: Decimal | None = None,
    notional: Money | None = None,
) -> CommissionEvidence | Money | None:
    """Prefer the newest posted charge; estimates and scenarios never rewrite it."""

    if (
        not isinstance(history, CommissionHistory)
        or not isinstance(order_key, str)
        or not order_key
        or order_key != order_key.strip()
    ):
        raise ValueError("commission resolution requires history and an order key")
    rows = [row for row in history.rows if row.order_key == order_key]
    posted = [row for row in rows if row.finality is FeeFinality.POSTED]
    if posted:
        return max(posted, key=lambda row: row.revision)
    latest = max(rows, key=lambda row: row.revision) if rows else None
    observed_currency = next((row.amount.currency for row in rows if row.amount is not None), None)
    if estimate is not None:
        if not isinstance(estimate, Money) or estimate.amount < 0:
            raise ValueError("commission estimate must be nonnegative money")
        if observed_currency is not None and estimate.currency != observed_currency:
            raise ValueError("commission estimate changes the observed order currency")
        return estimate
    if scenario_rate is None:
        return latest
    if (
        not isinstance(scenario_rate, Decimal) or not scenario_rate.is_finite() or scenario_rate < 0
        or not isinstance(notional, Money) or notional.amount < 0
    ):
        raise ValueError("scenario commission needs a nonnegative rate and notional")
    if observed_currency is not None and notional.currency != observed_currency:
        raise ValueError("commission scenario changes the observed order currency")
    context = Context(prec=80, traps=[Inexact, InvalidOperation, Overflow])
    return Money(context.multiply(notional.amount, scenario_rate), notional.currency)


def ObservedCommissionRate(posted: Money, notional: Money) -> Decimal:
    """Measure an observed decimal rate without treating it as a tariff rule."""

    if not isinstance(posted, Money) or not isinstance(notional, Money) or posted.currency != notional.currency:
        raise ValueError("posted commission and notional must use one currency")
    if posted.amount < 0 or notional.amount <= 0:
        raise ValueError("use a nonnegative commission and positive notional")
    return Context(prec=34).divide(posted.amount, notional.amount)


def _PreviewRecord(raw: object, field: str) -> Mapping[str, object]:
    """Reject missing records and embedded provider errors before reading amounts."""

    if not isinstance(raw, Mapping):
        raise TypeError(f"T-Invest preview requires {field}")

    if "code" in raw or "error" in raw:
        raise RuntimeError(f"T-Invest returned a preview error in {field}")

    return raw


def _MoneyValue(raw: object, field: str) -> Money:
    """Apply the exact T-Invest wire codec independently of caller decimal precision."""

    record = _PreviewRecord(raw, field)

    if record.keys() - {"currency", "units", "nano"}:
        raise ValueError(f"unexpected fields in T-Invest {field}")

    try:
        return DecodeMoney({"units": 0, "nano": 0, **record})

    except ValueError as error:
        raise ValueError(f"T-Invest {field} must use consistent integer billionths and a currency") from error


def _PreviewQuotation(raw: object, field: str, unit: str) -> Quotation:
    """Decode a present ProtoJSON quotation, with zero defaults for omitted scalars."""

    record = _PreviewRecord(raw, field)

    if record.keys() - {"units", "nano"}:
        raise ValueError(f"unexpected fields in T-Invest {field}")

    return DecodeQuotation({"units": 0, "nano": 0, **record}, unit=unit)


def _BondPreview(
    payload: Mapping[str, object], *, same_currency: bool,
) -> tuple[Money | None, Quotation | None]:
    """Read ExtraBond once and reconcile the earlier flat accrual representation."""

    accrued = _MoneyValue(payload["aciValue"], "aciValue") if payload.get("aciValue") is not None else None

    if payload.get("extraBond") is None:
        return accrued, None

    bond = _PreviewRecord(payload["extraBond"], "extraBond")

    if bond.keys() - {"aciValue", "nominalConversionRate"}:
        raise ValueError("unexpected fields in T-Invest extraBond")

    if bond.get("aciValue") is not None:
        nested = _MoneyValue(bond["aciValue"], "extraBond.aciValue")

        if accrued is not None and accrued != nested:
            raise ValueError("conflicting T-Invest aciValue and extraBond.aciValue")

        accrued = nested

    if "nominalConversionRate" not in bond:
        return accrued, None

    conversion = _PreviewQuotation(bond["nominalConversionRate"], "extraBond.nominalConversionRate", "ratio")
    return accrued, None if same_currency and conversion.value == 0 else conversion


def DecodeTInvestOrderPreview(
    request: PreviewRequest,
    payload: Mapping[str, object],
    scope: EvidenceScope,
    *,
    require_lots: bool = False,
    bond_cash_price: Quotation | None = None,
) -> OrderPricePreview:
    """Normalize GetOrderPrice and keep the aggregate fee provisional.

    Set ``require_lots=True`` for fresh responses. Legacy snapshots may omit
    the echo or store only a flat accrual. Every supplied count must match
    the request as a positive int64. Fresh bond accruals require extraBond.
    A supplied RUB equivalent must agree with a RUB-denominated commission.
    A confirmed bond cash price supplies the unit of a fresh price echo.
    """

    if not isinstance(request, PreviewRequest) or not isinstance(scope, EvidenceScope):
        raise TypeError("T-Invest preview requires a request and evidence scope")

    if scope.account.provider != "t-invest":
        raise ValueError("T-Invest preview requires a T-Invest account scope")

    if not isinstance(payload, Mapping) or "code" in payload or "error" in payload:
        raise RuntimeError("T-Invest returned an order-price preview error")

    if type(require_lots) is not bool:
        raise TypeError("require_lots must be a boolean")

    if request.lots >= 2 ** 63:
        raise ValueError("T-Invest lotsRequested must fit a positive int64")

    if require_lots or "lotsRequested" in payload:
        lots = payload.get("lotsRequested")

        if type(lots) not in (int, str) or lots not in (request.lots, str(request.lots)):
            raise ValueError("T-Invest lotsRequested must match the requested lot count")

    if "price" in payload:
        expected = bond_cash_price or request.limit_price
        if _PreviewQuotation(payload["price"], "price", expected.unit) != expected:
            raise ValueError("unexpected T-Invest preview price")

    if payload.get("extraBond") is not None and payload.get("extraFuture") is not None:
        raise ValueError("T-Invest preview contains conflicting instrument extensions")

    if require_lots and payload.get("aciValue") is not None:
        bond = payload.get("extraBond")

        if not isinstance(bond, Mapping) or bond.get("aciValue") is None:
            raise ValueError("a fresh T-Invest bond accrual requires extraBond.aciValue")

    clean = _MoneyValue(payload.get("initialOrderAmount"), "initialOrderAmount")
    total = _MoneyValue(payload.get("totalOrderAmount"), "totalOrderAmount")
    aggregate = _MoneyValue(payload.get("executedCommission"), "executedCommission")

    if payload.get("executedCommissionRub") is not None:
        # A converted fee is diagnostic. Charge the settlement amount only once.
        converted = _MoneyValue(payload["executedCommissionRub"], "executedCommissionRub")

        if (
            converted.currency != "RUB" or converted.amount < 0
            or (aggregate.currency == "RUB" and converted != aggregate)
        ):
            raise ValueError("inconsistent T-Invest executedCommissionRub")

    if bond_cash_price is not None and (
        request.limit_price.unit != "percent" or bond_cash_price.unit != clean.currency
    ):
        raise ValueError("T-Invest bond preview currency differs from the verified terms")

    accrued, conversion = _BondPreview(payload, same_currency=bond_cash_price is not None)
    components: list[FeeComponent] = []

    for wire_name, name in (
        ("serviceCommission", "service"),
        ("dealCommission", "deal"),
        ("extraBondCommission", "bond"),
    ):
        if payload.get(wire_name) is not None:
            components.append(FeeComponent(name, _MoneyValue(payload[wire_name], wire_name)))

    return OrderPricePreview(request, scope, clean, total, aggregate, tuple(components), accrued, conversion)


READ_COST_EVIDENCE: Final[Operation[None, tuple[PortfolioCostEvidence, ...]]] = Operation(
    "read_cost_evidence", Capability.COSTS
)
PREVIEW_ORDER_COST: Final[Operation[PreviewRequest, OrderPricePreview]] = Operation(
    "preview_order_cost", Capability.COSTS
)
READ_CURRENT_TARIFF: Final[Operation[None, TariffEvidence]] = Operation("read_current_tariff", Capability.COSTS)
READ_COMMISSION_HISTORY: Final[Operation[None, CommissionHistory]] = Operation(
    "read_commission_history", Capability.COSTS
)
