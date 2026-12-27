"""Collect selected T-Invest bond observations once. Project and export without a transport."""

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from dataclasses import asdict
from datetime import UTC, date, datetime
from typing import Any

from tksbrokerapi.connectors.bonds import BondCatalogue, BondSnapshot
from tksbrokerapi.connectors.contract import AccountRef, SessionConfig
from tksbrokerapi.connectors.tinvest.bond_enrichment import (
    EnrichBond, _METRICS, _Quote, _ValidBookTime, _ValidMessage,
)
from tksbrokerapi.connectors.tinvest.bonds import (
    DecodeBondAsset, DecodeBonds, _ASSET, _CheckScope, _DETAIL, _ID_TYPES, _LIST,
)
from tksbrokerapi.connectors.tinvest.mapping import _Uid
from tksbrokerapi.connectors.tinvest.portfolio import TInvestPortfolioTransport, _ValidateEndpoint
from tksbrokerapi.connectors.tinvest.quotations import EncodeMoney
from tksbrokerapi.domain.bonds import BondTerms
from tksbrokerapi.domain.money import CleanBondValue
from tksbrokerapi.projections import Projection

_BOOK = "MarketDataService/GetOrderBook"
_COUPONS = "InstrumentsService/GetBondCoupons"
_GROUPS = {"detail", "asset", "market", "coupons", "pricing"}
_FAILURES = (ValueError, TypeError, ArithmeticError, RuntimeError, OSError, KeyError)

# The 61 Bond fields use the source names here and the typed observation on the right.
_TERMS = {
    "isin": "isin", "ticker": "ticker", "classCode": "class_code", "name": "name",
    "positionUid": "position_id", "assetUid": "asset_id", "exchange": "exchange",
    "realExchange": "settlement_exchange", "bondType": "bond_type", "issueKind": "issue_kind",
    "stateRegDate": "registration_date", "placementDate": "placement_date", "placementPrice": "placement_price",
    "issueSize": "issue_size", "issueSizePlan": "planned_issue_size", "maturityDate": "maturity_date",
    "callDate": "call_date", "currency": "settlement_currency", "nominal": "nominal",
    "initialNominal": "initial_nominal", "indexedNominalFlag": "indexed_nominal", "amortizationFlag": "amortizing",
    "perpetualFlag": "perpetual", "aciValue": "accrued_interest", "couponQuantityPerYear": "coupons_per_year",
    "floatingCouponFlag": "floating_coupon", "baseTypeName": "base_type_name", "rateSpreadPct": "rate_spread",
    "riskLevel": "risk_level", "liquidityFlag": "liquidity_flag", "subordinatedFlag": "subordinated",
    "countryOfRisk": "country_of_risk", "countryOfRiskName": "country_of_risk_name", "sector": "sector",
    "forIisFlag": "individual_savings_account", "forQualInvestorFlag": "qualified_only",
    "blockedTcaFlag": "blocked_tca", "weekendFlag": "weekend", "otcFlag": "otc", "lot": "lot_size",
    "minPriceIncrement": "tick", "tradingStatus": "trading_status", "buyAvailableFlag": "buy_available",
    "sellAvailableFlag": "sell_available", "apiTradeAvailableFlag": "api_trade_available",
    "shortEnabledFlag": "short_enabled", "first1minCandleDate": "first_minute_candle",
    "first1dayCandleDate": "first_daily_candle",
}
_MARGIN = {
    "klong": "long_coefficient", "kshort": "short_coefficient", "dlong": "long_rate", "dshort": "short_rate",
    "dlongMin": "long_min", "dshortMin": "short_min", "dlongClient": "client_long", "dshortClient": "client_short",
}
_PRIVATE = {"klong", "kshort", "dlongClient", "dshortClient", "requiredTests"}


def _Ids(terms: BondTerms) -> dict[str, str]:
    """Preserve both stable aliases without joining by ticker."""

    identifiers = (terms.instrument.primary, *terms.instrument.aliases)
    ids = {item.namespace: item.value for item in identifiers}
    if len(ids) != len(identifiers) or not ids.keys() <= _ID_TYPES.keys():
        raise ValueError("ambiguous bond identifiers")
    return ids


def _Terms(terms: BondTerms, private: bool) -> dict[str, Any]:
    """Project the normalized listing only. No raw extension or account ID enters a public result."""

    ids = _Ids(terms)
    row: dict[str, Any] = {
        "uid": ids.get("instrument_uid"), "figi": ids.get("figi"), "risk_quality": terms.risk_quality,
        "brand": None if terms.brand is None else {
            "logoName": terms.brand.logo_name, "logoBaseColor": terms.brand.logo_base_color,
            "textColor": terms.brand.text_color,
        },
        "ratings": None if terms.ratings is None else tuple({
            "agencyName": rating.agency_name, "ratingLevel": rating.rating_level, "ratingDate": rating.rating_date,
            "forecast": rating.forecast, "isUnderWatch": rating.is_under_watch, "pressReleaseLink": rating.press_release_link,
        } for rating in terms.ratings),
        "client_terms_reason": None if private else "requires_scoped_snapshot",
    }
    for key, attribute in _TERMS.items():
        value = getattr(terms, attribute)
        if key in {"nominal", "initialNominal", "aciValue", "placementPrice"}:
            row[key] = value.amount if value else None
            row[key + "Currency"] = value.currency if value else None
        elif key in {"minPriceIncrement", "rateSpreadPct"}:
            row[key] = value.value if value else None
            row[key + "Unit"] = "percent"
        else:
            row[key] = value
    for key, attribute in _MARGIN.items():
        if private or key not in _PRIVATE:
            value = getattr(terms.margin, attribute)
            row[key] = value.value if value else None
            row[key + "Unit"] = "coefficient" if key in {"klong", "kshort"} else "ratio"
    if private:
        row["requiredTests"] = terms.required_tests
    return row


def _CheckedBook(row: dict[str, Any], book: dict[str, Any], *, require_uid: bool) -> dict[str, Any]:
    """Require a matching native identity. A conflicting alias disqualifies the entire book."""

    uid, figi = _Uid(book), book.get("figi")
    if (
        not _ValidMessage(book) or not _ValidBookTime(book, "orderbookTs")
        or (require_uid and uid != row["uid"])
        or not ((uid and uid == row["uid"]) or (figi and figi == row["figi"]))
        or (uid and row["uid"] and uid != row["uid"]) or (figi and row["figi"] and figi != row["figi"])
    ):
        raise ValueError("invalid or foreign bond book")
    return book


def _Quotes(row: dict[str, Any], book: dict[str, Any], terms: BondTerms) -> None:
    """Convert each mark from percent of current par to clean cash per security once."""

    nominal = terms.nominal
    row["orderbookTs"] = book.get("orderbookTs")
    for key in ("bid", "ask", "lastPrice", "closePrice", "limitDown", "limitUp"):
        if key in ("bid", "ask"):
            levels = book.get(key + "s")
            level = levels[0] if isinstance(levels, list) and levels else None
            quote = _Quote(level, "price", "percent") if _ValidMessage(level) else None
        else:
            quote = _Quote(book, key, "percent") if _ValidBookTime(book, key + "Ts") else None
            row[key + "Ts"] = book.get(key + "Ts") if quote else None

        reason = None
        if quote is None or quote.value <= 0:
            reason = "missing_quote"
        elif not nominal or nominal.amount <= 0:
            reason = "missing_principal"
        elif terms.settlement_currency is None:
            reason = "missing_settlement_currency"
        elif nominal.currency != terms.settlement_currency:
            reason = "currency_mismatch"

        row[key + "Percent"] = quote.value if quote and quote.value > 0 else None
        row[key] = CleanBondValue(quote, nominal).amount if quote and nominal and reason is None else None
        row[key + "Currency"] = nominal.currency if nominal and reason is None else None
        row[key + "_reason"] = reason


def _Pricing(
    row: dict[str, Any], terms: BondTerms, book: dict[str, Any], schedule: dict[str, Any],
    settlement: date, assume_entitled: bool, pricing: bool,
) -> None:
    """Reuse the legacy adapter's coupon validation and exact pricing service, excluding display floats."""

    source = {key: row[key] for key in (
        "uid", "figi", "currency", "floatingCouponFlag", "indexedNominalFlag", "amortizationFlag", "perpetualFlag",
    )}
    for key in ("callDate", "maturityDate"):
        source[key] = row[key].isoformat() if row[key] else None
    for key, money in (("aciValue", terms.accrued_interest), ("nominal", terms.nominal)):
        source[key] = EncodeMoney(money) if money else None

    valued = EnrichBond(
        source, book if terms.settlement_currency else {}, schedule,
        settlement=settlement, assume_entitled=assume_entitled,
    )
    row.update(calendar=valued["calendar"], schedule_reason=valued["schedule_reason"])
    if pricing:
        for name in _METRICS:
            value = valued[name]
            row[name] = value.isoformat() if type(value) is date else value
            row[name + "_reason"] = valued[name + "_reason"]
            row[name + "_status"] = valued[name + "_status"]
        row["next_coupon_currency"] = valued["next_coupon_currency"]
        row["day_basis"] = valued["day_basis"]


def ReadBondReport(
    config: SessionConfig, transport_factory: Callable[[SessionConfig], TInvestPortfolioTransport] | None = None, *,
    catalogue: BondSnapshot[BondTerms] | None = None, selection: BondCatalogue | None = None,
    instruments: Iterable[str] | None = None, predicate: Callable[[BondTerms], bool] | None = None,
    groups: tuple[str, ...] = (), settlement: date | None = None, assume_entitled: bool = False,
    client_scope: AccountRef | None = None,
) -> Projection:
    """Select unique catalogue identities before optional reads, then detach a reusable report.

    Supply no groups for a catalogue-only read. A supplied catalogue needs no transport
    unless a selected group requires one. Pricing implies market and coupons. Client
    terms require the exact matching account and produce a separate private projection.
    """

    if config.account.provider != "t-invest" or (
        client_scope is not None and (type(client_scope) is not AccountRef or client_scope != config.account)
    ):
        raise ValueError("foreign bond report scope")
    _ValidateEndpoint(config)
    if type(groups) is not tuple or not set(groups) <= _GROUPS or type(assume_entitled) is not bool:
        raise ValueError("invalid bond report options")
    if settlement is not None and type(settlement) is not date:
        raise TypeError("expected a settlement date")
    if isinstance(instruments, str):
        instruments = (instruments,)
    selected = None if instruments is None else set(instruments)
    if selected is not None and any(type(key) is not str or not key or key.strip() != key for key in selected):
        raise ValueError("expected canonical bond identifiers")
    if catalogue is not None:
        if type(catalogue) is not BondSnapshot or catalogue.account != config.account:
            raise ValueError("foreign bond catalogue")
        BondSnapshot.__post_init__(catalogue)
        if selection is None:
            selection = catalogue.selection
        if selection != catalogue.selection:
            raise ValueError("incompatible catalogue selection")
    if selection is None:
        selection = BondCatalogue()
    if type(selection) is not BondCatalogue or selection.exchange not in (None, "dealer"):
        raise ValueError("invalid catalogue scope")

    transport = None

    def Read(route: str, body: dict[str, object]) -> dict[str, Any]:
        """Acquire the read transport lazily and validate the response before reuse."""

        nonlocal transport
        if transport is None:
            if transport_factory is None:
                raise ValueError("selected bond data requires a transport")
            transport = transport_factory(config)
        payload = transport.Post(f"{config.endpoint.rstrip('/')}/tinkoff.public.invest.api.contract.v1.{route}", body)
        if not isinstance(payload, Mapping):
            raise TypeError("invalid bond response")
        raw = deepcopy(dict(payload))
        header = {k: v for k, v in raw.items() if k != "instruments"} if route == _LIST else raw
        _CheckScope(header, config.account)
        if not _ValidMessage(header):
            raise ValueError("incomplete bond response")
        return raw

    issues: dict[int, str] = {}
    rows = []
    assets: dict[str, object] = {}
    raw_indexes = []

    try:
        if catalogue is None:
            body = {"instrumentStatus": "INSTRUMENT_STATUS_ALL" if selection.include_all else "INSTRUMENT_STATUS_BASE"}
            if selection.exchange:
                body["instrumentExchange"] = "INSTRUMENT_EXCHANGE_DEALER"
            listings = Read(_LIST, body).get("instruments")
            observed = datetime.now(UTC)
            if not isinstance(listings, list):
                raise TypeError("missing bond catalogue")
            normalized = []
            for index, listing in enumerate(listings):
                try:
                    decoded = DecodeBonds(config, selection, {"instruments": [listing]}, observed_at=observed)
                    normalized.append(decoded.rows[0])
                    raw_indexes.append(index)
                except _FAILURES:
                    issues[index] = "invalid_listing"
            catalogue = BondSnapshot(config.account, _LIST, observed, tuple(normalized), selection=selection)

        as_of = settlement or catalogue.observed_at.date()
        indexes = raw_indexes or range(len(catalogue.rows))
        listings_with_ids = []
        seen: dict[tuple[str, str], BondTerms] = {}
        conflicts: set[tuple[str, str]] = set()
        figi_owners: defaultdict[str, set[tuple[str, str]]] = defaultdict(set)

        # A later contradictory record invalidates every row with that primary ID.
        for index, terms in zip(indexes, catalogue.rows, strict=True):
            ids = _Ids(terms)
            namespace = "instrument_uid" if "instrument_uid" in ids else "figi"
            primary = namespace, ids[namespace]
            listings_with_ids.append((index, terms, ids, primary))

            if seen.setdefault(primary, terms) != terms:
                conflicts.add(primary)

            if figi := ids.get("figi"):
                figi_owners[figi].add(primary)

        chosen = []
        retained: set[tuple[str, str]] = set()

        for index, terms, ids, primary in listings_with_ids:
            namespace, key = primary

            if primary in conflicts or (namespace == "figi" and len(figi_owners[key]) > 1):
                issues[index] = "conflicting_listing_aliases"
                continue

            if primary in retained:
                continue

            retained.add(primary)

            if selected is not None and not selected.intersection((*ids.values(), terms.ticker, terms.isin)):
                continue

            if predicate is None or predicate(terms):
                chosen.append((terms, primary))

        if chosen and groups and transport_factory is None:
            raise ValueError("selected bond data requires a transport")
        for terms, (namespace, key) in chosen:
            ref = terms.instrument
            row = _Terms(terms, client_scope is not None)
            row["observed_at"] = catalogue.observed_at
            row["instrument_id"] = key
            row["namespace"] = namespace
            errors: dict[str, str] = {}

            if "detail" in groups:
                try:
                    raw = Read(_DETAIL, {"idType": _ID_TYPES[namespace], "id": key})
                    detail = DecodeBonds(config, ref, raw, observed_at=datetime.now(UTC))
                    terms = detail.rows[0]
                    row.update(_Terms(terms, client_scope is not None))
                    row["observed_at"] = detail.observed_at
                except _FAILURES:
                    errors["detail"] = "unavailable_detail"

            if "asset" in groups:
                asset_id = terms.asset_id
                if asset_id and asset_id not in assets:
                    try:
                        raw = Read(_ASSET, {"id": asset_id})
                        asset = DecodeBondAsset(config, asset_id, raw, observed_at=datetime.now(UTC))
                        assets[asset_id] = {"observed_at": asset.observed_at, **asdict(asset.rows[0])} if asset.rows else None
                    except _FAILURES:
                        assets[asset_id] = None
                row["asset"] = assets.get(asset_id)
                if row["asset"] is None:
                    errors["asset"] = "unavailable_asset"

            book: dict[str, Any] = {}
            schedule: dict[str, Any] = {}
            if "market" in groups or "pricing" in groups:
                try:
                    shared_figi = len(figi_owners.get(row["figi"], ())) > 1
                    book = _CheckedBook(row, Read(_BOOK, {"instrumentId": key, "depth": 1}), require_uid=shared_figi)
                    row["market_observed_at"] = datetime.now(UTC)
                except _FAILURES:
                    errors["market"] = "unavailable_market"
                _Quotes(row, book, terms)

            if "coupons" in groups or "pricing" in groups:
                try:
                    if not row["figi"]:
                        raise ValueError("coupon schedule requires a FIGI")
                    schedule = Read(_COUPONS, {
                        "instrumentId": key,
                        "from": terms.placement_date.isoformat() if terms.placement_date else "1970-01-01T00:00:00Z",
                        "to": terms.maturity_date.isoformat() if terms.maturity_date else "2099-12-31T23:59:59Z",
                    })
                    row["coupons_observed_at"] = datetime.now(UTC)
                except _FAILURES:
                    errors["coupons"] = "unavailable_coupons"
                try:
                    _Pricing(row, terms, book, schedule, as_of, assume_entitled, "pricing" in groups)
                except _FAILURES:
                    errors["pricing"] = "unavailable_pricing"
                    row["calendar"] = ()

            row["errors"] = errors
            rows.append(row)
        data = {
            "provider": config.account.provider, "environment": config.account.environment.value,
            "source": catalogue.source, "observed_at": catalogue.observed_at, "effective_at": catalogue.effective_at,
            "include_all": selection.include_all, "exchange": selection.exchange, "groups": groups,
            "settlement_date": as_of.isoformat(), "assume_entitled": assume_entitled, "rows": rows,
            "issues": [{"index": index, "reason": issues[index]} for index in sorted(issues)],
        }
        if client_scope is not None:
            data["account_id"] = config.account.account_id
        return Projection("scoped_bonds" if client_scope is not None else "bond_report", data)
    finally:
        if transport is not None:
            transport.Close()
