"""Read one exchange schedule through an injected T-Invest REST transport."""

from collections.abc import Callable, Mapping
from datetime import datetime

from tksbrokerapi.connectors.contract import ConnectorSession, SessionConfig
from tksbrokerapi.connectors.schedules import (
    READ_TRADING_SCHEDULE,
    TradingScheduleRequest,
)
from tksbrokerapi.connectors.tinvest.mapping import ExchangeCalendar
from tksbrokerapi.connectors.tinvest.portfolio import (
    TInvestPortfolioTransport,
    _ValidateEndpoint,
)
from tksbrokerapi.domain.records import TradingCalendar

_PROVIDER = "t-invest"
_ROUTE = "InstrumentsService/TradingSchedules"


def _WireTime(value: datetime) -> str:
    """Serialize the already validated UTC instant without changing precision."""

    return value.isoformat().replace("+00:00", "Z")


def OpenTInvestTradingSchedules(
    config: SessionConfig,
    transport_factory: Callable[[SessionConfig], TInvestPortfolioTransport],
) -> ConnectorSession:
    """Bind the read-only TradingSchedules operation to one T-Invest origin."""

    if config.account.provider != _PROVIDER:
        raise ValueError("expected a T-Invest session")

    _ValidateEndpoint(config)
    url = f"{config.endpoint.rstrip('/')}/tinkoff.public.invest.api.contract.v1.{_ROUTE}"
    transport = transport_factory(config)

    def Read(request: TradingScheduleRequest) -> TradingCalendar:
        """Request one explicit exchange and preserve unavailable as ``days=None``."""

        if not isinstance(request, TradingScheduleRequest):
            raise TypeError("expected a trading schedule request")

        payload = transport.Post(url, {
            "exchange": request.exchange,
            "from": _WireTime(request.starts_at),
            "to": _WireTime(request.ends_at),
        })

        if not isinstance(payload, Mapping):
            raise TypeError("T-Invest TradingSchedules response must be an object")

        if "code" in payload or "error" in payload:
            raise RuntimeError("T-Invest returned a trading schedule error")

        if (
            payload.get("hasNext", False) is not False
            or payload.get("nextPageToken", "") != ""
            or payload.get("nextCursor", "") != ""
        ):
            raise ValueError("T-Invest trading schedule response is incomplete")

        return ExchangeCalendar(
            payload,
            request.exchange,
            zone=request.zone,
            starts_at=request.starts_at,
            ends_at=request.ends_at,
        )

    return ConnectorSession(config, (READ_TRADING_SCHEDULE.Bind(Read),), close=transport.Close)
