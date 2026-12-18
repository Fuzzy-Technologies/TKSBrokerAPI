"""Project T-Invest bond observations into the public extended-bond table without network I/O."""

from collections.abc import Mapping
from datetime import date, datetime
from decimal import Context, Decimal, localcontext
from typing import Any, TypeGuard

from tksbrokerapi.bond_pricing import PriceBond
from tksbrokerapi.connectors.tinvest.bond_cashflows import (
    CouponSchedule,
    DecodeCouponSchedule,
    _CompleteMessage,
    _Instant,
)
from tksbrokerapi.connectors.tinvest.mapping import _Count, _Uid
from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney, DecodeQuotation
from tksbrokerapi.domain.money import CleanBondValue, Money, Quotation
from tksbrokerapi.TKSEnums import TKS_REAL_EXCHANGES, TKS_TRADING_STATUSES

_METRICS = (
    "clean_price", "dirty_price", "acquisition_outlay", "discount_to_par_pct", "coupon_rate_pct",
    "current_coupon_yield_pct", "annual_coupon_cash_yield_pct", "yield_to_maturity_pct", "repricing_error",
    "days_to_maturity", "days_to_next_coupon", "next_coupon_date", "next_coupon_amount", "next_coupon_period_days",
)
# A public workbook has no account boundary. Client tests, client margin
# ratios and unfamiliar extensions must stay with their scoped source.
_PUBLIC_FIELDS = {
    "type", "step", "figi", "isin", "ticker", "classCode", "name", "assetUid", "exchange", "realExchange",
    "bondType", "issueKind", "issueSize", "issueSizePlan", "stateRegDate", "placementDate", "maturityDate",
    "callDate", "first1minCandleDate", "first1dayCandleDate", "currency", "indexedNominalFlag",
    "amortizationFlag", "perpetualFlag", "couponQuantityPerYear", "floatingCouponFlag", "baseTypeName",
    "riskLevel", "liquidityFlag", "subordinatedFlag", "countryOfRisk", "countryOfRiskName", "sector",
    "forIisFlag", "forQualInvestorFlag", "blockedTcaFlag", "weekendFlag", "otcFlag", "lot", "tradingStatus",
    "buyAvailableFlag", "sellAvailableFlag", "apiTradeAvailableFlag", "shortEnabledFlag",
}
_DETAIL_FIELDS = {
    "brand": {"logoName", "logoBaseColor", "textColor"},
    "initialNominal": {"units", "nano", "currency"},
    "minPriceIncrement": {"units", "nano"},
    "rateSpreadPct": {"units", "nano"},
}
_RATING_FIELDS = {"agencyName", "ratingLevel", "ratingDate", "forecast", "isUnderWatch", "pressReleaseLink"}
_CASH_FLOW_FLAGS = ("floatingCouponFlag", "indexedNominalFlag", "amortizationFlag", "perpetualFlag")

type RawBond = dict[str, Any]


def CheckBondSource(payload: object) -> None:
    """Reject account-bound messages on the public legacy path, including nested aliases."""

    if isinstance(payload, Mapping):
        if "accountId" in payload or "brokerAccountId" in payload:
            raise ValueError("account-scoped bond evidence requires a scoped connector snapshot")

        for item in payload.values():
            CheckBondSource(item)

    elif isinstance(payload, (list, tuple)):
        for item in payload:
            CheckBondSource(item)


def MatchesBond(instrument: RawBond, evidence: RawBond) -> bool:
    """Reject contradictory FIGIs or UID aliases on a selected book or trading status."""

    if not isinstance(evidence, dict) or evidence.get("figi", instrument["figi"]) != instrument["figi"]:
        return False

    try:
        expected, actual = _Uid(instrument), _Uid(evidence)

    except ValueError:
        return False

    if "uid" not in evidence and "instrumentUid" not in evidence:
        return True

    return actual is not None and (expected == actual if expected is not None else "figi" in evidence)


def _ValidMessage(value: object) -> TypeGuard[RawBond]:
    """Never strip an error marker and export the remaining data as successful evidence."""

    return isinstance(value, dict) and "code" not in value and "error" not in value and _CompleteMessage(value)


def BondTradingFlags(instrument: RawBond, status: object) -> dict[str, bool | None]:
    """Never use stale listing permissions to fill a missing or failed current status."""

    CheckBondSource(status)

    if isinstance(status, dict) and not MatchesBond(instrument, status):
        raise ValueError("trading status returned a different listing")

    if not _ValidMessage(status):
        status = {}

    return {
        key: status[key] if type(status.get(key)) is bool else None
        for key in ("limitOrderAvailableFlag", "marketOrderAvailableFlag", "apiTradeAvailableFlag")
    }


def _Fields(source: RawBond, names: set[str]) -> RawBond:
    """Detach public scalar attributes without silently carrying nested provider data."""

    fields: dict[str, object] = {}

    for key, value in source.items():
        if key not in names:
            continue

        if key.endswith("Flag") or key == "isUnderWatch":
            fields[key] = value if type(value) is bool else None

        elif value is None or isinstance(value, (str, bool, int, float, Decimal)):
            fields[key] = value

    return fields


def _PublicListing(instrument: RawBond) -> RawBond:
    """Keep only recognized public listing fields, including every reported agency observation."""

    row = _Fields(instrument, _PUBLIC_FIELDS)

    for key, names in _DETAIL_FIELDS.items():
        if key in instrument:
            value = instrument[key]
            row[key] = _Fields(value, names) if _ValidMessage(value) else None

    if "ratings" in instrument:
        ratings = instrument["ratings"]
        row["ratings"] = (
            [_Fields(item, _RATING_FIELDS) for item in ratings]
            if isinstance(ratings, list) and all(map(_ValidMessage, ratings)) else None
        )

    return row


def DecodeBondMoney(row: RawBond, key: str) -> Money | None:
    """A missing or invalid amount cannot supply a zero for pricing."""

    try:
        raw = row.get(key)

        return DecodeMoney(raw) if _ValidMessage(raw) else None

    except (ValueError, TypeError):
        return None


def DecodeBondMaturity(row: RawBond) -> datetime | None:
    """Use a documented UTC redemption timestamp when it is valid."""

    try:
        return _Instant(row, "maturityDate")

    except (ValueError, OverflowError):
        return None


def _Quote(row: RawBond, key: str, unit: str) -> Quotation | None:
    """Read wire precision before any display rounding."""

    try:
        raw = row.get(key)

        return DecodeQuotation(raw, unit=unit) if _ValidMessage(raw) and "currency" not in raw else None

    except (ValueError, TypeError):
        return None


def _ValidBookTime(book: RawBond, field: str) -> bool:
    """Keep optional timestamps optional, but never silently normalize malformed evidence."""

    try:
        if field in book:
            _Instant(book, field)

    except (ValueError, OverflowError):
        return False

    return True


def _PriceFields(row: RawBond, book: RawBond, nominal: Money | None) -> Quotation | None:
    """Keep the original percentage and money columns separate from the exact valuation."""

    prices = {}

    for name in ("limitUp", "limitDown", "lastPrice", "closePrice"):
        quote = _Quote(book, name, "percent") if _ValidBookTime(book, name + "Ts") else None
        if quote is not None and quote.value <= 0:
            quote = None

        prices[name] = quote
        row[name + "Percent"] = float(quote.value) if quote else None
        row[name] = float(CleanBondValue(quote, nominal).amount) if quote and nominal and nominal.amount > 0 else None

    last, close = prices["lastPrice"], prices["closePrice"]
    row["changes"] = float(100 * (last.value - close.value) / close.value) if last and close else None
    row["changesDelta"] = (
        float(CleanBondValue(last, nominal).amount - CleanBondValue(close, nominal).amount)
        if last and close and nominal and nominal.amount > 0 else None
    )

    return last


def _CouponTotals(row: RawBond, settlement: date, nominal: Money | None, accrued: Money | None, legacy: bool) -> None:
    """Report only comparable cash. Deprecated ratios are opt-in and exclude principal."""

    currency = nominal.currency if nominal else None
    # A partial page can supply calendar rows, but never totals for a whole issue.
    calendar = [] if row["schedule_reason"] == "incomplete_coupon_schedule" else row["calendar"]
    comparable = bool(calendar and currency) and all(
        item["payOneBond"] is not None and item["payCurrency"].upper() == currency for item in calendar
    )
    row["periodDays"] = sum(item["couponPeriod"] for item in calendar) if calendar else None
    row["sumCoupons"] = sum(item["payOneBond"] for item in calendar) if comparable else None
    remaining = sum((
        item["payOneBond"] for item in calendar if date.fromisoformat(item["couponDate"][:10]) > settlement
    ), Decimal(0)) if comparable else None
    row["sumLastCoupons"] = remaining
    row["lastPayments"] = (
        remaining - accrued.amount if remaining is not None and accrued and accrued.currency == currency else None
    )
    row["legacy_estimates"] = legacy

    if legacy:
        period, days = row["periodDays"], row["days_to_maturity"]
        row["couponsYield"] = (
            float(36500 * row["sumCoupons"] / nominal.amount / period)
            if comparable and period and nominal and nominal.amount > 0 else None
        )
        row["currentYield"] = (
            float(36500 * row["lastPayments"] / row["clean_price"] / days)
            if row["lastPayments"] is not None and row["clean_price"] and days and days > 0 else None
        )


def _ConfirmedZeroCoupon(
    instrument: RawBond, schedule: RawBond, settlement: date, maturity: date | None,
    nominal: Money | None, accrued: Money | None,
) -> bool:
    """Require listing terms and an explicit, complete empty response covering the valuation horizon."""

    frequency = instrument.get("couponQuantityPerYear")

    if (
        type(frequency) is not int or frequency != 0 or maturity is None or maturity <= settlement
        or nominal is None or nominal.amount <= 0 or accrued is None
        or accrued.currency != nominal.currency or accrued.amount != 0
        or any(instrument.get(flag) is not False for flag in _CASH_FLOW_FLAGS) or instrument.get("callDate")
        or not _ValidMessage(schedule) or schedule.get("events") != [] or not MatchesBond(instrument, schedule)
    ):
        return False

    try:
        # Match the coupon request's start boundary when the listing provides it.
        start = _Instant(instrument, "placementDate").date() if "placementDate" in instrument else date(1970, 1, 1)

    except (ValueError, OverflowError):
        return False

    return start <= settlement


def EnrichBond(
    instrument: RawBond, book: RawBond, schedule: RawBond, *, settlement: date,
    legacy_estimates: bool = False, assume_entitled: bool = False,
) -> RawBond:
    """Value one collected listing on an explicit date, retaining unavailable metrics and reasons.

    The legacy table uses display floats for market columns. Only the original
    wire observations enter the pricing service. Principal-only pricing requires
    explicit zero-coupon terms as well as a matching empty coupon response.
    """

    CheckBondSource((instrument, book, schedule))

    if not _ValidMessage(instrument):
        raise ValueError("cannot price a failed instrument lookup")

    row = _PublicListing(instrument)
    nominal, accrued, placement = (DecodeBondMoney(instrument, key) for key in ("nominal", "aciValue", "placementPrice"))
    row["nominalCurrency"] = nominal.currency.lower() if nominal else None
    row["aciCurrency"] = accrued.currency.lower() if accrued else None
    row["placement_currency"] = placement.currency.lower() if placement else None
    row["nominal"] = float(nominal.amount) if nominal else None
    row["aciValue"] = float(accrued.amount) if accrued else None
    row["placementPrice"] = float(placement.amount) if placement else None

    for key in ("issueSize", "issueSizePlan"):
        if key in row:
            try:
                row[key] = _Count(row, key)

            except ValueError:
                row[key] = None

    for key, labels in (("tradingStatus", TKS_TRADING_STATUSES), ("realExchange", TKS_REAL_EXCHANGES)):
        status = row.get(key)
        row[key] = labels.get(status, status) if isinstance(status, str) else status

    # The historical coefficient columns reveal a customer's risk class.
    # Preserve their names without inferring access to a scoped observation.
    row["klong"] = row["kshort"] = None
    row["client_terms_reason"] = "requires_scoped_snapshot"

    for key in ("dlong", "dshort", "dlongMin", "dshortMin"):
        value = _Quote(instrument, key, "ratio")
        row[key] = float(value.value) if value else None

    row.setdefault("step", None)
    row["settlement_date"] = settlement.isoformat()
    row["assume_entitled"] = assume_entitled

    stamp = DecodeBondMaturity(instrument)
    maturity = stamp.date() if stamp else None

    if (
        not _ValidMessage(book) or not {"figi", "uid", "instrumentUid"}.intersection(book)
        or not MatchesBond(instrument, book) or not _ValidBookTime(book, "orderbookTs")
    ):
        book = {}

    try:
        # A FIGI-only catalogue can acquire an alias from a book with that same FIGI.
        instrument_uid = _Uid(instrument) or _Uid(book)

    except ValueError:
        coupons = CouponSchedule(None, "invalid_coupon_schedule", [])

    else:
        coupons = DecodeCouponSchedule(
            schedule, figi=row["figi"], instrument_uid=instrument_uid,
            settlement=settlement, maturity=maturity, assume_entitled=assume_entitled,
        )

    zero_coupon = coupons.reason == "missing_coupon_schedule" and _ConfirmedZeroCoupon(
        instrument, schedule, settlement, maturity, nominal, accrued,
    )

    if zero_coupon:
        coupons = CouponSchedule((), None, [])

    row["calendar"] = coupons.calendar
    row["schedule_reason"] = coupons.reason
    currency = nominal.currency if nominal else None
    quoted_currency = instrument.get("currency")
    mismatch = nominal and quoted_currency and str(quoted_currency).upper() != currency
    foreign_accrual = nominal and accrued and accrued.currency != currency
    reference_currency = currency or (accrued.currency if accrued else None)
    foreign_coupon = reference_currency and coupons.coupons and any(
        item.amount.currency != reference_currency for item in coupons.coupons
    )
    unknown_terms = any(type(instrument.get(key)) is not bool for key in _CASH_FLOW_FLAGS)

    with localcontext(Context(prec=60)):
        quote = _PriceFields(row, {} if mismatch else book, nominal)
        result = PriceBond(
            settlement=settlement, maturity=maturity, nominal=nominal, quote=quote,
            accrued_interest=None if foreign_accrual else accrued,
            coupons=None if foreign_coupon or not coupons.complete else coupons.coupons,
            zero_coupon=zero_coupon,
            perpetual=instrument.get("perpetualFlag") is True,
            amortizing=instrument.get("amortizationFlag") is True,
            unresolved_option=bool(instrument.get("callDate")),
            uncertain_flows=unknown_terms or bool(instrument.get("floatingCouponFlag") or instrument.get("indexedNominalFlag")),
        )

        for name in _METRICS:
            value = getattr(result, name)
            row[name] = value.amount if isinstance(value, Money) else value
            reason = result.Reason(name)

            if reason:
                if (
                    (mismatch and reason == "missing_quote")
                    or (foreign_accrual and reason == "missing_accrual")
                    or (foreign_coupon and reason == "unknown_schedule")
                ):
                    reason = "currency_mismatch"

                elif reason == "unknown_schedule" and coupons.reason:
                    reason = coupons.reason

                elif reason == "uncertain_flows" and unknown_terms:
                    reason = "unconfirmed_bond_terms"

            row[name + "_reason"] = reason
            row[name + "_status"] = result.Status(name)

        row["next_coupon_currency"] = result.next_coupon_amount.currency.lower() if result.next_coupon_amount else None
        row["day_basis"] = result.day_basis
        row["daysToMaturity"] = result.days_to_maturity
        _CouponTotals(row, settlement, nominal, accrued, legacy_estimates)

    return row
