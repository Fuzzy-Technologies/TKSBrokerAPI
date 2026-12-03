"""Exercise the 1.x T-Invest contract at the prepared HTTP request boundary."""

import json
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import UUID

import pytest
import requests

from tksbrokerapi import TKSBrokerAPI as broker


@pytest.fixture
def rest_client(tmp_path, monkeypatch):
    """Provide an isolated cache directory and only synthetic credentials."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TKS_API_TOKEN", "test-token")
    monkeypatch.delenv("TKS_ACCOUNT_ID", raising=False)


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
    ("options", "host", "cache"),
    [
        ({}, "invest-public-api.tbank.ru", "dump.json"),
        ({"sandbox": True}, "sandbox-invest-public-api.tbank.ru", "dump.sandbox.json"),
    ],
)
def test_RouteFromFirstRequest(rest_client, monkeypatch, options, host, cache):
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
        assert request.headers["Authorization"] == "Bearer test-token", "Missing sandbox fixture credentials"
        methods.append(method)

        if method == "GetAccounts":
            assert service == "/rest/tinkoff.public.invest.api.contract.v1.UsersService", "Invalid accounts route"
            assert payload == {}, "GetAccounts must work without an account ID"

            return Reply(request, 200, {"accounts": [account]})

        assert service == "/rest/tinkoff.public.invest.api.contract.v1.InstrumentsService", "Unexpected service"
        assert payload == {"instrumentStatus": "INSTRUMENT_STATUS_UNSPECIFIED"}, "Invalid catalog body"

        return Reply(request, 200, {"instruments": [{"ticker": "DEMO"}]})

    monkeypatch.setattr(requests.Session, "send", Send)
    client = broker.TinkoffBrokerServer(token=None, **options)
    result = client.OverviewAccounts()

    assert client.accountId is None, "A new client should allow account discovery"
    assert result["stat"]["test-id"]["closed"] == "—", "An open account can omit closedDate"
    assert sorted(methods) == sorted([*broker.TKS_INSTRUMENTS, "GetAccounts"]), "Unexpected cold-start traffic"
    assert list(Path.cwd().glob("dump*.json")) == [Path.cwd() / cache], "Incorrect default cache"


def test_AuthenticationErrorIsReturnedOnce(rest_client):
    """Keep the original broker error even though a Requests 401 is falsey."""

    cache = Path("cached.json")
    cache.write_text('{"Shares":{"DEMO":{}}}', encoding="utf-8")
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


def test_OrderRequestsReuseTheirIdOnRetry(rest_client, monkeypatch):
    """Exercise all three order builders without sending an order to any server."""

    cache = Path("cached.json")
    cache.write_text('{"Shares":{"DEMO":{}}}', encoding="utf-8")
    client = broker.TinkoffBrokerServer(token=None, accountId="test-id", defaultCache=str(cache), sandbox=True)
    client.ticker = "DEMO"
    client.pause = 0
    client.retry = 1
    instrument = {"ticker": "DEMO", "figi": "TEST-FIGI", "currency": "rub", "currentPrice": {}}
    monkeypatch.setattr(client, "SearchByTicker", lambda **kwargs: instrument)
    attempts = []

    def Send(session, request, **kwargs):
        """Fail once per logical order and stop before order response processing."""

        attempts.append((request.url, json.loads(request.body)))
        status = 503 if len(attempts) % 2 else 400

        return Reply(request, status, {"code": 3, "message": "simulated refusal"})

    monkeypatch.setattr(requests.Session, "send", Send)
    client.Trade("Buy")
    client.Order("Buy", "Limit", 1, 100.0)
    client.Order("Sell", "Stop", 1, 100.0, 100.0, "SL")

    assert len(attempts) == 6, "Each of the three orders must have two simulated attempts"
    assert attempts[::2] == attempts[1::2], "A retry changed the request or the idempotency key"
    assert [url.rsplit("/", 1)[1] for url, _ in attempts[::2]] == ["PostOrder", "PostOrder", "PostStopOrder"], "Wrong order method"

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
