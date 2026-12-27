"""Read-only, account-scoped exit scenarios for normalized portfolio snapshots."""

from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, is_dataclass, replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from types import MappingProxyType
from typing import Self

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
    PortfolioPosition,
    PortfolioSnapshot,
)
from tksbrokerapi.cost_evidence import (
    EvidenceScope,
    FeeComponent,
    OrderPricePreview,
    PreviewRequest,
    TradeSide,
)
from tksbrokerapi.domain.money import FxRate, Money, OrderCharges, Quotation
from tksbrokerapi.domain.rounding import CurrencyRule
from tksbrokerapi.exit_profit import (
    BrokerMark,
    EstimateExitProfit,
    ExitBasis,
    ExitOrigin,
    ExitReceipt,
    ExitResult,
    ExitSale,
    ExitStatus,
    SaleFee,
)
from tksbrokerapi.projections import Projection, QueryRows, View


@dataclass(frozen=True, slots=True)
class ExitSelection:
    """Supply evidence for exactly the requested whole lots under one primary identifier.

    Lot size is in instrument units. The allocated basis, hypothetical sale and
    optional observed broker mark must each cover the same selected units.
    """

    instrument: NativeIdentifier
    lots: int
    lot_size: int
    basis: ExitBasis | None
    sale: ExitSale | None
    broker_mark: BrokerMark | None = None

    def __post_init__(self) -> None:
        """Reject ambiguous quantities and mutable evidence before a portfolio read."""

        if not isinstance(self.instrument, NativeIdentifier):
            raise TypeError("expected a primary native identifier")

        if any(type(value) is not int or value <= 0 for value in (self.lots, self.lot_size)):
            raise ValueError("lots and lot size must be positive integers")

        if self.basis is not None and not isinstance(self.basis, ExitBasis):
            raise TypeError("expected an allocated exit basis")

        if self.basis is not None and self.basis.receipts is not None and not isinstance(self.basis.receipts, tuple):
            raise TypeError("receipts must be immutable")

        if self.sale is not None and not isinstance(self.sale, ExitSale):
            raise TypeError("expected an exit sale scenario")

        if self.broker_mark is not None and not isinstance(self.broker_mark, BrokerMark):
            raise TypeError("expected a broker mark")

    @property
    def units(self) -> int:
        """Return the requested instrument units independent of Decimal precision."""

        return self.lots * self.lot_size


class PreviewIssue(StrEnum):
    """Explain a missing provisional fee without disclosing transport details."""

    UNSUPPORTED = "preview_unsupported"
    UNAVAILABLE = "preview_unavailable"
    INVALID = "preview_invalid"
    STALE = "preview_stale"


@dataclass(frozen=True, slots=True)
class ExitRow:
    """Keep the request, an observed mark and independent scenario evidence."""

    selection: ExitSelection
    status: ExitStatus
    reasons: tuple[str, ...]
    result: ExitResult | None = None
    broker_mark: BrokerMark | None = None
    preview: OrderPricePreview | PreviewIssue | None = None

    def MissingFeeRequest(self) -> PreviewRequest | None:
        """Only quote scoped, priced holdings with no supplied sale fee."""

        result = self.result

        if (
            result is None or result.clean_sale is None or result.sale_fee is not None
            or not isinstance(result.sale.price, Quotation) or self.preview is not None
        ):
            return None

        return PreviewRequest(self.selection.instrument.value, TradeSide.SELL, self.selection.lots, result.sale.price)

    def WithPreview(
        self, snapshot: PortfolioSnapshot, preview: OrderPricePreview | PreviewIssue,
    ) -> Self:
        """Apply one aggregate estimate to this price only, never to the break-even search."""

        request = self.MissingFeeRequest()
        result = self.result

        if request is None or result is None:
            raise ValueError("no missing sale fee to preview")

        if type(preview) is OrderPricePreview:
            if type(preview.scope.observed_at) is not datetime or type(preview.scope.observed_at.tzinfo) is not timezone:
                return self.WithPreview(snapshot, PreviewIssue.INVALID)

            sale_at = result.sale.at.astimezone(UTC)

            if (
                preview.request != request or preview.scope.account != snapshot.account
                or preview.clean_amount != result.clean_sale
                or preview.estimated_fee.currency != result.basis.clean_cost.currency
                or (result.basis.kind is not InstrumentKind.BOND and (
                    preview.accrued_interest is not None or preview.nominal_conversion_rate is not None
                ))
            ):
                preview = PreviewIssue.INVALID

            elif (
                snapshot.observed_at.date() != sale_at.date()
                or not snapshot.observed_at <= _CanonicalTimestamp(preview.scope.observed_at) <= sale_at
            ):
                preview = PreviewIssue.STALE

            else:
                # Normalize the instant while retaining the civil date used by a fee schedule.
                scenario = replace(self.selection, sale=replace(result.sale, at=sale_at))
                context = (snapshot.observed_at, result.sale.at.date(), _PlanValue(scenario))
                original_context = getattr(preview.request, "_exit_context", None)

                if original_context is None:
                    bound = replace(preview.request)
                    object.__setattr__(bound, "_exit_context", context)
                    preview = replace(preview, request=bound)

                elif type(original_context) is not tuple or original_context != context:
                    preview = PreviewIssue.INVALID

        if isinstance(preview, PreviewIssue):
            return replace(self, preview=preview, reasons=(*self.reasons, preview.value))

        if type(preview) is not OrderPricePreview:
            raise TypeError("expected a normalized fee preview")

        accrued = result.sale.charges.accrued_interest

        if request.limit_price.unit == "percent":
            try:
                confirmed = preview._BondAccrual(self.selection.units)

            except (ValueError, ArithmeticError):
                return self.WithPreview(snapshot, PreviewIssue.INVALID)

            if accrued is not None and accrued != confirmed:
                return self.WithPreview(snapshot, PreviewIssue.INVALID)

            accrued = confirmed

        charges = replace(result.sale.charges, estimated_fee=preview.estimated_fee, accrued_interest=accrued)
        sale = replace(result.sale, charges=charges)
        priced = EstimateExitProfit(result.basis, sale, broker_mark=self.broker_mark)

        # A sale estimate may only use a broker total reconciled with the
        # independently priced proceeds. Never infer a fee from the difference.
        if priced.net_proceeds is not None and preview.total_amount != priced.net_proceeds:
            return self.WithPreview(snapshot, PreviewIssue.INVALID)

        return replace(self, result=priced, status=priced.status, reasons=priced.reasons, preview=preview)

    def Fields(self) -> Mapping[str, object]:
        """Label the assumed quote and separate pre-tax scenario P&L from any observed P&L."""

        item = self.selection
        result = self.result
        mark = self.broker_mark
        sale = result.sale if result else None
        quote = sale.price if sale and isinstance(sale.price, Quotation) else None

        scenario = {
            "sale_fee": result.sale_fee.amount if result and result.sale_fee else None,
            "net_proceeds": result.net_proceeds.amount if result and result.net_proceeds else None,
            "estimated_pretax_profit_loss": (
                result.exit_performance.profit_loss if result and result.exit_performance else None
            ),
        }

        return {
            "namespace": item.instrument.namespace, "instrument_id": item.instrument.value,
            "lots": item.lots, "lot_size": item.lot_size, "units": item.units,
            "status": self.status, "reasons": self.reasons,
            "sale_fee_origin": result.sale_fee_origin if result else None,
            "preview_at": self.preview.scope.observed_at if isinstance(self.preview, OrderPricePreview) else None,
            "price_origin": sale.origin if sale else None, "price_at": sale.at.astimezone(UTC) if sale else None,
            "assumed_price": quote.value if quote else None, "price_unit": quote.unit if quote else None,
            "broker_profit_loss": mark.profit_loss.amount if mark else None,
            "broker_currency": mark.profit_loss.currency if mark else None, "broker_at": mark.at if mark else None,
            "currency": result.basis.clean_cost.currency if result else None,
            **scenario,
            "rounded": CurrencyRule(result.basis.clean_cost.currency).Results(scenario) if result else None,
            "rounded_broker": CurrencyRule(mark.profit_loss.currency).Results({
                "broker_profit_loss": mark.profit_loss.amount,
            }) if mark else None,
        }


@dataclass(frozen=True, slots=True)
class PortfolioExits:
    """Retain the immutable observation for additional offline scenarios."""

    snapshot: PortfolioSnapshot
    rows: tuple[ExitRow, ...]
    _preview_signatures: tuple[object, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Remember an independent exact-value signature of every retained preview."""

        if type(self.rows) is not tuple or not self.rows or any(type(row) is not ExitRow for row in self.rows):
            raise TypeError("exit rows must be a non-empty immutable tuple")

        object.__setattr__(self, "_preview_signatures", tuple(_PreviewSignature(row.preview) for row in self.rows))

    def Project(self, overview: Projection | None = None) -> Projection:
        """Return standalone analytics or append rows to a matching valued Overview.

        Standalone analytics omit account IDs. An existing Overview keeps
        its account block and all previous fields. Reject mismatched scope,
        timestamp, holdings and any attempt to overwrite a prior estimate.
        """

        rows = self._ValidatedRows()
        estimates = QueryRows(View.ANALYTICS, rows, ExitRow.Fields, context={
            "analysis": "exit_estimates", "provider": self.snapshot.account.provider,
            "environment": self.snapshot.account.environment, "observed_at": self.snapshot.observed_at,
        })

        if overview is None:
            return estimates

        observed_at = self._CheckOverview(overview, rows)

        return Projection("overview", {
            **overview.data, "observed_at": observed_at, "exit_estimates": estimates.data["rows"],
        })

    def _ValidatedRows(self) -> tuple[ExitRow, ...]:
        """Recompute retained results so forged post-estimate mutations cannot reach a projection."""

        _ValidateSnapshot(self.snapshot)

        if type(self.rows) is not tuple or not self.rows or any(type(row) is not ExitRow for row in self.rows):
            raise TypeError("exit rows must be a non-empty immutable tuple")

        signatures = tuple(_PreviewSignature(row.preview) for row in self.rows)

        if type(self._preview_signatures) is not tuple or signatures != self._preview_signatures:
            raise ValueError("retained preview evidence changed after estimation")

        current = ExitPlan(self.snapshot.account, tuple(row.selection for row in self.rows)).Estimate(self.snapshot)

        verified = tuple(
            plain.WithPreview(self.snapshot, saved.preview) if saved.preview is not None else plain
            for plain, saved in zip(current.rows, self.rows, strict=True)
        )

        if verified != self.rows:
            raise ValueError("retained exit evidence changed after estimation")

        return verified

    def _CheckOverview(self, overview: Projection, rows: tuple[ExitRow, ...]) -> datetime:
        """Join positions by source and instrument, or by a unique instrument without a source."""

        scope = self.snapshot.account
        account = overview.data.get("account") if type(overview) is Projection else None
        observed_at = overview.data.get("observed_at") if type(overview) is Projection else None
        expected_account = {
            "provider": scope.provider, "environment": scope.environment.value, "account_id": scope.account_id,
        }
        account_matches = (
            type(account) is MappingProxyType and len(account) == len(expected_account)
            and all(type(key) is str and type(value) is str for key, value in account.items())
            and all(account.get(key) == value for key, value in expected_account.items())
        )

        try:
            canonical_observation = _CanonicalTimestamp(observed_at)

        except ValueError:
            canonical_observation = None

        if (
            type(overview) is not Projection or type(overview.data) is not MappingProxyType
            or overview.name != "overview" or "exit_estimates" in overview.data
            or not account_matches
            or canonical_observation is None or canonical_observation != self.snapshot.observed_at
        ):
            raise ValueError("expected an unmodified Overview of the same observation")

        positions = overview.data.get("positions")
        holdings = self.snapshot.positions
        instruments = Counter(position.instrument.primary.value for position in holdings)
        sources = Counter(position.source_id for position in holdings if position.source_id is not None)
        expected = {
            (position.source_id, position.instrument.primary.value): position for position in holdings
            if position.source_id is not None or instruments[position.instrument.primary.value] == 1
        }

        if (
            type(positions) is not tuple or len(positions) != len(expected)
            or len(expected) != len(holdings) or len(sources) != sources.total()
            or len(instruments) != len({position.instrument.primary for position in holdings})
        ):
            raise ValueError("Overview holdings are incomplete or ambiguous")

        currencies = {}

        for item in rows:
            if item.result is not None:
                currencies[item.selection.instrument] = item.result.basis.clean_cost.currency

            elif item.broker_mark is not None:
                currencies[item.selection.instrument] = item.broker_mark.profit_loss.currency

        for row in positions:
            if (
                type(row) is not MappingProxyType or any(type(key) is not str for key in row)
                or type(row.get("instrument_id")) is not str
            ):
                raise TypeError("Overview holding has no primary ID")

            instrument_id = row["instrument_id"]
            _ValidateLabel(instrument_id, "Overview instrument ID")
            source_id = row.get("source_id")
            source = source_id if type(source_id) is str and source_id in sources else None
            holding = expected.pop((source, instrument_id), None)
            quantity = row.get("quantity")
            asset = row.get("asset")

            if (
                holding is None or type(quantity) is not Decimal or not quantity.is_finite()
                or quantity != holding.quantity
                or type(asset) is not str
                or (
                    asset != holding.kind.value
                    and not (holding.kind is InstrumentKind.CURRENCY and asset == "cash")
                )
            ):
                raise ValueError("Overview holding does not match the portfolio")

            currency = currencies.get(holding.instrument.primary)
            denomination = row.get("currency")

            if currency and denomination is not None and (
                type(denomination) is not str or denomination.upper() != currency
            ):
                raise ValueError("Overview denomination does not match the exit basis")

        return canonical_observation


def _PreviewSignature(value: OrderPricePreview | PreviewIssue | None) -> object:
    """Freeze exact preview evidence as scalar values independent of its retained object graph."""

    if value is None or type(value) is PreviewIssue:
        return value

    if type(value) is not OrderPricePreview:
        raise TypeError("expected a normalized fee preview")

    request = value.request
    scope = value.scope

    if type(request) is not PreviewRequest or type(scope) is not EvidenceScope:
        raise TypeError("preview requires exact request and scope evidence")

    _ValidateLabel(request.instrument_id, "preview instrument ID")

    if type(request.side) is not TradeSide or type(request.lots) is not int or request.lots <= 0:
        raise ValueError("preview requires an exact side and positive lot count")

    _ValidateQuotation(request.limit_price)
    PreviewRequest.__post_init__(request)
    _ValidateAccount(scope.account)
    _ValidateLabel(scope.source, "preview source")
    observed_at = _CanonicalTimestamp(scope.observed_at)

    if scope.observed_at.utcoffset() != timedelta(0):
        raise ValueError("preview observation time must be in UTC")

    if scope.revision is not None:
        _ValidateLabel(scope.revision, "preview revision")

    EvidenceScope.__post_init__(scope)

    for money in (value.clean_amount, value.total_amount, value.estimated_fee):
        _ValidateMoney(money)

    if value.accrued_interest is not None:
        _ValidateMoney(value.accrued_interest)

    if value.nominal_conversion_rate is not None:
        _ValidateQuotation(value.nominal_conversion_rate)

    if type(value.components) is not tuple:
        raise TypeError("preview fee components must be immutable")

    components = []

    for component in value.components:
        if type(component) is not FeeComponent:
            raise TypeError("preview requires exact fee components")

        _ValidateLabel(component.name, "preview component name")
        _ValidateMoney(component.amount)
        FeeComponent.__post_init__(component)
        components.append((component.name, component.amount.amount, component.amount.currency))

    OrderPricePreview.__post_init__(value)

    return (
        request.instrument_id, request.side, request.lots,
        request.limit_price.value, request.limit_price.unit,
        scope.account.provider, scope.account.environment, scope.account.account_id,
        scope.source, observed_at, scope.revision,
        value.clean_amount.amount, value.clean_amount.currency,
        value.total_amount.amount, value.total_amount.currency,
        value.estimated_fee.amount, value.estimated_fee.currency,
        tuple(components),
        (
            None if value.accrued_interest is None
            else (value.accrued_interest.amount, value.accrued_interest.currency)
        ),
        (
            None if value.nominal_conversion_rate is None
            else (value.nominal_conversion_rate.value, value.nominal_conversion_rate.unit)
        ),
        getattr(request, "_exit_context", None),
    )


def _EstimateRow(item: ExitSelection, position: PortfolioPosition, observed_at: datetime) -> ExitRow:
    """Verify holding size and evidence identity before delegating the cash calculation."""

    def Unavailable(reason: str, mark: BrokerMark | None = None) -> ExitRow:
        """Preserve a separately validated observation even when an estimate is unavailable."""

        return ExitRow(item, ExitStatus.UNAVAILABLE, (reason,), broker_mark=mark)

    if position.lots is None:
        return Unavailable("missing_lots")

    if position.quantity < item.units or position.lots < item.lots:
        return Unavailable("insufficient_holding")

    if Fraction(position.lots) * item.lot_size != Fraction(position.quantity):
        return Unavailable("incompatible_lot_size")

    mark = item.broker_mark
    basis = item.basis
    sale = item.sale

    if mark is not None and (
        mark.instrument_id != item.instrument.value or type(mark.units) is not int or mark.units != item.units
        or not isinstance(mark.profit_loss, Money) or not isinstance(mark.at, datetime)
        or mark.at.utcoffset() is None or mark.at > observed_at
        or not isinstance(mark.source, str) or not mark.source.strip()
        or (
            sale is not None and isinstance(sale.at, datetime) and sale.at.utcoffset() is not None
            and mark.at.astimezone(UTC) > sale.at.astimezone(UTC)
        )
    ):
        return Unavailable("incompatible_broker_mark")

    if basis is None:
        return Unavailable("missing_basis", mark)

    if (
        basis.instrument_id != item.instrument.value or basis.units != item.units or basis.kind is not position.kind
        or not isinstance(basis.at, datetime) or basis.at.utcoffset() is None or basis.at > observed_at
    ):
        return Unavailable("incompatible_basis", mark)

    if mark is not None and (
        mark.at.astimezone(UTC) < basis.at.astimezone(UTC) or not isinstance(basis.clean_cost, Money)
        or mark.profit_loss.currency != basis.clean_cost.currency
    ):
        return Unavailable("incompatible_broker_mark")

    if sale is None:
        return Unavailable("missing_price", mark)

    if sale.instrument_id != item.instrument.value:
        return Unavailable("incompatible_sale", mark)

    if sale.origin is not ExitOrigin.SCENARIO or not isinstance(sale.price, Quotation):
        return Unavailable("expected_scenario_quote", mark)

    try:
        result = EstimateExitProfit(basis, sale, broker_mark=mark)

    except (TypeError, ValueError, ArithmeticError):
        return Unavailable("incompatible_evidence", mark)

    if any(receipt.at > observed_at for receipt in basis.receipts or ()):
        return Unavailable("future_receipt", mark)

    return ExitRow(item, result.status, result.reasons, result, mark)


def _ValidateIdentifier(identifier: NativeIdentifier) -> None:
    """Re-run the canonical native-identity invariant on frozen evidence."""

    if type(identifier) is not NativeIdentifier:
        raise TypeError("expected a native instrument identifier")

    _ValidateLabel(identifier.namespace, "native identifier namespace")
    _ValidateLabel(identifier.value, "native identifier value")

    NativeIdentifier.__post_init__(identifier)


def _ValidateLabel(value: str, subject: str) -> None:
    """Require an exact non-empty string for an evidence identity or source."""

    if type(value) is not str or not value or value != value.strip():
        raise ValueError(f"{subject} must be a canonical non-empty string")


def _CanonicalTimestamp(value: object) -> datetime:
    """Detach an exact built-in fixed-offset timestamp as an immutable UTC value."""

    if type(value) is not datetime or type(value.tzinfo) is not timezone:
        raise ValueError("evidence requires a built-in fixed-offset datetime")

    return value.astimezone(UTC)


def _ValidateAccount(value: AccountRef) -> None:
    """Revalidate exact provider, environment and account scalar types."""

    if type(value) is not AccountRef:
        raise TypeError("expected an account scope")

    if (
        type(value.provider) is not str or type(value.environment) is not Environment
        or type(value.account_id) is not str
    ):
        raise TypeError("account scope has non-canonical scalar fields")

    _ValidateLabel(value.provider, "account provider")
    _ValidateLabel(value.account_id, "account ID")
    AccountRef.__post_init__(value)


def _ValidateMoney(value: Money) -> None:
    """Reject a forged monetary shell instead of repairing it in place."""

    if (
        type(value) is not Money or type(value.amount) is not Decimal or type(value.currency) is not str
        or Money(value.amount, value.currency) != value
    ):
        raise ValueError("expected canonical money")


def _ValidateQuotation(value: Quotation) -> None:
    """Reject a forged quotation shell before it reaches exact arithmetic."""

    if (
        type(value) is not Quotation or type(value.value) is not Decimal or type(value.unit) is not str
        or Quotation(value.value, value.unit) != value
    ):
        raise ValueError("expected a canonical quotation")


def _ValidateFx(value: FxRate | None) -> None:
    """Re-run the exact currency-pair and positive-rate invariant."""

    if value is not None and (
        type(value) is not FxRate or type(value.base_currency) is not str
        or type(value.quote_currency) is not str or type(value.rate) is not Decimal
        or FxRate(value.base_currency, value.quote_currency, value.rate) != value
    ):
        raise ValueError("expected a canonical FX rate")


def _ValidateCharges(value: OrderCharges) -> None:
    """Revalidate every nested monetary charge."""

    if type(value) is not OrderCharges:
        raise TypeError("expected normalized order charges")

    OrderCharges.__post_init__(value)

    for amount in (value.estimated_fee, value.posted_fee, value.accrued_interest):
        if amount is not None:
            _ValidateMoney(amount)


def _ValidateEvidence(item: ExitSelection) -> ExitSelection:
    """Validate immutable evidence and preserve the sale's civil date for tariffs."""

    basis = item.basis
    sale = item.sale
    mark = item.broker_mark

    if basis is not None:
        if type(basis) is not ExitBasis:
            raise TypeError("expected an allocated exit basis")

        _ValidateLabel(basis.instrument_id, "basis instrument ID")

        if type(basis.kind) is not InstrumentKind:
            raise TypeError("basis requires a normalized instrument kind")

        if type(basis.units) is not int or basis.units <= 0:
            raise ValueError("basis units must be a positive integer")

        basis_at = _CanonicalTimestamp(basis.at)
        _ValidateLabel(basis.source, "basis source")
        _ValidateMoney(basis.clean_cost)
        _ValidateCharges(basis.charges)
        _ValidateFx(basis.fx)

        if basis.receipts is not None and type(basis.receipts) is not tuple:
            raise TypeError("receipts must be immutable")

        receipts: set[tuple[datetime, str]] = set()

        copied_receipts = []

        for receipt in basis.receipts or ():
            if type(receipt) is not ExitReceipt:
                raise TypeError("expected normalized exit receipts")

            receipt_at = _CanonicalTimestamp(receipt.at)
            _ValidateLabel(receipt.source, "receipt source")
            _ValidateMoney(receipt.income)
            _ValidateMoney(receipt.principal)
            _ValidateFx(receipt.fx)
            identity = receipt_at, receipt.source

            if identity in receipts:
                raise ValueError("duplicate receipt identity")

            receipts.add(identity)
            copied_receipts.append(receipt if receipt_at is receipt.at else replace(receipt, at=receipt_at))

        canonical_receipts = None if basis.receipts is None else tuple(copied_receipts)
        receipts_changed = basis.receipts is not None and any(
            copied is not original for copied, original in zip(canonical_receipts or (), basis.receipts)
        )

        if basis_at is not basis.at or receipts_changed:
            basis = replace(basis, at=basis_at, receipts=canonical_receipts)

    if sale is not None:
        if type(sale) is not ExitSale:
            raise TypeError("expected an exit sale scenario")

        _ValidateLabel(sale.instrument_id, "sale instrument ID")

        if type(sale.units) is not int or sale.units <= 0:
            raise ValueError("sale units must be a positive integer")

        sale_at = _CanonicalTimestamp(sale.at)
        _ValidateLabel(sale.source, "sale source")

        if type(sale.origin) is not ExitOrigin:
            raise TypeError("sale requires a normalized origin")

        if isinstance(sale.price, Money):
            _ValidateMoney(sale.price)
        elif isinstance(sale.price, Quotation):
            _ValidateQuotation(sale.price)
        else:
            raise TypeError("sale price must be normalized money or a quotation")

        _ValidateCharges(sale.charges)
        _ValidateFx(sale.fx)

        if sale.nominal is not None:
            _ValidateMoney(sale.nominal)

        if sale.tick is not None:
            _ValidateQuotation(sale.tick)

        if sale.observed_spread is not None:
            _ValidateQuotation(sale.observed_spread)

        if sale.fee_schedule is not None:
            if type(sale.fee_schedule) is not SaleFee:
                raise TypeError("expected a normalized fee schedule")

            _ValidateLabel(sale.fee_schedule.source, "fee schedule source")
            SaleFee.__post_init__(sale.fee_schedule)

            if (
                type(sale.fee_schedule.rate) is not Decimal
                or (
                    sale.fee_schedule.quantum is not None
                    and type(sale.fee_schedule.quantum) is not Decimal
                )
                or any(
                    value is not None and type(value) is not date
                    for value in (sale.fee_schedule.start, sale.fee_schedule.end)
                )
            ):
                raise TypeError("fee schedule has non-canonical scalar fields")

            _ValidateMoney(sale.fee_schedule.minimum)

        # A nonzero sale offset carries the civil date used by the tariff.
        if sale_at is not sale.at and sale.at.utcoffset() == timedelta(0):
            sale = replace(sale, at=sale_at)

    if mark is not None:
        if type(mark) is not BrokerMark:
            raise TypeError("expected a broker mark")

        _ValidateLabel(mark.instrument_id, "broker mark instrument ID")

        if type(mark.units) is not int or mark.units <= 0:
            raise ValueError("broker mark units must be a positive integer")

        mark_at = _CanonicalTimestamp(mark.at)
        _ValidateLabel(mark.source, "broker mark source")
        _ValidateMoney(mark.profit_loss)

        if mark_at is not mark.at:
            mark = replace(mark, at=mark_at)

    if basis is item.basis and sale is item.sale and mark is item.broker_mark:
        return item

    return replace(item, basis=basis, sale=sale, broker_mark=mark)


def _ValidatePosition(position: PortfolioPosition, provider: str) -> None:
    """Reject forged nested holdings before they enter the identity index."""

    if type(position) is not PortfolioPosition:
        raise TypeError("expected a normalized portfolio position")

    PortfolioPosition.__post_init__(position)

    if type(position.quantity) is not Decimal or (
        position.lots is not None and type(position.lots) is not Decimal
    ):
        raise TypeError("portfolio quantities must be exact Decimals")

    if type(position.instrument) is not InstrumentRef:
        raise TypeError("portfolio position requires an instrument reference")

    InstrumentRef.__post_init__(position.instrument)

    if type(position.instrument.provider) is not str or type(position.instrument.aliases) is not tuple:
        raise TypeError("instrument scope and aliases must be canonical")

    _ValidateLabel(position.instrument.provider, "instrument provider")
    _ValidateIdentifier(position.instrument.primary)

    for alias in position.instrument.aliases:
        _ValidateIdentifier(alias)

    if position.instrument.provider != provider:
        raise ValueError("portfolio instrument belongs to another provider")

    if type(position.kind) is not InstrumentKind:
        raise TypeError("portfolio position requires a normalized instrument kind")

    if position.source_id is not None:
        _ValidateLabel(position.source_id, "portfolio source ID")


def _ValidateSnapshot(snapshot: PortfolioSnapshot) -> PortfolioSnapshot:
    """Revalidate the snapshot and detach its exact UTC observation clock."""

    if type(snapshot) is not PortfolioSnapshot:
        raise TypeError("expected a normalized portfolio snapshot")

    _ValidateAccount(snapshot.account)

    observed_at = _CanonicalTimestamp(snapshot.observed_at)

    if snapshot.observed_at.utcoffset() != timedelta(0):
        raise ValueError("portfolio observation time must be in UTC")

    if type(snapshot.positions) is not tuple or not all(
        type(position) is PortfolioPosition for position in snapshot.positions
    ):
        raise TypeError("portfolio positions must be normalized and immutable")

    for position in snapshot.positions:
        _ValidatePosition(position, snapshot.account.provider)

    return PortfolioSnapshot(snapshot.account, observed_at, snapshot.positions)


def _PlanValue(value: object) -> object:
    """Detach validated records into immutable values, distinguishing money from a quotation."""

    if type(value) is tuple:
        return tuple(_PlanValue(item) for item in value)

    if is_dataclass(value):
        return type(value), tuple(_PlanValue(getattr(value, item.name)) for item in fields(value))

    if type(value) is datetime:
        # The retained signature includes the fixed offset even for equivalent instants.
        return value.isoformat()

    return value


def _SelectionKey(item: ExitSelection) -> tuple[ExitSelection, date | None]:
    """Add the sale's tariff date to the selection's instant-based equality."""

    return item, item.sale.at.date() if item.sale is not None else None


@dataclass(frozen=True, eq=False)
class ExitPlan:
    """Bind all supplied evidence to one account, provider and environment before any read."""

    # Keep the private comparison value outside the public dataclass fields and exports.
    __slots__ = ("_signature", "account", "selections")

    account: AccountRef
    selections: tuple[ExitSelection, ...]

    def __post_init__(self) -> None:
        """Bind the original account and normalized selections once."""

        if hasattr(self, "_signature"):
            self._CheckRetained()

            return

        selections = self._ValidatedSelections()
        object.__setattr__(self, "selections", selections)
        object.__setattr__(self, "_signature", _PlanValue((self.account, selections)))

    def __reduce__(self) -> tuple[type[Self], tuple[AccountRef, tuple[ExitSelection, ...]]]:
        """Reconstruct a copied plan from its validated public inputs."""

        self._CheckRetained()

        return type(self), (self.account, self.selections)

    def __eq__(self, other: object) -> bool:
        """Compare plans by their ordered evidence and sale dates."""

        if not isinstance(other, ExitPlan) or type(other) is not type(self):
            return NotImplemented

        return self._Key() == other._Key()

    def __hash__(self) -> int:
        """Hash plans using the same evidence as equality."""

        return hash(self._Key())

    def _Key(self) -> tuple[AccountRef, tuple[tuple[ExitSelection, date | None], ...]]:
        """Include tariff dates when a plan is used as a mapping key."""

        return self.account, tuple(_SelectionKey(item) for item in self.selections)

    def _CheckRetained(self) -> None:
        """Reject even well-formed replacements before a read or an offline estimate."""

        self._ValidatedSelections()

        signature = getattr(self, "_signature", None)

        if type(signature) is not tuple or _PlanValue((self.account, self.selections)) != signature:
            raise ValueError("retained exit plan changed after construction")

    def _ValidatedSelections(self) -> tuple[ExitSelection, ...]:
        """Collapse identical requests in order and reject conflicting scenarios for one instrument."""

        _ValidateAccount(self.account)

        if type(self.selections) is not tuple or not self.selections:
            raise ValueError("expected a non-empty tuple of selections")

        unique: dict[NativeIdentifier, ExitSelection] = {}
        raw_identifiers: dict[str, NativeIdentifier] = {}

        for item in self.selections:
            if type(item) is not ExitSelection:
                raise TypeError("expected an exit selection")

            ExitSelection.__post_init__(item)
            _ValidateIdentifier(item.instrument)
            item = _ValidateEvidence(item)

            prior = raw_identifiers.setdefault(item.instrument.value, item.instrument)

            if prior != item.instrument:
                raise ValueError("distinct native identifiers share an unnamespaced evidence ID")

            retained = unique.setdefault(item.instrument, item)

            if retained is not item and _SelectionKey(retained) != _SelectionKey(item):
                raise ValueError("conflicting scenarios for one instrument")

        return tuple(unique.values())

    def Estimate(self, snapshot: PortfolioSnapshot) -> PortfolioExits:
        """Evaluate selected positions offline, rejecting cross-account observations.

        Duplicate holdings cannot safely be combined. Missing or incompatible
        evidence affects only its own row. Holdings do not imply availability
        to trade and scenario quotes carry no execution guarantee.
        """

        ExitPlan._CheckRetained(self)
        snapshot = _ValidateSnapshot(snapshot)

        if snapshot.account != self.account:
            raise ValueError("portfolio scope does not match the exit plan")

        selected = {item.instrument for item in self.selections}
        matches = {row.instrument.primary: row for row in snapshot.positions if row.instrument.primary in selected}
        identifiers = Counter({
            key: 0 for row in matches.values() for key in (row.instrument.primary, *row.instrument.aliases)
        })
        sources = Counter({row.source_id: 0 for row in matches.values() if row.source_id})
        uid_owners: defaultdict[NativeIdentifier, set[NativeIdentifier]] = defaultdict(set)
        tinvest = snapshot.account.provider == "t-invest"

        # An unselected row can still refer to the same units under another primary ID.
        for holding in snapshot.positions:
            if holding.source_id and holding.source_id in sources:
                sources[holding.source_id] += 1

            primary = holding.instrument.primary

            for key in (primary, *holding.instrument.aliases):
                if key in identifiers:
                    identifiers[key] += 1

                    if tinvest and key.namespace == "figi" and primary.namespace == "instrument_uid":
                        uid_owners[key].add(primary)

        # A T-Invest FIGI alias may be shared by separately identified listings.
        # A FIGI-primary observation or repeated owner leaves the match ambiguous.
        ambiguous_ids = {
            key for key, count in identifiers.items() if count > 1 and count != len(uid_owners.get(key, ()))
        }
        rows = []

        for item in self.selections:
            position = matches.get(item.instrument)

            if position is None:
                rows.append(ExitRow(item, ExitStatus.UNAVAILABLE, ("missing_position",)))

            elif (
                (position.source_id and sources[position.source_id] > 1)
                or not ambiguous_ids.isdisjoint((position.instrument.primary, *position.instrument.aliases))
            ):
                rows.append(ExitRow(item, ExitStatus.UNAVAILABLE, ("ambiguous_position",)))

            else:
                rows.append(_EstimateRow(item, position, snapshot.observed_at))

        return PortfolioExits(snapshot, tuple(rows))
