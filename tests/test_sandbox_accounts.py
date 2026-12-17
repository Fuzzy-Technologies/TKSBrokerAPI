"""Exercise unbound account discovery and sandbox creation through the public HTTP facade."""

import json
from typing import Any

import pytest
import requests
from tinvest_fixtures import PREFIX, AccountList

from tksbrokerapi.account_discovery import AccountDirectory, AccountSelectionError
from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.TKSBrokerAPI import TInvest

TOKEN = "synthetic-sandbox-token"
LIVE_TOKEN = "synthetic-live-token"
LIVE_ID = "configured-live-account"
FIRST = "sandbox-first-id"
SECOND = "sandbox-second-id"
NAME = "Учебный портфель"
DETAIL = "private-provider-detail"
LIST = ("UsersService/GetAccounts", {"status": "ACCOUNT_STATUS_ALL"})
OPEN = ("SandboxService/OpenSandboxAccount", {"name": NAME})
UNNAMED: tuple[str, dict[str, object]] = ("SandboxService/OpenSandboxAccount", {})
PORTFOLIO = ("SandboxService/GetSandboxPortfolio", {"accountId": FIRST})


def _Directory(*identifiers: str, **fields: str) -> dict[str, list[dict[str, str]]]:
    """Make all visible accounts share the same display name, independent of identity."""

    directory = AccountList(*identifiers)

    for row in directory["accounts"]:
        row.update(name=NAME, accessLevel="ACCOUNT_ACCESS_LEVEL_FULL_ACCESS")
        row.update(fields)

    return directory


def _Record(monkeypatch: pytest.MonkeyPatch, *responses: object) -> list[requests.PreparedRequest]:
    """Record each attempt at the last HTTP boundary, including requests whose response is lost."""

    captured: list[requests.PreparedRequest] = []
    replies = iter(responses)

    def Send(adapter: object, request: requests.PreparedRequest, **options: Any) -> requests.Response:
        """Serve one scripted response per actual call without using a socket."""

        captured.append(request)
        payload = next(replies)

        if payload is None:
            raise requests.ConnectionError(DETAIL, request=request)

        response = requests.Response()
        response.status_code = payload if type(payload) is int else 200

        if response.status_code != 200:
            payload = {"message": DETAIL}

        response.request = request
        response.url = request.url or ""
        response.headers["Content-Type"] = "application/json"
        response._content = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        response._content_consumed = True

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Send)

    return captured


def _Calls(
    captured: list[requests.PreparedRequest], *, sandbox: bool = True,
) -> list[tuple[str, dict[str, object]]]:
    """Check scope and credentials on every prepared request before comparing routes and bodies."""

    prefix = PREFIX if sandbox else "https://invest-public-api.tbank.ru/rest/tinkoff.public.invest.api.contract.v1."
    token = TOKEN if sandbox else LIVE_TOKEN
    calls: list[tuple[str, dict[str, object]]] = []

    for request in captured:
        assert request.method == "POST" and request.url and request.url.startswith(prefix)
        assert request.headers["Authorization"] == f"Bearer {token}"
        assert isinstance(request.body, bytes)
        calls.append((request.url.removeprefix(prefix), json.loads(request.body)))

    return calls


def _AssertPrivate(error: Exception, caplog: pytest.LogCaptureFixture) -> None:
    """Keep provider details, names, account IDs and credentials out of public failures."""

    diagnostics = f"{error!s} {error!r} {caplog.text}"
    assert error.__context__ is None and error.__cause__ is None

    for value in (TOKEN, LIVE_TOKEN, LIVE_ID, FIRST, SECOND, NAME, DETAIL):
        assert value not in diagnostics


@pytest.mark.parametrize("configured", [False, True])
def test_OpenTwoAccountsWithoutSelection(monkeypatch: pytest.MonkeyPatch, configured: bool) -> None:
    """Open from an empty directory, observe external closure and never select or close by name."""

    monkeypatch.setenv("TKS_SANDBOX_TOKEN", TOKEN)
    monkeypatch.delenv("TKS_API_TOKEN", raising=False)
    monkeypatch.delenv("TKS_ACCOUNT_ID", raising=False)
    settings = {"TKS_SANDBOX_TOKEN": TOKEN, "TKS_API_TOKEN": LIVE_TOKEN, "TKS_ACCOUNT_ID": LIVE_ID}
    empty, one, both = _Directory(), _Directory(FIRST), _Directory(FIRST, SECOND)
    closed = _Directory(FIRST, SECOND)
    closed["accounts"][0]["status"] = "ACCOUNT_STATUS_CLOSED"
    captured = _Record(
        monkeypatch, empty, empty, {"accountId": FIRST}, one, one, {"accountId": SECOND}, both, both, closed,
    )

    with TInvest(sandbox=True, environ=settings if configured else None) as trader:
        assert captured == []
        initial = trader.GetAccounts()
        assert isinstance(initial, AccountDirectory) and initial.complete and initial.entries == ()
        assert initial.environment is Environment.SANDBOX and initial.provider == "t-invest"
        assert _Calls(captured) == [LIST]
        first = trader.OpenSandboxAccount(name=NAME)
        second = trader.OpenSandboxAccount(name=NAME)
        assert first == AccountRef("t-invest", Environment.SANDBOX, FIRST)
        assert second == AccountRef("t-invest", Environment.SANDBOX, SECOND)
        opened = trader.GetAccounts()
        refreshed = trader.GetAccounts()
        assert [entry.account for entry in opened.entries] == [first, second]
        assert all(entry.is_open and entry.name == NAME for entry in opened.entries)
        assert [entry.account for entry in refreshed.entries if entry.is_open] == [second]
        assert trader.Selection is None

    assert _Calls(captured) == [LIST, LIST, OPEN, LIST, LIST, OPEN, LIST, LIST, LIST]


def test_OpenPreservesBoundPortfolio(monkeypatch: pytest.MonkeyPatch) -> None:
    """Listing and an unnamed open must leave the existing explicit portfolio binding intact."""

    one, both = _Directory(FIRST), _Directory(FIRST, SECOND)
    portfolio: dict[str, list[object]] = {"positions": []}
    captured = _Record(monkeypatch, one, portfolio, one, one, {"accountId": SECOND}, both, both, portfolio)

    with TInvest(sandbox=True, token=TOKEN, accountId=FIRST) as trader:
        selected = trader.ReadPortfolio().account
        selection = trader.Selection
        assert selection is not None and selection.account == selected
        assert len(trader.GetAccounts().entries) == 1
        assert trader.OpenSandboxAccount() == AccountRef("t-invest", Environment.SANDBOX, SECOND)
        assert len(trader.GetAccounts().entries) == 2
        assert trader.Selection == selection
        assert trader.ReadPortfolio().account == selected

    assert _Calls(captured) == [LIST, PORTFOLIO, LIST, LIST, UNNAMED, LIST, LIST, PORTFOLIO]


def test_OpenAfterEmptyPortfolioDiscovery(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refresh discovery without overriding the first failed portfolio decision from ADR 0011."""

    one = _Directory(FIRST)
    del one["accounts"][0]["name"]
    captured = _Record(monkeypatch, _Directory(), _Directory(), {"accountId": FIRST}, one, one, one, {"positions": []})

    with TInvest(sandbox=True, token=TOKEN) as trader:
        with pytest.raises(AccountSelectionError) as initial:
            trader.ReadPortfolio()

        account = trader.OpenSandboxAccount(name=NAME)
        assert account == AccountRef("t-invest", Environment.SANDBOX, FIRST)
        assert trader.GetAccounts().entries[0].account == account
        assert trader.Selection is initial.value.selection

        with pytest.raises(AccountSelectionError) as repeated:
            trader.ReadPortfolio()

        assert repeated.value.selection is initial.value.selection

    assert _Calls(captured) == [LIST, LIST, OPEN, LIST, LIST]

    with TInvest(sandbox=True, token=TOKEN, accountId=account.account_id) as bound:
        assert bound.ReadPortfolio().account == account

    assert _Calls(captured) == [LIST, LIST, OPEN, LIST, LIST, LIST, PORTFOLIO]


def test_LiveListingRejectsOpening(monkeypatch: pytest.MonkeyPatch) -> None:
    """Forbid sandbox creation locally while preserving live read-only discovery."""

    captured = _Record(monkeypatch, AccountList(LIVE_ID))
    credentials = {"TKS_SANDBOX_TOKEN": TOKEN, "TKS_API_TOKEN": LIVE_TOKEN}

    with TInvest(sandbox=False, environ=credentials) as trader:
        with pytest.raises(ValueError):
            trader.OpenSandboxAccount(name=NAME)

        assert captured == []
        listing = trader.GetAccounts()
        assert listing.environment is Environment.LIVE
        assert listing.entries[0].account == AccountRef("t-invest", Environment.LIVE, LIVE_ID)
        assert trader.Selection is None

    assert _Calls(captured, sandbox=False) == [LIST]


@pytest.mark.parametrize(("sandbox", "other"), [
    (True, {"TKS_API_TOKEN": LIVE_TOKEN}), (False, {"TKS_SANDBOX_TOKEN": TOKEN}),
])
def test_NoCrossEnvironmentFallback(monkeypatch: pytest.MonkeyPatch, sandbox: bool, other: dict[str, str]) -> None:
    """An opposite-mode credential cannot make discovery available."""

    captured = _Record(monkeypatch)

    with pytest.raises(RuntimeError), TInvest(sandbox=sandbox, environ=other) as trader:
        trader.GetAccounts()

    assert captured == []


@pytest.mark.parametrize("name", ["", " ", " padded", "padded ", "bad\nname", "bad\ud800", True, 42])
def test_RejectInvalidNameBeforeDiscovery(monkeypatch: pytest.MonkeyPatch, name: Any) -> None:
    """Reject invalid user input even before the preflight read."""

    captured = _Record(monkeypatch)

    with TInvest(sandbox=True, token=TOKEN) as trader, pytest.raises(ValueError):
        trader.OpenSandboxAccount(name=name)

    assert captured == []


@pytest.mark.parametrize("opening", [False, True])
@pytest.mark.parametrize("invalid", [None, {"message": DETAIL}, {"accounts": None}, _Directory(FIRST, FIRST)])
def test_UnavailableDirectoryBlocksWrites(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, opening: bool, invalid: object,
) -> None:
    """An unreadable or ambiguous directory cannot prove that the token has zero accounts."""

    captured = _Record(monkeypatch, invalid)

    with TInvest(sandbox=True, token=TOKEN) as trader, pytest.raises(RuntimeError, match="directory") as failure:
        if opening:
            trader.OpenSandboxAccount(name=NAME)

        else:
            trader.GetAccounts()

    _AssertPrivate(failure.value, caplog)
    assert _Calls(captured) == [LIST]


@pytest.mark.parametrize("receipt", [
    None, {}, {"accountId": None}, {"accountId": 42}, {"accountId": " padded"}, {"accountId": FIRST},
    {"accountId": SECOND, "message": DETAIL}, b'{"accountId":"sandbox-first-id","accountId":"sandbox-second-id"}',
])
def test_AmbiguousReceiptCannotClaimNewAccount(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, receipt: object,
) -> None:
    """Even a single new ID with the requested name cannot repair a missing or ambiguous receipt."""

    captured = _Record(monkeypatch, _Directory(FIRST), receipt, _Directory(FIRST, SECOND))

    with TInvest(sandbox=True, token=TOKEN) as trader, pytest.raises(RuntimeError, match="unresolved") as failure:
        trader.OpenSandboxAccount(name=NAME)

    _AssertPrivate(failure.value, caplog)
    assert _Calls(captured) in ([LIST, OPEN], [LIST, OPEN, LIST])


@pytest.mark.parametrize(("source", "prior"), [
    ("listing", [_Directory(FIRST)]),
    ("portfolio", [_Directory(FIRST), {"positions": []}]),
    ("verified", [_Directory(), {"accountId": FIRST}, _Directory(FIRST)]),
    ("unconfirmed", [_Directory(), {"accountId": FIRST}, None]),
    ("preflight", [_Directory(FIRST), None]),
    ("postflight", [_Directory(), {"accountId": SECOND}, _Directory(FIRST, SECOND)]),
])
def test_PreviouslySeenIdCannotBecomeNew(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, source: str, prior: list[object],
) -> None:
    """An empty preflight cannot erase a prior observation or a receipt whose verification failed."""

    captured = _Record(monkeypatch, *prior, _Directory(), {"accountId": FIRST}, _Directory(FIRST))

    with TInvest(sandbox=True, token=TOKEN) as trader:
        if source == "listing":
            assert trader.GetAccounts().entries[0].account.account_id == FIRST

        elif source == "portfolio":
            assert trader.ReadPortfolio().account.account_id == FIRST

        elif source in {"unconfirmed", "preflight"}:
            with pytest.raises(RuntimeError, match="unresolved"):
                trader.OpenSandboxAccount(name=NAME)

        else:
            expected = SECOND if source == "postflight" else FIRST
            assert trader.OpenSandboxAccount(name=NAME).account_id == expected

        assert len(captured) == len(prior)
        selection = trader.Selection

        with pytest.raises(RuntimeError, match="unresolved") as failure:
            trader.OpenSandboxAccount(name=NAME)

        assert trader.Selection is selection

    _AssertPrivate(failure.value, caplog)
    assert _Calls(captured)[len(prior):] in ([LIST, OPEN], [LIST, OPEN, LIST])


def test_AccountObservationsStayInOneContext(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two concurrent clients must not share account history, even with the same token."""

    captured = _Record(monkeypatch, _Directory(FIRST), _Directory(), {"accountId": FIRST}, _Directory(FIRST))

    with TInvest(sandbox=True, token=TOKEN) as observer, TInvest(sandbox=True, token=TOKEN) as creator:
        assert observer.GetAccounts().entries[0].account.account_id == FIRST
        assert creator.OpenSandboxAccount(name=NAME).account_id == FIRST

    assert _Calls(captured) == [LIST, LIST, OPEN, LIST]


@pytest.mark.parametrize("after", [
    None, 403, {"message": DETAIL}, _Directory(), _Directory(SECOND), _Directory(FIRST, FIRST),
    _Directory(FIRST, name=DETAIL), AccountList(FIRST),
    _Directory(FIRST, status="ACCOUNT_STATUS_CLOSED"), _Directory(FIRST, accessLevel="ACCOUNT_ACCESS_LEVEL_NO_ACCESS"),
    _Directory(FIRST, closedDate="2021-01-01T00:00:00Z"),
])
def test_RequireVerifiedOpenAccount(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, after: object,
) -> None:
    """A returned ID must resolve to a unique accessible open row before it reaches the caller."""

    captured = _Record(monkeypatch, _Directory(), {"accountId": FIRST}, after)

    with TInvest(sandbox=True, token=TOKEN) as trader, pytest.raises(RuntimeError, match="unresolved") as failure:
        trader.OpenSandboxAccount(name=NAME)

    _AssertPrivate(failure.value, caplog)
    assert _Calls(captured) == [LIST, OPEN, LIST]


@pytest.mark.parametrize(("status", "diagnostic"), [
    (403, "rejected"), (408, "unresolved"), (499, "unresolved"), (503, "unresolved"),
])
def test_NoReplayAfterHttpFailure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, status: int, diagnostic: str,
) -> None:
    """Distinguish a definite refusal from a lost outcome without resending the mutation."""

    captured = _Record(monkeypatch, _Directory(), status)

    with TInvest(sandbox=True, token=TOKEN) as trader, pytest.raises(RuntimeError, match=diagnostic) as failure:
        trader.OpenSandboxAccount(name=NAME)

    _AssertPrivate(failure.value, caplog)
    assert _Calls(captured) == [LIST, OPEN]
