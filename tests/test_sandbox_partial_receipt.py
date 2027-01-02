"""Check immediate partial fills and contradictory evidence after exactly one synthetic submission."""

import sys

import pytest
from test_sandbox_orders import ACCOUNT, ASYNC_ACK, DIRECTORY, KEY, PREFLIGHT, UID, _Record, _Route, _Row

from tksbrokerapi import TKSBrokerAPI as broker


@pytest.mark.parametrize(("intent", "status", "exit_code"), [
    pytest.param("", "NEW", 0, id="accepted-then-partially-filled"),
    pytest.param("", "PARTIALLYFILL", 0, id="confirmed-partial-fill"),
    pytest.param("", "FILL", 64, id="terminal-receipt-conflicts-with-partial-fill"),
    pytest.param("\t", "NEW", 64, id="tab-is-not-empty"),
    pytest.param(False, "NEW", 64, id="false-is-not-empty"),
])
def test_SandboxAsyncPartialFillKeepsReadback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], intent: object, status: str, exit_code: int,
) -> None:
    """A partial fill is evidence even if the receipt conflicts. Never place a second order."""

    receipt = ASYNC_ACK | {"tradeIntentId": intent, "executionReportStatus": f"EXECUTION_REPORT_STATUS_{status}"}
    state = _Row(
        0, "PARTIALLYFILL", 1, orderRequestId=KEY, initialSecurityPrice={"currency": "rub", "units": "10", "nano": 1},
    )
    calls = _Record(monkeypatch, True, DIRECTORY, *PREFLIGHT, receipt, state)
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", "fixture")
    monkeypatch.setattr(sys, "argv", [
        "tksbrokerapi", "orders", "--sandbox", "--account-id", ACCOUNT, "submit", KEY, "Buy", UID, "3", "--limit",
        "10.000000001",
    ])

    with pytest.raises(SystemExit) as result:
        broker.Main()

    output = capsys.readouterr()
    assert len(calls) == 6
    assert calls[4][0] == "SandboxService/PostSandboxOrderAsync"
    assert calls[4][1]["orderId"] == KEY and calls[4][1]["quantity"] == "3"
    assert calls[5] == ("SandboxService/GetSandboxOrderState", {
        "accountId": ACCOUNT, "orderId": KEY, "orderIdType": "ORDER_ID_TYPE_REQUEST",
    })
    assert result.value.code == exit_code
    assert output.out == "1 PARTIALLYFILL 1/3 lots\n"
    assert ("64 CONNECTOR_WRITE_UNRESOLVED" in output.err) is (exit_code == 64)
    assert all(value not in output.out + output.err for value in (ACCOUNT, KEY, state["orderId"]))


@pytest.mark.parametrize(("sandbox", "accepted"), [
    pytest.param(True, True, id="mock-sandbox"),
    pytest.param(False, False, id="mock-live"),
])
def test_AsyncMarketEmptyIntentRespectsEnvironment(
    monkeypatch: pytest.MonkeyPatch, sandbox: bool, accepted: bool,
) -> None:
    """Keep verified NEW evidence in both environments. Only Sandbox accepts the empty intent."""

    receipt = ASYNC_ACK | {"tradeIntentId": ""}
    state = _Row(0, orderRequestId=KEY, orderType="ORDER_TYPE_MARKET")
    calls = _Record(monkeypatch, sandbox, DIRECTORY, *PREFLIGHT, receipt, state)

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client:
        result = client.PostOrderAsync(request_id=KEY, instrument_id=UID, direction="Buy", lots=3)

    assert [route for route, _ in calls[:4]] == [
        "UsersService/GetAccounts", "InstrumentsService/GetInstrumentBy", "MarketDataService/GetTradingStatus",
        "SandboxService/GetSandboxMaxLots" if sandbox else "OrdersService/GetMaxLots",
    ]
    assert calls[4:] == [
        (_Route(sandbox, "PostOrderAsync"), {
            "accountId": ACCOUNT, "instrumentId": UID, "orderId": KEY, "quantity": "3",
            "direction": "ORDER_DIRECTION_BUY", "orderType": "ORDER_TYPE_MARKET",
        }),
        (_Route(sandbox, "GetOrderState"), {
            "accountId": ACCOUNT, "orderId": KEY, "orderIdType": "ORDER_ID_TYPE_REQUEST",
        }),
    ]
    observed, = result.states
    assert observed is not None
    assert (observed.request_id, observed.instrument_uid, observed.exchange_id) == (KEY, UID, "ex-0")
    assert (observed.status, observed.requested, observed.executed) == ("NEW", 3, 0)
    assert result.acknowledged is accepted
