"""Exercise the terminal's scope and display boundaries with synthetic T-Invest messages."""

from typing import Any

import pytest

from tksbrokerapi.connectors.tinvest.terminal import ReadOnlyMarket, ScopeError
from tksbrokerapi.terminal_live import LiveSession, _Symbols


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
