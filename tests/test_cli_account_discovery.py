"""Exercise command selection and account discovery at a synthetic HTTP boundary."""

import json
import sys
from collections.abc import Iterator
from io import StringIO
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

from instrument_cache_fixtures import WriteCatalogueCache
from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi import UniLogger

_READ = {
    "id": "native-101", "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY",
    "name": "PRIVATE_ALIAS",
}
_FULL = dict(_READ, id="native-202", accessLevel="ACCOUNT_ACCESS_LEVEL_FULL_ACCESS")
_CLOSED = dict(_FULL, id="native-303", status="ACCOUNT_STATUS_CLOSED")
_DENIED = dict(_FULL, id="native-404", accessLevel="ACCOUNT_ACCESS_LEVEL_NO_ACCESS")
_SINGLE = {"accounts": [_READ]}
_BOTH = {"accounts": [_FULL, _READ]}
_CALL = "/tinkoff.public.invest.api.contract.v1.UsersService/GetAccounts"


@pytest.fixture
def streams(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[StringIO, StringIO]]:
    """Keep both catalogues local and capture CLI channels without any interactive fallback."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TKS_API_TOKEN", "SYNTHETIC_TOKEN")
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", "SYNTHETIC_TOKEN_SANDBOX")
    monkeypatch.delenv("TKS_ACCOUNT_ID", raising=False)

    for path in ("dump.json", "dump.sandbox.json"):
        WriteCatalogueCache(Path(path), sandbox="sandbox" in path)

    stdout, stderr = StringIO(), StringIO()
    stdin = Mock()
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(UniLogger.streamHandler, "stream", stdout)

    yield stdout, stderr

    stdin.read.assert_not_called()
    stdin.readline.assert_not_called()
    assert "SYNTHETIC_TOKEN" not in stdout.getvalue() + stderr.getvalue(), "credential reached the console"


def _Reply(payload: object, status: int = 200) -> requests.Response:
    """Simulate both successful and hostile provider envelopes."""

    response = requests.Response()
    response.status_code = status
    response._content = payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    return response


def _Run(monkeypatch: pytest.MonkeyPatch, streams: tuple[StringIO, StringIO], *args: str) -> object:
    """Exercise the actual parser and command dispatcher."""

    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", *args])
    monkeypatch.setattr(sys, "stdout", streams[0])
    monkeypatch.setattr(sys, "stderr", streams[1])

    return pytest.raises(SystemExit, broker.Main).value.code


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("visible", [_READ, _FULL])
def test_OneAccessibleAccount(
    monkeypatch: pytest.MonkeyPatch, streams: tuple[StringIO, StringIO], sandbox: bool, visible: dict[str, str],
) -> None:
    """One visible open account selects the same ID on the same origin, regardless of trading rights."""

    stdout, stderr = streams
    limits: dict[str, list[object]] = {"money": [], "blocked": [], "blockedGuarantee": []}
    send = Mock(side_effect=[_Reply({"accounts": [_CLOSED, visible, _DENIED]}), _Reply(limits)])
    monkeypatch.setattr(requests.Session, "send", send)
    flags = ["--sandbox"] if sandbox else []
    assert _Run(monkeypatch, streams, "--limits", *flags) == 0, "withdrawal limits failed"
    first, second = [call.args[0] for call in send.call_args_list]
    origin = broker.TKS_SANDBOX_REST_URL if sandbox else broker.TKS_PRODUCTION_REST_URL
    expected = "Bearer SYNTHETIC_TOKEN_SANDBOX" if sandbox else "Bearer SYNTHETIC_TOKEN"
    assert first.headers["Authorization"] == second.headers["Authorization"] == expected, "Wrong read credential"
    assert first.url == origin + _CALL, "discovery escaped the selected environment"
    assert json.loads(first.body) == {"status": "ACCOUNT_STATUS_ALL"}, "discovery filtered the account list"
    assert second.url == origin + "/tinkoff.public.invest.api.contract.v1.OperationsService/GetWithdrawLimits"
    assert json.loads(second.body) == {"accountId": visible["id"]}, "wrong stable ID on the bound request"
    assert stderr.getvalue().count("Auto-selected") == 1, "expected one decision"
    assert visible["id"] not in stderr.getvalue() and visible["name"] not in stderr.getvalue(), "unsafe notice"
    assert "Auto-selected" not in stdout.getvalue(), "notice contaminated the report"


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("action", ["deals", "limits"])
@pytest.mark.parametrize(("level", "patch", "status", "headers"), [
    pytest.param("wire", {}, 200, {}, id="complete"),
    pytest.param("wire", {}, 206, {}, id="partial-status"),
    pytest.param("wire", {}, 200, {"Content-Range": "items 0-0/2"}, id="partial-header"),
    pytest.param("wire", {"hasNext": True, "nextCursor": "next"}, 200, {}, id="continuation"),
    pytest.param("wire", {"code": 13}, 200, {}, id="error-envelope"),
    pytest.param("wire", {"accountId": "foreign-id"}, 200, {}, id="foreign-envelope"),
    pytest.param("row", {"isPartial": True}, 200, {}, id="partial-row"),
    pytest.param("row", {"brokerAccountId": "foreign-id"}, 200, {}, id="foreign-row"),
])
def test_LegacyReportRequiresCompleteAccountResponse(
    monkeypatch: pytest.MonkeyPatch, streams: tuple[StringIO, StringIO], sandbox: bool, action: str,
    level: str, patch: dict[str, object], status: int, headers: dict[str, str],
) -> None:
    """Publish only a complete result for the chosen account and preserve a previous report on failure."""

    payment = {"currency": "rub", "units": "100", "nano": 0}

    if action == "deals":
        row = {"state": "OPERATION_STATE_EXECUTED", "operationType": "OPERATION_TYPE_INPUT",
               "date": "2026-01-05T12:00:00Z", "figi": "", "quantity": "0", "payment": payment}
        payload = {"operations": [row]}
        flags = ["--deals", "2026-01-05", "2026-01-05"]
        method = "GetOperations"

    else:
        row = payment
        payload = {"money": [row], "blocked": [], "blockedGuarantee": []}
        flags = ["--limits"]
        method = "GetWithdrawLimits"

    (payload if level == "wire" else row).update(patch)
    response = _Reply(payload, status)
    response.headers.update(headers)
    send = Mock(side_effect=[_Reply(_BOTH), response])
    monkeypatch.setattr(requests.Session, "send", send)
    result = Path("legacy.md")
    result.write_text("previous evidence", encoding="utf-8")
    account = _READ["id"]
    args = ["--account-id", account, "--output", str(result), "--more", "--verbosity", "10", *flags]

    if sandbox:
        args.append("--sandbox")

    complete = status == 200 and not (headers or patch)
    expected = 0 if complete else 68
    assert _Run(monkeypatch, streams, *args) == expected, "The CLI misclassified the response"
    first, second = [call.args[0] for call in send.call_args_list]
    origin = broker.TKS_SANDBOX_REST_URL if sandbox else broker.TKS_PRODUCTION_REST_URL
    token = "Bearer SYNTHETIC_TOKEN_SANDBOX" if sandbox else "Bearer SYNTHETIC_TOKEN"
    assert first.url == origin + _CALL and first.headers["Authorization"] == second.headers["Authorization"] == token
    assert second.url == origin + "/tinkoff.public.invest.api.contract.v1.OperationsService/" + method
    assert json.loads(second.body)["accountId"] == account, "The report used the other visible account"
    assert ("All operations were finished success" in streams[0].getvalue()) is complete
    report = result.read_text(encoding="utf-8")

    if complete:
        assert "100.00" in report and "previous evidence" not in report

    else:
        assert report == "previous evidence", "An incomplete response overwrote the prior report"


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("count", [999, 1000])
def test_DealsReportRejectsSaturatedRange(
    monkeypatch: pytest.MonkeyPatch, streams: tuple[StringIO, StringIO], sandbox: bool, count: int,
) -> None:
    """Preserve the previous report when GetOperations may have truncated the range."""

    row = {"state": "OPERATION_STATE_EXECUTED", "operationType": "OPERATION_TYPE_INPUT",
           "date": "2026-01-05T12:00:00Z", "figi": "", "quantity": "0",
           "payment": {"currency": "rub", "units": "1", "nano": 0}}
    send = Mock(side_effect=[_Reply(_BOTH), _Reply({"operations": [dict(row, id=str(n)) for n in range(count)]})])
    monkeypatch.setattr(requests.Session, "send", send)
    report = Path("deals.md")
    report.write_bytes(b"previous deals evidence\n")
    args = ["--account-id", _READ["id"], "--output", str(report), "--deals", "2026-01-05", "2026-01-05"]

    if sandbox:
        args.append("--sandbox")

    if count == 999:
        assert _Run(monkeypatch, streams, *args) == 0
        assert "rub: +999.00" in report.read_text(encoding="utf-8")
    else:
        assert _Run(monkeypatch, streams, *args) == 68
        assert report.read_bytes() == b"previous deals evidence\n"

    assert send.call_count == 2


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("fault", ["duplicate-currency", "negative-reserve", "out-of-range-nano"])
def test_WithdrawalReportPreservesPreviousFileOnInvalidAmounts(
    monkeypatch: pytest.MonkeyPatch, streams: tuple[StringIO, StringIO], sandbox: bool, fault: str,
) -> None:
    """Reject contradictory balances before printing or replacing a withdrawal report."""

    payload = {
        "money": [{"currency": "rub", "units": "200", "nano": 200_000_001}],
        "blocked": [{"currency": "rub", "units": "13", "nano": 500_000_000}],
        "blockedGuarantee": [{"currency": "rub", "units": "0", "nano": 0}],
    }

    if fault == "duplicate-currency":
        payload["money"].append({"currency": "RUB", "units": "19", "nano": 0})
    elif fault == "negative-reserve":
        payload["blocked"][0].update(units="0", nano=-500_000_000)
    else:
        payload["blockedGuarantee"][0]["nano"] = 1_000_000_000

    send = Mock(side_effect=[_Reply(_BOTH), _Reply(payload)])
    monkeypatch.setattr(requests.Session, "send", send)
    report = Path("withdrawal.md")
    report.write_bytes(b"previous withdrawal evidence\n")
    args = ["--account-id", _READ["id"], "--output", str(report), "--limits"]

    if sandbox:
        args.append("--sandbox")

    assert _Run(monkeypatch, streams, *args) == 68
    assert report.read_bytes() == b"previous withdrawal evidence\n"
    assert "Available for withdrawal" not in streams[0].getvalue()
    assert send.call_count == 2


@pytest.mark.parametrize("command", ["--limits", "--accounts"])
def test_KeepTokenAcrossReads(
    monkeypatch: pytest.MonkeyPatch, streams: tuple[StringIO, StringIO], command: str,
) -> None:
    """Ambient HTTP credentials must never replace the token that defines the directory."""

    lookup = Mock(return_value=("ambient", "private"))
    replies = [_Reply(_SINGLE), _Reply({"money": [], "blocked": [], "blockedGuarantee": []})]
    send = Mock(side_effect=replies)
    monkeypatch.setattr(requests.sessions, "get_netrc_auth", lookup)
    monkeypatch.setattr(requests.Session, "send", send)

    assert _Run(monkeypatch, streams, command, "--sandbox", "--token", "explicit-fixture") == 0
    expected = 1 if command == "--accounts" else 2
    headers = [call.args[0].headers["Authorization"] for call in send.call_args_list]
    assert headers == ["Bearer explicit-fixture"] * expected, "The selected token changed between requests"
    lookup.assert_not_called()


@pytest.mark.parametrize("second", ["private-one", "private-two"])
def test_RejectRepeatedSelector(
    monkeypatch: pytest.MonkeyPatch, streams: tuple[StringIO, StringIO], second: str,
) -> None:
    """An explicit selector must never be silently replaced before validation."""

    client = Mock()
    monkeypatch.setattr(broker, "TinkoffBrokerServer", client)
    args = ("--overview", "--account-id", "private-one", f"--account-id={second}")

    assert _Run(monkeypatch, streams, *args) == 2, "Repeated account selector reached the dispatcher"
    client.assert_not_called()
    assert "--account-id" in streams[1].getvalue() and "private-" not in streams[1].getvalue(), "Unsafe parser error"


@pytest.mark.parametrize(("closed", "expected"), [
    ("1970-01-01T00:00:00.0Z", "—"), ("1970-01-01T00:00:00.000000000+00:00", "—"),
    ("1970-01-01T00:00:00.000000001Z", "1970-01-01 00:00:00"),
    ("2026-03-01T00:00:00Z", "2026-03-01 00:00:00"),
])
def test_ReportedClosureMatchesDiscovery(closed: str, expected: str) -> None:
    """Only the exact epoch sentinel denotes an absent close, including fractional zeros."""

    details = broker._AccountDetails(dict(_READ if expected == "—" else _CLOSED, closedDate=closed))

    assert details["closed"] == expected, "The report lost a closure or presented an unset date as real"


@pytest.mark.parametrize(("configured", "explicit", "expected"), [
    (None, None, "native-101"), ("native-202", None, "native-202"), ("native-202", "native-101", "native-101"),
])
def test_AccountPrecedenceAndMachineOutput(
    monkeypatch: pytest.MonkeyPatch, streams: tuple[StringIO, StringIO],
    configured: str | None, explicit: str | None, expected: str,
) -> None:
    """Explicit and configured selectors choose by ID. Automatic selection leaves stdout untouched."""

    stdout, stderr = streams
    send = Mock(return_value=_Reply(_BOTH if configured else _SINGLE))
    monkeypatch.setattr(requests.Session, "send", send)
    seen = []

    def Overview(client: broker.TinkoffBrokerServer, **kwargs: object) -> None:
        """Record the selected account independently of the synthetic report bytes."""

        seen.append(client.accountId)
        print('{"positions":[]}')

    monkeypatch.setattr(broker.TinkoffBrokerServer, "Overview", Overview)

    if configured is not None:
        monkeypatch.setenv("TKS_ACCOUNT_ID", configured)

    flags = ["--account-id", explicit] if explicit is not None else []
    assert _Run(monkeypatch, streams, "--overview", *flags) == 0
    send.assert_called_once()
    assert seen == [expected], "the wrong account reached the report"
    assert stdout.getvalue() == '{"positions":[]}\n', "report bytes changed"
    assert bool(stderr.getvalue()) == (configured is None), "unexpected selection notice"


@pytest.mark.parametrize(("payload", "status", "configured", "explicit", "reason"), [
    ({"accounts": []}, 200, None, None, "No accessible"),
    ({"accounts": [_DENIED, _CLOSED]}, 200, None, None, "No accessible"),
    (_BOTH, 200, None, None, "Multiple accounts"),
    (_SINGLE, 200, "native-202", None, "No accessible"),
    (_SINGLE, 200, "native-101", "missing", "No accessible"),
    (_SINGLE, 200, "native-101", "", "No accessible"),
    (_SINGLE, 200, None, "PRIVATE_ALIAS", "No accessible"),
    ({"accounts": [_CLOSED, _READ]}, 200, None, _CLOSED["id"], "No accessible"),
    ({"accounts": [_DENIED, _READ]}, 200, None, _DENIED["id"], "No accessible"),
    ({"accounts": [_READ, _READ]}, 200, None, _READ["id"], "verified"),
    ({"accounts": [dict(_READ, status="unknown")]}, 200, None, None, "verified"),
    (dict(_SINGLE, nextPageToken="PRIVATE_ALIAS"), 200, None, None, "verified"),
    (dict(_SINGLE, code=16, message="SYNTHETIC_TOKEN"), 200, None, None, "verified"),
    (b'{"accounts":[], "accounts":[]}', 200, None, None, "verified"),
    (_SINGLE, 206, None, None, "verified"),
    (_SINGLE, 302, None, None, "verified"),
    (_SINGLE, 403, None, None, "verified"),
    (_SINGLE, 429, None, None, "verified"),
    (_SINGLE, 503, None, None, "verified"),
])
def test_NoFallbackOrPortfolio(
    monkeypatch: pytest.MonkeyPatch, streams: tuple[StringIO, StringIO], payload: object,
    status: int, configured: str | None, explicit: str | None, reason: str,
) -> None:
    """Stop once before portfolio I/O with one safe diagnostic, even for an apparently usable error body."""

    stdout, stderr = streams
    send = Mock(return_value=_Reply(payload, status))
    overview = Mock()
    monkeypatch.setattr(requests.Session, "send", send)
    monkeypatch.setattr(broker.TinkoffBrokerServer, "Overview", overview)

    if configured is not None:
        monkeypatch.setenv("TKS_ACCOUNT_ID", configured)

    flags = ["--account-id", explicit] if explicit is not None else []
    expected = {302: 60, 403: 65, 429: 69, 503: 71}.get(status, 68 if reason == "verified" else 6)
    assert _Run(monkeypatch, streams, "--sandbox", "--overview", *flags) == expected
    send.assert_called_once()
    overview.assert_not_called()
    assert stdout.getvalue() == "", "failure reached the report stream"
    assert reason in stderr.getvalue() and len(stderr.getvalue().splitlines()) == 1
    assert not any(private in stderr.getvalue() for private in ("native-", "PRIVATE_ALIAS", "missing"))


def test_RangedDirectory(monkeypatch: pytest.MonkeyPatch, streams: tuple[StringIO, StringIO]) -> None:
    """A 200 response with a partial range cannot prove uniqueness."""

    response = _Reply(_SINGLE)
    response.headers["Content-Range"] = "accounts 0-0/2"
    send = Mock(return_value=response)
    overview = Mock()
    monkeypatch.setattr(requests.Session, "send", send)
    monkeypatch.setattr(broker.TinkoffBrokerServer, "Overview", overview)
    assert _Run(monkeypatch, streams, "--sandbox", "--overview") == 68
    send.assert_called_once()
    overview.assert_not_called()
    assert streams[0].getvalue() == "" and "verified" in streams[1].getvalue()


def test_SelectedUserInfoOnly(monkeypatch: pytest.MonkeyPatch, streams: tuple[StringIO, StringIO]) -> None:
    """Reuse discovery for the report. Never request another account's margin."""

    send = Mock(return_value=_Reply({"accounts": [_FULL, _READ, _CLOSED, _DENIED]}))
    monkeypatch.setattr(requests.Session, "send", send)
    margin = Mock(return_value={})
    monkeypatch.setattr(broker.TinkoffBrokerServer, "Overview", Mock(return_value={}))
    monkeypatch.setattr(broker.TinkoffBrokerServer, "RequestMarginStatus", margin)
    monkeypatch.setattr(broker.TinkoffBrokerServer, "RequestUserInfo", Mock(return_value={}))
    monkeypatch.setattr(broker.TinkoffBrokerServer, "RequestTariffLimits", Mock(return_value={}))
    assert _Run(monkeypatch, streams, "--sandbox", "--user-info", "--account-id", _READ["id"]) == 0
    send.assert_called_once()
    margin.assert_called_once_with(accountId=_READ["id"])
    report = Path("user-info.md").read_text(encoding="utf-8")
    assert _READ["id"] in report and all(row["id"] not in report for row in (_FULL, _CLOSED, _DENIED))


@pytest.mark.parametrize(("args", "method", "account"), [
    (("--list", "--overview"), "ShowInstrumentsInfo", None),
    (("--buy", "--ticker", "DEMO"), "Buy", "configured"),
    (("--sell", "--ticker", "DEMO", "--account-id", "selected"), "Sell", "selected"),
])
def test_NoImplicitTradingOrDiscovery(
    monkeypatch: pytest.MonkeyPatch, streams: tuple[StringIO, StringIO], args: tuple[str, ...],
    method: str, account: str | None,
) -> None:
    """Neither an unselected report nor a trading action may acquire a discovered account."""

    send = Mock()
    seen = []

    def Record(client: broker.TinkoffBrokerServer, **kwargs: object) -> None:
        """Observe only the intended action with all order and read traffic disabled."""

        seen.append((client.accountId, getattr(client, "_cli_account_read", False)))

    monkeypatch.setattr(requests.Session, "send", send)
    monkeypatch.setattr(broker.TinkoffBrokerServer, method, Record)

    if account is not None:
        monkeypatch.setenv("TKS_ACCOUNT_ID", "configured")

    assert _Run(monkeypatch, streams, *args) == 0, "A supported command was not dispatched"
    send.assert_not_called()
    assert seen == [(account, False)], "The action acquired an unexpected account binding"



@pytest.mark.parametrize("options", [(), ("--sandbox",)])
@pytest.mark.parametrize("directory", [
    {"accounts": [_READ, _FULL, dict(_READ, status="ACCOUNT_STATUS_CLOSED")]},
    {"accounts": [_FULL, _FULL]},
    {"accounts": [_READ], "hasNext": True},
    {"accounts": [_READ, dict(_FULL, accessLevel="unknown")]},
    {"accounts": [None]},
    {"unrelated": []},
])
def test_RejectAmbiguousListBeforeExport(
    monkeypatch: pytest.MonkeyPatch, streams: tuple[StringIO, StringIO], options: tuple[str, ...], directory: dict,
) -> None:
    """Keep the previous report intact when a directory cannot support a complete listing."""

    send = Mock(return_value=_Reply(directory))
    monkeypatch.setattr(requests.Session, "send", send)
    target = Path("directory.md")
    target.write_text("previous verified report", encoding="utf-8")
    status = _Run(monkeypatch, streams, *options, "--accounts", "--html", "--output", str(target))
    assert status == 68 and streams[1].getvalue().startswith("68 CONNECTOR_INVALID_RESPONSE"), "Unverified list accepted"
    assert target.read_text(encoding="utf-8") == "previous verified report", "A bad directory overwrote the report"
    assert not target.with_suffix(".html").exists(), "A bad directory produced HTML"
    assert "PRIVATE_ALIAS" not in "".join(stream.getvalue() for stream in streams), "Unverified account reached output"
    send.assert_called_once()


def test_ListOnly(monkeypatch: pytest.MonkeyPatch, streams: tuple[StringIO, StringIO]) -> None:
    """Listing accounts needs no selector even when the configured one is unavailable."""

    send = Mock(return_value=_Reply({"accounts": []}))
    monkeypatch.setenv("TKS_ACCOUNT_ID", "missing")
    monkeypatch.setattr(requests.Session, "send", send)
    assert _Run(monkeypatch, streams, "--accounts") == 0
    send.assert_called_once()
    assert json.loads(send.call_args.args[0].body) == {}, "legacy list request changed"
    assert not streams[1].getvalue(), "list-only command attempted selection"


@pytest.mark.parametrize("origin", [broker.TKS_PRODUCTION_REST_URL, broker.TKS_SANDBOX_REST_URL + ".invalid"])
def test_RejectChangedOrigin(
    monkeypatch: pytest.MonkeyPatch, streams: tuple[StringIO, StringIO], origin: str,
) -> None:
    """A changed endpoint must fail before even the directory request."""

    client = broker.TinkoffBrokerServer(token="SYNTHETIC_TOKEN", sandbox=True)
    client.server = origin
    send = Mock()
    monkeypatch.setattr(requests.Session, "send", send)
    monkeypatch.setattr(broker, "TinkoffBrokerServer", Mock(return_value=client))
    assert _Run(monkeypatch, streams, "--sandbox", "--deals") == 6
    send.assert_not_called()
    assert "verified" in streams[1].getvalue()


def test_DiscoveryNetworkFailure(monkeypatch: pytest.MonkeyPatch, streams: tuple[StringIO, StringIO]) -> None:
    """No HTTP fallback, sensitive exception text or change to the original client's retry policy."""

    client = broker.TinkoffBrokerServer(token="SYNTHETIC_TOKEN", accountId="previous", sandbox=True)
    retries = client.retry
    send = Mock(side_effect=requests.ConnectionError("SYNTHETIC_TOKEN"))
    monkeypatch.setattr(requests.Session, "send", send)
    monkeypatch.setattr(broker, "TinkoffBrokerServer", Mock(return_value=client))
    assert _Run(monkeypatch, streams, "--sandbox", "--deals") == 61
    send.assert_called_once()
    assert client.retry == retries and client.accountId == "previous"
    assert streams[0].getvalue() == "" and "verified" in streams[1].getvalue()


def test_OverviewTakesPriority(monkeypatch: pytest.MonkeyPatch, streams: tuple[StringIO, StringIO]) -> None:
    """Dispatch only the first matching report, keeping its selected output and binding private."""

    send = Mock(return_value=_Reply(_SINGLE))
    overview = Mock()
    buy = Mock()
    client = broker.TinkoffBrokerServer(token="SYNTHETIC_TOKEN", accountId="stale", sandbox=True)
    monkeypatch.setattr(requests.Session, "send", send)
    monkeypatch.setattr(client, "Overview", overview)
    monkeypatch.setattr(client, "Buy", buy)
    monkeypatch.setattr(broker, "TinkoffBrokerServer", Mock(return_value=client))
    flags = ("--overview-orders", "--overview-calendar", "--output", "chosen.md")
    assert _Run(monkeypatch, streams, "--sandbox", *flags) == 0
    send.assert_called_once()
    overview.assert_called_once_with(show=True, details="orders")
    buy.assert_not_called()
    assert client.accountId == _READ["id"] and client.overviewOrdersFile == "chosen.md"


@pytest.mark.parametrize("dates", [("invalid",), ("today", "yesterday"), ("1", "2", "3")])
def test_InvalidDealsDoNotDiscover(
    monkeypatch: pytest.MonkeyPatch, streams: tuple[StringIO, StringIO], dates: tuple[str, ...],
) -> None:
    """Reject malformed date arguments locally before account discovery."""

    send = Mock()
    monkeypatch.setattr(requests.Session, "send", send)
    assert _Run(monkeypatch, streams, "--deals", *dates) == 2
    send.assert_not_called()
