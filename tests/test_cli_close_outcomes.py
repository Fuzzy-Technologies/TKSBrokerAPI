"""Verify the classic CLI keeps close outcomes and never repeats a cancellation."""

import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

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
    (tmp_path / "dump.sandbox.json").write_text(json.dumps(catalogue), encoding="utf-8")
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
        calls.append((url.rsplit("/", 1)[-1], json.loads(client.body)))
        assert kwargs["reqType"] == "POST"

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


@pytest.mark.parametrize(("firstReply", "expected"), [
    ({"time": "2026-01-01T10:00:00Z"}, ExitCode.OK),
    ({}, ExitCode.CONNECTOR_WRITE_UNRESOLVED),
])
def test_CancelOrdersDispatchesUniqueIdsInInputOrder(
    CloseCli, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], firstReply: dict, expected: ExitCode,
) -> None:
    """Accept each distinct cancellation once, even when the first reply is inconclusive."""

    run, calls, replies, _ = CloseCli
    pending = Mock(return_value=[{"orderId": "ORDER-Z"}])
    stops = Mock(return_value=[{"stopOrderId": "ORDER-A"}])
    monkeypatch.setattr(broker.TinkoffBrokerServer, "RequestPendingOrders", pending)
    monkeypatch.setattr(broker.TinkoffBrokerServer, "RequestStopOrders", stops)
    replies.extend([firstReply, {"time": "2026-01-01T10:00:01Z"}])

    assert run("--cancel-orders", "ORDER-Z", "ORDER-A", "ORDER-Z", "ORDER-A") == expected
    assert calls == [
        ("CancelOrder", {"accountId": "fixture-account", "orderId": "ORDER-Z"}),
        ("CancelStopOrder", {"accountId": "fixture-account", "stopOrderId": "ORDER-A"}),
    ]
    assert not replies
    pending.assert_called_once_with()
    stops.assert_called_once_with()
    stderr = capsys.readouterr().err

    if expected == ExitCode.CONNECTOR_WRITE_UNRESOLVED:
        assert stderr.startswith("64 CONNECTOR_WRITE_UNRESOLVED ")
        assert "[CONNECTOR_WRITE_UNRESOLVED, OK]" in stderr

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


@pytest.mark.parametrize(("changes", "receipt", "expected", "ordered"), [
    ({}, {"orderId": "accepted", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"},
     ExitCode.PLATFORM_PARTIAL, "OK, PLATFORM_CONTEXT_INVALID"),
    ({"availableLots": 3}, {"orderId": "accepted", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"},
     ExitCode.CONNECTOR_PARTIAL, "OK, CONNECTOR_INVALID_RESPONSE"),
    ({}, {}, ExitCode.CONNECTOR_WRITE_UNRESOLVED, "CONNECTOR_WRITE_UNRESOLVED, PLATFORM_CONTEXT_INVALID"),
])
def test_ExplicitCloseKeepsMixedOutcomes(
    CloseCli, capsys: pytest.CaptureFixture[str], changes: dict, receipt: dict, expected: ExitCode, ordered: str,
) -> None:
    """Keep the one dispatched close and the skipped position in the final outcome."""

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
    assert f"[{ordered}]" in stderr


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
