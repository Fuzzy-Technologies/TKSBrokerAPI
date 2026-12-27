"""Inspect final order requests at the Requests adapter without any network I/O."""

import json
import sys
from decimal import Decimal
from itertools import combinations, product
from pathlib import Path
from random import Random
from urllib.parse import urlsplit

import pytest
import requests

from instrument_cache_fixtures import PublishCatalogueFixture, WriteCatalogueCache
from order_contract_fixtures import OrderExample
from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi.domain.rounding import CurrencyRule


@pytest.fixture
def recorded_orders(monkeypatch, tmp_path):
    """Provide one sandbox instrument, a CLI runner and a recording HTTP adapter."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", "synthetic-token")
    monkeypatch.setenv("TKS_ACCOUNT_ID", "synthetic-account")
    instrument = {
        "ticker": "DEMO",
        "figi": "TEST-FIGI",
        "lot": 1,
        "currency": "rub",
        "minPriceIncrement": {"units": "0", "nano": 10_000},
        "step": 0.01,  # Deliberately stale. The native increment must take precedence.
    }
    catalog = {category: {} for category in broker.TKS_INSTRUMENTS}
    catalog["Shares"]["DEMO"] = instrument
    WriteCatalogueCache(Path("dump.sandbox.json"), catalog)
    monkeypatch.setattr(broker.TinkoffBrokerServer, "SearchByTicker", lambda *args, **kwargs: instrument)
    monkeypatch.setattr(broker.TinkoffBrokerServer, "SearchByFIGI", lambda *args, **kwargs: instrument)
    submitted = []

    def Record(adapter, request, **kwargs):
        """Collect the serialized payload and acknowledge precisely one synthetic fill."""

        assert request.method == "POST"
        assert urlsplit(request.url).netloc == "sandbox-invest-public-api.tbank.ru"
        method = request.url.rsplit("/", 1)[-1]
        assert method in {"PostOrder", "PostStopOrder", "GetOrderState"}
        submitted.append((method, json.loads(request.body)))
        response = requests.Response()
        response.request = request
        response.url = request.url
        response.status_code = 200
        if method == "PostOrder":
            receipt = OrderExample("PostOrder_minimal")["PostOrderResponse"]
            receipt["lotsExecuted"] = submitted[-1][1]["quantity"]

        elif method == "GetOrderState":
            previous_method, entry = submitted[-2]
            assert previous_method == "PostOrder", "Readback did not follow the original entry"
            assert submitted[-1][1] == {
                "accountId": entry["accountId"], "orderId": "market", "orderIdType": "ORDER_ID_TYPE_EXCHANGE",
            }, "Protection read another exchange order"
            receipt = OrderExample("GetOrderState")["OrderState"]
            receipt.update(figi=entry["instrumentId"], direction=entry["direction"], orderRequestId=entry["orderId"],
                           lotsRequested=entry["quantity"], lotsExecuted=entry["quantity"])
            receipt["stages"][0]["quantity"] = entry["quantity"]

        else:
            receipt = {"stopOrderId": f"protection-{len(submitted)}"}

        response._content = json.dumps(receipt).encode("utf-8")
        response._content_consumed = True

        return response

    def Run(*args):
        """Exercise argument parsing and the production order builder."""

        monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--sandbox", "--ticker", "DEMO", *args])

        with pytest.raises(SystemExit) as result:
            broker.Main()

        return result.value.code

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Record)
    client = broker.TinkoffBrokerServer(token=None, sandbox=True)
    client.ticker = "DEMO"

    return client, Run, instrument, submitted


@pytest.mark.parametrize("price", [0.00001, Decimal("0.00001"), "1e-5"])
def test_PythonOrderPayload(recorded_orders, price):
    """Keep the original legacy float example and exact inputs on the same grid."""

    client, _, _, submitted = recorded_orders
    client.BuyLimit(1, price)
    assert len(submitted) == 1
    assert submitted[0][0] == "PostOrder"
    assert submitted[0][1]["price"] == {"units": "0", "nano": 10_000}


def test_OrderBookTickReachesTheLimitBuilder(recorded_orders, monkeypatch):
    """Keep both quote sides on a sub-micro tick and send only the exact selected ask."""

    client, _, instrument, submitted = recorded_orders
    instrument["minPriceIncrement"]["nano"] = 10_001
    client.iList["Shares"]["DEMO"]["minPriceIncrement"]["nano"] = 10_001
    PublishCatalogueFixture(client)
    client.figi = instrument["figi"]
    ask = {"units": "0", "nano": 20_002}
    bid = {"units": "0", "nano": 10_001}
    reply = {"figi": instrument["figi"], "asks": [{"price": ask, "quantity": "3"}],
             "bids": [{"price": bid, "quantity": "2"}]}
    reply.update(limitUp=ask, limitDown=bid, lastPrice=ask, closePrice=bid)

    with monkeypatch.context() as quote:
        quote.setattr(client, "SendAPIRequest", lambda url, **kwargs: reply)
        book = client.GetCurrentPrices(show=False)

    assert book["buy"] == [{"price": 0.000020002, "quantity": 3}], "The ask left the tick grid"
    assert book["sell"] == [{"price": 0.000010001, "quantity": 2}], "The bid left the tick grid"
    assert book["limitUp"] == book["lastPrice"] == 0.000020002
    assert book["limitDown"] == book["closePrice"] == 0.000010001

    with pytest.raises(ValueError, match="tick grid"):
        client.BuyLimit(1, "0.000020003")

    assert not submitted, "An off-grid neighbour reached the adapter"
    client.BuyLimit(1, book["buy"][0]["price"])
    request, = submitted
    assert request[0] == "PostOrder" and request[1]["price"] == ask, "The order lost a quoted tick"


@pytest.mark.parametrize(("ladder", "price"), [
    ("asks", {"units": "0"}), ("bids", {"units": "invalid", "nano": 0}),
])
def test_IncompleteBookQuoteCannotBecomeZero(recorded_orders, monkeypatch, ladder, price):
    """Reject invalid components on either side before returning a tradable quote."""

    client, _, instrument, submitted = recorded_orders
    client.figi = instrument["figi"]
    reply = {"figi": instrument["figi"], "asks": [], "bids": [], ladder: [{"price": price, "quantity": "1"}]}
    monkeypatch.setattr(client, "SendAPIRequest", lambda url, **kwargs: reply)

    with pytest.raises(ValueError, match="units|nano"):
        client.GetCurrentPrices(show=False)

    assert not submitted, "A malformed quotation reached the order adapter"


def test_OrderBookCannotSupplyAnotherInstrumentsQuote(recorded_orders, monkeypatch):
    """Keep foreign prices out of active orders and the limit builder."""

    client, _, instrument, submitted = recorded_orders
    client.figi = instrument["figi"]
    reply = {"figi": "OTHER", "asks": [{"price": {"units": "1", "nano": 0}, "quantity": "1"}], "bids": []}
    monkeypatch.setattr(client, "SendAPIRequest", lambda url, **kwargs: reply)

    with pytest.raises(ValueError, match="FIGI"):
        client.GetCurrentPrices(show=False)

    assert not submitted, "A foreign price reached the order adapter"


_CLI_ORDERS = (
    ("Buy", "Limit", 1, "short", "0.00001"),
    ("Sell", "Limit", 1, "short", "1e-5"),
    ("Sell", "Limit", 1, "generic", "0.00001"),
    ("Buy", "Limit", 2, "short", "0.00001"),
    ("Buy", "Limit", 2**63 - 1, "generic", "1e-5"),
    ("Buy", "Stop", 1, "short", "0.00001"),
    ("Sell", "Stop", 2, "generic", "1e-5"),
    ("Sell", "Stop", 2**63 - 1, "short", "0.00001"),
)


def test_CliOrderPairs() -> None:
    """Cover every pair of valid priced-order factors and retain the two-lot buy regression."""

    domains = (("Buy", "Sell"), ("Limit", "Stop"), (1, 2, 2**63 - 1), ("short", "generic"), ("0.00001", "1e-5"))

    for left, right in combinations(range(len(domains)), 2):
        observed = {(row[left], row[right]) for row in _CLI_ORDERS}
        assert observed == set(product(domains[left], domains[right])), f"Incomplete CLI pair coverage at {left}, {right}"

    assert ("Buy", "Limit", 2, "short", "0.00001") in _CLI_ORDERS, "The two-lot BuyLimit regression lost its CLI case"


@pytest.mark.parametrize(("side", "kind", "lots", "syntax", "price"), _CLI_ORDERS)
def test_CliOrderPayload(recorded_orders, side: str, kind: str, lots: int, syntax: str, price: str) -> None:
    """Verify one prepared limit or stop request against the original CLI intent."""

    _, run, _, submitted = recorded_orders
    command = ["--order", side, kind] if syntax == "generic" else [f"--{side.lower()}-{kind.lower()}"]
    assert run(*command, str(lots), price) == 0, "CLI rejected a representable priced order"
    assert len(submitted) == 1, "A single priced order was skipped or replayed"
    method, payload = submitted[0]
    assert payload["quantity"] == str(lots), "The CLI changed the requested number of lots"
    assert payload["price"] == {"units": "0", "nano": 10_000}, "The order lost its exact decimal price"

    if kind == "Limit":
        assert method == "PostOrder" and payload["orderType"] == "ORDER_TYPE_LIMIT", "Limit order changed type"
        assert payload["direction"] == f"ORDER_DIRECTION_{side.upper()}", "Limit order reversed side"

    else:
        assert method == "PostStopOrder" and payload["stopOrderType"] == "STOP_ORDER_TYPE_STOP_LIMIT", "Stop changed type"
        assert payload["direction"] == f"STOP_ORDER_DIRECTION_{side.upper()}", "Stop order reversed side"
        assert payload["stopPrice"] == payload["price"], "Default stop limit differs from its trigger"


@pytest.mark.parametrize("seed", range(8))
def test_ExactPriceAndAdjacentNanounits(recorded_orders, seed: int) -> None:
    """Generate an integral tick count and reject both neighbours without rounding or dispatch."""

    client, _, instrument, submitted = recorded_orders
    random = Random(seed)
    tick = random.randrange(2, 1_000_000_000)
    instrument["minPriceIncrement"]["nano"] = tick
    nanounits = tick * random.randrange(1, 2**63)
    lots = random.randrange(1, 2**63)
    units, nano = divmod(nanounits, 1_000_000_000)

    for offset in (-1, 1):
        with pytest.raises(ValueError, match="tick grid"):
            client.SellLimit(lots, f"{nanounits + offset}e-9")

        assert not submitted, f"Off-grid order reached transport at {tick=}, {nanounits=}, {offset=}"

    client.SellLimit(lots, f"{nanounits}e-9")
    assert len(submitted) == 1, "A valid grid price did not produce exactly one order"
    method, payload = submitted[0]
    assert method == "PostOrder" and payload["quantity"] == str(lots), "The limit order changed size or route"
    assert payload["price"] == {"units": str(units), "nano": nano}, f"Price lost precision at {tick=}, {nanounits=}"


def test_CliPreservesBothPricesBeyondBinaryPrecision(recorded_orders):
    """Never pass a decimal string through binary floating point before encoding."""

    _, run, instrument, submitted = recorded_orders
    instrument["minPriceIncrement"]["nano"] = 1
    assert run("--buy-stop", "1", "9007199254740993.000000001", "9007199254740993.000000002") == 0
    assert len(submitted) == 1
    method, payload = submitted[0]
    assert method == "PostStopOrder"
    assert payload["stopPrice"] == {"units": "9007199254740993", "nano": 1}
    assert payload["price"] == {"units": "9007199254740993", "nano": 2}


def test_ProtectiveStopPrices(recorded_orders):
    """Check that the follow-up order preserves the trigger and limit."""

    _, run, _, submitted = recorded_orders
    assert run("--buy", "1", "0.00001") == 0
    assert [method for method, _ in submitted] == ["PostOrder", "GetOrderState", "PostStopOrder"]
    assert submitted[2][1]["price"] == submitted[2][1]["stopPrice"] == {"units": "0", "nano": 10_000}


@pytest.mark.parametrize("args", [
    ["--buy-limit", "1", "1e-6"],
    ["--sell-stop", "1", "0.00001", "1e-10"],
    ["--order", "Buy", "Stop", "1", "1e-10"],
    ["--trade", "Buy", "1", "0.00001", "1e-10"],
    ["--sell", "1", "1e-9999"],
    ["--buy", "1", "NaN"],
])
def test_InvalidPricesPreventSubmission(recorded_orders, args):
    """Reject off-grid prices before an entry could create unprotected exposure."""

    _, run, _, submitted = recorded_orders
    assert run(*args) != 0
    assert submitted == []


@pytest.mark.parametrize("value", [True, float("inf"), 0, -0.01, 1e-6, "0.0000100001"])
def test_InvalidPythonPricesPreventSubmission(recorded_orders, value):
    """Keep invalid Python inputs away from the order endpoint."""

    client, _, _, submitted = recorded_orders

    with pytest.raises((TypeError, ValueError)):
        client.BuyLimit(1, value)

    assert submitted == []


def test_LegacyStepAndMissingMetadata(recorded_orders):
    """Use a legacy step when supplied, then enforce wire precision on older catalogs."""

    client, _, instrument, submitted = recorded_orders
    del instrument["minPriceIncrement"]

    with pytest.raises(ValueError, match="tick grid"):
        client.BuyLimit(1, 0.00001)

    del instrument["step"]

    with pytest.raises(ValueError):
        client.BuyLimit(1, "1e-10")

    client.BuyLimit(1, 0.00001)
    assert len(submitted) == 1
    assert submitted[0][1]["price"] == {"units": "0", "nano": 10_000}


@pytest.mark.parametrize(("nominal", "points", "cash", "cash_wire", "point_nano"), [
    ("800", "97.5", "780", {"units": "780", "nano": 0}, 500_000_000),
    ("125", "97.51", "121.8875", {"units": "121", "nano": 887_500_000}, 510_000_000),
])
def test_BondOrderUnits(recorded_orders, nominal, points, cash, cash_wire, point_nano):
    """Validate the converted cash tick for limits and keep the original point tick for stops."""

    client, run, instrument, submitted = recorded_orders
    instrument.update(
        type="Bonds", nominal={"units": nominal, "nano": 0, "currency": "rub"},
        initialNominal={"units": "1000", "nano": 0, "currency": "rub"},
        minPriceIncrement={"units": "0", "nano": 10_000_000},
        aciValue={"currency": "rub", "units": "3", "nano": 0},
    )
    assert run("--buy-limit", "1", cash) == 0
    client.SellStop(1, Decimal(points), Decimal(points))
    assert [route for route, _ in submitted] == ["PostOrder", "PostStopOrder"]
    assert submitted[0][1]["priceType"] == "PRICE_TYPE_CURRENCY", "A clean bond limit requires a cash price"
    assert submitted[1][1]["priceType"] == "PRICE_TYPE_POINT", "A bond stop requires points"
    assert submitted[0][1]["price"] == cash_wire
    assert submitted[1][1]["price"] == submitted[1][1]["stopPrice"] == {"units": "97", "nano": point_nano}


@pytest.mark.parametrize(("cash", "display", "nano"), [
    ("780.008", "780.01", 8_000_000),
    ("780.009", "780.01", None),
    ("780.010", "780.01", None),
    ("780.016", "780.02", 16_000_000),
    ("780.008000001", "780.01", None),
])
def test_BondCliUsesExactSubKopeckTick(recorded_orders, cash: str, display: str, nano: int | None) -> None:
    """A 0.001 point tick on 800 RUB is 0.008 RUB. Equal display amounts can have different validity."""

    _, run, instrument, submitted = recorded_orders
    instrument.update(
        type="Bonds", nominal={"units": "800", "nano": 0, "currency": "rub"},
        minPriceIncrement={"units": "0", "nano": 1_000_000},
    )
    assert str(CurrencyRule("RUB").Round(Decimal(cash))) == display
    assert run("--buy-limit", "2", cash) == (2 if nano is None else 0)

    if nano is None:
        assert submitted == []
    else:
        (method, body), = submitted
        assert method == "PostOrder" and body["quantity"] == "2"
        assert body["priceType"] == "PRICE_TYPE_CURRENCY"
        assert body["price"] == {"units": "780", "nano": nano}


@pytest.mark.parametrize(("side", "kind"), [
    ("Buy", "sl"), ("Sell", "TP "), ("Sell", False), ("Buy", "STOP_ORDER_TYPE_STOP_LOSS"),
])
def test_InvalidStopTypeCannotSelectStopLimit(recorded_orders, monkeypatch, side: str, kind: object) -> None:
    """Reject an unrecognized Python stop before even looking up the instrument."""

    client, _, _, submitted = recorded_orders
    lookups = []
    original = client._TradeInstrument

    def Lookup() -> dict:
        """Observe any unexpected lookup without hiding a subsequent order."""

        lookups.append(True)

        return original()

    monkeypatch.setattr(client, "_TradeInstrument", Lookup)

    with pytest.raises(ValueError, match="stop type"):
        getattr(client, side + "Stop")(1, 100, stopType=kind)

    assert not lookups and not submitted, "An invalid stop reached the provider"


@pytest.mark.parametrize("metadata", [
    {"type": "Futures"}, {"instrumentType": "future"}, {"instrumentKind": "INSTRUMENT_TYPE_FUTURES"},
    {"type": "Futures", "instrumentType": "futures", "instrumentKind": "INSTRUMENT_TYPE_FUTURES"},
])
def test_FuturesLimitAndStopUseExplicitPoints(recorded_orders, metadata: dict) -> None:
    """Keep distinct limit and trigger quotations in points across the Python and CLI paths."""

    client, run, instrument, submitted = recorded_orders
    instrument.update(metadata)
    client.SellLimit(1, "100.25")
    assert run("--buy-stop", "1", "101.25", "101.5", "Limit") == 0, "CLI rejected a futures stop limit"
    assert [name for name, _ in submitted] == ["PostOrder", "PostStopOrder"], "Unexpected order route or replay"
    limit, stop = (body for _, body in submitted)
    assert limit["priceType"] == stop["priceType"] == "PRICE_TYPE_POINT", "Futures prices must stay in points"
    assert limit["price"] == {"units": "100", "nano": 250_000_000}, "Futures limit price changed"
    assert stop["stopOrderType"] == "STOP_ORDER_TYPE_STOP_LIMIT", "CLI changed the stop type"
    assert stop["price"] == {"units": "101", "nano": 500_000_000}, "Stop limit price changed"
    assert stop["stopPrice"] == {"units": "101", "nano": 250_000_000}, "Stop trigger price changed"


@pytest.mark.parametrize("metadata", [
    {},
    {"type": "Currencies", "instrumentType": "currency", "instrumentKind": "INSTRUMENT_TYPE_CURRENCY"},
    {"type": "Shares", "instrumentType": "share", "instrumentKind": "INSTRUMENT_TYPE_SHARE"},
    {"type": "Etfs", "instrumentType": "etf", "instrumentKind": "INSTRUMENT_TYPE_ETF"},
])
def test_CashPriceKeepsTheLegacyWireContract(recorded_orders, metadata: dict) -> None:
    """Retain cash pricing for supported non-point assets and old rows without type fields."""

    client, _, instrument, submitted = recorded_orders
    instrument.update(metadata)
    client.SellLimit(1, "100.25")
    client.BuyStop(1, "101.25", "101.5", stopType="Limit")
    limit, stop = (body for _, body in submitted)
    assert "priceType" not in limit and "priceType" not in stop
    assert limit["price"] == {"units": "100", "nano": 250_000_000}
    assert stop["stopPrice"] == {"units": "101", "nano": 250_000_000}
    assert stop["price"] == {"units": "101", "nano": 500_000_000}


@pytest.mark.parametrize("metadata", [
    {"type": "Bonds", "instrumentType": "future"},
    {"type": "Shares", "instrumentKind": "INSTRUMENT_TYPE_FUTURES"},
    {"instrumentType": "bond", "instrumentKind": "INSTRUMENT_TYPE_SHARE"},
    {"instrumentType": "bond "},
    {"instrumentKind": "INSTRUMENT_TYPE_UNSPECIFIED"},
    {"type": ["Futures"]},
    {"type": "Currencies", "instrumentType": "share"},
])
def test_ContradictoryOrderUnitsPreventEntry(recorded_orders, metadata: dict) -> None:
    """Reject disputed price units before the parent or either priced order can be sent."""

    client, _, instrument, submitted = recorded_orders
    instrument.update(metadata, nominal={"currency": "rub", "units": "800", "nano": 0})

    for submit in (client.BuyLimit, client.SellStop, client.Buy):
        with pytest.raises(ValueError, match="price units"):
            submit(1, 100)

        assert not submitted, "An ambiguous quote reached the broker"

    with pytest.raises(ValueError, match="price units"):
        client.Sell(1)

    assert not submitted, "A disputed instrument class reached an unpriced order"


def test_FuturesProtectionRequiresPointTick(recorded_orders) -> None:
    """Missing futures ticks must not silently permit any wire-representable price."""

    client, _, instrument, submitted = recorded_orders
    instrument["type"] = "Futures"
    del instrument["minPriceIncrement"], instrument["step"]

    with pytest.raises(ValueError, match="point tick"):
        client.Sell(1, sl="101.5")

    assert not submitted, "The parent order preceded protection price validation"


def test_FuturesProtectionRechecksPriceUnits(recorded_orders, monkeypatch) -> None:
    """A changed instrument class must not turn a futures trigger into a cash price."""

    client, _, instrument, submitted = recorded_orders
    instrument["type"] = "Futures"
    monkeypatch.setattr(client, "SearchByFIGI", lambda **kwargs: {**instrument, "type": "Shares"})
    receipt = client.Buy(1, tp="101.5")
    assert receipt["lotsExecuted"] == "1" and client.Paused, "A disputed unit must preserve the fill and pause"
    assert [name for name, _ in submitted] == ["PostOrder", "GetOrderState"], "A stale trigger reached the broker"
    assert "priceType" not in submitted[0][1], "An unpriced market entry acquired a unit"


@pytest.mark.parametrize("price", ["780.01", "97.5"])
def test_BondLimitRejectsOffCashGrid(recorded_orders, price):
    """A 0.01 point tick on a face value of 800 means a 0.08 step in cash."""

    client, _, instrument, submitted = recorded_orders
    instrument.update(instrumentType="bond", nominal={"units": "800", "nano": 0, "currency": "rub"})
    del instrument["minPriceIncrement"]

    with pytest.raises(ValueError, match="tick grid"):
        client.BuyLimit(1, price)

    assert submitted == []


@pytest.mark.parametrize("nominal", [
    None,
    {"units": "0", "nano": 0, "currency": "rub"},
    {"units": "800", "currency": "rub"},
    {"units": "800", "nano": 0, "currency": "usd"},
])
def test_BondLimitRequiresKnownNominal(recorded_orders, nominal):
    """Do not invent face value, fractional parts or an FX rate."""

    client, _, instrument, submitted = recorded_orders
    instrument.update(type="Bonds", nominal=nominal)

    with pytest.raises((TypeError, ValueError)):
        client.BuyLimit(1, "780")

    assert submitted == []


def test_BondRequiresPointGrid(recorded_orders):
    """Missing bond terms cannot fall back to a guessed tick."""

    client, _, instrument, submitted = recorded_orders
    del instrument["minPriceIncrement"]
    del instrument["step"]
    instrument.update(type="Bonds", nominal={"units": "800", "nano": 0, "currency": "rub"})

    with pytest.raises(ValueError, match="point tick"):
        client.BuyLimit(1, "780")

    with pytest.raises(ValueError, match="point tick"):
        client.SellStop(1, "97.5")

    assert submitted == []


@pytest.mark.parametrize("side", ["Buy", "Sell"])
@pytest.mark.parametrize("kind", ["Market", "Limit", "Stop"])
@pytest.mark.parametrize("lots", [0, -1, None, False, True, 1.5, 1, 2])
def test_OrderLotBoundary(recorded_orders, caplog, side, kind, lots):
    """Distinguish omitted size from invalid input and verify the actual submitted quantity."""

    client, _, _, submitted = recorded_orders
    action = getattr(client, side if kind == "Market" else side + kind)
    prices = {} if kind == "Market" else {"targetPrice": 100}

    if type(lots) is int and lots > 0:
        action(lots=lots, **prices)
        expected = "PostStopOrder" if kind == "Stop" else "PostOrder"
        assert [(method, payload["quantity"]) for method, payload in submitted] == [(expected, str(lots))]

    else:
        with pytest.raises(ValueError, match="lots"):
            action(lots=lots, **prices)

        assert not submitted, "Invalid lots reached the HTTP adapter"
        assert any(row.levelname == "WARNING" and "lots" in row.message for row in caplog.records)


@pytest.mark.parametrize("side", ["Buy", "Sell"])
def test_OmittedMarketLots(recorded_orders, side):
    """Retain the one-lot default only when no Python argument is supplied."""

    client, _, _, submitted = recorded_orders
    getattr(client, side)()
    assert [payload["quantity"] for _, payload in submitted] == ["1"]


@pytest.mark.parametrize("value", ["1", 1.0, Decimal("1"), 2**63])
def test_RejectNonNativeLotCount(recorded_orders, value):
    """Restrict the Python order interface to representable positive integers."""

    client, _, _, submitted = recorded_orders

    with pytest.raises(ValueError, match="lots"):
        client.Trade("Buy", value, tp=100, sl=90)

    assert not submitted, "Invalid size reached an entry or a protective order"


@pytest.mark.parametrize("expiration", ["bad", "2020-12-01 12:00:00", "2030-02-30 12:00:00", False])
@pytest.mark.parametrize("protection", [{"tp": 105}, {"sl": 95}, {"tp": 105, "sl": 95}])
def test_InvalidProtectionPreventsEntry(recorded_orders, expiration, protection):
    """Never open a market position before validating the requested protection deadline."""

    client, _, _, submitted = recorded_orders

    with pytest.raises(ValueError, match="expiration"):
        client.Buy(1, expDate=expiration, **protection)

    with pytest.raises(ValueError, match="expiration"):
        client.SellStop(1, 100, expDate=expiration)

    assert not submitted, "An invalid protection deadline reached the order transport"


def test_ExplicitProtectionExpiry(recorded_orders):
    """Preserve the accepted local expiration across entry and stop submission."""

    _, run, _, submitted = recorded_orders
    assert run("--sell", "1", "95", "105", "2037-01-15 12:00:00") == 0
    assert [method for method, _ in submitted] == ["PostOrder", "GetOrderState", "PostStopOrder", "PostStopOrder"]
    first, second = (body["expireDate"] for _, body in submitted[2:])
    assert first == second and first.endswith("Z"), "Protection lost its explicit UTC deadline"
