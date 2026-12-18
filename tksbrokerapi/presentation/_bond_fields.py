"""Closed public bond report schema for the CLI and all registered output adapters."""

from collections.abc import Mapping
from typing import Any

_TOP = {
    "provider", "environment", "source", "observed_at", "effective_at", "include_all", "exchange",
    "groups", "settlement_date", "assume_entitled", "rows", "issues",
}
_LISTING = {
    "isin", "ticker", "classCode", "name", "positionUid", "assetUid", "exchange", "realExchange", "bondType",
    "issueKind", "stateRegDate", "placementDate", "placementPrice", "issueSize", "issueSizePlan", "maturityDate",
    "callDate", "currency", "nominal", "initialNominal", "indexedNominalFlag", "amortizationFlag",
    "perpetualFlag", "aciValue", "couponQuantityPerYear", "floatingCouponFlag", "baseTypeName", "rateSpreadPct",
    "riskLevel", "liquidityFlag", "subordinatedFlag", "countryOfRisk", "countryOfRiskName", "sector",
    "forIisFlag", "forQualInvestorFlag", "blockedTcaFlag", "weekendFlag", "otcFlag", "lot", "minPriceIncrement",
    "tradingStatus", "buyAvailableFlag", "sellAvailableFlag", "apiTradeAvailableFlag", "shortEnabledFlag",
    "first1minCandleDate", "first1dayCandleDate",
    "uid", "figi", "instrument_id", "namespace", "risk_quality", "brand", "ratings", "observed_at", "errors",
    "nominalCurrency", "initialNominalCurrency", "aciValueCurrency", "placementPriceCurrency",
    "minPriceIncrementUnit", "rateSpreadPctUnit", "client_terms_reason", "dlong", "dlongUnit", "dshort", "dshortUnit",
    "dlongMin", "dlongMinUnit", "dshortMin", "dshortMinUnit",
}
_METRICS = (
    "clean_price", "dirty_price", "acquisition_outlay", "discount_to_par_pct", "coupon_rate_pct",
    "current_coupon_yield_pct", "annual_coupon_cash_yield_pct", "yield_to_maturity_pct", "repricing_error",
    "days_to_maturity", "days_to_next_coupon", "next_coupon_date", "next_coupon_amount",
    "next_coupon_period_days",
)
_MARKS = ("lastPrice", "closePrice", "limitDown", "limitUp")
_MARKET = {
    "market_observed_at", "orderbookTs", *(mark + "Ts" for mark in _MARKS),
    *(mark + suffix for mark in (*_MARKS, "bid", "ask") for suffix in ("", "Currency", "Percent", "_reason")),
}
_COUPONS = {"coupons_observed_at", "calendar", "schedule_reason"}
_PRICING = {
    "next_coupon_currency", "day_basis",
    *(key + suffix for key in _METRICS for suffix in ("", "_status", "_reason")),
}
_ASSET_QUOTES = {"current_nominal", "nominal", "issue_amount", "planned_issue_size", "placement_price"}
_ASSET = {
    "observed_at", "asset_id", "borrower", "nominal_currency", "issue_kind", "interest_kind", "coupons_per_year",
    "indexed_nominal", "subordinated", "collateralized", "tax_free_flag", "amortizing", "floating_coupon",
    "perpetual", "maturity_date", "return_condition", "registration_date", "placement_date", *_ASSET_QUOTES,
}
_RATING = {"agencyName", "ratingLevel", "ratingDate", "forecast", "isUnderWatch", "pressReleaseLink"}
_COUPON = {
    "couponDate", "couponNumber", "fixDate", "payCurrency", "payOneBond", "couponType",
    "couponStartDate", "couponEndDate", "couponPeriod",
}
_GROUPS = {"detail", "asset", "market", "coupons", "pricing"}


def _Record(value: Any, allowed: set[str], nested: tuple[str, ...] = ()) -> None:
    """Reject extra keys and nested payloads wherever the report calls for a scalar."""

    if not isinstance(value, Mapping) or not value.keys() <= allowed or any(
        key not in nested and isinstance(item, (Mapping, list, tuple)) for key, item in value.items()
    ):
        raise ValueError("invalid public bond fields")


def _Records(values: Any, allowed: set[str]) -> None:
    """Validate all repeated entries before selecting rows or sending output."""

    if not isinstance(values, tuple):
        raise ValueError("invalid public bond collection")
    for value in values:
        _Record(value, allowed)


def PublicBondRows(name: str, data: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    """Accept only the public fields of one complete observation, including every nested object."""

    if name != "bond_report" or data.keys() != _TOP:
        raise ValueError("expected a public bond report")
    _Record(data, _TOP, ("rows", "issues", "groups"))
    _Records(data["issues"], {"index", "reason"})
    groups, rows = data["groups"], data["rows"]
    if not isinstance(rows, tuple) or not isinstance(groups, tuple) or any(
        type(group) is not str or group not in _GROUPS for group in groups
    ):
        raise ValueError("invalid public bond groups or rows")

    allowed = _LISTING.copy()
    if "asset" in groups:
        allowed.add("asset")
    if "market" in groups or "pricing" in groups:
        allowed.update(_MARKET)
    if "coupons" in groups or "pricing" in groups:
        allowed.update(_COUPONS)
    if "pricing" in groups:
        allowed.update(_PRICING)

    seen = set()
    for row in rows:
        _Record(row, allowed, ("brand", "ratings", "asset", "calendar", "errors"))
        if not _LISTING <= row.keys() or row.get("client_terms_reason") != "requires_scoped_snapshot":
            raise ValueError("incomplete or private bond listing")
        _Record(row["errors"], _GROUPS)
        if row["brand"] is not None:
            _Record(row["brand"], {"logoName", "logoBaseColor", "textColor"})
        if row["ratings"] is not None:
            _Records(row["ratings"], _RATING)
        if "calendar" in row:
            _Records(row["calendar"], _COUPON)
        if row.get("asset") is not None:
            asset = row["asset"]
            _Record(asset, _ASSET, tuple(_ASSET_QUOTES))
            for field in _ASSET_QUOTES:
                if asset.get(field) is not None:
                    _Record(asset[field], {"value", "unit"})

        namespace, identity = row["namespace"], row["instrument_id"]
        if (
            namespace not in ("figi", "instrument_uid") or type(identity) is not str or not identity.strip()
            or row["uid" if namespace == "instrument_uid" else "figi"] != identity
            or (namespace, identity) in seen
        ):
            raise ValueError("invalid or duplicate bond identity")
        seen.add((namespace, identity))
    return rows
