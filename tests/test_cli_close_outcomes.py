"""Verify the classic CLI keeps close outcomes and never repeats a cancellation."""

import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

from instrument_cache_fixtures import WriteCatalogueCache
from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi._cli_status import ExitCode


@pytest.fixture
def CloseCli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Run the actual command dispatcher against a local catalogue and synthetic replies."""

    monkeypatch.chdir(tmp_path)
    catalogue = {kind: {} for kind in broker.TKS_INSTRUMENTS}
    catalogue["Shares"] = {
        ticker: {"ticker": ticker, "figi": f"TEST-{ticker}", "lot": 1, "currency": "rub"}
        for ticker in ("FREE", "BLOCKED")
    }
    catalogue["Shares"]["UNSIZED"] = {"ticker": "UNSIZED", "figi": "TEST-UNSIZED", "lot": 0, "currency": "rub"}
    catalogue["Futures"] = {"FUTURE": {"ticker": "FUTURE", "figi": "TEST-FUTURE", "lot": 1, "currency": "rub", "type": "Futures"}}
    WriteCatalogueCache(tmp_path / "dump.sandbox.json", catalogue)
    stats = {kind: [] for kind in broker.TKS_INSTRUMENTS}
    stats.update(orders=[], stopOrders=[])
    monkeypatch.setattr(broker.TinkoffBrokerServer, "Overview", Mock(return_value={"stat": stats}))
    monkeypatch.setattr(broker.TinkoffBrokerServer, "GetCurrentPrices", Mock(return_value={"closePrice": 100, "lastPrice": 100}))
    http = Mock(side_effect=AssertionError("The test attempted a real request"))
    monkeypatch.setattr(requests.Session, "send", http)
    calls = []
    replies = []

    def Send(client: broker.TinkoffBrokerServer, url: str, **kwargs: object) -> dict:
        """Capture the write sent by the real close implementation."""

        assert url.startswith(broker.TKS_SANDBOX_REST_URL + "/")
        assert kwargs["reqType"] == "POST"
        body = kwargs.get("_internalBody")
        payload = client.body if body is None else body

        if isinstance(payload, dict):
            payload = json.dumps(payload)

        data = json.loads(payload)
        assert data["accountId"] == "fixture-account", "A close command targeted another account"
        calls.append((url.rsplit("/", 1)[-1], data))

        return replies.pop(0)

    def Run(*args: str) -> int:
        """Invoke the parsed process entry and return its status."""

        monkeypatch.setattr(sys, "argv", [
            "tksbrokerapi", "--sandbox", "--token", "synthetic", "--account-id", "fixture-account", *args,
        ])

        with pytest.raises(SystemExit) as result:
            broker.Main()

        return result.value.code

    monkeypatch.setattr(broker.TinkoffBrokerServer, "SendAPIRequest", Send)

    yield Run, calls, replies, stats

    http.assert_not_called()


def Position(ticker: str, availableLots: int) -> dict:
    """Supply a two-lot long position with the specified freely closable lots."""

    return {
        "ticker": ticker, "figi": f"TEST-{ticker}", "direction": "Long", "lots": 2, "volume": 2,
        "blocked": 2 - availableLots, "availableLots": availableLots, "lotSize": 1,
    }


def test_DuplicateCancellationStopsBeforeLookup(CloseCli, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject the entire command before asking the broker for either list."""

    run, calls, _, _ = CloseCli
    pending, stops = Mock(), Mock()
    monkeypatch.setattr(broker.TinkoffBrokerServer, "RequestPendingOrders", pending)
    monkeypatch.setattr(broker.TinkoffBrokerServer, "RequestStopOrders", stops)

    assert run("--cancel-orders", "ORDER-Z", "ORDER-A", "ORDER-Z") == ExitCode.PLATFORM_USAGE
    assert calls == []
    pending.assert_not_called()
    stops.assert_not_called()


@pytest.mark.parametrize(("firstReply", "expected"), [
    ({"time": "2026-01-01T10:00:00Z"}, ExitCode.OK),
    ({}, ExitCode.CONNECTOR_WRITE_UNRESOLVED),
])
def test_CancelOrdersDispatchesUniqueIdsInInputOrder(
    CloseCli, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], firstReply: dict, expected: ExitCode,
) -> None:
    """Only a confirmed regular cancellation permits the next stop cancellation."""

    run, calls, replies, _ = CloseCli
    writes_before_lookup = []

    def Lookup(order: dict) -> list[dict]:
        """Record how many cancellations preceded each lookup."""

        writes_before_lookup.append(len(calls))

        return [order]

    pending = Mock(side_effect=lambda: Lookup({"orderId": "ORDER-Z"}))
    stops = Mock(side_effect=lambda: Lookup({"stopOrderId": "ORDER-A"}))
    monkeypatch.setattr(broker.TinkoffBrokerServer, "RequestPendingOrders", pending)
    monkeypatch.setattr(broker.TinkoffBrokerServer, "RequestStopOrders", stops)
    replies.extend([firstReply, {"time": "2026-01-01T10:00:01Z"}])

    assert run("--cancel-orders", "ORDER-Z", "ORDER-A") == expected
    actions = [
        ("CancelOrder", {"accountId": "fixture-account", "orderId": "ORDER-Z"}),
        ("CancelStopOrder", {"accountId": "fixture-account", "stopOrderId": "ORDER-A"}),
    ]
    dispatched = 2 if expected == ExitCode.OK else 1
    assert calls == actions[:dispatched]
    assert len(replies) == 2 - dispatched
    pending.assert_called_once_with()
    stops.assert_called_once_with()
    assert writes_before_lookup == [0, 0], "Both active-order lists must be read before the first cancellation"
    stderr = capsys.readouterr().err

    if expected == ExitCode.CONNECTOR_WRITE_UNRESOLVED:
        assert stderr.startswith("64 CONNECTOR_WRITE_UNRESOLVED ")
        assert "Ordered results" not in stderr

    else:
        assert not stderr


@pytest.mark.parametrize(("changes", "expected"), [
    ({}, ExitCode.PLATFORM_CONTEXT_INVALID),
    ({"blocked": None}, ExitCode.PLATFORM_CONTEXT_INVALID),
    ({"availableLots": "0"}, ExitCode.CONNECTOR_INVALID_RESPONSE),
    ({"availableLots": 3}, ExitCode.CONNECTOR_INVALID_RESPONSE),
    ({"volume": -2}, ExitCode.CONNECTOR_INVALID_RESPONSE),
])
def test_ExplicitCloseFailsBeforeDispatchForUnusablePosition(
    CloseCli, capsys: pytest.CaptureFixture[str], changes: dict, expected: ExitCode,
) -> None:
    """Report absent close capacity and inconsistent portfolio evidence as failed steps."""

    run, calls, _, stats = CloseCli
    stats["Shares"] = [Position("BLOCKED", 0) | changes]

    assert run("--close-trade", "--ticker", "BLOCKED") == expected
    assert calls == []
    assert capsys.readouterr().err.startswith(f"{int(expected)} {expected.name} ")


def UnsizedPosition() -> dict:
    """Represent the Overview result for a holding whose catalogue lot is zero."""

    return Position("UNSIZED", 0) | {"lotSize": None, "lots": None, "blocked": 0}


@pytest.mark.parametrize("command", [
    ("--close-trade", "--ticker", "UNSIZED"),
    ("--close-all", "--figi", "TEST-UNSIZED"),
    ("--close-all", "shares"),
], ids=["targeted", "close-all-target", "close-all-category"])
@pytest.mark.parametrize(("changes", "expected"), [
    ({}, ExitCode.PLATFORM_CONTEXT_INVALID),
    ({"direction": "Short", "volume": -2}, ExitCode.PLATFORM_CONTEXT_INVALID),
    ({"volume": -2}, ExitCode.CONNECTOR_INVALID_RESPONSE),
    ({"availableLots": 1}, ExitCode.CONNECTOR_INVALID_RESPONSE),
], ids=["long", "short", "contradictory-direction", "unverified-closeability"])
def test_CloseDistinguishesUnknownSizingFromCorruption(
    CloseCli, capsys: pytest.CaptureFixture[str], command: tuple[str, ...], changes: dict, expected: ExitCode,
) -> None:
    run, calls, _, stats = CloseCli
    stats["Shares"] = [UnsizedPosition() | changes]

    result = run(*command)
    assert calls == []
    assert result == expected
    assert capsys.readouterr().err.startswith(f"{int(expected)} {expected.name} ")


def test_UnreservedSingleCloseAcceptsAggregateFill(CloseCli, capsys: pytest.CaptureFixture[str]) -> None:
    """Complete a single unreserved close when its PostOrder acknowledgement confirms every lot."""

    run, calls, replies, stats = CloseCli
    stats["Shares"] = [Position("FREE", 2)]
    replies.append({
        "orderId": "closed", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", "lotsRequested": "2", "lotsExecuted": "2",
    })
    assert run("--close-trade", "--ticker", "FREE") == ExitCode.OK, "A confirmed, unreserved single close was reported incomplete"
    assert [(method, payload["instrumentId"], payload["quantity"], payload["direction"]) for method, payload in calls] == [
        ("PostOrder", "TEST-FREE", "2", "ORDER_DIRECTION_SELL"),
    ], "The command repeated or changed the close"
    assert not replies and not capsys.readouterr().err, "The command did not consume the successful receipt"


_LEGACY_FILLED = {
    "orderId": "filled", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", "lotsRequested": "2", "lotsExecuted": "2",
    "stages": [{"tradeId": "trade-A", "quantity": "2", "price": {"units": "100", "nano": 0, "currency": "rub"}}],
}


def test_MixedCloseWritesOnlyTheSizedPosition(CloseCli, capsys: pytest.CaptureFixture[str]) -> None:
    """Use an extended legacy receipt to prove the first fill before checking the next position."""

    run, calls, replies, stats = CloseCli
    stats["Shares"] = [Position("FREE", 2), UnsizedPosition()]
    replies.append(_LEGACY_FILLED)

    result = run("--close-trades", "FREE", "UNSIZED")
    assert [(method, payload["instrumentId"], payload["quantity"], payload["direction"]) for method, payload in calls] == [
        ("PostOrder", "TEST-FREE", "2", "ORDER_DIRECTION_SELL"),
    ]
    assert not replies
    assert result == ExitCode.PLATFORM_PARTIAL
    stderr = capsys.readouterr().err
    assert stderr.startswith("10 PLATFORM_PARTIAL ") and "[OK, PLATFORM_CONTEXT_INVALID]" in stderr


def test_MixedCloseStillReportsMissingFillDetails(CloseCli, capsys: pytest.CaptureFixture[str]) -> None:
    """An aggregate-only acknowledgement cannot complete the batch's fill evidence."""

    run, calls, replies, stats = CloseCli
    stats["Shares"] = [UnsizedPosition(), Position("FREE", 2)]
    replies.append({
        "orderId": "filled", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", "lotsRequested": "2", "lotsExecuted": "2",
    })

    assert run("--close-trades", "UNSIZED", "FREE") == ExitCode.CONNECTOR_PARTIAL
    assert [(method, payload["instrumentId"], payload["quantity"], payload["direction"]) for method, payload in calls] == [
        ("PostOrder", "TEST-FREE", "2", "ORDER_DIRECTION_SELL"),
    ]
    assert not replies
    stderr = capsys.readouterr().err
    assert stderr.startswith("70 CONNECTOR_PARTIAL ") and "[PLATFORM_CONTEXT_INVALID, OK, CONNECTOR_PARTIAL]" in stderr


@pytest.mark.parametrize("command", [
    ("--close-trades", "FREE", "FUTURE"),
    ("--close-all", "shares", "futures"),
])
@pytest.mark.parametrize("executed", ["2", "1"], ids=["full", "partial"])
def test_CloseReportsPartialWhenFollowUpBuyCannotProceed(
    CloseCli, capsys: pytest.CaptureFixture[str], command: tuple[str, ...], executed: str,
) -> None:
    """Keep the first close's result when a pending purchase cannot be dispatched."""

    run, calls, replies, stats = CloseCli
    stats["Shares"] = [Position("FREE", 2)]
    stats["Futures"] = [Position("FUTURE", 2) | {"direction": "Short", "lots": -2, "volume": -2}]
    status = "FILL" if executed == "2" else "PARTIALLYFILL"
    first = _LEGACY_FILLED | {
        "executionReportStatus": f"EXECUTION_REPORT_STATUS_{status}",
        "lotsExecuted": executed,
        "stages": [_LEGACY_FILLED["stages"][0] | {"quantity": executed}],
    }
    second = _LEGACY_FILLED | {"orderId": "unsubmitted", "stages": [_LEGACY_FILLED["stages"][0] | {"tradeId": "trade-B"}]}
    replies.extend((first, second))

    assert run(*command) == ExitCode.CONNECTOR_PARTIAL, "The CLI hid an incomplete close sequence"
    assert [(method, payload["instrumentId"], payload["direction"]) for method, payload in calls] == [
        ("PostOrder", "TEST-FREE", "ORDER_DIRECTION_SELL"),
    ], "The CLI sent a new buy after a close with unreconciled settlement"
    assert replies == [second], "The synthetic broker handled the purchase that should have been skipped"
    stderr = capsys.readouterr().err
    assert stderr.startswith("70 CONNECTOR_PARTIAL "), "The published partial exit code changed"
    assert "[OK, CONNECTOR_PARTIAL]" in stderr, "The CLI lost the first confirmed write or the incomplete close"


@pytest.mark.parametrize(("changes", "receipt", "expected", "ordered"), [
    ({}, _LEGACY_FILLED, ExitCode.PLATFORM_PARTIAL, "OK, PLATFORM_CONTEXT_INVALID"),
    ({"availableLots": 3}, _LEGACY_FILLED, ExitCode.CONNECTOR_PARTIAL, "OK, CONNECTOR_INVALID_RESPONSE"),
    ({}, {"orderId": "accepted", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"},
     ExitCode.CONNECTOR_PARTIAL, "OK, CONNECTOR_PARTIAL"),
    ({}, {key: value for key, value in _LEGACY_FILLED.items() if key != "stages"}, ExitCode.CONNECTOR_PARTIAL, "OK, CONNECTOR_PARTIAL"),
    ({}, {key: value for key, value in _LEGACY_FILLED.items() if key != "lotsExecuted"}, ExitCode.CONNECTOR_PARTIAL, "OK, CONNECTOR_PARTIAL"),
    ({}, {}, ExitCode.CONNECTOR_WRITE_UNRESOLVED, ""),
])
def test_ExplicitCloseKeepsMixedOutcomes(
    CloseCli, capsys: pytest.CaptureFixture[str], changes: dict, receipt: dict, expected: ExitCode, ordered: str,
) -> None:
    """Distinguish a blocked second position from a halt before it was evaluated."""

    run, calls, replies, stats = CloseCli
    stats["Shares"] = [Position("FREE", 2), Position("BLOCKED", 0) | changes]
    replies.append(receipt)

    assert run("--close-trades", "FREE", "BLOCKED") == expected
    assert [(method, payload["instrumentId"], payload["quantity"], payload["direction"]) for method, payload in calls] == [
        ("PostOrder", "TEST-FREE", "2", "ORDER_DIRECTION_SELL"),
    ]
    assert not replies
    stderr = capsys.readouterr().err
    assert stderr.startswith(f"{int(expected)} {expected.name} ")
    if ordered:
        assert f"[{ordered}]" in stderr

    else:
        assert "Ordered results" not in stderr


@pytest.mark.parametrize("changes", [{"availableLots": "0"}, {"volume": -2}])
def test_CloseAllRejectsCorruptPositions(CloseCli, changes: dict) -> None:
    """Never interpret malformed availability as an empty portfolio."""

    run, calls, _, stats = CloseCli
    stats["Shares"] = [Position("BLOCKED", 0) | changes]

    assert run("--close-all", "--figi", "TEST-BLOCKED") == ExitCode.CONNECTOR_INVALID_RESPONSE
    assert calls == []


@pytest.mark.parametrize("hasPosition", [False, True])
def test_CloseAllKeepsAvailableOnlyScope(CloseCli, capsys: pytest.CaptureFixture[str], hasPosition: bool) -> None:
    """Allow a close-all request to succeed when there are no available positions."""

    run, calls, _, stats = CloseCli

    if hasPosition:
        stats["Shares"] = [Position("BLOCKED", 0)]

    assert run("--close-all", "--figi", "TEST-BLOCKED") == ExitCode.OK
    assert calls == []
    assert not capsys.readouterr().err


def test_SdkCloseRetainsReturnContract(CloseCli) -> None:
    """Keep the Python API result when a position has no closable lots."""

    _, calls, _, stats = CloseCli
    stats["Shares"] = [Position("BLOCKED", 0)]
    client = broker.TinkoffBrokerServer("synthetic", accountId="fixture-account", sandbox=True, environ={})

    assert client.CloseTrades(["BLOCKED"]) is None
    assert calls == []
