"""Map T-Invest bond REST reads to scoped immutable market observations.

The raw JSON is private replay evidence. No links are fetched and no market
depth, agency opinion, app stars or instrument suitability are inferred.
"""

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Protocol, cast

from tksbrokerapi.connectors.bonds import LIST_BONDS, READ_BOND, READ_BOND_ASSET, BondCatalogue, BondSnapshot
from tksbrokerapi.connectors.contract import AccountRef, ConnectorSession, InstrumentRef, NativeIdentifier, SessionConfig
from tksbrokerapi.connectors.tinvest.mapping import (
    BindTInvest,
    Row,
    _Count,
    _Identifiers,
    _Required,
    _Text,
    _Timestamp,
)
from tksbrokerapi.connectors.tinvest.portfolio import TInvestPortfolioTransport, _ValidateEndpoint
from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney, DecodeQuotation, _DecodeAmount
from tksbrokerapi.connectors.tinvest.reads import CatalogueInstrumentUID, CheckInstrumentAliases, ReadInstrumentCatalogue
from tksbrokerapi.domain.bonds import AgencyRating, BondAsset, BondTerms, Brand, BrokerRisk, MarginTerms, RiskQuality
from tksbrokerapi.domain.money import Money, Quotation, _CurrencyCode

_LIST = "InstrumentsService/Bonds"
_DETAIL = "InstrumentsService/BondBy"
_ASSET = "InstrumentsService/GetAssetBy"
_ID_TYPES = {"instrument_uid": "INSTRUMENT_ID_TYPE_UID", "figi": "INSTRUMENT_ID_TYPE_FIGI"}
_RISK = {
    1: BrokerRisk.LOW, "RISK_LEVEL_LOW": BrokerRisk.LOW,
    2: BrokerRisk.MODERATE, "RISK_LEVEL_MODERATE": BrokerRisk.MODERATE,
    3: BrokerRisk.HIGH, "RISK_LEVEL_HIGH": BrokerRisk.HIGH,
}


class _ReferenceBinding(Protocol):
    """Describe the shared mapper surface used by the bond decoder."""

    reference: Callable[[tuple[tuple[str, str], ...]], InstrumentRef]


_REFERENCE = cast(Callable[[], _ReferenceBinding], BindTInvest)().reference
# Only supported messages reserve code/error and pagination keys. Unknown
# extensions may use those names for unrelated concepts such as a country code.
_MESSAGES = frozenset({
    "instruments", "instrument", "asset", "security", "bond", "ratings", "brand",
    "nominal", "initialNominal", "currentNominal", "placementPrice", "aciValue", "issueSize", "issueSizePlan",
    "minPriceIncrement", "rateSpreadPct", "klong", "kshort", "dlong", "dshort",
    "dlongMin", "dshortMin", "dlongClient", "dshortClient",
    "bids", "asks", "price", "lastPrice", "closePrice", "limitDown", "limitUp", "events", "payOneBond",
})


def _Object(value: object) -> Row:
    """Refuse malformed nested messages rather than fabricating empty fields."""

    if not isinstance(value, Mapping):
        raise TypeError("expected a T-Invest JSON object")

    return value


def _String(row: Row, key: str) -> str | None:
    """Retain the provider's text, including an explicit empty free-form value."""

    value = row.get(key)

    if value is not None and not isinstance(value, str):
        raise TypeError(f"expected a string for {key}")

    return value


def _Flag(row: Row, key: str) -> bool | None:
    """Reject numeric flags and truthy strings such as 'false'."""

    value = row.get(key)

    if value is not None and not isinstance(value, bool):
        raise TypeError(f"expected a boolean for {key}")

    return value


def _Code(row: Row, key: str) -> str | int | None:
    """Preserve both numeric and symbolic enum encodings, including future codes."""

    value = row.get(key)

    if value is not None and type(value) not in (str, int):
        raise TypeError(f"expected a symbol or integer for {key}")

    return cast(str | int | None, value)


def _Currency(row: Row, key: str) -> str | None:
    """Validate an explicit denomination without borrowing another field's currency."""

    value = _Text(row, key)

    return None if value is None else _CurrencyCode(value)


def _SmallCount(row: Row, key: str) -> int | None:
    """Bound a lot size or coupon frequency to the documented int32 range."""

    count = _Count(row, key)

    if count is not None and count >= 2 ** 31:
        raise ValueError(f"T-Invest {key} exceeds int32 range")

    return count


def _Cash(row: Row, key: str) -> Money | None:
    """Use the embedded MoneyValue currency even when settlement differs."""

    value = row.get(key)

    return None if value is None else DecodeMoney(_Object(value))


def _PlacementPrice(row: Row) -> Money | None:
    """Treat the broker's all-default placement price as unavailable."""

    value = row.get("placementPrice")

    if value is None:
        return None

    payload = _Object(value)

    if (
        payload.keys() == {"currency", "units", "nano"} and payload["currency"] == ""
        and _DecodeAmount(payload).is_zero()
    ):
        return None

    return DecodeMoney(payload)


def _Quote(row: Row, key: str, unit: str) -> Quotation | None:
    """Decode a quotation in the unit of its specific source field."""

    value = row.get(key)

    return None if value is None else DecodeQuotation(_Object(value), unit=unit)


def _Risk(row: Row) -> tuple[BrokerRisk, RiskQuality]:
    """Only explicit recognized assessments have an ordered interpretation."""

    value = _Code(row, "riskLevel")

    if value in _RISK:
        return _RISK[value], RiskQuality.REPORTED

    if "riskLevel" not in row:
        return BrokerRisk.UNKNOWN, RiskQuality.MISSING

    if value is None:
        return BrokerRisk.UNKNOWN, RiskQuality.NULL

    if value in (0, "RISK_LEVEL_UNSPECIFIED"):
        return BrokerRisk.UNKNOWN, RiskQuality.UNSPECIFIED

    return BrokerRisk.UNKNOWN, RiskQuality.UNRECOGNIZED


def _Tests(row: Row) -> tuple[str, ...] | None:
    """Keep account-specific outstanding tests distinct from a missing response."""

    tests = row.get("requiredTests")

    if tests is None:
        return None

    if not isinstance(tests, list) or not all(isinstance(item, str) for item in tests):
        raise TypeError("requiredTests must be an array of strings")

    return tuple(tests)


def _Ratings(row: Row) -> tuple[AgencyRating, ...] | None:
    """Keep order and revisions, including conflicting views from one agency."""

    ratings = row.get("ratings")

    if ratings is None:
        return None

    if not isinstance(ratings, list):
        raise TypeError("ratings must be an array")

    return tuple(
        AgencyRating(
            _String(item, "agencyName"), _String(item, "ratingLevel"), _Timestamp(_Text(item, "ratingDate")),
            _String(item, "forecast"), _Flag(item, "isUnderWatch"), _String(item, "pressReleaseLink"),
        )
        for item in map(_Object, ratings)
    )


def _Brand(row: Row) -> Brand | None:
    """Return display metadata only when a brand message was supplied."""

    if row.get("brand") is None:
        return None

    brand = _Object(row["brand"])

    return Brand(_String(brand, "logoName"), _String(brand, "logoBaseColor"), _String(brand, "textColor"))


def _Bond(row: Row) -> BondTerms:
    """Decode one listing without applying portfolio or trading defaults."""

    level, quality = _Risk(row)

    return BondTerms(
        instrument=_REFERENCE(_Identifiers(row)),
        isin=_Text(row, "isin"),
        ticker=_Text(row, "ticker"),
        class_code=_Text(row, "classCode"),
        name=_String(row, "name"),
        position_id=_Text(row, "positionUid"),
        asset_id=_Text(row, "assetUid"),
        exchange=_String(row, "exchange"),
        settlement_exchange=_Code(row, "realExchange"),
        brand=_Brand(row),
        bond_type=_Code(row, "bondType"),
        issue_kind=_String(row, "issueKind"),
        registration_date=_Timestamp(_Text(row, "stateRegDate")),
        placement_date=_Timestamp(_Text(row, "placementDate")),
        placement_price=_PlacementPrice(row),
        issue_size=_Count(row, "issueSize"),
        planned_issue_size=_Count(row, "issueSizePlan"),
        maturity_date=_Timestamp(_Text(row, "maturityDate")),
        call_date=_Timestamp(_Text(row, "callDate")),
        settlement_currency=_Currency(row, "currency"),
        nominal=_Cash(row, "nominal"),
        initial_nominal=_Cash(row, "initialNominal"),
        indexed_nominal=_Flag(row, "indexedNominalFlag"),
        amortizing=_Flag(row, "amortizationFlag"),
        perpetual=_Flag(row, "perpetualFlag"),
        accrued_interest=_Cash(row, "aciValue"),
        coupons_per_year=_SmallCount(row, "couponQuantityPerYear"),
        floating_coupon=_Flag(row, "floatingCouponFlag"),
        base_type_name=_String(row, "baseTypeName"),
        rate_spread=_Quote(row, "rateSpreadPct", "percent"),
        risk_level=level,
        risk_quality=quality,
        ratings=_Ratings(row),
        liquidity_flag=_Flag(row, "liquidityFlag"),
        subordinated=_Flag(row, "subordinatedFlag"),
        country_of_risk=_String(row, "countryOfRisk"),
        country_of_risk_name=_String(row, "countryOfRiskName"),
        sector=_String(row, "sector"),
        required_tests=_Tests(row),
        individual_savings_account=_Flag(row, "forIisFlag"),
        qualified_only=_Flag(row, "forQualInvestorFlag"),
        blocked_tca=_Flag(row, "blockedTcaFlag"),
        weekend=_Flag(row, "weekendFlag"),
        otc=_Flag(row, "otcFlag"),
        lot_size=_SmallCount(row, "lot"),
        tick=_Quote(row, "minPriceIncrement", "percent"),
        trading_status=_Code(row, "tradingStatus"),
        buy_available=_Flag(row, "buyAvailableFlag"),
        sell_available=_Flag(row, "sellAvailableFlag"),
        api_trade_available=_Flag(row, "apiTradeAvailableFlag"),
        short_enabled=_Flag(row, "shortEnabledFlag"),
        first_minute_candle=_Timestamp(_Text(row, "first1minCandleDate")),
        first_daily_candle=_Timestamp(_Text(row, "first1dayCandleDate")),
        margin=MarginTerms(
            long_coefficient=_Quote(row, "klong", "coefficient"),
            short_coefficient=_Quote(row, "kshort", "coefficient"),
            long_rate=_Quote(row, "dlong", "ratio"),
            short_rate=_Quote(row, "dshort", "ratio"),
            long_min=_Quote(row, "dlongMin", "ratio"),
            short_min=_Quote(row, "dshortMin", "ratio"),
            client_long=_Quote(row, "dlongClient", "ratio"),
            client_short=_Quote(row, "dshortClient", "ratio"),
        ),
    )


def _Asset(asset_id: str, row: Row) -> BondAsset:
    """Keep the asset's cash volume distinct from the listing's security count."""

    currency = _Currency(row, "nominalCurrency")
    unit = currency or "nominal_currency_unknown"

    return BondAsset(
        asset_id=asset_id,
        borrower=_String(row, "borrowName"),
        nominal_currency=currency,
        current_nominal=_Quote(row, "currentNominal", unit),
        nominal=_Quote(row, "nominal", unit),
        issue_amount=_Quote(row, "issueSize", "issue_amount"),
        planned_issue_size=_Quote(row, "issueSizePlan", "securities"),
        issue_kind=_String(row, "issueKind"),
        interest_kind=_String(row, "interestKind"),
        coupons_per_year=_SmallCount(row, "couponQuantityPerYear"),
        indexed_nominal=_Flag(row, "indexedNominalFlag"),
        subordinated=_Flag(row, "subordinatedFlag"),
        collateralized=_Flag(row, "collateralFlag"),
        tax_free_flag=_Flag(row, "taxFreeFlag"),
        amortizing=_Flag(row, "amortizationFlag"),
        floating_coupon=_Flag(row, "floatingCouponFlag"),
        perpetual=_Flag(row, "perpetualFlag"),
        maturity_date=_Timestamp(_Text(row, "maturityDate")),
        return_condition=_String(row, "returnCondition"),
        registration_date=_Timestamp(_Text(row, "stateRegDate")),
        placement_date=_Timestamp(_Text(row, "placementDate")),
        placement_price=_Quote(row, "placementPrice", "placement_price"),
    )


def _CheckScope(value: object, account: AccountRef, *, message: bool = True) -> None:
    """Check retained account aliases and explicit scope on consumed messages."""

    if isinstance(value, (list, tuple)):
        for item in value:
            _CheckScope(item, account, message=message)

        return

    if not isinstance(value, Mapping):
        return

    if (
        value.get("accountId", account.account_id) != account.account_id
        or value.get("brokerAccountId", account.account_id) != account.account_id
    ):
        raise ValueError("T-Invest read does not match the session")

    if message:
        if (
            value.get("provider", account.provider) != account.provider
            or value.get("environment", account.environment) != account.environment
        ):
            raise ValueError("T-Invest read does not match the session provider or environment")

        if "code" in value or "error" in value:
            raise RuntimeError("T-Invest returned a bond read error")

        if (
            value.get("hasNext", False) is not False
            or value.get("nextPageToken", "") != "" or value.get("nextCursor", "") != ""
        ):
            raise ValueError("T-Invest bond response is incomplete")

    for key, child in value.items():
        if isinstance(child, (dict, list, tuple)):
            _CheckScope(child, account, message=message and key in _MESSAGES)


def _Evidence(config: SessionConfig, payload: Row) -> tuple[tuple[str, str], ...]:
    """Detach the entire response, including unknown nested attributes, for private replay."""

    if config.account.provider != "t-invest":
        raise ValueError("expected a T-Invest session")

    _CheckScope(payload, config.account)

    return (("t-invest.bonds.v1", json.dumps(dict(payload), separators=(",", ":"), allow_nan=False)),)


def DecodeBonds(
    config: SessionConfig, selection: BondCatalogue | InstrumentRef, payload: Row, *,
    observed_at: datetime, effective_at: datetime | None = None,
) -> BondSnapshot[BondTerms]:
    """Normalize a recorded list or detail. Supply an effective time only with dated evidence."""

    extensions = _Evidence(config, _Object(payload))

    if isinstance(selection, BondCatalogue):
        source = _LIST
        instruments = payload.get("instruments")

        if not isinstance(instruments, list):
            raise TypeError("Bonds must include an instruments array")

        rows = tuple(_Bond(_Object(row)) for row in instruments)

    elif isinstance(selection, InstrumentRef):
        source = _DETAIL
        instrument = _Object(payload.get("instrument"))
        ids = dict(_Identifiers(instrument))
        CheckInstrumentAliases((payload, instrument), uid=ids.get("instrument_uid"), figi=ids.get("figi"))
        rows = (_Bond(instrument),)

    else:
        raise TypeError("expected a catalogue selection or instrument reference")

    return BondSnapshot(
        config.account, source, observed_at, rows, selection=selection, effective_at=effective_at, extensions=extensions,
    )


def DecodeBondAsset(
    config: SessionConfig, asset_id: str, payload: Row, *, observed_at: datetime,
) -> BondSnapshot[BondAsset]:
    """Normalize a selected asset, keeping a missing optional supplement unavailable."""

    extensions = _Evidence(config, _Object(payload))
    asset = _Object(payload.get("asset"))

    if _Required(asset, "uid") != asset_id or _Code(asset, "type") not in (None, 4, "ASSET_TYPE_SECURITY"):
        raise ValueError("expected the requested security asset")

    security = _Object(asset["security"]) if asset.get("security") is not None else {}

    if _String(security, "type") not in (None, "bond"):
        raise ValueError("expected a bond security")

    rows = () if security.get("bond") is None else (_Asset(asset_id, _Object(security["bond"])),)

    return BondSnapshot(config.account, _ASSET, observed_at, rows, selection=asset_id, extensions=extensions)


def OpenTInvestBonds(
    config: SessionConfig,
    transport_factory: Callable[[SessionConfig], TInvestPortfolioTransport],
) -> ConnectorSession:
    """Bind three explicit, read-only operations without loading a catalogue or an account."""

    if config.account.provider != "t-invest":
        raise ValueError("expected a T-Invest session")

    _ValidateEndpoint(config)
    prefix = f"{config.endpoint.rstrip('/')}/tinkoff.public.invest.api.contract.v1."
    transport = transport_factory(config)

    def Catalogue(request: BondCatalogue) -> BondSnapshot[BondTerms]:
        """One list call per explicit request, without per-listing enrichment."""

        body = {"instrumentStatus": "INSTRUMENT_STATUS_ALL" if request.include_all else "INSTRUMENT_STATUS_BASE"}

        if request.exchange is not None:
            if request.exchange != "dealer":
                raise ValueError("unsupported bond exchange filter")

            body["instrumentExchange"] = "INSTRUMENT_EXCHANGE_DEALER"

        payload = transport.Post(prefix + _LIST, body)

        return DecodeBonds(config, request, payload, observed_at=datetime.now(UTC))

    def Detail(request: InstrumentRef) -> BondSnapshot[BondTerms]:
        """Resolve only a provider-scoped instrument UID or FIGI."""

        if request.provider != config.account.provider or request.primary.namespace not in _ID_TYPES:
            raise ValueError("expected a T-Invest bond UID or FIGI")

        namespace, identifier = request.primary.namespace, request.primary.value

        if namespace == "figi":
            uids = {alias.value for alias in request.aliases if alias.namespace == "instrument_uid"}

            if len(uids) > 1:
                raise ValueError("Conflicting T-Invest bond UIDs")

            catalogue = ReadInstrumentCatalogue(config, transport.Post, sections=("Bonds",))
            identifier = CatalogueInstrumentUID(catalogue, identifier, uid=next(iter(uids), ""))
            namespace = "instrument_uid"

        body = {"idType": _ID_TYPES[namespace], "id": identifier}
        payload = transport.Post(prefix + _DETAIL, body)
        result = DecodeBonds(config, request, payload, observed_at=datetime.now(UTC))

        if result.rows[0].instrument.primary != NativeIdentifier(namespace, identifier):
            raise ValueError("BondBy differs from the selected instrument UID")

        return result

    def Asset(asset_id: str) -> BondSnapshot[BondAsset]:
        """Read a specific asset UID only on an explicit request."""

        if not isinstance(asset_id, str) or not asset_id.strip():
            raise ValueError("expected a bond asset UID")

        payload = transport.Post(prefix + _ASSET, {"id": asset_id})

        return DecodeBondAsset(config, asset_id, payload, observed_at=datetime.now(UTC))

    return ConnectorSession(
        config, (LIST_BONDS.Bind(Catalogue), READ_BOND.Bind(Detail), READ_BOND_ASSET.Bind(Asset)), close=transport.Close,
    )
