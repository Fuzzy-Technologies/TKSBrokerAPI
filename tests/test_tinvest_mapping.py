"""Verify the mapping boundary independently of transport and shared model implementations."""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tksbrokerapi.connectors.tinvest.mapping import (
    Capabilities,
    Schedule,
    TInvestMapper,
)

_FIRST = {
    "ticker": "DEMO", "classCode": "A", "uid": "id-a", "figi": "figi-a", "exchange": "venue",
    "lot": 10, "minPriceIncrement": {"units": "0", "nano": 1},
}
_SECOND = {"ticker": "DEMO", "classCode": "B", "uid": "id-b", "figi": "figi-b"}
_ORDER = {
    "instrumentUid": "id-a", "figi": "figi-a", "orderId": "exchange-id", "orderRequestId": "request-id",
    "direction": "ORDER_DIRECTION_SELL", "executionReportStatus": "EXECUTION_REPORT_STATUS_PARTIALLYFILL",
    "lotsRequested": "3", "lotsExecuted": "1",
}


def Arguments(*values):
    """Expose the exact arguments passed to a shared constructor."""

    return values


def Mapper():
    """Record the inputs to contract factories without reimplementing financial calculations."""

    return TInvestMapper(tuple, Arguments, Mock(), Mock(), Mock(), Arguments, Arguments)


@pytest.mark.parametrize("rows", [(_FIRST, _SECOND), (_SECOND, _FIRST)])
def test_TwoBoardsShareATicker(rows):
    """A ticker alone cannot select either venue or overwrite the other."""

    mapper = Mapper()
    catalogue = mapper.Catalogue(rows, quote_unit="RUB")
    first = catalogue.Resolve(uid="id-a")
    second = catalogue.Resolve(uid="id-b")
    assert first.instrument == (("instrument_uid", "id-a"), ("figi", "figi-a")), "Lost UID priority or native alias"
    assert first == catalogue.ResolveRow(_FIRST), "The catalogue's own UID spelling was ignored"
    assert first == catalogue.Resolve(ticker="DEMO", class_code="A"), "Board A resolved to another listing"
    assert second == catalogue.Resolve(figi="figi-b"), "FIGI did not resolve to board B"
    assert first.venue == "venue" and first.lot_size == 10, "Listing terms changed"
    assert second.lot_size is None and second.tick is None, "Missing terms were invented"
    mapper.quotation.assert_called_once_with(_FIRST["minPriceIncrement"], unit="RUB")

    with pytest.raises(LookupError, match="ambiguous"):
        catalogue.Resolve(ticker="DEMO")

    with pytest.raises(LookupError, match="conflicting"):
        catalogue.Resolve(uid="id-a", figi="figi-b")

    with pytest.raises(LookupError, match="ambiguous"):
        mapper.Order({"orderId": "one", "ticker": "DEMO"}, catalogue=catalogue)

    order = mapper.Order({"orderId": "one", "ticker": "DEMO", "classCode": "B"}, catalogue=catalogue)
    assert order.instrument == second.instrument, "Order ignored the selected board"

    with pytest.raises(LookupError, match="conflicting"):
        mapper.Order(dict(_ORDER, classCode="B"), catalogue=catalogue)


def test_IdentityCannotBeGuessed():
    """Retain a FIGI-only listing and reject missing, contradictory or duplicated identifiers."""

    mapper = Mapper()
    rows = ({"ticker": "ONLY", "figi": "single"}, _FIRST, _FIRST)
    catalogue = mapper.Catalogue(rows, quote_unit="points")
    assert catalogue.Resolve(figi="single").instrument == (("figi", "single"),), "Fallback identity was lost"

    with pytest.raises(LookupError, match="ambiguous"):
        catalogue.Resolve(uid="id-a")

    with pytest.raises(ValueError, match="UID or FIGI"):
        mapper.Catalogue([{"ticker": "ONLY"}], quote_unit="RUB")

    with pytest.raises(ValueError, match="conflicting"):
        mapper.Catalogue([dict(_FIRST, instrumentUid="other")], quote_unit="RUB")


@pytest.mark.parametrize("lot", [0, -1, 0.1, True, "2.5", str(2 ** 63)])
def test_InvalidLot(lot):
    """A malformed lot cannot turn into a default execution size."""

    with pytest.raises(ValueError, match="lot"):
        Mapper().Catalogue([dict(_FIRST, lot=lot)], quote_unit="RUB")


def test_AccountScopeAndCapabilities():
    """Session support is independent of the permissions on any one listing."""

    mapper = Mapper()
    account = mapper.Account({"id": "demo", "status": "ACCOUNT_STATUS_FUTURE"}, environment="sandbox")
    assert account.account == ("t-invest", "sandbox", "demo"), "Account scope changed"
    assert (account.status, account.source_status) == ("unknown", "ACCOUNT_STATUS_FUTURE"), "Lost a new account state"
    config = SimpleNamespace(account=SimpleNamespace(provider="t-invest"))
    session = SimpleNamespace(Config=config, Capabilities=lambda: (SimpleNamespace(value="portfolio"),))
    assert Capabilities(session) == ("portfolio",), "The mapper advertised an unbound operation"
    position = {"instrumentUid": "id-a", "quantity": {"units": "1", "nano": 3}}
    assert mapper.Position(config, position) is mapper.position.return_value, "The canonical holding was replaced"
    mapper.position.assert_called_once_with(config, position)
    config.account.provider = "different"

    with pytest.raises(ValueError, match="T-Invest session"):
        mapper.Position(config, position)

    with pytest.raises(ValueError, match="T-Invest session"):
        Capabilities(session)


@pytest.mark.parametrize(("uid", "figi"), [("id-a", "figi-b"), ("id-b", "figi-a"), ("id-a", "unknown")])
def test_ConflictingHoldingIdentifiers(uid, figi):
    """Stop inconsistent identities before the primary UID can hide a conflicting FIGI."""

    mapper = Mapper()
    catalogue = mapper.Catalogue([_FIRST, _SECOND], quote_unit="RUB")
    config = SimpleNamespace(account=SimpleNamespace(provider="t-invest"))

    with pytest.raises(ValueError, match="conflicting instrument UID and FIGI"):
        mapper.Position(config, {"instrumentUid": uid, "figi": figi}, catalogue=catalogue)

    mapper.position.assert_not_called()


def test_UnresolvedHoldingSurvivesCatalogueLookup():
    """A missing listing must keep the holding returned by the portfolio adapter."""

    mapper = Mapper()
    catalogue = mapper.Catalogue([_FIRST], quote_unit="RUB")
    config = SimpleNamespace(account=SimpleNamespace(provider="t-invest"))
    holding = mapper.Position(config, {"figi": "not-listed"}, catalogue=catalogue)

    assert holding is mapper.position.return_value, "Unresolved holding was dropped or substituted"

    for row in ({"instrumentUid": "id-a", "figi": "figi-a"}, {"instrumentUid": "other", "figi": "new"}):
        assert mapper.Position(config, row, catalogue=catalogue) is holding, "Coherent or unlisted holding was dropped"


def test_OrderAndFillKeepTheirUnits():
    """Order lots, custody reservations, filled units and posted money remain distinct."""

    mapper = Mapper()
    order = mapper.Order(_ORDER)
    assert (order.order_id, order.request_id) == ("exchange-id", "request-id"), "Broker and request IDs were conflated"
    assert (order.status, order.requested_lots, order.filled_lots) == ("partial", 3, 1), "Partial fill lost lot counts"
    assert mapper.OpenOrder(order)[2] is None, "Unconfirmed reservations became tradable"
    assert mapper.OpenOrder(order, reserved_units=Decimal(20))[2] == 20, "Reservation was converted twice"
    payment = {"units": "780", "nano": 1, "currency": "rub"}
    trade = {"tradeId": "fill", "quantity": "10", "price": {"units": "97", "nano": 500_000_000}}
    fill = mapper.Execution(order, trade, payments={("exchange-id", "fill"): payment})
    mapper.money.assert_called_once_with(payment)
    assert fill == (order.instrument, "exchange-id", "fill", Decimal(-10), mapper.money.return_value), "Incorrect fill"

    with pytest.raises(ValueError, match="matched cash"):
        mapper.Execution(order, trade, payments={("other", "fill"): payment})

    with pytest.raises(ValueError, match="exceeds"):
        mapper.Order(dict(_ORDER, lotsExecuted="4"))

    with pytest.raises(ValueError, match="fully filled"):
        mapper.OpenOrder(mapper.Order(dict(_ORDER, lotsExecuted="3")))

    with pytest.raises(ValueError, match="nonnegative"):
        mapper.OpenOrder(order, reserved_units=Decimal(-1))


def test_NewOrderEnumsRemainVisible():
    """Preserve unfamiliar values without treating them as executable states."""

    mapper = Mapper()
    order = mapper.Order(dict(_ORDER, executionReportStatus="FUTURE_STATUS", direction="FUTURE_SIDE"))
    assert order.status == order.side == "unknown", "Unknown provider values became a known side or state"
    assert (order.source_status, order.source_side) == ("FUTURE_STATUS", "FUTURE_SIDE"), "Missing native enum values"

    with pytest.raises(ValueError, match="confirmed active"):
        mapper.OpenOrder(order)

    with pytest.raises(ValueError, match="side"):
        mapper.Execution(order, {"tradeId": "x", "quantity": "1"}, payments={})


def test_TradingSessionTimes():
    """Preserve closed days and convert offset-aware session times to UTC."""

    day = {"date": "2026-01-02T00:00:00Z", "isTradingDay": True,
           "startTime": "2026-01-02T10:00:00+03:00", "endTime": "2026-01-02T19:00:00+03:00"}
    holiday = {"date": "2026-01-03T00:00:00Z", "isTradingDay": False}
    session, closed = Schedule({"exchange": "venue", "days": [day, holiday]})
    assert session.opens_at == datetime(2026, 1, 2, 7, tzinfo=UTC), "Opening time lost its timezone"
    assert session.closes_at == datetime(2026, 1, 2, 16, tzinfo=UTC), "Closing time lost its timezone"
    assert not closed.trading and closed.opens_at is None and closed.closes_at is None, "Invented a session"

    with pytest.raises(ValueError, match="timezone"):
        Schedule({"exchange": "venue", "days": [dict(day, startTime="2026-01-02T10:00:00")]})
