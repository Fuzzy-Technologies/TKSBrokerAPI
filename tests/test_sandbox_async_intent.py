"""Check asynchronous Sandbox receipt identities at the CLI and prepared HTTP boundary."""

import sys
from decimal import Decimal

import pytest
from test_sandbox_orders import (
    ACCOUNT,
    ASYNC_ACK,
    DIRECTORY,
    KEY,
    PREFLIGHT,
    UID,
    _Record,
    _Row,
)

from tksbrokerapi import TKSBrokerAPI as broker

_SUBMIT = "SandboxService/PostSandboxOrderAsync"
_LOOKUP = (
    "SandboxService/GetSandboxOrderState", {"accountId": ACCOUNT, "orderId": KEY, "orderIdType": "ORDER_ID_TYPE_REQUEST"},
)
_INTENT = "fixture-private-trade-intent"
_EXCHANGE_ID = "fixture-private-exchange-id"
_FOREIGN_KEY = "50f4f3bc-60e1-4e31-b3bc-12826f2d955c"
_STATE = _Row(
    0, orderId=_EXCHANGE_ID, orderRequestId=KEY, initialSecurityPrice={"currency": "rub", "units": "10", "nano": 1},
)


@pytest.mark.parametrize(("receipt", "state", "code", "printed"), [
    pytest.param(ASYNC_ACK, _STATE, 0, True, id="absent-intent"),
    pytest.param(ASYNC_ACK | {"tradeIntentId": ""}, _STATE, 0, True, id="empty-intent"),
    pytest.param(ASYNC_ACK | {"tradeIntentId": _INTENT}, _STATE, 0, True, id="distinct-intent"),
    pytest.param(ASYNC_ACK | {"tradeIntentId": " " + _INTENT}, _STATE, 64, True, id="malformed-padded-intent"),
    pytest.param(ASYNC_ACK | {"tradeIntentId": " "}, _STATE, 64, True, id="whitespace-intent"),
    pytest.param(ASYNC_ACK | {"tradeIntentId": None}, _STATE, 64, True, id="malformed-null-intent"),
    pytest.param(ASYNC_ACK | {"tradeIntentId": 10}, _STATE, 64, True, id="malformed-numeric-intent"),
    pytest.param(ASYNC_ACK | {"tradeIntentId": KEY}, _STATE, 64, True, id="request-id-collision"),
    pytest.param(ASYNC_ACK | {"tradeIntentId": _EXCHANGE_ID}, _STATE, 64, False, id="exchange-id-collision"),
    pytest.param(ASYNC_ACK | {"tradeIntentId": ""}, None, 64, False, id="empty-with-unavailable-state"),
    pytest.param(ASYNC_ACK | {"tradeIntentId": ""}, _STATE | {"orderRequestId": _FOREIGN_KEY},
                 64, False, id="empty-with-foreign-state"),
    pytest.param(ASYNC_ACK | {"tradeIntentId": ""}, _STATE | {"lotsRequested": "4"},
                 64, False, id="empty-with-different-lots"),
    pytest.param({"orderRequestId": KEY, "tradeIntentId": ""}, _STATE, 64, True, id="empty-with-missing-status"),
    pytest.param(ASYNC_ACK | {"orderRequestId": _FOREIGN_KEY, "tradeIntentId": ""}, _STATE,
                 64, True, id="empty-with-foreign-receipt"),
])
def test_AsyncSandboxReceiptUsesOriginalRequestForSingleReadback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], receipt: dict[str, object],
    state: dict[str, object] | None, code: int, printed: bool,
) -> None:
    """Submit once and allow success only with a valid receipt and verified state for the original request."""

    calls = _Record(monkeypatch, True, DIRECTORY, *PREFLIGHT, receipt, state)
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", "fixture")
    monkeypatch.setattr(sys, "argv", [
        "tksbrokerapi", "orders", "--sandbox", "--account-id", ACCOUNT, "submit", KEY, "Buy", UID, "3", "--limit",
        "10.000000001",
    ])

    with pytest.raises(SystemExit) as result:
        broker.Main()

    assert [route for route, _ in calls] == [
        "UsersService/GetAccounts", "InstrumentsService/GetInstrumentBy", "MarketDataService/GetTradingStatus",
        "SandboxService/GetSandboxMaxLots", _SUBMIT, _LOOKUP[0],
    ], "The CLI omitted the recovery read or dispatched another write"
    assert calls[-2] == (_SUBMIT, {
        "accountId": ACCOUNT, "instrumentId": UID, "orderId": KEY, "quantity": "3", "direction": "ORDER_DIRECTION_BUY",
        "orderType": "ORDER_TYPE_LIMIT", "price": {"units": "10", "nano": 1}, "priceType": "PRICE_TYPE_CURRENCY",
    }), "The submitted limit, lots, or request key changed"
    assert calls[-1] == _LOOKUP, "Readback must use the caller's original key in the request namespace"
    output = capsys.readouterr()
    assert result.value.code == code, "CLI exit did not reflect the independent receipt and state checks"
    assert output.out == ("1 NEW 0/3 lots\n" if printed else ""), "The CLI lost or fabricated observed state"
    assert ("64 CONNECTOR_WRITE_UNRESOLVED" in output.err) is (code == 64), "The CLI lost the unresolved diagnostic"
    assert all(value not in output.out + output.err for value in (ACCOUNT, KEY, _FOREIGN_KEY, _INTENT, _EXCHANGE_ID)), (
        "The CLI exposed private receipt or state identifiers"
    )


def test_AsyncSandboxStateProvidesReadOnlyRecovery(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Recover a later exchange state by the request UUID without sending another order."""

    receipt = ASYNC_ACK | {"tradeIntentId": KEY}
    later_state = _STATE | {"executionReportStatus": "EXECUTION_REPORT_STATUS_PARTIALLYFILL", "lotsExecuted": "1"}
    calls = _Record(monkeypatch, True, DIRECTORY, *PREFLIGHT, receipt, None, DIRECTORY, later_state)
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", "fixture")
    argv = ["tksbrokerapi", "orders", "--sandbox", "--account-id", ACCOUNT]
    monkeypatch.setattr(sys, "argv", [*argv, "submit", KEY, "Buy", UID, "3", "--limit", "10.000000001"])

    with pytest.raises(SystemExit) as initial:
        broker.Main()

    assert initial.value.code == 64 and not capsys.readouterr().out, "An ambiguous receipt was reported as an order"
    monkeypatch.setattr(sys, "argv", [*argv, "state", "request", KEY])

    with pytest.raises(SystemExit) as resumed:
        broker.Main()

    assert resumed.value.code == 0 and capsys.readouterr().out == "1 PARTIALLYFILL 1/3 lots\n", (
        "Later reconciliation lost the independently observed partial fill"
    )
    assert [route for route, _ in calls].count(_SUBMIT) == 1, "Read-only recovery repeated the order write"
    assert calls[5] == calls[7] == _LOOKUP and len(calls) == 8, "Recovery did not look up the original request key"


def test_AsyncLiveReceiptStillRejectsEmptyIntent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the strict live receipt interpretation while retaining verified readback evidence."""

    calls = _Record(monkeypatch, False, DIRECTORY, *PREFLIGHT, ASYNC_ACK | {"tradeIntentId": ""}, _STATE)

    with broker.TInvest(token="fixture", sandbox=False, accountId=ACCOUNT) as client:
        result = client.PostOrderAsync(
            request_id=KEY, instrument_id=UID, direction="Buy", lots=3, limit_price=Decimal("10.000000001"),
        )

    assert not result.acknowledged, "Sandbox compatibility allowed an empty live intent"
    state, = result.states
    assert state is not None and state.status == "NEW" and state.exchange_id == _EXCHANGE_ID, (
        "An invalid live receipt must preserve independently verified state"
    )
    assert len(calls) == 6 and calls[-2][0] == "OrdersService/PostOrderAsync", "The live order was dispatched again"
    assert calls[-1] == ("OrdersService/GetOrderState", _LOOKUP[1]), "The live recovery used a different identity"
