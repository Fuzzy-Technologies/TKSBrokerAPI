"""Exercise the terminal's scope and display boundaries with synthetic T-Invest messages."""

from typing import Any

import pytest

from tksbrokerapi.connectors.tinvest.terminal import ReadOnlyMarket, ScopeError
from tksbrokerapi.terminal_live import LiveSession, _Symbols
from tksbrokerapi.terminal_snapshot import Holdings


def test_snapshot_classification() -> None:
    """Keep the selected sector and reserved lots when exporting from a narrow screen."""

    price = {"units": "125", "nano": 0, "currency": "rub"}
    portfolio = {"totalAmountPortfolio": price, "totalAmountShares": price, "positions": [
        {"instrumentUid": "one", "ticker": "AAA", "instrumentType": "share", "blockedLots": "1",
         "quantity": {"units": "1", "nano": 0}, "currentPrice": price},
    ]}
    instruments = {"one": {"uid": "one", "sector": "energy", "figi": "SYNTHETIC"}}
    symbols = {"AAA": "one"}
    allocation = Holdings(portfolio, instruments, symbols, False, "", "sector")
    assert allocation["rows"] == [{"group": "energy", "amount": 125, "currency": "RUB", "weight_percent": 100}]
    holding = Holdings(portfolio, instruments, symbols, False, "")["rows"][0]
    assert (holding["figi"], holding["blocked_lots"], holding["price"]) == ("SYNTHETIC", "1", 125)


def test_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject full access, a second account, a closed account and mismatching IDs before any portfolio read."""

    market = ReadOnlyMarket("synthetic", "1001")
    account = {"id": "1001", "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY"}
    reads: list[str] = []
    rows = [account]

    def Read(route: str, body: dict[str, Any]) -> dict[str, Any]:
        reads.append(route)
        assert body == {"status": "ACCOUNT_STATUS_ALL"}
        return {"accounts": rows}

    with pytest.raises(ScopeError):
        market.Portfolio()
    monkeypatch.setattr(market, "_Read", Read)
    for rows in ([], [account, account], [dict(account, id="1002")], [dict(account, status="ACCOUNT_STATUS_CLOSED")],
                 [dict(account, accessLevel="ACCOUNT_ACCESS_LEVEL_FULL_ACCESS")]):
        with pytest.raises(ScopeError):
            market.Verify()
    rows = [account]
    assert market.Verify().entries[0].is_open
    assert set(reads) == {"UsersService/GetAccounts"}


def test_stream_selection() -> None:
    """A previous instrument or inconsistent update cannot supply the selected book."""

    live = LiveSession(ReadOnlyMarket("synthetic", "1001"))
    live._portfolio = {"positions": [{"ticker": "AAA", "instrumentUid": "a"}, {"ticker": "BBB", "instrumentUid": "b"}]}
    live._symbols = _Symbols(live._portfolio)
    live._symbol = "AAA"
    ids = ("a", "b")
    event = '{"orderbook":{"instrumentUid":"a","isConsistent":true,"bids":[{"quantity":"2","price":{"units":"123","nano":0}}]}}'
    live._Receive(event, ids, set())
    assert "123" in "".join(live.Frame("depth", 86, 20)[1])
    live.Handle("overview", "down")
    assert "123" not in "".join(live.Frame("depth", 86, 20)[1])
    live.Handle("monitor", "depth aaa")
    live._Receive(event.replace("true", "false"), ids, set())
    assert "123" not in "".join(live.Frame("depth", 86, 20)[1])
    live.Handle("depth", "pause")
    live._Receive(event, ids, set())
    assert "PAUSED" in live.Frame("depth", 86, 20)[0] and not live._books
    assert "buy" not in live.Commands()


def test_favorite_venue(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep exact listings ahead of derivatives and never add another venue silently."""

    market = ReadOnlyMarket("synthetic", "1001")
    live = LiveSession(market)
    desired = {"uid": "a", "ticker": "AAA", "classCode": "BASE"}
    other = dict(desired, uid="b", classCode="ALT")

    def Read(route: str, body: dict[str, Any]) -> dict[str, Any]:
        if route.endswith("/FindInstrument"):
            return {"instruments": [other, *[dict(other, ticker=f"AAA{i}") for i in range(120)], desired]}
        assert route.endswith("/GetInstrumentBy") and body["id"] == "AAA"
        return {"instrument": desired}

    monkeypatch.setattr(market, "_Read", Read)
    assert market.Find("aaa")[:2] == [other, desired]
    assert not market.Find("AAA:ALT")
    live.Handle("monitor", "fav aaa")
    live._Enrich()
    assert not live._favorites
    live.Handle("monitor", "fav aaa:base")
    live._Enrich()
    assert live._favorites == {"AAA": "a"}
    live.Handle("monitor", "unfav aaa")
    assert not live._favorites and not live._symbols


def test_private_details(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only show the pinned number on request. Do not fetch a profile on every repaint."""

    now = [30.0]
    monkeypatch.setattr("tksbrokerapi.terminal_live.monotonic", lambda: now[0])
    market = ReadOnlyMarket("test-only", "12340001")
    calls = []

    def Read(route: str, body: dict[str, Any]) -> dict[str, Any]:
        calls.append(route)
        if route.endswith("/GetAccounts"):
            return {"accounts": [{"id": "12340001", "name": "Fixture 12340001", "type": "ACCOUNT_TYPE_TINKOFF",
                                  "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY"}]}
        if route.endswith("/GetInfo"):
            return {"tariff": "Individual", "userId": "private-user", "premStatus": False}
        if route.endswith("/GetAccountValues"):
            assert body["accounts"] == ["12340001"]
            return {"accounts": [{"accountId": "another", "values": []}]}
        raise ValueError

    monkeypatch.setattr(market, "_Read", Read)
    market.Verify()
    live = LiveSession(market)

    def Render() -> str:
        return "\n".join(live.Frame("account", 74, 14)[1])

    assert "12340001" not in Render()
    live._Enrich()
    assert "Individual" in Render() and "private-user" not in Render()
    live._Enrich()
    assert len(calls) == 2
    live.Handle("account", "account id")
    assert Render().count("12340001") == 1
    now[0] += 15
    assert "12340001" not in Render()
    live.Handle("account", "account id")
    live.Leave("account")
    assert "12340001" not in Render()
    live.Handle("account", "left")
    assert "[API limits]" in Render()
    live.Handle("account", "left")
    live._Enrich()
    live._Enrich()
    assert "[Margin]" in Render() and "Unavailable" in Render() and not live._failed
    assert live._account_data["fees"] is None


def test_cycle_and_holdings() -> None:
    """An owned ticker is pinned even when the operator removes a watchlist-only instrument."""

    session = LiveSession(ReadOnlyMarket("test-only", "12340001"))
    session._portfolio = {"positions": [{"ticker": "AAA", "instrumentUid": "1"}]}
    session._symbols = {"AAA": "1"}
    session._symbol = "AAA"
    session.Handle("monitor", "unfav")
    assert session._symbols == {"AAA": "1"}
    session._Favorite({"ticker": "BBB", "uid": "2"})
    session.Handle("monitor", "unfav")
    assert session._symbols == {"AAA": "1"} and session._symbol == "AAA"
    for category in ("currency", "positions", "company", "sector", "country", "type"):
        session.Handle("allocation", "right")
        assert session._breakdown == category
    session.Handle("allocation", "left")
    assert session._breakdown == "country"


def test_search_boards() -> None:
    """Different boards keep separate identities. A matching ticker alone never joins issues."""

    live = LiveSession(ReadOnlyMarket("synthetic", "1001"))
    common = {"isin": "XX0000000001", "ticker": "AAA", "name": "First", "instrumentType": "share"}
    live._found = [
        {**common, "uid": "a", "classCode": "SPEQ", "figi": "AAA1"},
        {**common, "uid": "b", "classCode": "TQBR", "figi": "AAA2"},
        {**common, "uid": "c", "isin": "XX0000000002", "name": "Second"},
    ]
    screen = "\n".join(live.Frame("search", 100, 19)[1])
    assert "1/2" in screen and "[TQBR], SPEQ" in screen and "AAA2" in screen
    live.Handle("search", "right")
    assert "AAA1" in "\n".join(live.Frame("search", 72, 14)[1])
    assert live.Handle("search", "enter") == "monitor"
    assert live._favorites == {"AAA": "a"}
    live.Handle("search", "down")
    assert live.Handle("search", "enter") is None
    assert live._favorites == {"AAA": "a"}


def test_trade_selection() -> None:
    """A short order creates a draft only for the selected symbol. Arrows discard it."""

    live = LiveSession(ReadOnlyMarket("synthetic", "1001"))
    live._symbols = {"AAA": "a", "BBB": "b"}
    live._symbol = "AAA"
    live._portfolio = {"positions": [{"instrumentUid": "a", "ticker": "AAA", "instrumentType": "share"}]}
    received: list[str] = []

    class Preview:
        def Handle(self, key: str, **kwargs: Any) -> None:
            received.append(key)

    live._trade = Preview()
    assert live.Handle("overview", "buy 2") == "trade"
    assert received == ["buy 2 market"] and live._dispatch is None
    live.Handle("trade", "down")
    assert live._symbol == "BBB" and live._trade is None and received[-1] == "clear"
    live.Handle("trade", "up")
    assert live._symbol == "AAA" and live._trade is None
