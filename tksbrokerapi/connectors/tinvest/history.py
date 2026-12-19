"""Read exact minute candles through the T-Invest ``GetCandles`` route."""

import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from tksbrokerapi.connectors.contract import ConnectorSession, SessionConfig
from tksbrokerapi.connectors.history import (
    READ_HISTORY_PAGE,
    HistoryBar,
    HistoryPage,
    HistoryQuery,
    HistoryRequest,
    UnsupportedHistoryRange,
)
from tksbrokerapi.connectors.tinvest.portfolio import (
    TInvestPortfolioTransport,
    _ValidateEndpoint,
)
from tksbrokerapi.connectors.tinvest.quotations import DecodeQuotation

_PROVIDER = "t-invest"
_ROUTE = "MarketDataService/GetCandles"
_INTERVAL = "CANDLE_INTERVAL_1_MIN"
_SOURCE = "CANDLE_SOURCE_EXCHANGE"
_CHUNK = timedelta(days=1)
_INT64 = re.compile(r"-?[0-9]{1,19}")
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})"
)


def _WireTime(value: datetime) -> str:
    """Serialize the validated UTC instant without changing its precision."""

    return value.isoformat().replace("+00:00", "Z")


def _Time(value: object) -> datetime:
    """Decode an exact RFC 3339 instant representable by Python's datetime."""

    if not isinstance(value, str) or _TIMESTAMP.fullmatch(value) is None:
        raise ValueError("invalid T-Invest candle time")

    try:
        result = datetime.fromisoformat(value)
    except ValueError as error:
        raise ValueError("invalid T-Invest candle time") from error

    if result.utcoffset() != timedelta(0):
        raise ValueError("T-Invest candle time must use UTC")

    return result.astimezone(UTC)


def _Volume(value: object) -> Decimal:
    """Decode the provider's nonnegative int64 lot count without float conversion."""

    if isinstance(value, str) and _INT64.fullmatch(value):
        value = int(value)

    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError("invalid T-Invest candle volume")

    return Decimal(value)


def _Price(row: Mapping[str, object], field: str, unit: str) -> Decimal:
    """Decode one required quotation without accepting another JSON shape."""

    value = row.get(field)

    if not isinstance(value, Mapping):
        raise TypeError(f"T-Invest candle requires a {field} quotation")

    return DecodeQuotation(value, unit=unit).value


def _Envelope(
    payload: object, request: HistoryRequest
) -> tuple[Mapping[str, object], ...]:
    """Reject errors, partial envelopes, foreign price units and non-list rows."""

    if not isinstance(payload, Mapping):
        raise TypeError("T-Invest GetCandles response must be an object")

    if "code" in payload or "error" in payload:
        raise RuntimeError("T-Invest returned a candle history error")

    if (
        payload.get("isPartial", False) is not False
        or payload.get("partial", False) is not False
        or payload.get("hasNext", False) is not False
        or payload.get("nextCursor", "") not in ("", None)
        or payload.get("nextPageToken", "") not in ("", None)
    ):
        raise ValueError("T-Invest candle history response is incomplete")

    price_unit = payload.get("priceCurrency")

    if (
        not isinstance(price_unit, str)
        or not price_unit
        or price_unit.casefold() != request.query.price_unit.casefold()
    ):
        raise ValueError("T-Invest candle history has another price unit")

    rows = payload.get("candles")

    if not isinstance(rows, list) or not all(isinstance(row, Mapping) for row in rows):
        raise TypeError("T-Invest candle history requires a candle list")

    return tuple(rows)


def _Bar(row: Mapping[str, object], request: HistoryRequest) -> HistoryBar:
    """Map one minute candle while preserving quotation and volume precision."""

    source = row.get("candleSourceType", _SOURCE)

    if source != _SOURCE:
        raise ValueError("T-Invest returned a candle from another source")

    complete = row.get("isComplete")

    if type(complete) is not bool:
        raise ValueError("T-Invest candle requires an explicit completion status")

    unit = request.query.price_unit

    return HistoryBar(
        _Time(row.get("time")),
        request.query.source,
        complete,
        _Price(row, "open", unit),
        _Price(row, "high", unit),
        _Price(row, "low", unit),
        _Price(row, "close", unit),
        _Volume(row.get("volume")),
    )


def _Instrument(request: HistoryRequest) -> str:
    """Select an identifier accepted by GetCandles without guessing from a ticker."""

    identifier = request.query.instrument.primary

    if identifier.namespace not in ("instrument_uid", "figi"):
        raise UnsupportedHistoryRange(
            "T-Invest history requires an instrument UID or FIGI"
        )

    return identifier.value


def _CheckQuery(request: HistoryRequest, config: SessionConfig) -> None:
    """Keep this adapter's deliberately small minute-history contract explicit."""

    query = request.query

    if request.config != config or type(query) is not HistoryQuery:
        raise ValueError("history request does not match the T-Invest session")
    if not query.start <= request.start < request.end <= query.end:
        raise ValueError("history request lies outside its query")
    if query.instrument.provider != _PROVIDER:
        raise UnsupportedHistoryRange("T-Invest history requires a T-Invest instrument")
    if query.interval != "1m":
        raise UnsupportedHistoryRange(
            "T-Invest history currently supports only 1m candles"
        )
    if query.source != "exchange":
        raise UnsupportedHistoryRange(
            "T-Invest history currently supports only exchange candles"
        )
    if query.volume_unit != "lots":
        raise UnsupportedHistoryRange(
            "T-Invest candle volume is available only in lots"
        )
    if any(
        (value.second, value.microsecond) != (0, 0)
        for value in (request.start, request.end)
    ):
        raise UnsupportedHistoryRange(
            "T-Invest minute history requires minute-aligned bounds"
        )
    if request.cursor is not None:
        raise ValueError("T-Invest GetCandles does not use a cursor")


def OpenTInvestHistory(
    config: SessionConfig,
    transport_factory: Callable[[SessionConfig], TInvestPortfolioTransport],
) -> ConnectorSession:
    """Bind read-only, one-day minute chunks to an injected T-Invest transport."""

    if config.account.provider != _PROVIDER:
        raise ValueError("expected a T-Invest session")

    _ValidateEndpoint(config)
    url = (
        f"{config.endpoint.rstrip('/')}/tinkoff.public.invest.api.contract.v1.{_ROUTE}"
    )
    transport = transport_factory(config)

    def Read(request: HistoryRequest) -> HistoryPage:
        """Read one bounded window; the generic journal owns multi-year resume."""

        if type(request) is not HistoryRequest:
            raise TypeError("expected an exact history request")

        _CheckQuery(request, config)
        chunk_end = min(request.end, request.start + _CHUNK)
        payload = transport.Post(
            url,
            {
                "instrumentId": _Instrument(request),
                "from": _WireTime(request.start),
                "to": _WireTime(chunk_end),
                "interval": _INTERVAL,
                "candleSourceType": _SOURCE,
            },
        )
        bars = tuple(_Bar(row, request) for row in _Envelope(payload, request))

        return HistoryPage(request, chunk_end, bars, None)

    return ConnectorSession(
        config, (READ_HISTORY_PAGE.Bind(Read),), close=transport.Close
    )
