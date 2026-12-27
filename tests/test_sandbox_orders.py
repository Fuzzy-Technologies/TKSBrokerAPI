"""Synthetic order lifecycle at the prepared HTTP boundary in both T-Invest environments."""

import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import requests

from instrument_cache_fixtures import WriteCatalogueCache
from order_contract_fixtures import OrderExample
from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi.account_discovery import AccountSelectionError
from tksbrokerapi.connectors.contract import Capability, Operation
from tksbrokerapi.connectors.tinvest.order_controls import OrderEvidenceError
from tksbrokerapi.retry import RetryPolicy

ACCOUNT = "fixture-account"
DIRECTORY = {"accounts": [{
    "id": ACCOUNT, "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS",
}]}
KEY = "70232c66-d570-4bf8-ac09-00aa7f753c39"
ACK = OrderExample("CancelOrders")["CancelOrdersResponse"]
ASYNC_ACK = OrderExample("PostOrderAsync")["PostOrderAsyncResponse"]
TIME = {"time": "2026-01-05T12:00:00Z"}
PREFIX = "/tinkoff.public.invest.api.contract.v1."
UID = str(UUID(int=101))
FIGI = "TEST00000000"
NORMAL = "SECURITY_TRADING_STATUS_NORMAL_TRADING"
SHARE = {
    "uid": UID, "figi": FIGI, "lot": 10, "currency": "rub", "instrumentKind": "INSTRUMENT_TYPE_SHARE",
    "buyAvailableFlag": True, "sellAvailableFlag": True, "apiTradeAvailableFlag": True, "tradingStatus": NORMAL,
    "minPriceIncrement": {"units": "0", "nano": 1}, "blockedTcaFlag": False, "otcFlag": False,
    "forQualInvestorFlag": False, "requiredTests": [],
}
STATUS = {
    "instrumentUid": UID, "figi": FIGI, "tradingStatus": NORMAL, "apiTradeAvailableFlag": True,
    "marketOrderAvailableFlag": True, "limitOrderAvailableFlag": True, "onlyBestPrice": False,
}
LIMITS = OrderExample("GetMaxLots")["GetMaxLotsResponse"]
PREFLIGHT = ({"instrument": SHARE}, STATUS, LIMITS)
_CATALOGUE_METHODS = ("Currencies", "Shares", "Bonds", "Etfs", "Futures")


def _CatalogueReplies(*rivals: dict[str, object]) -> tuple[dict, ...]:
    """Provide complete scoped listings before resolving a FIGI for a write."""

    shares = {"instruments": [dict(SHARE, ticker="DEMO", classCode="TQBR"), *rivals]}
    return tuple(shares if group == "Shares" else {"instruments": []} for group in _CATALOGUE_METHODS)


def _CatalogueCalls() -> list[tuple[str, dict[str, str]]]:
    return [
        ("InstrumentsService/" + group, {"instrumentStatus": "INSTRUMENT_STATUS_ALL"}) for group in _CATALOGUE_METHODS
    ]


def _Row(index: int, status: str = "NEW", executed: int = 0, **changes: object) -> dict[str, Any]:
    """Build a distinct active or final regular order in lots."""

    return {
        "orderId": f"ex-{index}", "orderRequestId": str(UUID(int=index + 1)), "direction": "ORDER_DIRECTION_BUY",
        "orderType": "ORDER_TYPE_LIMIT", "instrumentUid": str(UUID(int=index + 101)), "figi": f"TEST{index:08d}",
        "lotsRequested": "3", "lotsExecuted": str(executed), "executionReportStatus": f"EXECUTION_REPORT_STATUS_{status}",
        **changes,
    }


def _Record(
    monkeypatch: pytest.MonkeyPatch, sandbox: bool, *replies: object,
) -> list[tuple[str, dict[str, Any]]]:
    """Reject extra sends, redirects, environment switches and credentials from another mode."""

    calls: list[tuple[str, dict[str, Any]]] = []
    base = broker.TKS_SANDBOX_REST_URL if sandbox else broker.TKS_PRODUCTION_REST_URL

    def Send(adapter: object, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        """Observe actual JSON and surface a transport interruption at the HTTP adapter."""

        assert request.url and request.url.startswith(base + PREFIX), "Wrong order endpoint"
        assert request.method == "POST" and request.headers["Authorization"] == "Bearer fixture"
        route = request.url.removeprefix(base + PREFIX)
        assert isinstance(request.body, (bytes, str))
        calls.append((route, json.loads(request.body)))
        reply = replies[len(calls) - 1]

        if callable(reply):
            reply = reply()

        if reply is None:
            raise requests.Timeout("lost synthetic reply")

        response = requests.Response()
        response.request = request
        response.url = request.url
        response.status_code = 503 if reply == 503 else 200
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(reply).encode()
        response._content_consumed = True

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Send)

    return calls


def _Route(sandbox: bool, method: str) -> str:
    """Describe the expected v1 routes independently of the connector map."""

    if sandbox:
        return "SandboxService/" + method.replace("Order", "SandboxOrder", 1)

    return "OrdersService/" + method


def _Cancel(client: broker.TInvest, **changes: Any) -> Any:
    """Request a single explicit regular order using the native batch method."""

    return client.CancelOrders(**{
        "idempotency_key": KEY, "order_ids": ("ex-0",), "id_type": "exchange", "direction": "Buy", **changes,
    })


@pytest.fixture(params=["accountId", "brokerAccountId", "provider", "environment", "isPartial", "isConsistent"])
def scope_conflict(request: pytest.FixtureRequest, sandbox: bool) -> dict[str, object]:
    """Inject explicit contradictory metadata while keeping identity fields intact."""

    values = {
        "accountId": "foreign", "brokerAccountId": "foreign", "provider": "foreign",
        "environment": "live" if sandbox else "sandbox", "isPartial": True, "isConsistent": False,
    }

    return {request.param: values[request.param]}


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("id_type", ["request", "exchange"])
def test_NativeBatchTen(monkeypatch: pytest.MonkeyPatch, sandbox: bool, id_type: str) -> None:
    """Exercise both ten-element boundaries with unrelated orders in the snapshot."""

    rows = [_Row(index) for index in range(11)]
    ids = tuple(row["orderRequestId" if id_type == "request" else "orderId"] for row in rows[:10])
    guards = tuple(row["instrumentUid"] for row in rows[:10])
    calls = _Record(
        monkeypatch, sandbox, DIRECTORY, {"orders": rows[::-1]}, ACK, *[_Row(i, "CANCELLED", 1) for i in range(10)],
    )

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client:
        result = _Cancel(client, order_ids=ids, id_type=id_type, instrument_ids=guards)

    assert result.AllCancelled and [state.executed for state in result.states] == [1] * 10
    assert [route for route, _ in calls] == [
        "UsersService/GetAccounts", _Route(sandbox, "GetOrders"), _Route(sandbox, "CancelOrders"),
        *[_Route(sandbox, "GetOrderState")] * 10,
    ]
    assert calls[1][1] == {"accountId": ACCOUNT}
    cancellation = OrderExample("CancelOrders")["CancelOrdersRequest"]
    assert calls[2][1] == {**cancellation, "orderId": list(ids), "orderIdType": "ORDER_ID_TYPE_" + id_type.upper()}
    assert [body for _, body in calls[3:]] == [
        {"accountId": ACCOUNT, "orderId": f"ex-{index}", "orderIdType": "ORDER_ID_TYPE_EXCHANGE"} for index in range(10)
    ]


@pytest.mark.parametrize("change", [
    {"order_ids": ()}, {"order_ids": (), "instrument_ids": (UID,)}, {"order_ids": ("ex-0", "ex-0")},
    {"order_ids": tuple(f"ex-{i}" for i in range(11))}, {"instrument_ids": tuple(f"uid-{i}" for i in range(11))},
    {"instrument_ids": (UID, UID)}, {"instrument_ids": ("",)}, {"order_ids": "ex-0"},
    {"order_ids": (" padded",)}, {"order_ids": [1]}, {"id_type": "stop"}, {"id_type": "request"},
    {"idempotency_key": ""}, {"idempotency_key": str(UUID(int=0))}, {"idempotency_key": KEY.upper()},
    {"direction": ""}, {"direction": "BOTH"}, {"order_ids": (KEY,)},
])
def test_InvalidBatchNeverDiscovers(monkeypatch: pytest.MonkeyPatch, change: dict[str, Any]) -> None:
    """No mutation or directory read can precede complete selector validation."""

    calls = _Record(monkeypatch, True)

    with broker.TInvest(token="fixture", sandbox=True, accountId=ACCOUNT) as client, pytest.raises(ValueError):
        _Cancel(client, **change)

    assert not calls


@pytest.mark.parametrize("rows", [
    [], [_Row(0), _Row(0)], [_Row(0, accountId="foreign")], [_Row(0, stopOrderId="stop")],
    [_Row(0, direction="ORDER_DIRECTION_SELL")], [_Row(0, "FILL", 3)], [_Row(0, "NEW", 1)],
    [_Row(0, lotsExecuted=True)], [_Row(0, orderRequestId=KEY)], [_Row(0, instrumentUid="other")],
    [_Row(0), _Row(1, orderRequestId=_Row(0)["orderRequestId"])],
])
def test_RefuseUnprovenScope(monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]]) -> None:
    """Abort the whole operation on foreign, ambiguous, stale or inconsistent evidence."""

    calls = _Record(monkeypatch, True, DIRECTORY, {"orders": rows})

    with broker.TInvest(token="fixture", sandbox=True, accountId=ACCOUNT) as client, pytest.raises(ValueError):
        _Cancel(client, instrument_ids=(UID,))

    assert len(calls) == 2


@pytest.mark.parametrize("field", ["uid", "instrumentId"])
def test_CancelRejectsConflictingInstrumentAliasesInActiveOrders(monkeypatch, field):
    row = _Row(0, **{field: str(UUID(int=999))})
    calls = _Record(monkeypatch, True, DIRECTORY, {"orders": [row]}, ACK, _Row(0, "CANCELLED"))

    with broker.TInvest(token="fixture", sandbox=True, accountId=ACCOUNT) as client, pytest.raises(OrderEvidenceError):
        _Cancel(client, instrument_ids=(UID,))

    assert [route for route, _ in calls] == ["UsersService/GetAccounts", _Route(True, "GetOrders")]


@pytest.mark.parametrize("field", ["uid", "instrumentId"])
def test_CancelCannotConfirmConflictingInstrumentAliasesOnReadback(monkeypatch, field):
    final = _Row(0, "CANCELLED", **{field: str(UUID(int=999))})
    calls = _Record(monkeypatch, True, DIRECTORY, {"orders": [_Row(0)]}, ACK, final)

    with broker.TInvest(token="fixture", sandbox=True, accountId=ACCOUNT) as client:
        result = _Cancel(client, instrument_ids=(UID,))

    assert result.acknowledged and result.states == (None,) and not result.AllCancelled
    assert [route for route, _ in calls] == [
        "UsersService/GetAccounts", _Route(True, "GetOrders"), _Route(True, "CancelOrders"), _Route(True, "GetOrderState"),
    ]


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("location", ["directory", "row"])
def test_ConflictingScopeCannotAuthorizeCancellation(
    monkeypatch: pytest.MonkeyPatch, sandbox: bool, location: str, scope_conflict: dict[str, object],
) -> None:
    """Refuse the entire active snapshot when its envelope or a selected row contradicts scope."""

    listing = {"orders": [_Row(0, **scope_conflict)]} if location == "row" else {"orders": [_Row(0)], **scope_conflict}
    calls = _Record(monkeypatch, sandbox, DIRECTORY, listing, ACK, _Row(0, "CANCELLED"))

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client, pytest.raises(OrderEvidenceError):
        _Cancel(client)

    assert [route for route, _ in calls] == ["UsersService/GetAccounts", _Route(sandbox, "GetOrders")], (
        "Contradictory order evidence must block cancellation dispatch"
    )


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("receipt", [None, 503, {}, {"orderRequestId": "foreign"}, {**ACK, "code": 7}, ACK])
def test_ReconcileEachOrder(monkeypatch: pytest.MonkeyPatch, sandbox: bool, receipt: object) -> None:
    """One failed lookup cannot hide a late fill on another order or trigger another write."""

    calls = _Record(
        monkeypatch, sandbox, DIRECTORY, {"orders": [_Row(0), _Row(1), _Row(2, "PARTIALLYFILL", 2)]},
        receipt, None, _Row(1, "FILL", 3), _Row(2, "CANCELLED", 1), DIRECTORY,
    )

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client:
        result = _Cancel(client, order_ids=("ex-0", "ex-1", "ex-2"))

        with pytest.raises(ValueError, match="already attempted"):
            _Cancel(client)

    assert result.acknowledged is (receipt == ACK) and not result.AllCancelled
    first, second, third = result.states
    assert first is third is None and second.status == "FILL" and second.executed == 3
    assert [route for route, _ in calls[2:-1]] == [_Route(sandbox, "CancelOrders")] + [_Route(sandbox, "GetOrderState")] * 3


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("direction", ["Buy", "Sell"])
@pytest.mark.parametrize("limit", [None, Decimal("10.000000001")])
@pytest.mark.parametrize("lost", [False, True])
def test_AsyncStateAfterSubmit(
    monkeypatch: pytest.MonkeyPatch, sandbox: bool, direction: str, limit: Decimal | None, lost: bool,
) -> None:
    """Persist the original UUID through submission, an uncertain response and later readback."""

    side = "ORDER_DIRECTION_" + direction.upper()
    kind = "ORDER_TYPE_MARKET" if limit is None else "ORDER_TYPE_LIMIT"
    row = _Row(0, orderRequestId=KEY, direction=side, orderType=kind)

    if limit is not None:
        row["initialSecurityPrice"] = {"currency": "rub", "units": "10", "nano": 1}

    final = dict(row, executionReportStatus="EXECUTION_REPORT_STATUS_FILL", lotsExecuted="3")
    ack = None if lost else ASYNC_ACK
    calls = _Record(monkeypatch, sandbox, DIRECTORY, *_CatalogueReplies(), *PREFLIGHT, ack, row, DIRECTORY, final)

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client:
        result = client.PostOrderAsync(
            request_id=KEY, instrument_id=FIGI, direction=direction, lots=3, limit_price=limit,
        )

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client:
        state = client.ReconcileOrder(KEY)

    assert result.acknowledged is not lost
    assert result.states[0] is not None and result.states[0].executed == 0
    assert state.executed == 3 and state.exchange_id == "ex-0"
    limits_request = OrderExample("GetMaxLots")["GetMaxLotsRequest"]
    submit_request = OrderExample("PostOrderAsync")["PostOrderAsyncRequest"]
    assert calls[1:-4] == [
        *_CatalogueCalls(),
        ("InstrumentsService/GetInstrumentBy", {"idType": "INSTRUMENT_ID_TYPE_UID", "id": UID}),
        ("MarketDataService/GetTradingStatus", {"instrumentId": UID}),
        ("SandboxService/GetSandboxMaxLots" if sandbox else "OrdersService/GetMaxLots", {
            **limits_request,
            **({} if limit is None else {"price": {"units": "10", "nano": 1}}),
        }),
    ]
    assert calls[-4] == (_Route(sandbox, "PostOrderAsync"), {
        **submit_request, "instrumentId": UID, "direction": side, "orderType": kind,
        **({} if limit is None else {"price": {"units": "10", "nano": 1}, "priceType": "PRICE_TYPE_CURRENCY"}),
    })
    assert calls[-3] == calls[-1] == (_Route(sandbox, "GetOrderState"), {
        "accountId": ACCOUNT, "orderId": KEY, "orderIdType": "ORDER_ID_TYPE_REQUEST",
    })


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("cancel", [False, True], ids=["submit", "cancel"])
def test_SharedFIGICannotAuthorizeTypedOrderWrite(monkeypatch, sandbox, cancel):
    rival = dict(SHARE, ticker="DEMO", classCode="TQBR", uid=str(UUID(int=999)), lot=1)
    active = _Row(0)
    initial = ({"orders": [active]},) if cancel else ()
    calls = _Record(monkeypatch, sandbox, DIRECTORY, *initial, *_CatalogueReplies(rival))

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client, pytest.raises(OrderEvidenceError):
        if cancel:
            _Cancel(client, instrument_ids=(FIGI,))
        else:
            client.PostOrderAsync(request_id=KEY, instrument_id=FIGI, direction="Buy", lots=3)

    assert calls == [
        ("UsersService/GetAccounts", {"status": "ACCOUNT_STATUS_ALL"}),
        *([(_Route(sandbox, "GetOrders"), {"accountId": ACCOUNT})] if cancel else []),
        *_CatalogueCalls(),
    ]


@pytest.mark.parametrize("reply", [
    None, _Row(0), _Row(0, orderRequestId=KEY, lotsRequested="4"), _Row(0, orderRequestId=KEY, orderId="intent"),
    _Row(0, orderRequestId=KEY, initialSecurityPrice={"currency": "rub", "units": "11", "nano": 0}),
    _Row(0, orderRequestId=KEY, accountId="foreign"), _Row(0, orderRequestId=KEY, instrumentUid="other"),
])
def test_AckCannotEstablishFill(monkeypatch: pytest.MonkeyPatch, reply: object) -> None:
    """Reject missing or foreign execution evidence despite a well-formed intent."""

    calls = _Record(monkeypatch, True, DIRECTORY, *PREFLIGHT, {**ASYNC_ACK, "tradeIntentId": "intent"}, reply)

    with broker.TInvest(token="fixture", sandbox=True, accountId=ACCOUNT) as client:
        result = client.PostOrderAsync(
            request_id=KEY, instrument_id=UID, direction="Buy", lots=3, limit_price=Decimal(10),
        )

    assert result.acknowledged and result.states == (None,) and len(calls) == 6


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("location", ["order", "initialSecurityPrice", "executedOrderPrice"])
def test_ConflictingScopeCannotConfirmFill(
    monkeypatch: pytest.MonkeyPatch, sandbox: bool, location: str, scope_conflict: dict[str, object],
) -> None:
    """Keep the receipt while rejecting contradictory order and price metadata."""

    price = {"currency": "rub", "units": "10", "nano": 0}
    fill = _Row(0, "FILL", 3, orderRequestId=KEY, initialSecurityPrice=price, executedOrderPrice=price)

    if location == "order":
        fill.update(scope_conflict)

    else:
        fill[location] = {**price, **scope_conflict}

    calls = _Record(monkeypatch, sandbox, DIRECTORY, *PREFLIGHT, ASYNC_ACK, fill)

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client:
        result = client.PostOrderAsync(request_id=KEY, instrument_id=UID, direction="Buy", lots=3, limit_price=Decimal(10))

    assert result.acknowledged and result.states == (None,), "A scoped receipt cannot validate contradictory fill evidence"
    assert [route for route, _ in calls[4:]] == [_Route(sandbox, "PostOrderAsync"), _Route(sandbox, "GetOrderState")], (
        "An ambiguous fill must not cause another dispatch"
    )


@pytest.mark.parametrize("sandbox", [False, True])
def test_RequireLimitPriceForAsyncReadback(monkeypatch: pytest.MonkeyPatch, sandbox: bool) -> None:
    """Leave a limit fill unconfirmed when the state omits the original price."""

    state = _Row(0, "FILL", 3, orderRequestId=KEY, currency="rub")
    _Record(monkeypatch, sandbox, DIRECTORY, *PREFLIGHT, ASYNC_ACK, state)

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client:
        result = client.PostOrderAsync(
            request_id=KEY, instrument_id=UID, direction="Buy", lots=3, limit_price=Decimal(10),
        )

    assert result.acknowledged and result.states == (None,), "A limit fill needs the original price in its state"


@pytest.mark.parametrize("sandbox", [False, True])
def test_UnverifiedAsyncReceiptCannotVetoState(monkeypatch: pytest.MonkeyPatch, sandbox: bool) -> None:
    """Keep the verified readback even when a foreign receipt claims its exchange ID as an intent."""

    receipt = {**ASYNC_ACK, "orderRequestId": str(UUID(int=999)), "tradeIntentId": "ex-0"}
    state = _Row(0, "PARTIALLYFILL", 2, orderRequestId=KEY, orderType="ORDER_TYPE_MARKET")
    _Record(monkeypatch, sandbox, DIRECTORY, *PREFLIGHT, receipt, state)

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client:
        result = client.PostOrderAsync(request_id=KEY, instrument_id=UID, direction="Buy", lots=3)

    observed = result.states[0]
    assert not result.acknowledged, "The acknowledgement key belongs to a different request"
    assert observed is not None and observed.executed == 2, "Only verified evidence may constrain the state"


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("limit", [None, Decimal(10)])
@pytest.mark.parametrize(("currency", "resolved"), [("RUB", True), ("usd", False), (None, False)])
def test_BindAsyncFillCurrency(
    monkeypatch: pytest.MonkeyPatch, sandbox: bool, limit: Decimal | None, currency: object, resolved: bool,
) -> None:
    """A matching order key cannot confirm a fill with contradictory settlement currency."""

    row = _Row(0, "FILL", 3, orderRequestId=KEY, orderType="ORDER_TYPE_MARKET", currency=currency)

    if limit is not None:
        row.update(orderType="ORDER_TYPE_LIMIT", initialSecurityPrice={"currency": "rub", "units": "10", "nano": 0})

    calls = _Record(monkeypatch, sandbox, DIRECTORY, *PREFLIGHT, ASYNC_ACK, row)

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client:
        result = client.PostOrderAsync(request_id=KEY, instrument_id=UID, direction="Buy", lots=3, limit_price=limit)

    assert result.acknowledged and (result.states[0] is not None) is resolved, "The fill must match the verified currency"
    assert calls[-1][0] == _Route(sandbox, "GetOrderState") and len(calls) == 6


@pytest.mark.parametrize("order_currency", [{}, {"currency": "rub"}], ids=["price-only", "order-and-price"])
@pytest.mark.parametrize("executed_currency", ["RUB", "usd"])
def test_BindExecutedPriceToSettlementCurrency(
    monkeypatch: pytest.MonkeyPatch, order_currency: dict[str, str], executed_currency: str,
) -> None:
    """Use explicit executed price currency when checking the verified share settlement."""

    fill = _Row(
        0, "FILL", 3, orderRequestId=KEY, orderType="ORDER_TYPE_MARKET",
        executedOrderPrice={"currency": executed_currency, "units": "30", "nano": 0}, **order_currency,
    )
    _Record(monkeypatch, True, DIRECTORY, *PREFLIGHT, ASYNC_ACK, fill)

    with broker.TInvest(token="fixture", sandbox=True, accountId=ACCOUNT) as client:
        result = client.PostOrderAsync(request_id=KEY, instrument_id=UID, direction="Buy", lots=3)

    state = result.states[0]
    assert result.acknowledged, "Executed price currency is independent of the write receipt"
    assert (state is not None) is (executed_currency == "RUB"), "The executed price must match the verified RUB share"


@pytest.mark.parametrize("sandbox", [False, True])
def test_BindBatchReadbackCurrency(monkeypatch: pytest.MonkeyPatch, sandbox: bool) -> None:
    """An exchange-ID match cannot confirm a cancellation with a different currency."""

    calls = _Record(monkeypatch, sandbox, DIRECTORY, {"orders": [_Row(0, currency="rub")]}, ACK, _Row(0, "CANCELLED", currency="usd"))

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client:
        result = _Cancel(client)

    assert result.acknowledged and result.states == (None,), "A conflicting readback must leave the order unresolved"
    assert not result.AllCancelled and len(calls) == 4


@pytest.mark.parametrize("sandbox", [True, False])
def test_FreshExplicitScope(monkeypatch: pytest.MonkeyPatch, sandbox: bool) -> None:
    """Configured and inferred accounts never authorize an order. Recheck access after reads."""

    readonly = {"accounts": [dict(DIRECTORY["accounts"][0], accessLevel="ACCOUNT_ACCESS_LEVEL_READ_ONLY")]}
    calls = _Record(monkeypatch, sandbox, DIRECTORY, _Row(0), readonly, {"accounts": []})

    for environ in ({}, {"TKS_ACCOUNT_ID": ACCOUNT}):
        with broker.TInvest(token="fixture", sandbox=sandbox, environ=environ) as client, pytest.raises(ValueError):
            _Cancel(client)

    assert not calls

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client:
        assert client.ReconcileOrder("ex-0", id_type="exchange").executed == 0

        with pytest.raises(PermissionError):
            _Cancel(client)

        with pytest.raises(AccountSelectionError):
            _Cancel(client)

        with pytest.raises(ValueError):
            client._client.Invoke(Operation("replace_order", Capability.EXECUTION), {})

    assert len(calls) == 4


@pytest.mark.parametrize("sandbox", [True, False])
@pytest.mark.parametrize("action", ["submit", "cancel", "state"])
def test_OrderCommands(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], sandbox: bool, action: str,
) -> None:
    """Go through the installed entry point and preserve failure status without private data."""

    row = _Row(0, "REJECTED", orderRequestId=KEY, orderType="ORDER_TYPE_MARKET")
    argv = ["tksbrokerapi", "orders", *(["--sandbox"] if sandbox else []), "--account-id", ACCOUNT, action]
    monkeypatch.setenv("TKS_API_TOKEN", "wrong" if sandbox else "fixture")
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", "fixture" if sandbox else "wrong")

    if action == "submit":
        argv += [KEY, "Buy", UID, "3"]
        calls = _Record(monkeypatch, sandbox, DIRECTORY, *PREFLIGHT, {**ASYNC_ACK, "tradeIntentId": "intent"}, row)

    elif action == "cancel":
        argv += [KEY, "Buy", "exchange", "ex-0", "--instrument", UID]
        calls = _Record(monkeypatch, sandbox, DIRECTORY, {"orders": [_Row(0)]}, ACK, _Row(0, "CANCELLED"))

    else:
        argv += ["request", KEY]
        calls = _Record(monkeypatch, sandbox, DIRECTORY, row)

    monkeypatch.setattr(sys, "argv", argv)

    with pytest.raises(SystemExit) as exit_info:
        broker.Main()

    assert exit_info.value.code == (63 if action == "submit" else 0)
    output = capsys.readouterr()
    assert ("CANCELLED" if action == "cancel" else "REJECTED") in output.out
    assert ("63 BROKER_REJECTED" in output.err) is (action == "submit")
    assert all(value not in output.out + output.err for value in (KEY, ACCOUNT, "fixture"))
    assert calls[-1][0] == _Route(sandbox, "GetOrderState")


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("side", ["Buy", "Sell"])
def test_SharedTradeAndStops(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sandbox: bool, side: str,
) -> None:
    """Trace legacy market, limit, recovery, stop listing and both single cancellation namespaces."""

    monkeypatch.chdir(tmp_path)
    instrument = {"ticker": "DEMO", "figi": "SYNTHETIC", "lot": 1, "currency": "rub", "step": 0.01}
    cache = tmp_path / "cache.json"
    WriteCatalogueCache(cache, {"Shares": {"DEMO": instrument}}, sandbox=sandbox)
    monkeypatch.setattr(broker.TinkoffBrokerServer, "_TradeInstrument", lambda self: instrument)
    market = OrderExample("PostOrder")
    limit = OrderExample("PostOrder_limit")
    market_state = OrderExample("GetOrderState")["OrderState"]
    orders = OrderExample("GetOrders")
    limit_state, = orders["GetOrdersResponse"]["orders"]
    stop = OrderExample("PostStopOrder")
    stops = OrderExample("GetStopOrders")
    cancel_order = OrderExample("CancelOrder")
    cancel_stop = OrderExample("CancelStopOrder")
    order_direction = "ORDER_DIRECTION_" + side.upper()
    stop_direction = "STOP_ORDER_DIRECTION_" + side.upper()

    for pair in (market, limit):
        pair["PostOrderRequest"]["direction"] = pair["PostOrderResponse"]["direction"] = order_direction

    market_state["direction"] = limit_state["direction"] = order_direction
    stop["PostStopOrderRequest"]["direction"] = stops["GetStopOrdersResponse"]["stopOrders"][0]["direction"] = stop_direction
    calls = _Record(
        monkeypatch, sandbox, market["PostOrderResponse"], market_state, limit["PostOrderResponse"], limit_state,
        stop["PostStopOrderResponse"], orders["GetOrdersResponse"], stops["GetStopOrdersResponse"],
        cancel_order["CancelOrderResponse"], cancel_stop["CancelStopOrderResponse"],
    )
    client = broker.TinkoffBrokerServer(token="fixture", accountId=ACCOUNT, defaultCache=str(cache), sandbox=sandbox)
    client.ticker = "DEMO"
    client._strict_order_receipts = True
    market_request = market["PostOrderRequest"]
    stop_request = stop["PostStopOrderRequest"]
    assert client.Trade(side, request_id=market_request["orderId"]) == market["PostOrderResponse"]
    assert not client.Paused, "An ordinary market fill paused the client"
    assert client.ReconcileOrder(market_request["orderId"]) == market_state
    assert client.Order(side, "Limit", 1, 10, request_id=KEY) == limit["PostOrderResponse"]
    assert client.ReconcileOrder(KEY) == limit_state
    with monkeypatch.context() as keys:
        keys.setattr(broker, "uuid4", lambda: UUID(stop_request["orderId"]))
        assert client.Order(side, "Stop", 1, 10) == stop["PostStopOrderResponse"]

    client.CloseOrders(["limit", "stop"])
    assert not client.Paused and not client._order_submission_failed
    assert calls == [
        ("OrdersService/PostOrder", market_request),
        ("OrdersService/GetOrderState", {"accountId": ACCOUNT, "orderId": market_request["orderId"], "orderIdType": "ORDER_ID_TYPE_REQUEST"}),
        ("OrdersService/PostOrder", limit["PostOrderRequest"]),
        ("OrdersService/GetOrderState", {"accountId": ACCOUNT, "orderId": KEY, "orderIdType": "ORDER_ID_TYPE_REQUEST"}),
        ("StopOrdersService/PostStopOrder", stop_request),
        ("OrdersService/GetOrders", orders["GetOrdersRequest"]),
        ("StopOrdersService/GetStopOrders", stops["GetStopOrdersRequest"]),
        ("OrdersService/CancelOrder", cancel_order["CancelOrderRequest"]),
        ("StopOrdersService/CancelStopOrder", cancel_stop["CancelStopOrderRequest"]),
    ]


@pytest.mark.parametrize("sandbox", [True, False])
def test_MutationsRemainSingleShot(sandbox: bool) -> None:
    """Keep both native writes outside the retry budget."""

    base = broker.TKS_SANDBOX_REST_URL if sandbox else broker.TKS_PRODUCTION_REST_URL

    for method in ("PostOrderAsync", "CancelOrders"):
        assert RetryPolicy(base + PREFIX + _Route(sandbox, method), 10, 1).retries == 0


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize(("arguments", "route", "fields"), [
    pytest.param(["--trade", "Buy", "2"], "OrdersService/PostOrder", {
        "quantity": "2", "direction": "ORDER_DIRECTION_BUY", "orderType": "ORDER_TYPE_MARKET",
    }, id="market-buy"),
    pytest.param(["--order", "Sell", "Limit", "3", "10.25"], "OrdersService/PostOrder", {
        "quantity": "3", "direction": "ORDER_DIRECTION_SELL", "orderType": "ORDER_TYPE_LIMIT",
        "price": {"units": "10", "nano": 250_000_000},
    }, id="limit-sell"),
    pytest.param(["--buy-stop", "1", "10"], "StopOrdersService/PostStopOrder", {
        "quantity": "1", "direction": "STOP_ORDER_DIRECTION_BUY", "stopOrderType": "STOP_ORDER_TYPE_STOP_LIMIT",
        "expirationType": "STOP_ORDER_EXPIRATION_TYPE_GOOD_TILL_CANCEL",
        "stopPrice": {"units": "10", "nano": 0}, "price": {"units": "10", "nano": 0},
    }, id="stop-buy-default-limit"),
    pytest.param(["--sell-stop", "5", "10.75", "10.50"], "StopOrdersService/PostStopOrder", {
        "quantity": "5", "direction": "STOP_ORDER_DIRECTION_SELL", "stopOrderType": "STOP_ORDER_TYPE_STOP_LIMIT",
        "expirationType": "STOP_ORDER_EXPIRATION_TYPE_GOOD_TILL_CANCEL",
        "stopPrice": {"units": "10", "nano": 750_000_000}, "price": {"units": "10", "nano": 500_000_000},
    }, id="stop-sell-explicit-limit"),
    pytest.param(["--cancel-order", "regular"], "OrdersService/CancelOrder", {"orderId": "regular"}, id="cancel-limit"),
    pytest.param(["--cancel-order", "stop"], "StopOrdersService/CancelStopOrder", {"stopOrderId": "stop"}, id="cancel-stop"),
])
def test_LegacyOrderCommands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sandbox: bool, arguments: list[str], route: str,
    fields: dict[str, object],
) -> None:
    """Compare the complete prepared request sequence with literal CLI order contracts."""

    monkeypatch.chdir(tmp_path)
    instrument = {"ticker": "DEMO", "figi": "SYNTHETIC", "lot": 1, "currency": "rub", "step": 0.01}
    cache = tmp_path / ("dump.sandbox.json" if sandbox else "dump.json")
    WriteCatalogueCache(cache, {"Shares": {"DEMO": instrument}}, sandbox=sandbox)
    monkeypatch.setattr(broker.TinkoffBrokerServer, "_TradeInstrument", lambda self: instrument)
    monkeypatch.setattr(broker, "uuid4", lambda: UUID(KEY))
    monkeypatch.setattr(sys, "argv", [
        "tksbrokerapi", *(["--sandbox"] if sandbox else []), "--account-id", ACCOUNT,
        "--token", "fixture", "--ticker", "DEMO", *arguments,
    ])
    regular = {"orderId": "regular", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"}
    stop = {"stopOrderId": "stop"}

    if arguments[0] == "--cancel-order":
        calls = _Record(monkeypatch, sandbox, {"orders": [regular]}, {"stopOrders": [stop]}, TIME)
        expected = [
            ("OrdersService/GetOrders", {"accountId": ACCOUNT}),
            ("StopOrdersService/GetStopOrders", {"accountId": ACCOUNT}),
            (route, {"accountId": ACCOUNT, **fields}),
        ]

    else:
        calls = _Record(monkeypatch, sandbox, stop if "stopOrderType" in fields else regular)
        expected = [(route, {"accountId": ACCOUNT, "instrumentId": "SYNTHETIC", "orderId": KEY, **fields})]

    with pytest.raises(SystemExit) as exit_info:
        broker.Main()

    assert exit_info.value.code == 0, "A valid legacy command failed"
    assert calls == expected, "The CLI changed the order payload, cancellation target or RPC sequence"


@pytest.mark.parametrize("ids", [["regular", "ambiguous"], ["regular", "regular"]])
def test_RejectAmbiguousCancellation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ids: list[str]) -> None:
    """A later stop/exchange collision or repeated ID must abort before the first write."""

    monkeypatch.chdir(tmp_path)
    cache = tmp_path / "cache.json"
    WriteCatalogueCache(cache, {"Shares": {"DEMO": {"ticker": "DEMO", "figi": "DEMO", "lot": 1}}})
    calls = _Record(monkeypatch, True)
    client = broker.TinkoffBrokerServer(token="fixture", accountId=ACCOUNT, defaultCache=str(cache), sandbox=True)

    with pytest.raises(ValueError, match="ambiguous"):
        client.CloseOrders(ids, ["regular", "ambiguous"], ["ambiguous"])

    assert not calls


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("change", ["snapshot", "account", "endpoint"])
def test_ClassicCancellationScope(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sandbox: bool, change: str,
) -> None:
    """Keep stale order IDs from authorizing a cancellation on another account or endpoint."""

    cache = tmp_path / "instruments.json"
    WriteCatalogueCache(cache, {"Shares": {"DEMO": {"ticker": "DEMO", "figi": FIGI, "lot": 1}}}, sandbox=sandbox)
    client = broker.TinkoffBrokerServer(token="fixture", accountId=ACCOUNT, defaultCache=str(cache), sandbox=sandbox)
    regular = {"orders": [_Row(0)]}
    stops = {"stopOrders": [{"stopOrderId": "stop"}]}

    def ChangeAfterListing() -> object:
        """Change the active account during its regular order response."""

        client.accountId = "other-account-with-same-order-ids"

        return regular

    def ChangeAfterReceipt() -> object:
        """Acknowledge the first removal before redirecting the mutable client."""

        if change == "endpoint":
            client.server = broker.TKS_PRODUCTION_REST_URL if sandbox else broker.TKS_SANDBOX_REST_URL

        else:
            client.accountId = "other-account-with-same-order-ids"

        return TIME

    if change == "snapshot":
        calls = _Record(monkeypatch, sandbox, ChangeAfterListing, stops, TIME, TIME)
        expected = []

    else:
        calls = _Record(monkeypatch, sandbox, regular, stops, ChangeAfterReceipt, TIME)
        expected = [("StopOrdersService/CancelStopOrder", {"accountId": ACCOUNT, "stopOrderId": "stop"})] if change == "endpoint" else [
            ("OrdersService/CancelOrder", {"accountId": ACCOUNT, "orderId": "ex-0"}),
        ]

    targets = ["stop", "ex-0"] if change == "endpoint" else ["ex-0", "stop"]

    with pytest.raises(ValueError, match="Account or endpoint changed"):
        client.CloseOrders(targets)

    assert [item for item in calls if "/Cancel" in item[0]] == expected, "Do not repeat or extend an interrupted cancellation"
    assert all(body["accountId"] == ACCOUNT for _, body in calls), "A scope switch cannot rebind the original snapshot"


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("snapshot", ["regular", "stop"])
def test_ClassicCloseAllOrdersScope(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sandbox: bool, snapshot: str,
) -> None:
    """Never pass IDs from an earlier account to the cancellation implementation."""

    cache = tmp_path / "instruments.json"
    WriteCatalogueCache(cache, {"Shares": {"DEMO": {"ticker": "DEMO", "figi": FIGI, "lot": 1}}}, sandbox=sandbox)
    client = broker.TinkoffBrokerServer(token="fixture", accountId=ACCOUNT, defaultCache=str(cache), sandbox=sandbox)
    regular = {"orders": [_Row(0)]}
    stops = {"stopOrders": [{"stopOrderId": "stop"}]}

    def ChangeAfterListing() -> object:
        """Return the original account's response after another account becomes active."""

        client.accountId = "other-account-with-same-order-ids"

        return regular if snapshot == "regular" else stops

    replies = (ChangeAfterListing, stops) if snapshot == "regular" else (regular, ChangeAfterListing)
    calls = _Record(monkeypatch, sandbox, *replies, TIME, TIME)

    with pytest.raises(ValueError, match="Account or endpoint changed"):
        client.CloseAllOrders()

    assert len(calls) == (1 if snapshot == "regular" else 2), "Discard the stale scope before doing another RPC"
    assert all(body["accountId"] == ACCOUNT for _, body in calls), "A scope switch cannot rebind the original snapshot"


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize(("receipt", "expected"), [("snapshot", 6), (TIME, 10), ({}, 64), (None, 64)])
def test_ClassicCancellationScopeCommand(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    sandbox: bool, receipt: object, expected: int,
) -> None:
    """Preserve a confirmed cancellation and stop before using the second account."""

    monkeypatch.chdir(tmp_path)
    cache = tmp_path / ("dump.sandbox.json" if sandbox else "dump.json")
    WriteCatalogueCache(cache, {"Shares": {"DEMO": {"ticker": "DEMO", "figi": FIGI, "lot": 1}}}, sandbox=sandbox)
    clients = []
    factory = broker.TinkoffBrokerServer
    regular = {"orders": [_Row(0), _Row(1)]}

    def CaptureClient(**kwargs: Any) -> Any:
        """Use the real CLI client and let the HTTP fixture switch its account."""

        client = factory(**kwargs)
        clients.append(client)

        return client

    def ChangeAccount() -> object:
        """Switch the account after dispatch even when the response is lost."""

        clients[0].accountId = "other-account-with-same-order-ids"

        return regular if receipt == "snapshot" else receipt

    monkeypatch.setattr(broker, "TinkoffBrokerServer", CaptureClient)
    replies = (ChangeAccount, {"stopOrders": []}, TIME, TIME) if receipt == "snapshot" else (
        regular, {"stopOrders": []}, ChangeAccount, TIME,
    )
    calls = _Record(monkeypatch, sandbox, *replies)
    monkeypatch.setattr(sys, "argv", [
        "tksbrokerapi", *(["--sandbox"] if sandbox else []), "--account-id", ACCOUNT, "--token", "fixture",
        "--more", "--close-orders", "ex-0", "ex-1",
    ])

    with pytest.raises(SystemExit) as failure:
        broker.Main()

    output = capsys.readouterr()
    assert failure.value.code == expected, "The command must preserve the outcome of the first write"
    assert output.err.startswith(f"{expected} "), "Scope interruption must use the reviewed failure channel"
    assert "All operations were finished success" not in output.out + output.err
    expected_writes = [] if receipt == "snapshot" else [("OrdersService/CancelOrder", {"accountId": ACCOUNT, "orderId": "ex-0"})]
    assert [item for item in calls if "/Cancel" in item[0]] == expected_writes, "Never repeat or extend an interrupted cancellation"


@pytest.mark.parametrize("change", [
    {"lots": True}, {"lots": 0}, {"lots": 2 ** 63}, {"request_id": "invalid"},
    {"instrument_id": "TEST_TQBR"}, {"direction": "Both"}, {"limit_price": 1.0},
    {"limit_price": Decimal("NaN")}, {"limit_price": Decimal("0.0000000001")},
])
def test_RejectInvalidAsync(monkeypatch: pytest.MonkeyPatch, change: dict[str, Any]) -> None:
    """Avoid submitting orders we cannot identify and reconcile in the requested units."""

    calls = _Record(monkeypatch, True)

    with broker.TInvest(token="fixture", sandbox=True, accountId=ACCOUNT) as client, pytest.raises(ValueError):
        client.PostOrderAsync(**{
            "request_id": KEY, "instrument_id": FIGI, "direction": "Buy", "lots": 1, **change,
        })

    assert not calls


@pytest.mark.parametrize("confirmed", [True, False])
@pytest.mark.parametrize("bound", [True, False])
def test_CloseRetiresOrderScope(monkeypatch: pytest.MonkeyPatch, confirmed: bool, bound: bool) -> None:
    """Even a stale directory showing full access cannot revive a retired order account."""

    initial = [DIRECTORY, _Row(0)] if bound else []
    calls = _Record(monkeypatch, True, *initial, DIRECTORY, {} if confirmed else None, {"accounts": []}, DIRECTORY)

    with broker.TInvest(token="fixture", sandbox=True, accountId=ACCOUNT) as client:
        if bound:
            client.ReconcileOrder("ex-0", id_type="exchange")

        if confirmed:
            client.CloseSandboxAccount(accountId=ACCOUNT)

        else:
            with pytest.raises(RuntimeError, match="unresolved"):
                client.CloseSandboxAccount(accountId=ACCOUNT)

        assert client.GetAccounts().entries[0].is_open

        with pytest.raises(AccountSelectionError):
            client.ReconcileOrder("ex-0", id_type="exchange")

        with pytest.raises(AccountSelectionError):
            _Cancel(client)

        with pytest.raises(AccountSelectionError):
            client.PostOrderAsync(request_id=KEY, instrument_id=UID, direction="Buy", lots=1)

    assert len(calls) == len(initial) + 4


@pytest.mark.parametrize("sandbox", [False, True])
def test_OneAttemptPerKey(monkeypatch: pytest.MonkeyPatch, sandbox: bool) -> None:
    """A lost response must not authorize another submission or a different write with the same key."""

    calls = _Record(monkeypatch, sandbox, DIRECTORY, *PREFLIGHT, None, None, DIRECTORY, DIRECTORY)
    request = {"request_id": KEY, "instrument_id": UID, "direction": "Sell", "lots": 3}

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client:
        result = client.PostOrderAsync(**request)
        assert not result.acknowledged and result.states == (None,)

        with pytest.raises(ValueError, match="already attempted"):
            client.PostOrderAsync(**request)

        with pytest.raises(ValueError, match="already attempted"):
            _Cancel(client)

    assert [route for route, _ in calls] == [
        "UsersService/GetAccounts", "InstrumentsService/GetInstrumentBy", "MarketDataService/GetTradingStatus",
        "SandboxService/GetSandboxMaxLots" if sandbox else "OrdersService/GetMaxLots",
        _Route(sandbox, "PostOrderAsync"), _Route(sandbox, "GetOrderState"),
        "UsersService/GetAccounts", "UsersService/GetAccounts",
    ]


@pytest.mark.parametrize(("receipt", "last", "expected", "symbol"), [
    (None, _Row(1, "CANCELLED"), 64, "CONNECTOR_WRITE_UNRESOLVED"),
    (ACK, None, 64, "CONNECTOR_WRITE_UNRESOLVED"),
    (ACK, _Row(1, "PARTIALLYFILL", 1), 64, "CONNECTOR_WRITE_UNRESOLVED"),
    (ACK, _Row(1, "FILL", 3), 70, "CONNECTOR_PARTIAL"),
])
def test_BatchCommandOutcomes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], receipt: object, last: object,
    expected: int, symbol: str,
) -> None:
    """Keep inconclusive writes and terminal late fills distinct for automation."""

    calls = _Record(
        monkeypatch, True, DIRECTORY, {"orders": [_Row(0), _Row(1)]}, receipt, _Row(0, "CANCELLED"), last,
    )
    monkeypatch.setattr(sys, "argv", [
        "tksbrokerapi", "orders", "--sandbox", "--token", "fixture", "--account-id", ACCOUNT,
        "cancel", KEY, "Buy", "exchange", "ex-0", "ex-1",
    ])

    with pytest.raises(SystemExit) as exit_info:
        broker.Main()

    assert exit_info.value.code == expected and len(calls) == 5
    output = capsys.readouterr()
    assert f"{expected} {symbol}" in output.err and "1 CANCELLED" in output.out


@pytest.mark.parametrize(("directory", "expected"), [
    ({"accounts": []}, 6),
    ({"accounts": [dict(DIRECTORY["accounts"][0], accessLevel="ACCOUNT_ACCESS_LEVEL_READ_ONLY")]}, 65),
    ({"accounts": [dict(DIRECTORY["accounts"][0], status="ACCOUNT_STATUS_CLOSED")]}, 6),
])
def test_AsyncCommandRequiresAccess(monkeypatch: pytest.MonkeyPatch, directory: object, expected: int) -> None:
    """Reject an absent, closed or read-only account before an asynchronous write."""

    calls = _Record(monkeypatch, True, directory)
    monkeypatch.setattr(sys, "argv", [
        "tksbrokerapi", "orders", "--sandbox", "--token", "fixture", "--account-id", ACCOUNT,
        "submit", KEY, "Buy", FIGI, "3",
    ])

    with pytest.raises(SystemExit) as exit_info:
        broker.Main()

    assert exit_info.value.code == expected and len(calls) == 1


def test_OrderAndManagementHelp(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Keep the management confirmation and order help discoverable without any credentials."""

    calls = _Record(monkeypatch, True)
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.delenv("TKS_SANDBOX_TOKEN", raising=False)
    monkeypatch.delenv("TKS_API_TOKEN", raising=False)
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--help"])

    with pytest.raises(SystemExit) as exit_info:
        broker.Main()

    help_text = capsys.readouterr().out
    assert exit_info.value.code == 0 and not calls
    assert "--confirm-close" in help_text and "tksbrokerapi orders --help" in " ".join(help_text.split())


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize(("stage", "change"), [
    (1, {"uid": "foreign"}), (1, {"figi": "MISMATCH0000"}), (1, {"currency": "USD"}),
    (1, {"instrumentKind": "INSTRUMENT_TYPE_BOND"}), (1, {"instrumentType": "future"}),
    (1, {"buyAvailableFlag": False}), (1, {"blockedTcaFlag": True}), (1, {"apiTradeAvailableFlag": None}),
    (1, {"forQualInvestorFlag": True}), (1, {"requiredTests": ["other"]}), (1, {"lot": True}), (1, {"lot": 0}),
    (1, {"minPriceIncrement": None}), (1, {"minPriceIncrement": {"units": "0", "nano": 0}}),
    (1, {"minPriceIncrement": {"units": "0", "nano": 30_000_000}}),
    (2, {"instrumentUid": "foreign"}), (2, {"limitOrderAvailableFlag": False}), (2, {"apiTradeAvailableFlag": False}),
    (2, {"tradingStatus": "SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING"}),
    (3, {"accountId": "foreign"}), (3, {"currency": "usd"}), (3, {"instrumentUid": "foreign"}),
    (3, {"buyLimits": {}, "buyMarginLimits": {"buyMaxLots": "300"}}), (3, {"buyLimits": {"buyMaxLots": "2"}}),
])
def test_RequireCurrentTradingTerms(
    monkeypatch: pytest.MonkeyPatch, sandbox: bool, stage: int, change: dict[str, object],
) -> None:
    """Never place a limit order on unverified, blocked, off-tick, foreign or over-capacity terms."""

    controls = list(PREFLIGHT)
    controls[stage - 1] = {"instrument": {**SHARE, **change}} if stage == 1 else {**controls[stage - 1], **change}
    calls = _Record(monkeypatch, sandbox, DIRECTORY, *_CatalogueReplies(), *controls)

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client, pytest.raises(ValueError):
        client.PostOrderAsync(
            request_id=KEY, instrument_id=FIGI, direction="Buy", lots=3, limit_price=Decimal("10.00"),
        )

    assert calls[1:6] == _CatalogueCalls()
    assert all("Post" not in route for route, _ in calls) and 7 <= len(calls) <= 9


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("direction", ["Buy", "Sell"])
def test_NoMarginOrLimitFallback(monkeypatch: pytest.MonkeyPatch, sandbox: bool, direction: str) -> None:
    """Require the current regular market ceiling for the requested side and verified UID."""

    limits = {
        "currency": "rub", "buyLimits": {"buyMaxLots": "30", "buyMaxMarketLots": "0"},
        "sellLimits": {"sellMaxLots": "0"}, "sellMarginLimits": {"sellMaxLots": "30"},
    }
    calls = _Record(monkeypatch, sandbox, DIRECTORY, {"instrument": SHARE}, STATUS, limits)

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client, pytest.raises(ValueError):
        client.PostOrderAsync(request_id=KEY, instrument_id=UID, direction=direction, lots=3)

    assert len(calls) == 4 and calls[1][1] == {"idType": "INSTRUMENT_ID_TYPE_UID", "id": UID}


@pytest.mark.parametrize("stage", ["output", "cleanup"])
@pytest.mark.parametrize(("receipt", "expected"), [(ACK, 9), (None, 64)])
def test_PreserveWriteAfterLocalFailure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stage: str, receipt: object, expected: int,
) -> None:
    """Never represent a failed display or cleanup as permission to repeat a mutation."""

    from tksbrokerapi import order_cli, tinvest

    calls = _Record(monkeypatch, True, DIRECTORY, {"orders": [_Row(0)]}, receipt, _Row(0, "CANCELLED"))
    monkeypatch.setattr(sys, "argv", [
        "tksbrokerapi", "orders", "--sandbox", "--token", "fixture", "--account-id", ACCOUNT,
        "cancel", KEY, "Buy", "exchange", "ex-0",
    ])
    close = tinvest._PortfolioTransport.Close

    def FailClose(transport: tinvest._PortfolioTransport) -> None:
        """Release resources first to keep the fixture isolated."""

        close(transport)
        raise RuntimeError("private cleanup detail")

    def FailOutput(*args: object) -> None:
        """Simulate a closed output stream after reconciliation."""

        raise BrokenPipeError("private output detail")

    if stage == "cleanup":
        monkeypatch.setattr(tinvest._PortfolioTransport, "Close", FailClose)

    else:
        monkeypatch.setattr(order_cli, "_PrintState", FailOutput)

    with pytest.raises(SystemExit) as exit_info:
        broker.Main()

    diagnostic = capsys.readouterr().err
    assert exit_info.value.code == expected and "without repeating the write" in diagnostic
    assert len(calls) == 4 and "private" not in diagnostic


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize(("receipt", "accepted"), [
    ({"orderRequestId": KEY, "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"}, True),
    ({"orderRequestId": KEY, "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW", "tradeIntentId": "intent"}, True),
    ({"orderRequestId": KEY, "tradeIntentId": "intent"}, False),
    ({"executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"}, False),
    ({"orderRequestId": "other", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"}, False),
    ({"orderRequestId": KEY, "executionReportStatus": "EXECUTION_REPORT_STATUS_UNSPECIFIED"}, False),
    ({"orderRequestId": KEY, "executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED"}, False),
    ({"orderRequestId": KEY, "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL"}, False),
    ({"orderRequestId": KEY, "executionReportStatus": "UNKNOWN"}, False),
    ({"orderRequestId": KEY, "executionReportStatus": True}, False),
    ({"orderRequestId": KEY, "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW", "tradeIntentId": ""}, False),
    ({"orderRequestId": KEY, "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW", "tradeIntentId": KEY}, False),
])
def test_IndependentAsyncReceipts(
    monkeypatch: pytest.MonkeyPatch, sandbox: bool, receipt: dict[str, object], accepted: bool,
) -> None:
    """Require a request key and status independently of optional broker intent and later evidence."""

    state = _Row(0, orderRequestId=KEY, orderType="ORDER_TYPE_MARKET")
    calls = _Record(monkeypatch, sandbox, DIRECTORY, *PREFLIGHT, receipt, state)

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client:
        result = client.PostOrderAsync(request_id=KEY, instrument_id=UID, direction="Buy", lots=3)

    assert result.acknowledged is accepted
    assert result.states[0] is not None and result.states[0].status == "NEW"
    assert len(calls) == 6 and calls[-1][0] == _Route(sandbox, "GetOrderState")


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("price", [None, Decimal("10")])
@pytest.mark.parametrize("flag", [True, None, 0])
def test_RefuseBestPriceOnly(
    monkeypatch: pytest.MonkeyPatch, sandbox: bool, price: Decimal | None, flag: object,
) -> None:
    """Positive API, market and limit flags cannot override best-price-only restrictions."""

    calls = _Record(monkeypatch, sandbox, DIRECTORY, {"instrument": SHARE}, dict(STATUS, onlyBestPrice=flag))

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client, pytest.raises(ValueError):
        client.PostOrderAsync(request_id=KEY, instrument_id=UID, direction="Buy", lots=3, limit_price=price)

    assert len(calls) == 3 and calls[-1][0] == "MarketDataService/GetTradingStatus"


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("location", ["instrument", "tick", "status"])
def test_ConflictingPreflightCannotAuthorizeAsyncOrder(
    monkeypatch: pytest.MonkeyPatch, sandbox: bool, location: str, scope_conflict: dict[str, object],
) -> None:
    """Reject preflight evidence from a contradictory scope before any async submit."""

    instrument = dict(SHARE)
    status = dict(STATUS)

    if location == "instrument":
        instrument.update(scope_conflict)

    elif location == "tick":
        instrument["minPriceIncrement"] = {**SHARE["minPriceIncrement"], **scope_conflict}

    else:
        status.update(scope_conflict)

    calls = _Record(monkeypatch, sandbox, DIRECTORY, {"instrument": instrument}, status, LIMITS, ASYNC_ACK, _Row(0))

    with broker.TInvest(token="fixture", sandbox=sandbox, accountId=ACCOUNT) as client, pytest.raises(OrderEvidenceError):
        client.PostOrderAsync(request_id=KEY, instrument_id=UID, direction="Buy", lots=3)

    assert [route for route, _ in calls] == [
        "UsersService/GetAccounts", "InstrumentsService/GetInstrumentBy",
        *(["MarketDataService/GetTradingStatus"] if location == "status" else []),
    ], "A scope conflict must stop the preflight at the offending response"
