"""Map T-Invest REST observations into provider-neutral records without broker I/O."""

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, tzinfo
from decimal import Decimal
from typing import Any

from tksbrokerapi.connectors.contract import (
    AccountRef,
    InstrumentRef,
    NativeIdentifier,
    PortfolioPosition,
)
from tksbrokerapi.domain.market import Execution, OpenOrder
from tksbrokerapi.domain.money import Money, Quotation
from tksbrokerapi.domain.records import (
    AccountDetails,
    InstrumentTerms,
    OrderUpdate,
    SessionKind,
    TradingCalendar,
    TradingDay,
    TradingSession,
)
from tksbrokerapi.instrument_identity import (
    CheckFallbackFIGI,
    IndexListing,
    InstrumentSelectionError,
    ResolveListing,
    TradingClass,
)

type Row = Mapping[str, object]
type Identifiers = tuple[tuple[str, str], ...]

_PROVIDER = "t-invest"
_ACCOUNT_STATUS = {"ACCOUNT_STATUS_NEW": "opening", "ACCOUNT_STATUS_OPEN": "open", "ACCOUNT_STATUS_CLOSED": "closed"}
_ORDER_STATUS = {
    "EXECUTION_REPORT_STATUS_NEW": "active",
    "EXECUTION_REPORT_STATUS_PARTIALLYFILL": "partial",
    "EXECUTION_REPORT_STATUS_FILL": "filled",
    "EXECUTION_REPORT_STATUS_CANCELLED": "cancelled",
    "EXECUTION_REPORT_STATUS_REJECTED": "rejected",
}
_SIDE = {"ORDER_DIRECTION_BUY": "buy", "ORDER_DIRECTION_SELL": "sell"}


def _Text(row: Row, field: str) -> str | None:
    """Distinguish omitted optional values from malformed identifiers."""

    value = row.get(field)

    if value is None or value == "":
        return None

    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"invalid or missing T-Invest {field}. Expected text must be non-empty with no surrounding spaces.")

    return value


def _Required(row: Row, field: str) -> str:
    """Reject missing identifiers without converting them to placeholder values."""

    text = _Text(row, field)

    if text is None:
        raise ValueError(f"T-Invest requires {field}")

    return text


def _Count(row: Row, field: str, *, positive: bool = False) -> int | None:
    """Validate integer counts without accepting booleans or fractional lots."""

    value = row.get(field)

    if value is None:
        return None

    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 19:
        value = int(value)

    if type(value) is not int or not int(positive) <= value < 2 ** 63:
        raise ValueError(f"invalid T-Invest {field}")

    return value


def _Uid(row: Row) -> str | None:
    """Unify the catalogue and portfolio UID spellings without hiding a conflict."""

    uid, alternate = _Text(row, "uid"), _Text(row, "instrumentUid")

    if uid and alternate and uid != alternate:
        raise ValueError("conflicting T-Invest instrument UIDs")

    return uid or alternate


def _Identifiers(row: Row) -> Identifiers:
    """Choose UID before FIGI and never substitute a ticker for a missing ID."""

    native = (("instrument_uid", _Uid(row)), ("figi", _Text(row, "figi")))

    if not any(value for _, value in native):
        raise ValueError("T-Invest instrument requires UID or FIGI")

    return tuple((name, value) for name, value in native if value)


class InstrumentCatalogue[Reference, Quote]:
    """Index all listings without depending on the order of API responses."""

    def __init__(self, rows: Iterable[tuple[Identifiers, InstrumentTerms[Reference, Quote]]]) -> None:
        """Keep all rows and index every supported selector independently."""

        self._rows: list[tuple[dict[str, str], InstrumentTerms[Reference, Quote]]] = []
        self._index: defaultdict[tuple[str, str | tuple[str, str]], set[int]] = defaultdict(set)

        for index, (identifiers, terms) in enumerate(rows):
            native = dict(identifiers)
            self._rows.append((native, terms))
            IndexListing(
                self._index, index, ticker=terms.symbol or "", class_code=terms.board or "",
                figi=native.get("figi", ""), uid=native.get("instrument_uid", ""),
            )

    def _Candidates(self, records: set[int]) -> tuple[dict, ...]:
        """Describe the selected identities independent of the wire order."""

        identities = []

        for record in records:
            native, terms = self._rows[record]
            identities.append((
                terms.symbol or "", native.get("figi", ""), native.get("instrument_uid", ""), terms.board or "",
            ))

        return tuple(
            {"ticker": ticker, "figi": figi, "uid": uid, "classCode": board}
            for ticker, figi, uid, board in sorted(identities)
        )

    def Resolve(
        self, *, uid: str | None = None, figi: str | None = None,
        ticker: str | None = None, class_code: str | None = None, classCode: str | None = None,
    ) -> InstrumentTerms[Reference, Quote]:
        """Accept explicit keys or TICKER:CLASS and retain exact native identifiers."""

        return self._Resolve(uid, figi, ticker, class_code, classCode, shorthand=True)

    def _Resolve(
        self, uid: str | None, figi: str | None, ticker: str | None, class_code: str | None,
        classCode: str | None = None, *, shorthand: bool,
    ) -> InstrumentTerms[Reference, Quote]:
        """Use the common resolver while preserving the connector's lookup errors."""

        if not (uid or figi or ticker):
            raise ValueError("provide a UID, FIGI or symbol")

        if "" in (uid, figi, ticker, class_code):
            raise LookupError("unknown or conflicting instrument identifiers")

        try:
            record = ResolveListing(
                self._index, uid=uid or "", figi=figi or "", ticker=ticker or "",
                class_code=TradingClass(class_code or "", classCode), shorthand=shorthand, describe=self._Candidates,
            )
            native, terms = self._rows[record]
            CheckFallbackFIGI(self._index, native.get("figi", ""), native.get("instrument_uid", ""), self._Candidates)

        except InstrumentSelectionError as error:
            if error.reason == "Ambiguous":
                raise LookupError("ambiguous instrument identifier") from error

            raise LookupError("unknown or conflicting instrument identifiers") from error

        return terms

    def CheckIdentity(self, row: Row) -> None:
        """Reject conflicting aliases while preserving completely unlisted holdings."""

        uid, figi = _Uid(row), _Text(row, "figi")

        if uid and figi:
            by_uid = self._index.get(("uid", uid), set())
            by_figi = self._index.get(("figi", figi), set())

            if (by_uid or by_figi) and by_uid.isdisjoint(by_figi):
                raise ValueError("conflicting instrument UID and FIGI")

    def ResolveRow(self, row: Row) -> InstrumentTerms[Reference, Quote]:
        """Require all supplied provider selectors to identify the same listing."""

        return self._Resolve(
            _Uid(row), _Text(row, "figi"), _Text(row, "ticker"), _Text(row, "classCode"), shorthand=False,
        )


def _Timestamp(value: str | None) -> datetime | None:
    """Require an explicit timezone for each reported session boundary."""

    if value is None:
        return None

    stamp = datetime.fromisoformat(value)

    if stamp.tzinfo is None:
        raise ValueError("T-Invest session time requires a timezone")

    return stamp.astimezone(UTC)


_PHASES = (
    (SessionKind.PREMARKET, "premarketStartTime", "premarketEndTime"),
    (SessionKind.OPENING_AUCTION, "openingAuctionStartTime", "openingAuctionEndTime"),
    (SessionKind.CLEARING, "clearingStartTime", "clearingEndTime"),
    (SessionKind.CLOSING_AUCTION, "closingAuctionStartTime", "closingAuctionEndTime"),
    (SessionKind.EVENING_OPENING_AUCTION, "eveningOpeningAuctionStartTime", None),
    (SessionKind.EVENING, "eveningStartTime", "eveningEndTime"),
)
_EXACT_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6}0{0,3})?(?:Z|[+-][0-9]{2}:[0-5][0-9])"
)


def _ExactTimestamp(row: Row, field: str) -> datetime | None:
    """Reject zone-free stamps and sub-microsecond precision that datetime would truncate."""

    value = _Text(row, field)

    if value is not None and not _EXACT_TIME.fullmatch(value):
        raise ValueError(f"{field} requires an explicit timezone and microsecond precision or coarser")

    return _Timestamp(value)


def _Phases(row: Row, trading: bool) -> tuple[TradingSession, ...]:
    """Preserve provider-specific interval names without treating them as regular trading."""

    phases = []

    for kind, first, last in _PHASES if trading else ():
        start = _ExactTimestamp(row, first)
        end = _ExactTimestamp(row, last) if last else None

        if start is not None or end is not None:
            phases.append(TradingSession(kind, start, end))

    intervals = row.get("intervals", [])

    if not isinstance(intervals, list):
        raise TypeError("T-Invest intervals must be a list")

    for item in intervals:
        if not isinstance(item, Mapping) or not isinstance(interval := item.get("interval"), Mapping):
            raise TypeError("T-Invest interval must be an object")

        name = _Required(item, "type")
        kind = SessionKind.DEALER if name == "dealer_regular_trading_session" else SessionKind.EXTENSION
        phases.append(TradingSession(kind, _ExactTimestamp(interval, "startTs"), _ExactTimestamp(interval, "endTs"), name))

    return tuple(phases)


def Schedule(exchange: Row, *, zone: tzinfo = UTC) -> tuple[TradingDay, ...]:
    """Map one venue. Use the calendar zone for date labels and UTC for all phase boundaries."""

    if not isinstance(exchange, Mapping):
        raise TypeError("T-Invest exchange must be an object")

    venue = _Required(exchange, "exchange")
    days = exchange.get("days")

    if not isinstance(days, list):
        raise TypeError("T-Invest trading schedule requires a days list")

    if not isinstance(zone, tzinfo):
        raise TypeError("schedule requires an explicit timezone")

    result = []

    for row in days:
        if not isinstance(row, Mapping):
            raise TypeError("T-Invest trading day must be an object")

        stamp = _ExactTimestamp(row, "date")
        trading = row.get("isTradingDay")

        if stamp is None or type(trading) is not bool:
            raise ValueError("missing or invalid date or isTradingDay")

        day = stamp.astimezone(zone).date()
        start = _ExactTimestamp(row, "startTime") if trading else None
        end = _ExactTimestamp(row, "endTime") if trading else None
        result.append(TradingDay(venue, day, trading, start, end, _Phases(row, trading)))

    return tuple(result)


def ExchangeCalendar(
    response: Row | None,
    venue: str,
    *,
    zone: tzinfo = UTC,
    starts_at: datetime | None = None,
    ends_at: datetime | None = None,
) -> TradingCalendar:
    """Reject failed or partial reads before selecting a venue from fresh or saved evidence."""

    if response is None:
        return TradingCalendar(_PROVIDER, venue, zone, None, starts_at, ends_at)

    if not isinstance(response, Mapping):
        raise TypeError("T-Invest TradingSchedules response must be an object")

    if "code" in response or "error" in response:
        raise RuntimeError("T-Invest returned a trading schedule error")

    if (
        response.get("hasNext", False) is not False
        or response.get("nextPageToken", "") != ""
        or response.get("nextCursor", "") != ""
    ):
        raise ValueError("T-Invest trading schedule response is incomplete")

    exchanges = response.get("exchanges")

    if not isinstance(exchanges, list) or not all(isinstance(row, Mapping) for row in exchanges):
        raise TypeError("T-Invest TradingSchedules requires an exchanges list")

    matches = [row for row in exchanges if _Required(row, "exchange") == venue]

    if len(matches) > 1:
        raise ValueError("duplicate exchange schedule")

    days = Schedule(matches[0], zone=zone) if matches else None

    return TradingCalendar(_PROVIDER, venue, zone, days, starts_at, ends_at)


def Capabilities(session) -> tuple[str, ...]:
    """Use only the groups advertised by the bound connector, without guessing rights."""

    if session.Config.account.provider != _PROVIDER:
        raise ValueError("expected a T-Invest session")

    return tuple(group.value for group in session.Capabilities())


@dataclass(frozen=True, slots=True)
class TInvestMapper[Reference, AccountType, PositionType, Cash, Quote, ActiveOrder, Fill]:
    """Bind the connector, money and market contracts once at application assembly."""

    reference: Callable[[Identifiers], Reference]
    account: Callable[[str, Any, str], AccountType]
    position: Callable[[Any, Row], PositionType]
    money: Callable[[Row], Cash]
    quotation: Callable[..., Quote]
    active_order: Callable[[Reference, str, Decimal | None], ActiveOrder]
    fill: Callable[[Reference, str, str, Decimal, Cash], Fill]

    def Catalogue(self, rows: Iterable[Row], *, quote_unit: str) -> InstrumentCatalogue[Reference, Quote]:
        """Map one quotation convention at a time, keeping distinct trading boards."""

        entries = []
        seen = {}

        for row in rows:
            if not isinstance(row, Mapping):
                raise TypeError("expected a T-Invest instrument object")

            identifiers = _Identifiers(row)
            primary = identifiers[0]
            lot = _Count(row, "lot")

            if primary in seen:
                if seen[primary] != row:
                    raise ValueError("conflicting T-Invest instrument records for the same primary identifier")

                continue

            seen[primary] = row

            step = row.get("minPriceIncrement")
            tick = self.quotation(step, unit=quote_unit) if step is not None else None
            terms = InstrumentTerms(
                self.reference(identifiers), _Required(row, "ticker"),
                _Text(row, "classCode"), _Text(row, "exchange"), lot, tick,
            )
            entries.append((identifiers, terms))

        return InstrumentCatalogue(entries)

    def Account(self, row: Row, *, environment) -> AccountDetails[AccountType]:
        """Keep sandbox and live account identities distinct."""

        status = _Text(row, "status")
        account = self.account(_PROVIDER, environment, _Required(row, "id"))

        return AccountDetails(account, _ACCOUNT_STATUS.get(status or "", "unknown"), status)

    def Position(
        self, config, row: Row, *, catalogue: InstrumentCatalogue[Reference, Quote] | None = None,
    ) -> PositionType:
        """Enrich a FIGI-only holding if possible. Missing metadata never erases a holding."""

        if config.account.provider != _PROVIDER:
            raise ValueError("expected a T-Invest session")

        if catalogue is not None:
            catalogue.CheckIdentity(row)

        position = self.position(config, row)

        if catalogue is None or _Uid(row):
            return position

        try:
            terms = catalogue.ResolveRow(row)

        except LookupError:
            return position

        return replace(position, instrument=terms.instrument)

    def Order(
        self, row: Row, *, catalogue: InstrumentCatalogue[Reference, Quote] | None = None,
    ) -> OrderUpdate[Reference]:
        """Normalize an order read, including the distinction between request and order IDs."""

        instrument = catalogue.ResolveRow(row).instrument if catalogue is not None else self.reference(_Identifiers(row))
        status = _Text(row, "executionReportStatus")
        side = _Text(row, "direction")
        requested = _Count(row, "lotsRequested", positive=True)
        filled = _Count(row, "lotsExecuted")

        if requested is not None and filled is not None and filled > requested:
            raise ValueError("reported fill exceeds requested lots")

        return OrderUpdate(
            instrument, _Required(row, "orderId"), _Text(row, "orderRequestId"),
            _SIDE.get(side or "", "unknown"), _ORDER_STATUS.get(status or "", "unknown"), requested, filled, side, status,
        )

    def OpenOrder(self, order: OrderUpdate[Reference], *, reserved_units: Decimal | None = None) -> ActiveOrder:
        """Require confirmed reservations in units separately from requested order lots."""

        if order.status not in {"active", "partial"} or order.side not in {"buy", "sell"}:
            raise ValueError("order is not confirmed active")

        if order.requested_lots is not None and order.requested_lots == order.filled_lots:
            raise ValueError("a fully filled order cannot reserve inventory")

        if reserved_units is not None and (
            not isinstance(reserved_units, Decimal) or not reserved_units.is_finite() or reserved_units < 0
        ):
            raise ValueError("expected a confirmed nonnegative reservation in units")

        return self.active_order(order.instrument, order.order_id, reserved_units)

    def Execution(self, order: OrderUpdate[Reference], trade: Row, *, payments: Mapping[tuple[str, str], Row]) -> Fill:
        """Attach only the cash booked for this execution. Trade quantity already denotes units."""

        trade_id = _Required(trade, "tradeId")
        quantity = _Count(trade, "quantity", positive=True)

        if order.side not in {"buy", "sell"} or quantity is None:
            raise ValueError("execution needs a side and a positive quantity")

        key = order.order_id, trade_id

        if trade.get("orderId", order.order_id) != order.order_id or key not in payments:
            raise ValueError("no matched cash consideration for this execution")

        signed_units = Decimal(quantity if order.side == "buy" else -quantity)

        return self.fill(order.instrument, order.order_id, trade_id, signed_units, self.money(payments[key]))


def BindTInvest() -> TInvestMapper[
    InstrumentRef, AccountRef, PortfolioPosition, Money, Quotation, OpenOrder, Execution[Money],
]:
    """Connect to the installed v1 contracts without cloning their types or conversion rules."""

    from tksbrokerapi.connectors.tinvest.portfolio import _NormalizePosition
    from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney, DecodeQuotation

    def Reference(identifiers: Identifiers) -> InstrumentRef:
        """Construct native aliases in the same priority order as the portfolio adapter."""

        primary, *aliases = (NativeIdentifier(*pair) for pair in identifiers)

        return InstrumentRef(_PROVIDER, primary, tuple(aliases))

    return TInvestMapper(Reference, AccountRef, _NormalizePosition, DecodeMoney, DecodeQuotation, OpenOrder, Execution)
