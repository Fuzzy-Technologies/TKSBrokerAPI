"""Keep observable zero-lot listings distinct from executable sizing."""

import json
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

import pytest
from test_instrument_selection import (
    _ACCOUNT,
    _CATALOGUE_METHODS,
    _STATUS,
    BondRow,
    Cli,
    Client,
    ListingRow,
    Quote,
)
from test_instrument_selection import model as _model

from tksbrokerapi.connectors.tinvest.reads import MaxLotsRequest
from tksbrokerapi.cost_evidence import PreviewRequest, TradeSide
from tksbrokerapi.domain.money import Quotation
from tksbrokerapi.tinvest import TInvest

_INACTIVE = "SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING"
_YDEX_FIGI = "QALOT0000001"
model = _model


@pytest.fixture
def zero_lot_listings(model):
    """Use the reported identifiers and independent synthetic UUIDs."""

    ydex = ListingRow(70, _YDEX_FIGI, "YDEX", "TQBR", "rub", 5, "Synthetic share")
    usd = ListingRow(71, "USD0000FIXME", "USDFIXME", "CETS", "rub", 0, "Synthetic fixing")
    usd.update(isoCurrencyName="usd", nominal={**Quote(1), "currency": "usd"})
    bond = BondRow(72, "TCS30A10AAQ4", "RU000A10AAQ4", "A36", "rub", lot=0)
    for row in (usd, bond):
        row.update(apiTradeAvailableFlag=False, tradingStatus=_INACTIVE)
    model.shares.append(ydex)
    model.currencies.append(usd)
    model.bonds.append(bond)
    return ydex, usd, bond


@pytest.mark.parametrize("cold_entry", ["cli", "sdk"])
def test_ZeroLotListingsSurviveColdAndWarmCache(model, monkeypatch, zero_lot_listings, cold_entry):
    ydex, usd, bond = zero_lot_listings
    model.bonds.append(deepcopy(bond))

    def QuoteFromSDK():
        client = Client()
        selected = client.ResolveInstrument(ticker="YDEX")
        assert (selected["uid"], selected["lot"]) == (ydex["uid"], 5)
        assert client.SearchByTicker(requestPrice=True)["currentPrice"]["lastPrice"] == 99
        return client

    if cold_entry == "cli":
        assert Cli(monkeypatch, "--ticker", "YDEX", "--price") == 0
    else:
        QuoteFromSDK()

    assert sorted(rpc for rpc, _ in model.requests if rpc in _CATALOGUE_METHODS) == sorted(_CATALOGUE_METHODS)
    model.no_fetch = True
    assert Cli(monkeypatch, "--ticker", "YDEX", "--price") == 0
    client = QuoteFromSDK()
    assert model.RequestIds("GetOrderBook") == [ydex["uid"]] * 3 and not model.writes

    search = client.SearchInstruments(r"USDFIXME|RU000A10AAQ4|YDEX", show=False)
    cached = json.loads(Path(client.iListDumpFile).read_text(encoding="utf-8"))["catalogue"]
    for section, row in (("Currencies", usd), ("Bonds", bond)):
        found, = search[section].values()
        for selected in (
            found, cached[section][row["ticker"]], client.ResolveInstrument(uid=row["uid"]),
            client.ResolveInstrument(ticker=f"{row['ticker']}:{row['classCode']}"),
        ):
            assert (selected["figi"], selected["uid"], selected["apiTradeAvailableFlag"], selected["tradingStatus"]) == (
                row["figi"], row["uid"], False, _INACTIVE,
            )
            assert type(selected["lot"]) is int and selected["lot"] == 0
    assert [row["uid"] for row in search["Shares"].values()] == [ydex["uid"]]


@pytest.mark.parametrize("lot", [False, True, -1, 0.5], ids=["false", "true", "negative", "fractional"])
def test_MalformedLotsCannotSupplyACatalogue(model, lot):
    model.shares.append(ListingRow(70, _YDEX_FIGI, "YDEX", "TQBR", "rub", lot, "Synthetic share"))
    with pytest.raises(ValueError, match="sizing|lot"):
        Client()
    assert not model.writes


def test_TypedSizingReadResolvesUnrelatedFIGI(model, monkeypatch, zero_lot_listings):
    ydex, _, _ = zero_lot_listings
    reply = model.Reply

    def Reply(method, body):
        if method == "GetSandboxMaxLots":
            assert body == {"accountId": _ACCOUNT, "instrumentId": ydex["uid"]}
            return 200, {"currency": "rub", "buyLimits": {"buyMaxLots": "8", "buyMaxMarketLots": "7"},
                         "sellLimits": {"sellMaxLots": "3"}}
        return reply(method, body)

    monkeypatch.setattr(model, "Reply", Reply)
    with TInvest(token="synthetic-token", accountId=_ACCOUNT, sandbox=True) as client:
        limits = client.ReadMaxLots(MaxLotsRequest(_YDEX_FIGI))

    assert (limits.buy_max_lots, limits.buy_max_market_lots, limits.sell_max_lots) == (8, 7, 3)
    assert model.RequestIds("GetSandboxMaxLots") == [ydex["uid"]] and not model.writes


def test_TypedBondPreviewRejectsZeroLotBeforePriceRequest(model, monkeypatch, zero_lot_listings):
    _, _, bond = zero_lot_listings
    reply = model.Reply

    def Reply(method, body):
        if method == "BondBy":
            assert body == {"idType": "INSTRUMENT_ID_TYPE_UID", "id": bond["uid"]}
            return 200, {"instrument": dict(bond, apiTradeAvailableFlag=True, tradingStatus=_STATUS)}
        return reply(method, body)

    monkeypatch.setattr(model, "Reply", Reply)
    with TInvest(token="synthetic-token", accountId=_ACCOUNT, sandbox=True) as client, pytest.raises(ValueError, match="(?i)lot"):
        client.PreviewOrderCost(PreviewRequest(bond["figi"], TradeSide.SELL, 2, Quotation(99, "percent")))

    assert len([rpc for rpc, _ in model.requests if rpc == "BondBy"]) == 1
    assert not [rpc for rpc, _ in model.requests if rpc.endswith("OrderPrice")] and not model.writes


def test_ConflictingUIDCannotReplaceTheZeroLotSnapshot(model, zero_lot_listings):
    _, _, bond = zero_lot_listings
    client = Client()
    cache = Path(client.iListDumpFile)
    snapshot = cache.read_bytes()
    model.bonds.append(dict(bond, lot=1))

    with pytest.raises(ValueError, match="[Cc]onflict"):
        client.DumpInstruments()

    assert cache.read_bytes() == snapshot and not model.writes


@pytest.mark.parametrize("asset", ["currency", "bond"])
@pytest.mark.parametrize("order", ["market", "limit", "stop", "close"])
def test_ZeroLotBlocksOrdersWithPositiveTradeFlags(model, zero_lot_listings, asset, order):
    _, usd, bond = zero_lot_listings
    row, section = (usd, "Currencies") if asset == "currency" else (bond, "Bonds")
    # Isolate the preflight from catalogue validation by loading valid terms first.
    row.update(lot=1, apiTradeAvailableFlag=True, tradingStatus=_STATUS)
    sibling = bond if asset == "currency" else usd
    sibling["lot"] = 1
    client = Client()
    row["lot"] = client.iList[section][row["ticker"]]["lot"] = 0
    client.ResolveInstrument(uid=row["uid"])

    def Close():
        client.CloseTrades([row["uid"]], portfolio)

    holding = {
        "figi": row["figi"], "instrumentUid": row["uid"], "ticker": row["ticker"], "classCode": row["classCode"],
        "lotSize": 0, "lots": 2, "volume": 4, "availableLots": 2, "blocked": 0, "direction": "Long",
    }
    portfolio = {"stat": {group: [] for group in _CATALOGUE_METHODS}}
    portfolio["stat"][section].append(holding)
    method, args = {"market": (client.Buy, (2,)), "limit": (client.BuyLimit, (2, 100)),
                    "stop": (client.BuyStop, (2, 100)), "close": (Close, ())}[order]
    with pytest.raises((ValueError, RuntimeError), match="(?i)lot|sizing"):
        method(*args)

    assert not model.writes


@pytest.mark.parametrize("lot", [None, False, -1, 0.5], ids=["missing", "bool", "negative", "fractional"])
def test_MalformedOrderLotsCannotAuthorizeTrade(model, lot):
    client = Client()
    selected = client.ResolveInstrument(ticker="SBER")
    terms = client.iList["Shares"][selected["ticker"]]
    if lot is None:
        del terms["lot"]
    else:
        terms["lot"] = lot

    with pytest.raises(ValueError, match="(?i)lot|sizing"):
        client.Buy(2)

    assert not model.writes


def test_CLIZeroLotHasAnActionableFailure(model, monkeypatch, capsys, zero_lot_listings):
    _, _, bond = zero_lot_listings
    bond.update(apiTradeAvailableFlag=True, tradingStatus=_STATUS)
    Client()
    model.no_fetch = True

    assert Cli(monkeypatch, "--ticker", "RU000A10AAQ4:A36", "--buy", "2") == 6
    assert "positive lot size" in capsys.readouterr().err
    assert not model.RequestIds("GetOrderBook") and not model.writes


def test_ZeroLotInQuoteCannotAuthorizeTrade(model, monkeypatch):
    client = Client()
    selected = client.ResolveInstrument(ticker="SBER")
    quote = client.SearchByTicker

    def SearchWithZeroLot(**kwargs):
        return {**quote(**kwargs), "lot": 0}

    monkeypatch.setattr(client, "SearchByTicker", SearchWithZeroLot)
    with pytest.raises(ValueError, match="(?i)lot"):
        client.Buy(2)

    assert model.RequestIds("GetOrderBook") == [selected["uid"]] and not model.writes


def test_ZeroLotHoldingsKeepAmountsAndCannotSupplyCloseLots(model, zero_lot_listings):
    ydex, usd, bond = zero_lot_listings
    records = [
        {"figi": row["figi"], "instrumentUid": row["uid"], "ticker": row["ticker"],
         "classCode": row["classCode"], "instrumentType": kind}
        for row, kind in ((ydex, "share"), (usd, "currency"), (bond, "bond"))
    ]
    usd_amount = Quote(3, 125_000_000)
    model.portfolio = {
        "accountId": _ACCOUNT,
        **{f"totalAmount{section}": {**value, "currency": "rub"} for section, value in {
            "Portfolio": Quote(821, 290_000_003), "Currencies": Quote(281, 250_000_003),
            "Bonds": Quote(390, 40_000_000), "Shares": Quote(150), "Etf": Quote(0), "Futures": Quote(0),
        }.items()},
        "positions": [
            {**record, "quantity": quantity, "quantityLots": Quote(lots), "currentPrice": {**price, "currency": "rub"}}
            for record, quantity, lots, price in zip(
                records, (Quote(15), usd_amount, Quote(4)), (3, 0, 0),
                (Quote(10), Quote(90, 1), Quote(97, 510_000_000)), strict=True,
            )
        ],
    }
    model.positions = {
        "money": [{**usd_amount, "currency": "usd"}], "blocked": [], "limitsLoadingInProgress": False,
        "securities": [{**record, "balance": balance, "blocked": "0"}
                       for record, balance in ((records[0], "15"), (records[2], "4"))],
    }
    client = Client()
    view = client.Overview(show=True)
    for section, row, volume, cost in (
        ("Currencies", usd, 3.125, Decimal("281.250000003125")),
        ("Bonds", bond, 4, Decimal("390.04")),
    ):
        holding, = view["stat"][section]
        assert (holding["instrumentUid"], holding["volume"], holding["direction"]) == (row["uid"], volume, "Long")
        assert Decimal(str(holding["costRUB"])) == cost
        assert (holding["lotSize"], holding["lots"], holding["availableLots"]) == (None, None, 0)
    share, = view["stat"]["Shares"]
    assert (share["instrumentUid"], share["lotSize"], share["lots"], share["availableLots"]) == (ydex["uid"], 5, 3, 3)

    report = Path(client.overviewFile).read_text(encoding="utf-8")
    for row, displayed_cost in ((usd, "281.25 rub"), (bond, "390.04 rub")):
        position = next(line for line in report.splitlines() if f"{row['ticker']} [{row['figi']}]" in line)
        columns = [column.strip() for column in position.strip("|").split("|")]
        assert (columns[2], columns[5]) == ("—", displayed_cost)

    client.CloseTrades([usd["uid"], bond["uid"]], view)
    assert not model.writes
