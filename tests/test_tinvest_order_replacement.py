"""Verify T-Invest cancel/repost replacement with synthetic REST fixtures only."""

import json
from collections.abc import Mapping
from copy import deepcopy
from enum import StrEnum
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi.connectors.contract import AccountRef, Environment, SessionConfig
from tksbrokerapi.connectors.tinvest.order_replacement import (
    TInvestOrderReplacement,
    UnsupportedTInvestReplacement,
    _OrderTemplate,
    _Receipt,
)
from tksbrokerapi.order_replacement import (
    ReplacementOutcome,
    ReplacementSupport,
    ReplaceRequest,
)

ACCOUNT = "fixture-account"
OLD_ORDER = "exchange-old"
OLD_KEY = "00000000-0000-4000-8000-000000000001"
NEW_KEY = "00000000-0000-4000-8000-000000000002"
TIME = "2026-12-15T12:00:00Z"
DAY = "TIME_IN_FORCE_DAY"


def State(status: str, filled: int, *, order_type: str = "ORDER_TYPE_LIMIT") -> dict[str, object]:
    """Build an exact GetOrderState response for the original five-lot order."""

    return {
        "orderId": OLD_ORDER,
        "orderRequestId": OLD_KEY,
        "executionReportStatus": status,
        "lotsRequested": "5",
        "lotsExecuted": str(filled),
        "instrumentUid": "instrument-uid",
        "figi": "fixture-figi",
        "direction": "ORDER_DIRECTION_BUY",
        "orderType": order_type,
        "initialSecurityPrice": {"units": "123", "nano": 450_000_000, "currency": "rub"},
    }


def Receipt(lots: int, *, status: str = "EXECUTION_REPORT_STATUS_NEW") -> dict[str, object]:
    """Build the identity, quantity and price evidence required from PostOrder."""

    return {
        "orderId": "exchange-new",
        "orderRequestId": NEW_KEY,
        "executionReportStatus": status,
        "lotsRequested": str(lots),
        "lotsExecuted": "0",
        "instrumentUid": "instrument-uid",
        "figi": "fixture-figi",
        "direction": "ORDER_DIRECTION_BUY",
        "orderType": "ORDER_TYPE_LIMIT",
        "initialSecurityPrice": {"units": "123", "nano": 450_000_000, "currency": "rub"},
    }


def Client(*replies: object, sandbox: bool = False) -> tuple[broker.TinkoffBrokerServer, list[tuple[str, dict]]]:
    """Bind the public method to a recording in-memory SendAPIRequest seam."""

    client = object.__new__(broker.TinkoffBrokerServer)
    client.accountId = ACCOUNT
    client.server = broker.TKS_SANDBOX_REST_URL if sandbox else broker.TKS_PRODUCTION_REST_URL
    pending = list(replies)
    calls: list[tuple[str, dict]] = []

    def Send(
        url: str, reqType: str = "GET", methodName: str | None = None,
        _internalBody: dict | None = None, *, strict: bool = False,
    ) -> Mapping[str, object]:
        del methodName
        assert reqType == "POST" and strict and _internalBody is not None
        method = url.rsplit("/", 1)[-1]
        assert method != "ReplaceOrder", "the non-transactional native route must never be called"
        calls.append((method, deepcopy(_internalBody)))
        reply = pending.pop(0)

        if isinstance(reply, Exception):
            raise reply

        assert isinstance(reply, Mapping)

        return reply

    client.SendAPIRequest = Mock(side_effect=Send)

    return client, calls


def test_OriginalTimeInForceIsRequiredBeforeTransport() -> None:
    """The caller must supply persisted DAY evidence rather than rely on a default."""

    client, calls = Client()

    with pytest.raises(TypeError, match="original_time_in_force"):
        client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5)

    assert calls == []


class _ForgedTimeInForce(StrEnum):
    DAY = DAY


class _ForgedAccount(str):
    pass


class _ForgedScalar(str):
    """Keep different wire text while pretending to equal every expected string."""

    def __eq__(self, other: object) -> bool:
        return True

    def __ne__(self, other: object) -> bool:
        return False

    __hash__ = str.__hash__

    def strip(self, chars: str | None = None) -> str:
        del chars
        return self


@pytest.mark.parametrize("account", [None, 123, "", " fixture-account", "fixture-account ", _ForgedAccount(ACCOUNT)])
def test_AccountScopeMustBeCanonicalBeforeTransport(account: object) -> None:
    """Never coerce or trim the account that scopes cancellation and reposting."""

    client, calls = Client()
    client.accountId = account

    with pytest.raises(ValueError, match="canonical account ID"):
        client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert calls == []

    post = Mock()

    with pytest.raises(ValueError, match="account ID"):
        TInvestOrderReplacement(account, post, sandbox=False)  # type: ignore[arg-type]

    post.assert_not_called()


def test_ForgedOriginalOrderIdFailsBeforeTransport() -> None:
    """Do not serialize a string subclass whose equality hides another exchange order."""

    post = Mock()
    adapter = TInvestOrderReplacement(ACCOUNT, post, sandbox=False)
    request = ReplaceRequest(_ForgedScalar("different-order"), OLD_KEY, NEW_KEY, 5)

    with pytest.raises(ValueError, match="original order ID"):
        adapter.Replace(request)

    post.assert_not_called()


@pytest.mark.parametrize("target_lots", [True, 0, -1, 2**63])
def test_ForgedTargetLotsFailBeforeTransport(target_lots: int) -> None:
    """Revalidate a retained request quantity before any cancellation or repost read."""

    post = Mock()
    adapter = TInvestOrderReplacement(ACCOUNT, post, sandbox=False)
    request = ReplaceRequest(OLD_ORDER, OLD_KEY, NEW_KEY, 5)
    object.__setattr__(request, "target_lots", target_lots)

    with pytest.raises(ValueError, match="positive signed 64-bit lots"):
        adapter.Replace(request)

    post.assert_not_called()


@pytest.mark.parametrize("field", [
    "orderId", "orderRequestId", "lotsRequested", "lotsExecuted", "instrumentUid", "direction",
])
def test_ForgedPreflightScalarsCannotReachCancellation(field: str) -> None:
    """Reject non-JSON scalar subclasses before cancelling the original order."""

    preflight = State("EXECUTION_REPORT_STATUS_NEW", 0)
    values = {
        "orderId": "different-order", "orderRequestId": "different-request",
        "lotsRequested": "5", "lotsExecuted": "0",
        "instrumentUid": "different-instrument", "direction": "ORDER_DIRECTION_BUY",
    }
    preflight[field] = _ForgedScalar(values[field])
    client, calls = Client(preflight)

    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.UNRESOLVED
    assert [name for name, _ in calls] == ["GetOrderState"]


def test_ForgedPreflightOrderTypeIsNotAPlainLimitOrder() -> None:
    """A string subclass cannot select the supported order-type contract."""

    preflight = State("EXECUTION_REPORT_STATUS_NEW", 0)
    preflight["orderType"] = _ForgedScalar("ORDER_TYPE_LIMIT")
    client, calls = Client(preflight)

    with pytest.raises(UnsupportedTInvestReplacement, match="limit orders"):
        client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert [name for name, _ in calls] == ["GetOrderState"]


@pytest.mark.parametrize("field", [
    "orderId", "orderRequestId", "lotsRequested", "lotsExecuted", "instrumentUid", "direction", "orderType",
])
def test_ForgedTerminalScalarsCannotReachSubmission(field: str) -> None:
    """A forged terminal equality never authorizes the replacement write."""

    terminal = State("EXECUTION_REPORT_STATUS_CANCELLED", 0)
    values = {
        "orderId": "different-order", "orderRequestId": "different-request",
        "lotsRequested": "5", "lotsExecuted": "0", "instrumentUid": "different-instrument",
        "direction": "ORDER_DIRECTION_BUY", "orderType": "ORDER_TYPE_LIMIT",
    }
    terminal[field] = _ForgedScalar(values[field])
    client, calls = Client(State("EXECUTION_REPORT_STATUS_NEW", 0), {"time": TIME}, terminal)

    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.UNRESOLVED
    assert [name for name, _ in calls] == ["GetOrderState", "CancelOrder", "GetOrderState"]


@pytest.mark.parametrize("field", [
    "lotsRequested", "lotsExecuted", "instrumentUid", "figi", "direction", "orderType",
])
def test_ForgedReceiptScalarsStayUnresolvedWithoutWriteRetry(field: str) -> None:
    """After one uncertain submit, reject forged evidence and never repeat the write."""

    receipt = Receipt(5)
    values = {
        "lotsRequested": "5", "lotsExecuted": "0", "instrumentUid": "different-instrument",
        "figi": "fixture-figi", "direction": "ORDER_DIRECTION_BUY", "orderType": "ORDER_TYPE_LIMIT",
    }
    receipt[field] = _ForgedScalar(values[field])
    client, calls = Client(
        State("EXECUTION_REPORT_STATUS_NEW", 0),
        {"time": TIME},
        State("EXECUTION_REPORT_STATUS_CANCELLED", 0),
        receipt,
    )

    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.UNRESOLVED and result.replacement is None
    assert [name for name, _ in calls].count("PostOrder") == 1


@pytest.mark.parametrize(
    "time_in_force",
    [None, "", "TIME_IN_FORCE_UNSPECIFIED", "TIME_IN_FORCE_FILL_OR_KILL", _ForgedTimeInForce.DAY],
)
def test_UnsupportedOriginalTimeInForceFailsBeforeTransport(time_in_force: object) -> None:
    """Unknown and immediate-or-cancel orders are outside the DAY fallback contract."""

    client, calls = Client()

    with pytest.raises(UnsupportedTInvestReplacement, match="DAY limit orders"):
        client.ReplaceOrder(
            OLD_ORDER, OLD_KEY, NEW_KEY, 5,
            original_time_in_force=time_in_force,
        )

    assert calls == []


@pytest.mark.parametrize(("pre_filled", "terminal_filled", "expected"), [
    (0, 0, ReplacementOutcome.ACCEPTED),
    (2, 3, ReplacementOutcome.PARTIAL),
])
def test_ActiveAndLatePartialFillPostOnlyTerminalRemainder(
    pre_filled: int, terminal_filled: int, expected: ReplacementOutcome,
) -> None:
    """A fill racing cancellation reduces the repost instead of exceeding the target."""

    pre_status = "EXECUTION_REPORT_STATUS_NEW" if pre_filled == 0 else "EXECUTION_REPORT_STATUS_PARTIALLYFILL"
    client, calls = Client(
        State(pre_status, pre_filled),
        {"time": TIME},
        State("EXECUTION_REPORT_STATUS_CANCELLED", terminal_filled),
        Receipt(5 - terminal_filled),
    )

    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.support is ReplacementSupport.CANCEL_REPOST and result.outcome is expected
    assert (result.filled_lots, result.replacement_lots) == (terminal_filled, 5 - terminal_filled)
    assert [method for method, _ in calls] == ["GetOrderState", "CancelOrder", "GetOrderState", "PostOrder"]
    assert calls[0][1] == calls[2][1] == {
        "accountId": ACCOUNT,
        "orderId": OLD_ORDER,
        "orderIdType": "ORDER_ID_TYPE_EXCHANGE",
        "priceType": "PRICE_TYPE_CURRENCY",
    }
    assert calls[1][1] == {
        "accountId": ACCOUNT,
        "orderId": OLD_ORDER,
        "orderIdType": "ORDER_ID_TYPE_EXCHANGE",
    }
    assert calls[3][1] == {
        "accountId": ACCOUNT,
        "instrumentId": "instrument-uid",
        "orderId": NEW_KEY,
        "quantity": str(5 - terminal_filled),
        "price": {"units": "123", "nano": 450_000_000},
        "direction": "ORDER_DIRECTION_BUY",
        "orderType": "ORDER_TYPE_LIMIT",
        "priceType": "PRICE_TYPE_CURRENCY",
        "timeInForce": "TIME_IN_FORCE_DAY",
    }
    assert result.request.original_request_id == OLD_KEY
    assert result.replacement is not None and result.replacement.request_id == NEW_KEY


def test_ChangedOriginalQuantityBlocksRepost() -> None:
    """The same IDs and price cannot authorize a repost when terminal quantity contradicts preflight."""

    terminal = {**State("EXECUTION_REPORT_STATUS_CANCELLED", 3), "lotsRequested": "4"}
    client, calls = Client(
        State("EXECUTION_REPORT_STATUS_PARTIALLYFILL", 2),
        {"time": TIME},
        terminal,
    )

    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.UNRESOLVED and result.replacement_lots == 0
    assert [method for method, _ in calls] == ["GetOrderState", "CancelOrder", "GetOrderState"]


@pytest.mark.parametrize("terminal", [
    State("EXECUTION_REPORT_STATUS_CANCELLED", 2),
    State("EXECUTION_REPORT_STATUS_REJECTED", 0),
])
def test_TerminalFillsCannotDecreaseAfterPreflight(terminal: dict[str, object]) -> None:
    """Never repost lots that an earlier exact state had already confirmed as filled."""

    client, calls = Client(
        State("EXECUTION_REPORT_STATUS_PARTIALLYFILL", 3),
        {"time": TIME},
        terminal,
    )

    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.UNRESOLVED
    assert (result.filled_lots, result.replacement_lots, result.replacement) == (0, 0, None)
    assert [method for method, _ in calls] == ["GetOrderState", "CancelOrder", "GetOrderState"]


def test_BooleanPriceNanoCannotEqualIntegerEvidence() -> None:
    """Reject JSON booleans before Python can equate true with one nano."""

    preflight = State("EXECUTION_REPORT_STATUS_NEW", 0)
    preflight["initialSecurityPrice"] = {"units": "123", "nano": 1, "currency": "rub"}
    terminal = State("EXECUTION_REPORT_STATUS_CANCELLED", 0)
    terminal["initialSecurityPrice"] = {"units": "123", "nano": 1, "currency": "rub"}
    receipt = Receipt(5)
    receipt["initialSecurityPrice"] = {"units": "123", "nano": True, "currency": "rub"}
    client, calls = Client(preflight, {"time": TIME}, terminal, receipt)

    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.UNRESOLVED and result.replacement is None
    assert [method for method, _ in calls].count("PostOrder") == 1


def test_PriceUnitsMustFitSignedInt64InStateAndAcknowledgement() -> None:
    """Do not send or trust a quotation that protobuf cannot represent."""

    overflow = "9999999999999999999"
    state = State("EXECUTION_REPORT_STATUS_NEW", 0)
    state["initialSecurityPrice"] = {"units": overflow, "nano": 0, "currency": "rub"}
    client, calls = Client(state)

    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.UNRESOLVED
    assert [method for method, _ in calls] == ["GetOrderState"]

    request = ReplaceRequest(OLD_ORDER, OLD_KEY, NEW_KEY, 5)
    template = _OrderTemplate("instrument-uid", "ORDER_DIRECTION_BUY", overflow, 0, "rub", 5)
    config = SessionConfig(AccountRef("t-invest", Environment.LIVE, ACCOUNT), broker.TKS_PRODUCTION_REST_URL)
    receipt = Receipt(5)
    receipt["initialSecurityPrice"] = {"units": overflow, "nano": 0, "currency": "rub"}

    with pytest.raises(ValueError, match="signed 64-bit"):
        _Receipt(config, receipt, request, template, 5)


@pytest.mark.parametrize("account", ["foreign", _ForgedAccount(ACCOUNT)])
def test_OrderStateAccountIsOptionalButMustMatchWhenPresent(account: str) -> None:
    """The response schema omits accountId; reject only a conflicting future extension."""

    client, calls = Client({**State("EXECUTION_REPORT_STATUS_NEW", 0), "accountId": account})

    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.UNRESOLVED
    assert [method for method, _ in calls] == ["GetOrderState"]


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("override", [
    {"orderId": OLD_ORDER}, {"orderId": " " + OLD_ORDER}, {"orderId": OLD_ORDER + " "},
    {"accountId": "other"}, {"accountId": None}, {"accountId": ""}, {"accountId": 123},
    {"accountId": _ForgedAccount(ACCOUNT)}, {"brokerAccountId": "other"},
    {"accountId": ACCOUNT, "brokerAccountId": "other"}, {"figi": "another-instrument"},
    {"currency": "usd"},
    {"orderId": _ForgedAccount("exchange-new")}, {"orderRequestId": _ForgedAccount(NEW_KEY)},
    {"initialSecurityPrice": {"units": "123", "nano": 450_000_000, "currency": "rub", "accountId": "other"}},
])
def test_ContradictoryReplacementCannotBeConfirmed(override: dict[str, object], sandbox: bool) -> None:
    """Replay the independent #462 receipt controls without repeating an uncertain mutation."""

    client, calls = Client(
        State("EXECUTION_REPORT_STATUS_PARTIALLYFILL", 2),
        {"time": TIME},
        State("EXECUTION_REPORT_STATUS_CANCELLED", 3),
        Receipt(2) | override,
        sandbox=sandbox,
    )
    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)
    post = "PostSandboxOrder" if sandbox else "PostOrder"

    assert result.outcome is ReplacementOutcome.UNRESOLVED
    assert (result.filled_lots, result.replacement_lots, result.replacement) == (3, 2, None)
    assert result.request.replacement_request_id == NEW_KEY
    assert len(calls) == 4 and [name for name, _ in calls].count(post) == 1
    assert calls[-1][1]["orderId"] == NEW_KEY


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize(("stage", "change"), [
    pytest.param("preflight", {"provider": "foreign"}, id="foreign-preflight-provider"),
    pytest.param("preflight", {"environment": "foreign"}, id="foreign-preflight-environment"),
    pytest.param("preflight", {"isPartial": True}, id="incomplete-preflight"),
    pytest.param("preflight", {"timeInForce": "TIME_IN_FORCE_FILL_OR_KILL"}, id="non-day-order"),
    pytest.param("preflight", {"initialOrderPrice": {"units": "615", "nano": 0, "currency": "usd"}},
                 id="foreign-initial-currency"),
    pytest.param("preflight", {"stages": [{"tradeId": "1", "quantity": "1", "accountId": "other"}]},
                 id="foreign-execution-account"),
    pytest.param("preflight", {"stages": [{"tradeId": "1", "quantity": "1", "orderId": "other"}]},
                 id="foreign-execution-order"),
    pytest.param("terminal", {"stages": [{"tradeId": "1", "quantity": "1", "price": {
        "units": "123", "nano": 0, "currency": "rub", "brokerAccountId": "other",
    }}]}, id="foreign-stage-price-account"),
    pytest.param("terminal", {"totalOrderAmount": {"units": "246", "nano": 0, "currency": "usd"}},
                 id="foreign-terminal-total"),
    pytest.param("terminal", {"isConsistent": False}, id="inconsistent-terminal-state"),
    pytest.param("terminal", {"stages": [{"tradeId": "1", "quantity": "1", "isPartial": True}]},
                 id="incomplete-execution"),
    pytest.param("terminal", {"executedOrderPrice": {"units": "246", "nano": 0, "currency": "usd"}},
                 id="foreign-execution-currency"),
    pytest.param("terminal", {"priceType": "PRICE_TYPE_POINT"}, id="terminal-point-quote"),
    pytest.param("receipt", {"provider": "foreign"}, id="foreign-receipt-provider"),
    pytest.param("receipt", {"isPartial": True}, id="incomplete-receipt"),
    pytest.param("receipt", {"stages": [{"tradeId": "1", "quantity": "1"}]}, id="unfilled-with-trade"),
    pytest.param("receipt", {"timeInForce": "TIME_IN_FORCE_FILL_AND_KILL"}, id="non-day-repost"),
    pytest.param("receipt", {"stopOrderId": "other"}, id="stop-order-receipt"),
    pytest.param("receipt", {"totalOrderAmount": {"units": "123", "nano": 0, "currency": "rub", "accountId": "other"}},
                 id="foreign-total-account"),
])
def test_ContradictoryReplacementEnvelopeFailsClosed(stage: str, change: dict[str, object], sandbox: bool) -> None:
    """Stop at the first untrusted response and retain fills only from confirmed terminal state."""

    replies = [State("EXECUTION_REPORT_STATUS_PARTIALLYFILL", 1), {"time": TIME},
               State("EXECUTION_REPORT_STATUS_CANCELLED", 2), Receipt(3)]
    index = ("preflight", "cancel", "terminal", "receipt").index(stage)
    replies[index].update(change)

    if "environment" in change:
        replies[index]["environment"] = "live" if sandbox else "sandbox"

    client, calls = Client(*replies, sandbox=sandbox)
    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)
    routes = (
        ["GetSandboxOrderState", "CancelSandboxOrder", "GetSandboxOrderState", "PostSandboxOrder"] if sandbox
        else ["GetOrderState", "CancelOrder", "GetOrderState", "PostOrder"]
    )

    assert [route for route, _ in calls] == routes[:index + 1], "Dispatch must stop at the contradictory response"
    assert result.outcome is ReplacementOutcome.UNRESOLVED and result.replacement is None, "Do not trust the replacement"
    assert (result.filled_lots, result.replacement_lots) == ((2, 3) if stage == "receipt" else (0, 0)), (
        "Only a confirmed terminal state may establish fills and their remainder"
    )
    assert (result.request.original_request_id, result.request.replacement_request_id) == (OLD_KEY, NEW_KEY), (
        "The caller needs both request keys for reconciliation"
    )


def test_ExecutionAmountsPreservePerSecurityReplacementPrice() -> None:
    """Keep the currency limit while valid execution amounts and order totals differ."""

    preflight = State("EXECUTION_REPORT_STATUS_PARTIALLYFILL", 1)
    preflight["executedOrderPrice"] = {"units": "120", "nano": 0, "currency": "rub"}
    terminal = State("EXECUTION_REPORT_STATUS_CANCELLED", 2)
    terminal["executedOrderPrice"] = {"units": "241", "nano": 0, "currency": "RUB"}
    terminal["totalOrderAmount"] = {"units": "244", "nano": 0, "currency": "rub"}
    receipt = Receipt(3, status="EXECUTION_REPORT_STATUS_PARTIALLYFILL")
    receipt.update(lotsExecuted="1", executedOrderPrice={"units": "121", "nano": 0, "currency": "rub"})
    client, calls = Client(preflight, {"time": TIME}, terminal, receipt)
    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.PARTIAL and result.replacement is not None, "Accept the matching reply"
    assert (result.filled_lots, result.replacement_lots) == (2, 3), "Only the terminal lot count determines the remainder"
    assert calls[-1][0] == "PostOrder" and len(calls) == 4, "Send only one cancellation and one replacement"
    assert calls[-1][1]["price"] == {"units": "123", "nano": 450_000_000}, "Repost the per-security limit"
    assert calls[-1][1]["priceType"] == "PRICE_TYPE_CURRENCY", "Keep the original limit in settlement currency"


@pytest.mark.parametrize(("identity", "step", "currency", "allowed"), [
    ({"instrumentType": "share"}, 0, "usd", False),
    ({"instrumentKind": "INSTRUMENT_TYPE_SHARE"}, 2, "usd", False),
    ({"instrumentType": "share"}, 3, "usd", False),
    ({"instrumentKind": "INSTRUMENT_TYPE_SHARE", "instrumentType": "bond"}, 0, "rub", False),
    ({"instrumentType": "share"}, 2, "RUB", True),
    ({"instrumentType": "bond"}, 2, "usd", True),
    ({}, 2, "usd", True),
])
def test_StageCurrencyRequiresInstrumentEvidence(identity, step, currency, allowed) -> None:
    """Pin explicit share evidence through reposting without treating a bond point quote as cash."""

    replies = [State("EXECUTION_REPORT_STATUS_PARTIALLYFILL", 1) | identity, {"time": TIME},
               State("EXECUTION_REPORT_STATUS_CANCELLED", 2), Receipt(3, status="EXECUTION_REPORT_STATUS_PARTIALLYFILL")]
    replies[3]["lotsExecuted"] = "1"
    replies[step]["stages"] = [{
        "tradeId": "trade-1", "quantity": "1", "price": {"units": "100", "nano": 0, "currency": currency},
    }]
    client, calls = Client(*replies)
    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)
    expected = ReplacementOutcome.PARTIAL if allowed else ReplacementOutcome.UNRESOLVED
    assert result.outcome is expected, "Execution currency must be checked against established share terms"
    assert len(calls) == (4 if allowed else step + 1), "Only confirmed responses can authorize another mutation"


@pytest.mark.parametrize("scope", [{}, {"accountId": ACCOUNT}, {"brokerAccountId": ACCOUNT}])
def test_OptionalAccountEchoOnNewOrder(scope: dict[str, str]) -> None:
    """Use a protobuf-checked response. Only the defensive controls add account fields."""

    path = Path(__file__).with_name("fixtures") / "orders_PostOrder.json"
    contract = json.loads(path.read_text(encoding="utf-8"))
    client, calls = Client(
        State("EXECUTION_REPORT_STATUS_PARTIALLYFILL", 2),
        {"time": TIME},
        State("EXECUTION_REPORT_STATUS_CANCELLED", 3) | {"stages": [
            {"tradeId": "first", "quantity": "2"}, {"tradeId": "second", "quantity": "1"},
        ]},
        contract["PostOrderResponse"] | scope,
    )
    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.PARTIAL
    assert result.replacement is not None and result.replacement.order_id == "exchange-new"
    assert len(calls) == 4 and calls[-1] == ("PostOrder", contract["PostOrderRequest"])


@pytest.mark.parametrize("change", [
    {"figi": "another-instrument"}, {"currency": "usd"}, {"brokerAccountId": "other"},
    {"stages": [{"tradeId": "1", "quantity": "4"}]},
    {"stages": [{"tradeId": "1", "quantity": "2"}, {"tradeId": "2", "quantity": "2"}]},
    {"stages": [{"tradeId": "1", "quantity": "1"}, {"tradeId": "1", "quantity": "1"}]},
])
def test_ContradictoryTerminalStateBlocksNewOrder(change: dict[str, object]) -> None:
    """Any conflict in known aliases, price currency or cumulative stages blocks reposting."""

    client, calls = Client(
        State("EXECUTION_REPORT_STATUS_PARTIALLYFILL", 2),
        {"time": TIME},
        State("EXECUTION_REPORT_STATUS_CANCELLED", 3) | change,
        Receipt(2),
    )
    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.UNRESOLVED and result.replacement is None
    assert [name for name, _ in calls] == ["GetOrderState", "CancelOrder", "GetOrderState"]


@pytest.mark.parametrize("old,new", [(OLD_KEY, "invalid"), ("invalid", NEW_KEY)])
def test_DirectAdapterRequiresPersistableKeys(old: str, new: str) -> None:
    """Invalid replacement keys must not reach preflight or cancellation."""

    post = Mock()
    adapter = TInvestOrderReplacement(ACCOUNT, post, sandbox=True)

    with pytest.raises(ValueError, match="UUID"):
        adapter.Replace(ReplaceRequest(OLD_ORDER, old, new, 5))

    post.assert_not_called()


@pytest.mark.parametrize("reply", [
    OSError("reply lost"), {"time": TIME, "provider": "foreign"}, {"time": TIME, "orderId": "other"},
    {"time": TIME, "stopOrderId": OLD_ORDER},
])
def test_UntrustedCancellationReplyCanBeResolvedByExactTerminalState(reply: object) -> None:
    """Do not repeat cancellation; an exact cancelled state is sufficient to continue."""

    client, calls = Client(
        State("EXECUTION_REPORT_STATUS_PARTIALLYFILL", 2),
        reply,
        State("EXECUTION_REPORT_STATUS_CANCELLED", 3),
        Receipt(2),
    )

    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.PARTIAL
    assert result.cancellation is not None and result.cancellation.outcome.value == "unknown"
    assert [method for method, _ in calls] == ["GetOrderState", "CancelOrder", "GetOrderState", "PostOrder"]
    assert not client.Paused, "An exact terminal state and confirmed repost resolved the missing reply"


def test_TradingPauseAlsoBlocksReplacement() -> None:
    """A paused client must not replace an order as a way to bypass the account barrier."""

    client, calls = Client()
    client._PauseTrade()

    with pytest.raises(broker.UnresolvedOrder, match="Trading paused"):
        client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert not calls, "A paused client started a replacement"


@pytest.mark.parametrize("step", [1, 3], ids=["cancel", "repost"])
def test_InterruptedReplacementWritePausesBeforePropagating(step: int) -> None:
    """An interruption after a mutation starts must not silently release the next order."""

    client, _ = Client()
    replies = [State("EXECUTION_REPORT_STATUS_NEW", 0), {"time": TIME}, State("EXECUTION_REPORT_STATUS_CANCELLED", 2)]
    client.SendAPIRequest = Mock(side_effect=[*replies[:step], KeyboardInterrupt()])

    with pytest.raises(KeyboardInterrupt):
        client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert client.Paused and client.SendAPIRequest.call_count == step + 1, "Interrupted replacement did not halt"


@pytest.mark.parametrize("step", [0, 1, 2, 3], ids=["preflight", "cancel", "terminal", "repost"])
@pytest.mark.parametrize("status", [206, 200], ids=["partial-status", "content-range"])
def test_IncompleteSandboxResponseCannotConfirmReplacement(
    step: int, status: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even a valid JSON document cannot confirm a partial HTTP response at the SDK boundary."""

    monkeypatch.chdir(tmp_path)
    cache = tmp_path / "catalog.json"
    cache.write_text(json.dumps({"Shares": {"DEMO": {"ticker": "DEMO", "lot": 1}}}), encoding="utf-8")
    client = broker.TinkoffBrokerServer(token="synthetic", accountId=ACCOUNT, defaultCache=str(cache), sandbox=True)
    replies = [State("EXECUTION_REPORT_STATUS_NEW", 0), {"time": TIME},
               State("EXECUTION_REPORT_STATUS_CANCELLED", 2), Receipt(3)]
    calls = []

    def Send(adapter, request, **kwargs):
        """Inject one partial response beneath the real request retry and decoding logic."""

        index = len(calls)
        calls.append(request.url.rsplit("/", 1)[-1])
        response = requests.Response()
        response.status_code = status if index == step else 200
        response.url, response.request = request.url, request
        response._content = json.dumps(replies[index]).encode()
        response._content_consumed = True

        if index == step and status == 200:
            response.headers["Content-Range"] = "bytes 0-50/100"

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Send)
    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)
    routes = ["GetSandboxOrderState", "CancelSandboxOrder", "GetSandboxOrderState", "PostSandboxOrder"]

    if step == 1:
        assert result.cancellation is not None and result.cancellation.outcome.value == "unknown"
        assert result.outcome is ReplacementOutcome.PARTIAL and calls == routes, "Terminal evidence resolved cancellation"

    else:
        assert result.outcome is ReplacementOutcome.UNRESOLVED and result.replacement is None
        assert calls == routes[:step + 1], "A partial HTTP reply authorized a later mutation"
        assert client.Paused == (step > 0), "Only a mutation leaves the client paused"


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("lost", ["terminal", "repost"])
def test_LostReplyBlocksFurtherMutationsButAllowsReconciliation(sandbox: bool, lost: str) -> None:
    """Retain the uncertain key for read-only recovery and reject another write on this client."""

    terminal = State("EXECUTION_REPORT_STATUS_CANCELLED", 3)
    key = OLD_KEY if lost == "terminal" else NEW_KEY
    replies = [State("EXECUTION_REPORT_STATUS_NEW", 0), {"time": TIME}]

    if lost == "repost":
        replies.append(terminal)

    recovery = terminal if lost == "terminal" else Receipt(2)
    client, calls = Client(*replies, TimeoutError("lost reply"), sandbox=sandbox)
    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.UNRESOLVED and client.Paused, "Uncertain mutation did not pause trading"
    assert (result.filled_lots, result.replacement_lots) == ((0, 0) if lost == "terminal" else (3, 2))
    assert len(calls) == len(replies) + 1, "Uncertain write or state check was repeated"

    with pytest.raises(broker.UnresolvedOrder, match="Trading paused"):
        client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    with pytest.raises(broker.UnresolvedOrder, match="Trading paused"):
        client.Buy(lots=1)

    assert len(calls) == len(replies) + 1, "A second command reached the transport"
    lookup = Mock(return_value=recovery)
    client.SendAPIRequest = lookup
    assert client.ReconcileOrder(key) == recovery and client.Paused, "A lookup cannot silently clear the pause"
    lookup.assert_called_once_with(
        client.server + "/tinkoff.public.invest.api.contract.v1.OrdersService/GetOrderState", reqType="POST",
        _internalBody={"orderIdType": "ORDER_ID_TYPE_REQUEST", "orderId": key, "accountId": ACCOUNT},
    )


@pytest.mark.parametrize("terminal", [
    State("EXECUTION_REPORT_STATUS_UNSPECIFIED", 3),
    {**State("EXECUTION_REPORT_STATUS_CANCELLED", 3), "orderRequestId": "foreign"},
    {**State("EXECUTION_REPORT_STATUS_CANCELLED", 3), "lotsExecuted": "03"},
])
def test_UnknownOrMismatchedTerminalStateBlocksRepost(terminal: dict[str, object]) -> None:
    """Cancellation acknowledgement cannot substitute for exact terminal evidence."""

    client, calls = Client(
        State("EXECUTION_REPORT_STATUS_PARTIALLYFILL", 2),
        {"time": TIME},
        terminal,
    )

    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.UNRESOLVED and result.replacement_lots == 0
    assert [method for method, _ in calls] == ["GetOrderState", "CancelOrder", "GetOrderState"]


@pytest.mark.parametrize("reply", [
    OSError("submission reply lost"),
    {**Receipt(2), "instrumentUid": "foreign"},
    {**Receipt(2), "executionReportStatus": "EXECUTION_REPORT_STATUS_UNSPECIFIED"},
])
def test_UnknownRepostIsUnresolvedAndNeverRetried(reply: object) -> None:
    """Retain the intended remainder without converting uncertainty to rejection."""

    client, calls = Client(
        State("EXECUTION_REPORT_STATUS_PARTIALLYFILL", 2),
        {"time": TIME},
        State("EXECUTION_REPORT_STATUS_CANCELLED", 3),
        reply,
    )

    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.UNRESOLVED
    assert (result.filled_lots, result.replacement_lots, result.replacement) == (3, 2, None)
    assert [method for method, _ in calls].count("PostOrder") == 1


@pytest.mark.parametrize("reply", [
    {key: value for key, value in Receipt(2).items() if key != "orderRequestId"},
    {**Receipt(2), "orderRequestId": "foreign"},
    {key: value for key, value in Receipt(2).items() if key != "initialSecurityPrice"},
    {**Receipt(2), "initialSecurityPrice": {"units": "999", "nano": 450_000_000, "currency": "rub"}},
    {**Receipt(2), "initialSecurityPrice": {"units": "123", "nano": 450_000_001, "currency": "rub"}},
    {**Receipt(2), "initialSecurityPrice": {"units": "123", "nano": 450_000_000}},
    {**Receipt(2), "initialSecurityPrice": {"units": "123", "nano": 450_000_000, "currency": "usd"}},
])
def test_MissingOrMismatchedPostEvidenceIsUnresolved(reply: dict[str, object]) -> None:
    """Never accept another request key or an order posted at another price."""

    client, calls = Client(
        State("EXECUTION_REPORT_STATUS_PARTIALLYFILL", 2),
        {"time": TIME},
        State("EXECUTION_REPORT_STATUS_CANCELLED", 3),
        reply,
    )

    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.UNRESOLVED
    assert (result.filled_lots, result.replacement_lots, result.replacement) == (3, 2, None)
    assert [method for method, _ in calls].count("PostOrder") == 1


@pytest.mark.parametrize(("change", "expected_reads"), [
    ({"initialSecurityPrice": {"units": "0", "nano": 0}}, 1),
    ({"initialSecurityPrice": {"units": "123", "nano": 450_000_000}}, 1),
    ({"initialSecurityPrice": {"units": "123", "nano": 450_000_000, "currency": ""}}, 1),
    ({"instrumentUid": ""}, 1),
    ({"instrumentUid": " instrument-uid"}, 1),
    ({"instrumentUid": 7}, 1),
])
def test_UnsupportedOrderIsNotCancelledOrReposted(change: dict[str, object], expected_reads: int) -> None:
    """Reject definitions that the fallback cannot reproduce before any mutation."""

    state = {**State("EXECUTION_REPORT_STATUS_NEW", 0), **change}
    client, calls = Client(state, state)

    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.UNRESOLVED
    assert [method for method, _ in calls] == ["GetOrderState"] * expected_reads
    assert all(method not in {"CancelOrder", "PostOrder", "ReplaceOrder"} for method, _ in calls)


def test_UnsupportedOrderTypeIsExplicitBeforeMutation() -> None:
    """Surface a known unsupported definition instead of labelling it transport uncertainty."""

    state = State("EXECUTION_REPORT_STATUS_NEW", 0, order_type="ORDER_TYPE_MARKET")
    client, calls = Client(state)

    with pytest.raises(UnsupportedTInvestReplacement, match="Only T-Invest limit orders"):
        client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert [method for method, _ in calls] == ["GetOrderState"]


def test_FillDuringCancellationCompletesWithoutSecondOrder() -> None:
    """A target satisfied before terminal reconciliation needs no replacement."""

    client, calls = Client(
        State("EXECUTION_REPORT_STATUS_PARTIALLYFILL", 2),
        {"time": TIME},
        State("EXECUTION_REPORT_STATUS_FILL", 5),
    )

    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.COMPLETED
    assert (result.filled_lots, result.replacement_lots) == (5, 0)
    assert [method for method, _ in calls] == ["GetOrderState", "CancelOrder", "GetOrderState"]


def test_SandboxUsesOnlySandboxOrderRPCs() -> None:
    """Keep the selected environment bound across all fallback stages."""

    client, calls = Client(
        State("EXECUTION_REPORT_STATUS_NEW", 0),
        {"time": TIME},
        State("EXECUTION_REPORT_STATUS_CANCELLED", 0),
        Receipt(5),
        sandbox=True,
    )

    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.ACCEPTED
    assert [method for method, _ in calls] == [
        "GetSandboxOrderState", "CancelSandboxOrder", "GetSandboxOrderState", "PostSandboxOrder",
    ]


@pytest.mark.parametrize("bad_key", ["", "not-a-uuid", "00000000-0000-4000-8000-00000000000A"])
def test_InvalidIdempotencyKeyFailsBeforeTransport(bad_key: str) -> None:
    """Never normalize or invent either persisted request identity."""

    client, calls = Client()

    with pytest.raises(ValueError, match="canonical order request UUID"):
        client.ReplaceOrder(OLD_ORDER, OLD_KEY, bad_key, 5, original_time_in_force=DAY)

    assert calls == []


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("field", ["server", "accountId"])
@pytest.mark.parametrize("after", [1, 2, 3])
def test_ChangedScopeStopsReplacement(sandbox: bool, field: str, after: int) -> None:
    """Changing the selected endpoint or account never retargets a remaining RPC."""

    client, calls = Client(
        State("EXECUTION_REPORT_STATUS_NEW", 0),
        {"time": TIME},
        State("EXECUTION_REPORT_STATUS_CANCELLED", 0),
        Receipt(5),
        sandbox=sandbox,
    )
    original = Mock(wraps=client.SendAPIRequest)

    def ChangeScope(url: str, **kwargs: object) -> object:
        """Switch scope after preflight, cancellation or terminal reconciliation."""

        reply = original(url, **kwargs)

        if len(calls) == after:
            if field == "server":
                client.server = broker.TKS_PRODUCTION_REST_URL if sandbox else broker.TKS_SANDBOX_REST_URL
            else:
                client.accountId = "other"

        return reply

    client.SendAPIRequest = Mock(side_effect=ChangeScope)
    result = client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert result.outcome is ReplacementOutcome.UNRESOLVED
    assert len(calls) == after


def test_UnsupportedReplacementEndpointFailsBeforeTransport() -> None:
    """Only explicitly configured T-Invest servers can start replacement."""

    client, calls = Client()
    client.server = "fixture://unknown"

    with pytest.raises(ValueError, match="endpoint"):
        client.ReplaceOrder(OLD_ORDER, OLD_KEY, NEW_KEY, 5, original_time_in_force=DAY)

    assert calls == []
