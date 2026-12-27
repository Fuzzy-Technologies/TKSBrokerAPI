"""Cross-component trade checks. A recording adapter intercepts every provider call."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock

import pytest
from instrument_cache_fixtures import WriteCatalogueCache
from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi.buying_power import BuyingPowerGate, Positions, RateLimited
from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney
from tksbrokerapi.execution import (
    ExecutionBatch,
    FillStatus,
    InstrumentTerms,
    OrderIntent,
    Receipt,
)
from tksbrokerapi.http_transport import HTTPTransport
from tksbrokerapi.transport_errors import (
    ParseRateLimitHeaders,
    ParseSuccessPayload,
    TransportError,
    TransportErrorKind,
)

from test_order_acknowledgements import _FILL, _KEY, Record

_ACCOUNT = "fixture"
_RPC = broker.TKS_SANDBOX_REST_URL + "/tinkoff.public.invest.api.contract.v1."
_SECOND = "00000000-0000-4000-8000-000000000002"
_THIRD = "00000000-0000-4000-8000-000000000003"


def Client(cache):
    """Use a shared local instrument catalog in an isolated sandbox scope."""

    client = broker.TinkoffBrokerServer(token="synthetic", accountId=_ACCOUNT, defaultCache=str(cache), sandbox=True)
    client.ticker = "DEMO"

    return client


def Decode(response):
    """Use transport error classifications and rate metadata without a second retry policy."""

    return ParseSuccessPayload(
        response.content, status_code=response.status_code, operation=response.url.rsplit("/", 1)[-1],
        rate_limit=ParseRateLimitHeaders(response.headers),
    )


@pytest.mark.parametrize("change", [{"lot": 10}, {"nominal": {"units": "125", "nano": 0, "currency": "rub"}}])
def test_PositionTermsChangeDuringBookRetry(monkeypatch, tmp_path, change):
    """A read retry followed by a newer catalog revision must never submit stale terms."""

    instrument = {
        "ticker": "DEMO", "figi": "SYNTHETIC", "type": "Bonds", "lot": 1, "currency": "rub",
        "nominal": {"units": "800", "nano": 0, "currency": "rub"},
        "minPriceIncrement": {"units": "0", "nano": 10_000_000}, "step": 0.01,
    }
    cache = tmp_path / "catalog.json"
    WriteCatalogueCache(cache, {"Bonds": {"DEMO": instrument}})
    trader, updater = Client(cache), Client(cache)
    revised = {**updater.iList, "Bonds": {"DEMO": {**instrument, **change}}}
    updater.Listing = Mock(return_value=revised)
    trader.pause = 1
    sent = Record(monkeypatch, (429, {}, {"Retry-After": "2"}), (200, {"figi": "SYNTHETIC", "asks": [], "bids": []}), (200, _FILL))
    wait = Mock(side_effect=lambda delay: updater.DumpInstruments())
    monkeypatch.setattr(broker, "monotonic", lambda: sum(item.args[0] for item in wait.call_args_list))
    monkeypatch.setattr(broker, "sleep", wait)

    with pytest.raises(RuntimeError, match="Instrument terms changed"):
        trader.Order("Buy", "Limit", 1, "780", request_id=_KEY)

    wait.assert_called_once_with(2)
    assert [method for method, _ in sent] == ["GetOrderBook", "GetOrderBook"]
    assert sent[0] == sent[1]


@pytest.mark.parametrize("status", [307, 308, 429, 503])
def test_DirectTransportRejectsFalseFills(monkeypatch, status):
    """Exercise the injected connector decoder against a plausible error-body fill."""

    sent = Record(monkeypatch, (status, _FILL, {"Location": _RPC + "OrdersService/PostOrder", "Retry-After": "2"}))

    with HTTPTransport(broker.TKS_SANDBOX_REST_URL, decode=Decode) as transport, pytest.raises(TransportError) as failure:
        transport.Post(_RPC + "OrdersService/PostOrder", {"accountId": _ACCOUNT, "orderId": _KEY})

    assert failure.value.status_code == status and failure.value.rate_limit.retry_after == 2
    assert [method for method, _ in sent] == ["PostOrder"]


@pytest.mark.parametrize("latest", [False, True])
def test_SharedBarrierAndUncertainSecondSubmission(monkeypatch, tmp_path, latest):
    """Use exact order pricing, typed position reads, a shared barrier and actual Requests dispatch."""

    instrument = {"ticker": "DEMO", "figi": "SYNTHETIC", "lot": 1, "currency": "rub", "step": 0.00001}
    cache = tmp_path / "catalog.json"
    WriteCatalogueCache(cache, {"Shares": {"DEMO": instrument}})
    trader = Client(cache)
    trader.GetCurrentPrices = Mock(return_value={"closePrice": None, "lastPrice": None})
    timestamp = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)
    terms = InstrumentTerms("SYNTHETIC", 1, Decimal("0.00001"), timestamp + timedelta(minutes=1), True)
    order = OrderIntent(_KEY, "SYNTHETIC", 1, 1, "buy", "limit", Decimal("0.00001"))
    funds = {"currency": "rub", "units": "99", "nano": 999_990_000}
    reserved = {"currency": "rub", "units": "0", "nano": 0}
    stale = {"accountId": _ACCOUNT, "money": [funds], "limitsLoadingInProgress": True}
    reconciled = {**stale, "blocked": [reserved], "limitsLoadingInProgress": False}
    first_fill = {**_FILL, "orderRequestId": _KEY, "stages": [{"tradeId": "first-match", "quantity": "1"}]}
    false_fill = {
        **_FILL, "orderId": "redirected-order", "orderRequestId": _SECOND,
        "stages": [{"tradeId": "redirected-match", "quantity": "1"}],
    }
    sent = Record(
        monkeypatch, (200, first_fill),
        (429, {}, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "2", "Retry-After": "1"}),
        (200, stale), (200, reconciled if latest else stale),
        (307, false_fill, {"Location": _RPC + "OrdersService/PostOrder"}),
    )
    waits = []

    def Read(account, generation, remaining):
        """Check evidence against known opening cash of 100 RUB and one executed unit."""

        try:
            row = transport.Post(_RPC + "OperationsService/GetPositions", {"accountId": account})

        except TransportError as error:
            assert error.kind is TransportErrorKind.RATE_LIMIT

            raise RateLimited(max(error.rate_limit.retry_after, error.rate_limit.reset_after)) from error

        cash = DecodeMoney(row["money"][0]).amount
        blocked = DecodeMoney(row["blocked"][0]).amount if row.get("blocked") else None
        complete = not row["limitsLoadingInProgress"] and cash == Decimal(100) - order.limit and blocked == 0

        return Positions(row["accountId"], generation, cash, blocked, reconciled=complete)

    def Submit(intent):
        """Submit through the legacy order builder and normalize the synthetic acknowledgement."""

        reply = trader.Order("Buy", "Limit", intent.lots, intent.limit, request_id=intent.request_id)

        return Receipt(
            reply["orderRequestId"], intent.instrument_id, True, reply["orderId"], int(reply["lotsExecuted"]),
            account=_ACCOUNT, executions=tuple((stage["tradeId"], int(stage["quantity"])) for stage in reply["stages"]),
        )

    gate = BuyingPowerGate(_ACCOUNT, Read, attempts=3, clock=lambda: sum(waits), wait=waits.append)
    batch = ExecutionBatch(Submit, lambda: timestamp, gate=gate)
    second = replace(order, request_id=_SECOND)

    with HTTPTransport(trader.server, decode=Decode) as transport:
        assert batch.Execute(order, terms).fill is FillStatus.FILLED

        if latest:
            assert batch.Execute(second, terms).fill is FillStatus.UNKNOWN

            with pytest.raises(RuntimeError, match="paused"):
                ExecutionBatch(Submit, lambda: timestamp, gate=gate).Execute(second, terms)

            with pytest.raises(RuntimeError, match="paused"):
                ExecutionBatch(Submit, lambda: timestamp, gate=gate).Execute(replace(second, request_id=_THIRD), terms)

        else:
            with pytest.raises(RuntimeError, match="unresolved"):
                batch.Execute(second, terms)

    assert waits == [2, 0.25] and batch.Paused
    assert [route for route, _ in sent] == ["PostOrder"] + ["GetPositions"] * 3 + ["PostOrder"] * int(latest)
    writes = [body for route, body in sent if route == "PostOrder"]
    assert [body["orderId"] for body in writes] == [_KEY, _SECOND][:1 + int(latest)]
    assert all(body["price"] == {"units": "0", "nano": 10_000} for body in writes)
