"""Adapt one T-Invest OptionBy response to exact, read-only instrument terms."""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from enum import StrEnum

from tksbrokerapi.connectors.contract import (
    ConnectorSession,
    InstrumentRef,
    NativeIdentifier,
    SessionConfig,
)
from tksbrokerapi.connectors.options import READ_OPTION
from tksbrokerapi.connectors.tinvest.mapping import (
    Row,
    _Count,
    _ExactTimestamp,
    _Required,
    _Text,
)
from tksbrokerapi.connectors.tinvest.portfolio import (
    TInvestPortfolioTransport,
    _ValidateEndpoint,
)
from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney, DecodeQuotation
from tksbrokerapi.domain.market import Observation
from tksbrokerapi.domain.options import (
    ExerciseStyle,
    OptionPayment,
    OptionSettlement,
    OptionSide,
    OptionTerms,
)

_ROUTE = "InstrumentsService/OptionBy"
_DIRECTION: dict[str | int, OptionSide] = {
    1: OptionSide.PUT, "OPTION_DIRECTION_PUT": OptionSide.PUT,
    2: OptionSide.CALL, "OPTION_DIRECTION_CALL": OptionSide.CALL,
}
_STYLE: dict[str | int, ExerciseStyle] = {
    1: ExerciseStyle.AMERICAN, "OPTION_STYLE_AMERICAN": ExerciseStyle.AMERICAN,
    2: ExerciseStyle.EUROPEAN, "OPTION_STYLE_EUROPEAN": ExerciseStyle.EUROPEAN,
}
_PAYMENT: dict[str | int, OptionPayment] = {
    1: OptionPayment.PREMIUM, "OPTION_PAYMENT_TYPE_PREMIUM": OptionPayment.PREMIUM,
    2: OptionPayment.MARGIN, "OPTION_PAYMENT_TYPE_MARGINAL": OptionPayment.MARGIN,
}
_SETTLEMENT: dict[str | int, OptionSettlement] = {
    1: OptionSettlement.PHYSICAL, "OPTION_EXECUTION_TYPE_PHYSICAL_DELIVERY": OptionSettlement.PHYSICAL,
    2: OptionSettlement.CASH, "OPTION_EXECUTION_TYPE_CASH_SETTLEMENT": OptionSettlement.CASH,
}


def _Enum[T: StrEnum](row: Row, field: str, values: dict[str | int, T], unspecified: str) -> T | None:
    """Decode symbolic and integer codes without accepting booleans or floats."""

    value = row.get(field)

    if value is None or value == unspecified or (type(value) is int and value == 0):
        return None

    if (type(value) is int or isinstance(value, str)) and value in values:
        return values[value]

    raise ValueError(f"unknown T-Invest option {field}")


def _Message(value: object, account_id: str) -> Row:
    """Reject explicit errors, partial envelopes and foreign scope in each consumed message."""

    if not isinstance(value, Mapping):
        raise TypeError("expected an OptionBy object")

    if "code" in value or "error" in value:
        raise RuntimeError("T-Invest returned an option error")

    if any(value.get(key, account_id) != account_id for key in ("accountId", "brokerAccountId")):
        raise ValueError("foreign OptionBy account")

    if (
        value.get("hasNext", False) is not False
        or value.get("nextCursor", "") != "" or value.get("nextPageToken", "") != ""
    ):
        raise ValueError("incomplete OptionBy response")

    return value


def _Option(row: Row, instrument: InstrumentRef, account_id: str) -> OptionTerms:
    """Keep the underlying position ID distinct from the instrument UID and symbol."""

    uid = _Required(row, "uid")

    if uid != instrument.primary.value or _Text(row, "instrumentUid") not in (None, uid):
        raise ValueError("OptionBy returned another instrument")

    position = _Text(row, "positionUid")
    underlying = NativeIdentifier("position_uid", _Required(row, "basicAssetPositionUid"))
    aliases = (NativeIdentifier("position_uid", position),) if position else ()

    if underlying in aliases or not set(instrument.aliases).issubset(aliases):
        raise ValueError("inconsistent OptionBy position identifiers")

    side = _Enum(row, "direction", _DIRECTION, "OPTION_DIRECTION_UNSPECIFIED")
    expiry = _ExactTimestamp(row, "expirationDate")

    if side is None or expiry is None:
        raise ValueError("OptionBy requires a known direction and expirationDate")

    size = row.get("basicAssetSize")
    lot = _Count(row, "lot", positive=True)

    if lot is not None and lot >= 2 ** 31:
        raise ValueError("OptionBy lot exceeds int32 range")

    return OptionTerms(
        instrument=InstrumentRef(instrument.provider, instrument.primary, aliases),
        underlying=InstrumentRef(instrument.provider, underlying),
        side=side,
        strike=DecodeMoney(_Message(row.get("strikePrice"), account_id)),
        expires_at=expiry,
        multiplier=None if size is None else DecodeQuotation(_Message(size, account_id), unit="underlying").value,
        lot_size=lot,
        exercise_style=_Enum(row, "style", _STYLE, "OPTION_STYLE_UNSPECIFIED"),
        payment=_Enum(row, "paymentType", _PAYMENT, "OPTION_PAYMENT_TYPE_UNSPECIFIED"),
        settlement=_Enum(row, "settlementType", _SETTLEMENT, "OPTION_EXECUTION_TYPE_UNSPECIFIED"),
        settlement_currency=_Text(row, "settlementCurrency"),
    )


def OpenTInvestOptions(
    config: SessionConfig, transport_factory: Callable[[SessionConfig], TInvestPortfolioTransport],
) -> ConnectorSession:
    """Bind only OptionBy. The session owns the injected transport and never submits orders."""

    if config.account.provider != "t-invest":
        raise ValueError("expected a T-Invest session")

    _ValidateEndpoint(config)
    url = f"{config.endpoint.rstrip('/')}/tinkoff.public.invest.api.contract.v1.{_ROUTE}"
    transport = transport_factory(config)

    def Detail(request: InstrumentRef) -> Observation[OptionTerms]:
        """Read one explicit UID and fail on conflicting provider, identity or account evidence."""

        if (
            not isinstance(request, InstrumentRef) or request.provider != config.account.provider
            or request.primary.namespace != "instrument_uid" or request.primary.value != request.primary.value.strip()
            or len(request.aliases) > 1
            or any(alias.namespace != "position_uid" or alias.value != alias.value.strip() for alias in request.aliases)
        ):
            raise ValueError("expected a T-Invest option UID and optional position UID")

        payload = transport.Post(url, {"idType": "INSTRUMENT_ID_TYPE_UID", "id": request.primary.value})
        account_id = config.account.account_id
        row = _Message(_Message(payload, account_id).get("instrument"), account_id)
        terms = _Option(row, request, account_id)

        return Observation(config.account, _ROUTE, datetime.now(UTC), (terms,))

    return ConnectorSession(config, (READ_OPTION.Bind(Detail),), close=transport.Close)
