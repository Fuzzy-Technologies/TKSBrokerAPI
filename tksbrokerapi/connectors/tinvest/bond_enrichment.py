"""Project T-Invest bond observations into the public extended-bond table without network I/O."""

from datetime import date
from decimal import Context, Decimal, localcontext

from tksbrokerapi.bond_pricing import PriceBond
from tksbrokerapi.connectors.tinvest.bond_cashflows import DecodeCouponSchedule
from tksbrokerapi.connectors.tinvest.mapping import _Timestamp
from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney, DecodeQuotation
from tksbrokerapi.domain.money import CleanBondValue, Money, Quotation
from tksbrokerapi.TKSEnums import TKS_REAL_EXCHANGES, TKS_TRADING_STATUSES

_METRICS = (
    "clean_price", "dirty_price", "acquisition_outlay", "discount_to_par_pct", "coupon_rate_pct",
    "current_coupon_yield_pct", "annual_coupon_cash_yield_pct", "yield_to_maturity_pct", "repricing_error",
    "days_to_maturity", "days_to_next_coupon", "next_coupon_date", "next_coupon_amount", "next_coupon_period_days",
)


def CheckBondSource(payload: object) -> None:
    """Reject account-bound messages on the public legacy path, including nested aliases."""

    if isinstance(payload, dict):
        if "accountId" in payload or "brokerAccountId" in payload:
            raise ValueError("account-scoped bond evidence requires a scoped connector snapshot")

        for item in payload.values():
            CheckBondSource(item)

    elif isinstance(payload, (list, tuple)):
        for item in payload:
            CheckBondSource(item)


def _Money(row: dict, key: str) -> Money | None:
    """A missing or invalid amount cannot supply a zero for pricing."""

    try:
        raw = row.get(key)
        return DecodeMoney(raw) if isinstance(raw, dict) and not {"code", "error"}.intersection(raw) else None

    except (ValueError, TypeError):
        return None


def _Quote(row: dict, key: str, unit: str) -> Quotation | None:
    """Read wire precision before any display rounding."""

    try:
        raw = row.get(key)
        return DecodeQuotation(raw, unit=unit) if isinstance(raw, dict) and not {"currency", "error", "code"}.intersection(raw) else None

    except (ValueError, TypeError):
        return None


def _PriceFields(row: dict, book: dict, nominal: Money | None) -> Quotation | None:
    """Keep the original percentage and money columns separate from the exact valuation."""

    if (
        not isinstance(book, dict) or "error" in book or "code" in book
        or book.get("figi", row["figi"]) != row["figi"]
        or ("instrumentUid" in book and row.get("uid") and book["instrumentUid"] != row["uid"])
    ):
        book = {}

    prices = {}

    for name in ("limitUp", "limitDown", "lastPrice", "closePrice"):
        quote = _Quote(book, name, "percent")
        prices[name] = quote if quote and quote.value > 0 else None
        row[name + "Percent"] = float(quote.value) if prices[name] else None
        row[name] = float(CleanBondValue(quote, nominal).amount) if prices[name] and nominal and nominal.amount > 0 else None

    last, close = prices["lastPrice"], prices["closePrice"]
    row["changes"] = float(100 * (last.value - close.value) / close.value) if last and close else None
    row["changesDelta"] = (
        float(CleanBondValue(last, nominal).amount - CleanBondValue(close, nominal).amount)
        if last and close and nominal and nominal.amount > 0 else None
    )

    return last


def _CouponTotals(row: dict, settlement: date, nominal: Money | None, accrued: Money | None, legacy: bool) -> None:
    """Report only comparable cash. Deprecated ratios are opt-in and exclude principal."""

    currency = nominal.currency if nominal else None
    calendar = row["calendar"]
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


def EnrichBond(
    instrument: dict, book: dict, schedule: dict, *, settlement: date,
    legacy_estimates: bool = False, assume_entitled: bool = False,
) -> dict:
    """Value one collected listing on an explicit date, retaining unavailable metrics and reasons.

    The legacy table uses display floats for market columns. Only the original
    wire observations enter the pricing service. No fee, contractual coupon
    rate or confirmed zero-coupon status is inferred from a missing response.
    """

    CheckBondSource((instrument, book, schedule))

    if "error" in instrument or "code" in instrument:
        raise ValueError("cannot price a failed instrument lookup")

    row = instrument.copy()

    for name in ("positionUid", "currentPrice", "rawCalendar"):
        row.pop(name, None)

    nominal, accrued, placement = (_Money(instrument, key) for key in ("nominal", "aciValue", "placementPrice"))
    row["nominalCurrency"] = nominal.currency.lower() if nominal else None
    row["aciCurrency"] = accrued.currency.lower() if accrued else None
    row["nominal"] = float(nominal.amount) if nominal else None
    row["aciValue"] = float(accrued.amount) if accrued else None
    row["placementPrice"] = float(placement.amount) if placement else None

    for key in ("issueSize", "issueSizePlan"):
        raw_size = row.get(key)

        if raw_size is not None:
            text = str(raw_size)
            row[key] = int(text) if text.isascii() and text.isdecimal() and len(text) <= 19 and int(text) < 2**63 else None

    for key, labels in (("tradingStatus", TKS_TRADING_STATUSES), ("realExchange", TKS_REAL_EXCHANGES)):
        row[key] = labels.get(row.get(key), row.get(key))

    for key in ("klong", "kshort", "dlong", "dshort", "dlongMin", "dshortMin"):
        value = _Quote(instrument, key, "ratio")
        row[key] = float(value.value) if value else None

    row.setdefault("step", None)
    row["settlement_date"] = settlement.isoformat()
    row["assume_entitled"] = assume_entitled
    try:
        stamp = _Timestamp(instrument.get("maturityDate") or None)

    except (ValueError, TypeError, OverflowError):
        stamp = None

    maturity = stamp.date() if stamp else None
    coupons = DecodeCouponSchedule(
        schedule, figi=row["figi"], settlement=settlement, maturity=maturity, assume_entitled=assume_entitled,
    )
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
    flags = ("floatingCouponFlag", "indexedNominalFlag", "amortizationFlag", "perpetualFlag")
    unknown_terms = any(type(instrument.get(key)) is not bool for key in flags)

    with localcontext(Context(prec=60)):
        quote = _PriceFields(row, {} if mismatch else book, nominal)
        row.pop("uid", None)
        result = PriceBond(
            settlement=settlement, maturity=maturity, nominal=nominal, quote=quote,
            accrued_interest=None if foreign_accrual else accrued,
            coupons=None if foreign_coupon or not coupons.complete else coupons.coupons,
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

        row["day_basis"] = result.day_basis
        row["daysToMaturity"] = result.days_to_maturity
        _CouponTotals(row, settlement, nominal, accrued, legacy_estimates)

    return row
