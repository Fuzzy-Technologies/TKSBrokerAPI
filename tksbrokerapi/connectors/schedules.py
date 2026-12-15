"""Provider-neutral reads of one exchange trading schedule."""

from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from typing import Final

from tksbrokerapi.connectors.contract import Capability, ConnectorSession, Operation
from tksbrokerapi.domain.records import TradingCalendar


@dataclass(frozen=True, slots=True)
class TradingScheduleRequest:
    """Select one venue, an exact provider query interval and its calendar zone.

    ``starts_at`` and ``ends_at`` are instants. Adapters may normalize them to
    UTC, but must not derive either bound from the host timezone. ``zone`` is
    used only to label the venue dates returned by the provider.
    """

    exchange: str
    starts_at: datetime
    ends_at: datetime
    zone: tzinfo

    def __post_init__(self) -> None:
        """Reject missing scope, naive bounds and an empty or reversed interval."""

        if (
            not isinstance(self.exchange, str)
            or not self.exchange.strip()
            or self.exchange != self.exchange.strip()
        ):
            raise ValueError("trading schedule requires an exchange")

        if not isinstance(self.zone, tzinfo):
            raise TypeError("trading schedule requires an explicit timezone")

        if not all(isinstance(value, datetime) and value.utcoffset() is not None for value in (
            self.starts_at, self.ends_at,
        )):
            raise ValueError("trading schedule bounds require explicit timezones")

        starts_at = self.starts_at.astimezone(UTC)
        ends_at = self.ends_at.astimezone(UTC)

        if starts_at >= ends_at:
            raise ValueError("trading schedule requires an increasing interval")

        object.__setattr__(self, "starts_at", starts_at)
        object.__setattr__(self, "ends_at", ends_at)


READ_TRADING_SCHEDULE: Final[Operation[TradingScheduleRequest, TradingCalendar]] = Operation(
    "read_trading_schedule", Capability.MARKET_DATA,
)


def ReadTradingSchedule(
    session: ConnectorSession,
    request: TradingScheduleRequest,
    *,
    calendar: TradingCalendar | None = None,
) -> TradingCalendar:
    """Read or validate evidence for this exact provider, venue and interval."""

    if not isinstance(session, ConnectorSession) or not isinstance(request, TradingScheduleRequest):
        raise TypeError("expected a connector session and trading schedule request")

    if calendar is None:
        calendar = session.Invoke(READ_TRADING_SCHEDULE, request)

    if (
        not isinstance(calendar, TradingCalendar)
        or calendar.provider != session.Config.account.provider
        or calendar.venue != request.exchange
        or calendar.zone != request.zone
        or calendar.starts_at != request.starts_at
        or calendar.ends_at != request.ends_at
    ):
        raise ValueError("trading calendar does not match the session and request")

    return calendar
