"""Exercise the 1.x T-Invest contract at the prepared HTTP request boundary."""

import hashlib
import json
import ssl
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlsplit
from uuid import UUID

import pytest
import requests

from instrument_cache_fixtures import WriteCatalogueCache
from tksbrokerapi import TKSBrokerAPI as broker


@pytest.fixture
def rest_client(tmp_path, monkeypatch):
    """Provide an isolated cache directory and only synthetic credentials."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TKS_API_TOKEN", "test-token")
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", "test-sandbox-token")
    monkeypatch.delenv("TKS_ACCOUNT_ID", raising=False)
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    monkeypatch.delenv("CURL_CA_BUNDLE", raising=False)


def Reply(request, status, payload):
    """Construct a Requests response with its real status and truth semantics."""

    response = requests.Response()
    response.request = request
    response.url = request.url
    response.status_code = status
    response.headers["Content-Type"] = "application/json"
    response._content = json.dumps(payload).encode()

    return response


@pytest.mark.parametrize(
    ("options", "host", "cache", "token"),
    [
        ({}, "invest-public-api.tbank.ru", "dump.json", "test-token"),
        ({"sandbox": True}, "sandbox-invest-public-api.tbank.ru", "dump.sandbox.json", "test-sandbox-token"),
    ],
)
def test_RouteFromFirstRequest(rest_client, monkeypatch, options, host, cache, token):
    """Start with an empty cache and read accounts using the selected host."""

    methods = []
    account = {
        "id": "test-id", "type": "ACCOUNT_TYPE_TINKOFF", "name": "Sandbox",
        "status": "ACCOUNT_STATUS_OPEN", "openedDate": "2026-03-01T10:15:00.123456789Z",
        "accessLevel": "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS",
    }

    def Send(session, request, **kwargs):
        """Check the wire format of cold-start and account requests."""

        url = urlsplit(request.url)
        service, method = url.path.rsplit("/", 1)
        payload = json.loads(request.body)
        assert request.method == "POST", "T-Invest unary REST methods use POST"
        assert (url.scheme, url.netloc) == ("https", host), "A request escaped the selected environment"
        assert request.headers["Authorization"] == f"Bearer {token}", "Wrong credential on cold start"
        methods.append(method)

        if method == "GetAccounts":
            assert service == "/rest/tinkoff.public.invest.api.contract.v1.UsersService", "Invalid accounts route"
            assert payload == {}, "GetAccounts must work without an account ID"

            return Reply(request, 200, {"accounts": [account]})

        assert service == "/rest/tinkoff.public.invest.api.contract.v1.InstrumentsService", "Unexpected service"
        assert payload == {"instrumentStatus": "INSTRUMENT_STATUS_ALL"}, "Invalid catalog body"

        rows = [{"ticker": "DEMO", "figi": "FIXTURE-DEMO", "lot": 1}] if method == "Shares" else []
        return Reply(request, 200, {"instruments": rows})

    lookup = Mock(return_value=("ambient", "private"))
    monkeypatch.setattr(requests.sessions, "get_netrc_auth", lookup)
    monkeypatch.setattr(requests.Session, "send", Send)
    client = broker.TinkoffBrokerServer(token=None, **options)
    result = client.OverviewAccounts()

    lookup.assert_not_called()
    assert client.accountId is None, "A new client should allow account discovery"
    assert result["stat"]["test-id"]["closed"] == "—", "An open account can omit closedDate"
    assert sorted(methods) == sorted([*broker.TKS_INSTRUMENTS, "GetAccounts"]), "Unexpected cold-start traffic"
    assert list(Path.cwd().glob("dump*.json")) == [Path.cwd() / cache], "Incorrect default cache"


def test_AuthenticationErrorIsReturnedOnce(rest_client):
    """Keep the original broker error even though a Requests 401 is falsey."""

    cache = Path("cached.json")
    WriteCatalogueCache(cache)
    client = broker.TinkoffBrokerServer(token=None, defaultCache=str(cache), sandbox=True)
    error = {"code": 16, "message": "Authentication token is missing or invalid"}

    with patch.object(requests.Session, "send", autospec=True, side_effect=lambda session, request, **kw: Reply(request, 401, error)) as send:
        assert client.RequestAccounts() == error, "GetAccounts lost the broker's error payload"
        assert send.call_count == 1, "A rejected credential must not be retried"

        with pytest.raises(RuntimeError, match="Authentication token"):
            client.OverviewAccounts()


def test_SandboxFlagReachesCLIAndHistoryWorker(rest_client, monkeypatch):
    """Select the same sandbox from the CLI and its per-ticker worker."""

    monkeypatch.setattr("sys.argv", ["tksbrokerapi", "--sandbox", "--accounts"])

    with patch.object(broker, "TinkoffBrokerServer", autospec=True) as server:
        with pytest.raises(SystemExit) as result:
            broker.Main()

        assert result.value.code == 0, "CLI account discovery failed"
        assert server.call_args.kwargs["sandbox"] is True, "CLI routed to production"
        server.return_value.OverviewAccounts.assert_called_once_with(show=True)

        broker._HistoryAutoUpdaterWrapper({"ticker": "DEMO", "kwargs": {"sandbox": True, "interval": "day"}})
        assert server.call_args.kwargs["sandbox"] is True, "History worker routed to production"
        server.return_value.History.assert_called_once_with(interval="day")


def test_OrderRequestsKeepUniqueIdsWithoutRetry(rest_client, monkeypatch):
    """An order ID identifies the submission while the transport sends it only once."""

    cache = Path("cached.json")
    WriteCatalogueCache(cache)
    instrument = {"ticker": "DEMO", "figi": "TEST-FIGI", "lot": 1, "currency": "rub", "currentPrice": {}}
    attempts = []

    def Client(account):
        client = broker.TinkoffBrokerServer(token=None, accountId=account, defaultCache=str(cache), sandbox=True)
        client.ticker = "DEMO"
        client.pause = 0
        client.retry = 1
        monkeypatch.setattr(client, "SearchByTicker", lambda **kwargs: instrument)

        return client

    def Send(session, request, **kwargs):
        """Simulate ambiguous server failure for each submitted order."""

        attempts.append((request.url, json.loads(request.body)))

        return Reply(request, 503, {"code": 13, "message": "simulated server failure"})

    monkeypatch.setattr(requests.Session, "send", Send)
    market_client = Client("test-market")
    market_client.Trade("Buy")
    assert market_client.Paused

    with pytest.raises(broker.UnresolvedOrder, match="Trading paused"):
        market_client.Order("Buy", "Limit", 1, 100.0)

    assert len(attempts) == 1, "A paused account submitted a follow-up order"
    Client("test-limit").Order("Buy", "Limit", 1, 100.0)
    Client("test-stop").Order("Sell", "Stop", 1, 100.0, 100.0, "SL")

    assert len(attempts) == 3, "A trading request was replayed after an ambiguous failure"
    assert [url.rsplit("/", 1)[1] for url, _ in attempts] == ["PostOrder", "PostOrder", "PostStopOrder"], "Wrong order method"

    for url, body in attempts:
        assert urlsplit(url).netloc == "sandbox-invest-public-api.tbank.ru", "An order escaped the chosen sandbox"
        assert body["instrumentId"] == instrument["figi"], "The provider expects instrumentId"
        assert UUID(body["orderId"]).version == 4, "The order requires a UUID idempotency key"

    assert len({body["orderId"] for _, body in attempts}) == 3, "Distinct orders must get distinct keys"


def test_NoLegacyServiceDomainInRuntime():
    """Catch obsolete broker service hosts in every shipped Python module."""

    package = Path(broker.__file__).parent
    legacy_host = "invest-public-api.tinkoff.ru"
    paths = [path.name for path in package.rglob("*.py") if legacy_host in path.read_text(encoding="utf-8")]

    assert not paths, f"Runtime modules still reference the retired endpoint: {paths}"


def test_TLSRootsAreScopedAndUserOverridesWin(rest_client, monkeypatch):
    """Use the verified root only for the official API and preserve explicit trust configuration."""

    cache = Path("cached.json")
    WriteCatalogueCache(cache)
    client = broker.TinkoffBrokerServer(token=None, defaultCache=str(cache), sandbox=True)
    observed = []

    def Send(session, request, **kwargs):
        """Record the TLS options after Requests has resolved its environment."""

        observed.append((kwargs["verify"], kwargs["allow_redirects"]))

        return Reply(request, 200, {"accounts": []})

    monkeypatch.setattr(requests.Session, "send", Send)
    client.RequestAccounts()
    bundled_root = Path(broker.__file__).with_name("certs") / "russian-trusted-root-ca.pem"
    root = ssl.PEM_cert_to_DER_cert(bundled_root.read_text(encoding="ascii"))
    fingerprint = "d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31"
    assert hashlib.sha256(root).hexdigest() == fingerprint, "The bundled T-Invest trust anchor has changed"
    bundle, redirects = observed.pop()
    data = Path(bundle).read_bytes()
    assert bundled_root.read_bytes() in data, "The official bank CA is missing"
    assert Path(requests.certs.where()).read_bytes() in data, "The standard CA bundle must be preserved"
    assert redirects is False, "Broker trust must not be forwarded to a redirect target"

    for variable in ("CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE"):
        with monkeypatch.context() as environment:
            environment.setenv(variable, "/operator/certificates.pem")
            client.RequestAccounts()
            assert observed.pop() == ("/operator/certificates.pem", False), "Explicit CA overrides must win"

    client.server = "https://sandbox-invest-public-api.tbank.ru.example.org/rest"
    client.RequestAccounts()
    assert observed.pop() == (True, False), "Custom hosts must use standard Requests trust with redirects disabled"


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, (None, None, None)),
        ({"averagePositionPrice": {"units": "99"}, "expectedYield": {"units": "4"}}, (None, 4., None)),
        ({"averagePositionPriceFifo": {"units": "2"}, "expectedYield": {"nano": 500000000}}, (2., .5, 1.25)),
        ({"averagePositionPriceFifo": {"units": "0"}, "expectedYield": {"units": "0"}}, (0., 0., 0.)),
    ],
)
def test_OverviewOptionalPositionData(rest_client, monkeypatch, fields, expected):
    """Keep unknown FIFO distinct from zero and calculate lots from the actual lot size."""

    cache = Path("cached.json")
    instrument = {"figi": "TEST-FIGI", "ticker": "DEMO", "lot": 10, "currency": "rub", "step": .01}
    WriteCatalogueCache(cache, {"Shares": {"DEMO": instrument}}, sandbox=False)
    client = broker.TinkoffBrokerServer(token=None, accountId="test-id", defaultCache=str(cache))
    money = {"currency": "rub", "units": "0", "nano": 0}
    portfolio = {field: money for field in (
        "totalAmountCurrencies", "totalAmountShares", "totalAmountBonds", "totalAmountEtf", "totalAmountFutures",
    )}
    portfolio["positions"] = [{
        "figi": "TEST-FIGI", "instrumentType": "share", "quantity": {"units": "20", "nano": 0},
        "currentPrice": dict(money, units="3"), **fields,
    }]
    monkeypatch.setattr(client, "RequestPortfolio", lambda: portfolio)
    monkeypatch.setattr(client, "RequestPositions", dict)
    monkeypatch.setattr(client, "RequestPendingOrders", list)
    monkeypatch.setattr(client, "RequestStopOrders", list)
    monkeypatch.setattr(client, "SearchByFIGI", lambda **kwargs: instrument)

    view = client.Overview(details="positions", onlyFiles=True)
    share = view["stat"]["Shares"][0]
    assert (share["average"], share["profit"], share["percentProfit"]) == expected, "Optional valuation changed"
    assert share["lots"] == 2 and share["volume"] == 20, "Securities were mistaken for lots"
    assert share["cost"] == 60., "Missing FIFO must not remove current market value"

    if expected[0] is None:
        row = next(line for line in Path(client.overviewPositionsFile).read_text().splitlines() if "TEST-FIGI" in line)
        assert row.split("|")[5].strip() == "n/a", "Missing FIFO must be visible as unavailable"


@pytest.mark.parametrize(("quantity", "blocked", "balance", "flags", "orders", "expected"), [
    (20, 0, 20, {}, [], 2),
    (20, 0, 2, {}, [], 2),
    (20, None, 2, {}, [], 0),
    (20, 0, 2, {"exchangeBlocked": True}, [], 0),
    (20, 0, 2, {}, [("SELL", 1, 0)], 0),
    (20, 10, 10, {}, [], 1),
    (20, 1, 1, {}, [], 1),
    (50, 3, 2, {"quantityLots": {"units": "5"}}, [], 2),
    (-50, 3, -2, {}, [("BUY", 3, 0)], 2),
    (50, 3, 30, {}, [], 2),
    (50, 3, None, {}, [], 2),
    (50, 3, 2, {"blockedLots": {"units": "7"}}, [], 0),
    (50, 3, 2, {}, [("SELL", 1, 0)], 0),
    (50, 3, 2, {"quantityLots": {"units": "4"}}, [], 0),
    (20, 1, 19, {}, [], 1),
    (20, 11, 9, {}, [], 0),
    (20, 20, 0, {}, [], 0),
    (20, 30, 0, {}, [], 0),
    (0, 0, 0, {}, [], 0),
    (-20, 10, -10, {}, [], 1),
    (20, 0, 20, {"blocked": True}, [], 0),
    # Captured sandbox shapes: the portfolio counts lots, positions count shares.
    (20, 10, 10, {"blockedLots": {"units": "1"}}, [("SELL", 1, 0)], 1),
    (10, 0, 10, {"blockedLots": {"units": "0"}}, [("SELL", 1, 0)], 0),
    (50, 0, 50, {"blockedLots": {"units": "3"}}, [], 2),
    # Keep the stricter interpretation when the reported blocked lots fit the holding.
    (200, 10, 190, {"blockedLots": {"units": "10"}}, [], 10),
    (200, 0, 200, {"blockedLots": {"units": "10"}}, [("SELL", 1, 0)], 10),
    (100, 10, 90, {"blockedLots": {"units": "10"}}, [("SELL", 1, 0)], 0),
    (-200, 10, -190, {"blockedLots": {"units": "10"}}, [("BUY", 1, 0)], 10),
    (50, 20, 30, {"blockedLots": {"units": "2"}}, [("SELL", 2, 0)], 3),
    (50, 0, 50, {}, [("SELL", 2, 0)], 3),
    (20, 0, 20, {}, [("SELL", 2, 0)], 0),
    # Both quantityLots and the unit holding must rule out a reservation in lots.
    (100, 10, 90, {"quantityLots": {"units": "9"}, "blockedLots": {"units": "10"}}, [("SELL", 1, 0)], 0),
    (-100, 10, -90, {"quantityLots": {"units": "-9"}, "blockedLots": {"units": "10"}}, [("BUY", 1, 0)], 0),
    (100, 0, 100, {"quantityLots": {"units": "9"}, "blockedLots": {"units": "10"}}, [("SELL", 1, 0)], 0),
    (50, 10, 40, {"quantityLots": {"units": "10"}, "blockedLots": {"units": "10"}}, [("SELL", 1, 0)], 0),
    (50, 10, 40, {"quantityLots": {"units": "5"}, "blockedLots": {"units": "10"}}, [("SELL", 1, 0)], 4),
    # Legacy unit-form needs an independent matching reservation.
    (20, 10, 10, {"blockedLots": {"units": "10"}}, [], 1),
    (20, 0, 20, {"blockedLots": {"units": "10"}}, [("SELL", 1, 0)], 1),
    (20, 0, 20, {"blockedLots": {"units": "10"}}, [], 0),
    (20, 10, 10, {}, [("SELL", 2, 1)], 1),
    (20, 0, 20, {}, [("SELL", 1, 0), ("BUY", 3, 0)], 1),
    (-20, 0, -20, {}, [("BUY", 2, 0)], 0),
    (20, 0, 20, {"exchangeBlocked": True}, [], 0),
    (20, 0, 20, {"limitsLoadingInProgress": True}, [], 0),
])
def test_ReservedPositionClose(rest_client, monkeypatch, quantity, blocked, balance, flags, orders, expected):
    """Check both portfolio units and the actual direction/size submitted by the closing API."""

    figi = "TEST-FIGI"
    instrument = {"figi": figi, "ticker": "DEMO", "lot": 10, "currency": "rub",
                  "step": .01, "currentPrice": {"buy": [], "sell": []}}
    cache = Path("cached.json")
    WriteCatalogueCache(cache, {"Shares": {"DEMO": instrument}}, sandbox=False)
    client = broker.TinkoffBrokerServer(token=None, accountId="test-id", defaultCache=str(cache))
    money = {"currency": "rub", "units": "3", "nano": 0}
    portfolio = {key: money for key in (
        "totalAmountCurrencies", "totalAmountShares", "totalAmountBonds", "totalAmountEtf", "totalAmountFutures",
    )}
    portfolio["positions"] = [{"figi": figi, "instrumentType": "share", "currentPrice": money,
                               "quantity": dict(money, units=str(quantity)), **flags}]
    limits = {"securities": [{"figi": figi, "blocked": str(blocked), "balance": str(balance),
                              "exchangeBlocked": flags.get("exchangeBlocked", False)}],
              "limitsLoadingInProgress": flags.get("limitsLoadingInProgress", False)}
    if balance is None:
        limits["securities"][0].pop("balance")

    if blocked is None:
        limits["securities"][0].pop("blocked")

    pending = [{"figi": figi, "direction": "ORDER_DIRECTION_" + side, "lotsRequested": str(requested),
                "lotsExecuted": str(filled), "orderId": str(i), "orderType": "ORDER_TYPE_LIMIT",
                "executionReportStatus": "EXECUTION_REPORT_STATUS_PARTIALLYFILL" if filled else "EXECUTION_REPORT_STATUS_NEW",
                "orderDate": "2026-01-01T10:00:00Z",
                "initialSecurityPrice": money, "currency": "rub"} for i, (side, requested, filled) in enumerate(orders)]
    monkeypatch.setattr(client, "RequestPortfolio", lambda: portfolio)
    monkeypatch.setattr(client, "RequestPositions", lambda: limits)
    monkeypatch.setattr(client, "RequestPendingOrders", lambda: pending)
    monkeypatch.setattr(client, "RequestStopOrders", list)
    monkeypatch.setattr(client, "SearchByFIGI", lambda **kwargs: instrument)
    monkeypatch.setattr(client, "GetUniqueFIGIs", lambda names: [figi])
    view = client.Overview()
    share = view["stat"]["Shares"][0]
    assert share["blocked"] == (blocked or 0)
    assert share["availableLots"] == expected
    with patch.object(client, "Trade") as trade:
        client.CloseTrades(["DEMO"], view)
        if expected:
            trade.assert_called_once_with(operation="Buy" if quantity < 0 else "Sell", lots=expected)
        else:
            trade.assert_not_called()


@pytest.mark.parametrize(("legacy_blocked", "expected"), [(None, 1), (1, 4), (3, 2), (5, 0)])
def test_CloseWithTwoCustodyRowsOrLegacySnapshot(legacy_blocked, expected):
    """Pick the tradable custody row and keep the units of older Overview snapshots."""

    client = object.__new__(broker.TinkoffBrokerServer)
    client.accountId = "paper"
    client.server = broker.TKS_SANDBOX_REST_URL
    client.moreDebug = False
    share = {"figi": "FIGI", "ticker": "DEMO", "direction": "Long", "volume": 20, "lots": 2, "blocked": 10}
    portfolio = {"stat": {key: [] for key in broker.TKS_INSTRUMENTS}}
    portfolio["stat"]["Shares"] = [dict(share, lots=5, volume=50, blocked=legacy_blocked)] if legacy_blocked is not None else [
        dict(share, availableLots=0), dict(share, availableLots=1),
    ]
    with patch.object(client, "GetUniqueFIGIs", return_value=["FIGI"]), patch.object(client, "Trade") as trade:
        client.CloseTrades(["DEMO"], portfolio)
        if expected:
            trade.assert_called_once_with(operation="Sell", lots=expected)

        else:
            trade.assert_not_called()


@pytest.mark.parametrize("change", [
    {"direction": "Short"}, {"direction": "Unknown"}, {"lots": -2}, {"volume": -20}, {"lots": 0},
    {"availableLots": 0.5}, {"availableLots": True}, {"availableLots": 3}, {"availableLots": None},
])
def test_RejectInconsistentCloseSnapshot(change):
    """Do not reverse a holding or promote an invalid quantity to a one-lot order."""

    client = object.__new__(broker.TinkoffBrokerServer)
    client.accountId = "paper"
    client.server = broker.TKS_SANDBOX_REST_URL
    client.moreDebug = False
    share = {"figi": "FIGI", "ticker": "DEMO", "direction": "Long", "volume": 20, "lots": 2, "blocked": 0, "availableLots": 1}
    portfolio = {"stat": {key: [] for key in broker.TKS_INSTRUMENTS}}
    portfolio["stat"]["Shares"] = [dict(share, **change)]

    with patch.object(client, "GetUniqueFIGIs", return_value=["FIGI"]), patch.object(client, "Trade") as trade:
        client.CloseTrades(["DEMO"], portfolio)
        trade.assert_not_called()


def test_CloseAfterCancellationAndSeparateCustody(rest_client, monkeypatch):
    """Use released lots after cancellation and keep frozen custody separate from tradable reserves."""

    figi = "TEST-FIGI"
    money = {"currency": "rub", "units": "1", "nano": 0}
    instrument = {"ticker": "DEMO", "figi": figi, "lot": 10, "currency": "rub", "step": 0.01,
                  "currentPrice": {"buy": [], "sell": []}}
    WriteCatalogueCache(Path("cached.json"), {"Shares": {"DEMO": instrument}}, sandbox=False)
    client = broker.TinkoffBrokerServer(None, accountId="paper", defaultCache="cached.json")
    position = {"figi": figi, "quantity": dict(money, units="20"), "instrumentType": "share", "currentPrice": money}
    portfolio = {key: money for key in (
        "totalAmountCurrencies", "totalAmountShares", "totalAmountBonds", "totalAmountEtf", "totalAmountFutures",
    )}
    portfolio["positions"] = [position]
    limits = {"securities": [{"figi": figi, "balance": "1", "blocked": "1"}]}
    orders = [{"orderId": "working", "figi": figi, "direction": "ORDER_DIRECTION_SELL", "lotsRequested": "1",
               "lotsExecuted": "0", "orderType": "ORDER_TYPE_LIMIT", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW",
               "orderDate": "2026-01-01T10:00:00Z", "initialSecurityPrice": money, "currency": "rub"}]
    monkeypatch.setattr(client, "RequestPortfolio", lambda: portfolio)
    monkeypatch.setattr(client, "RequestPositions", lambda: limits)
    monkeypatch.setattr(client, "RequestPendingOrders", lambda: orders)
    monkeypatch.setattr(client, "RequestStopOrders", list)
    monkeypatch.setattr(client, "SearchByFIGI", lambda **kwargs: instrument)
    monkeypatch.setattr(client, "GetUniqueFIGIs", lambda names: [figi])

    def Cancel(orderIDs, **kwargs):
        """Simulate the broker releasing the reserved lot."""

        assert orderIDs == ["working"]
        orders.clear()
        limits["securities"][0].update(balance="2", blocked="0")

    monkeypatch.setattr(client, "CloseOrders", Cancel)
    assert client.Overview()["stat"]["Shares"][0]["availableLots"] == 1

    with patch.object(client, "Trade") as trade:
        client.CloseAllByFIGI(figi)
        trade.assert_called_once_with(operation="Sell", lots=2)

    portfolio["positions"].append(dict(position, blocked=True))
    limits["securities"] = [
        {"figi": figi, "balance": "0", "blocked": "20", "exchangeBlocked": True},
        {"figi": figi, "balance": "20", "blocked": "0", "exchangeBlocked": False},
    ]
    snapshot = client.Overview()
    assert snapshot["stat"]["blockedInstruments"][figi] == 20
    assert [r["availableLots"] for r in snapshot["stat"]["Shares"]] == [2, 0]

    with patch.object(client, "Trade") as trade:
        client.CloseTrades([figi], snapshot)
        trade.assert_called_once_with(operation="Sell", lots=2)
