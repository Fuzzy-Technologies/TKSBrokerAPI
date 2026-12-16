"""Exercise explicit sandbox closure and bounded read-only confirmation using prepared HTTP requests."""

from decimal import Decimal
from typing import Any
from unittest.mock import Mock

import pytest
import requests
from test_sandbox_accounts import (
    DETAIL,
    FIRST,
    LIST,
    LIVE_ID,
    LIVE_TOKEN,
    PORTFOLIO,
    SECOND,
    TOKEN,
    _AssertPrivate,
    _Calls,
    _Directory,
    _Record,
)
from tinvest_fixtures import AccountList

from tksbrokerapi.account_discovery import AccountSelectionError
from tksbrokerapi.connectors.contract import AccountRef, ConnectorSession, Environment
from tksbrokerapi.TKSBrokerAPI import TInvest

CLOSE = ("SandboxService/CloseSandboxAccount", {"accountId": SECOND})
CLOSE_FIRST = ("SandboxService/CloseSandboxAccount", {"accountId": FIRST})
IMPORTED = "already-present-id"
CLOSED = "ACCOUNT_STATUS_CLOSED"
NEW = "ACCOUNT_STATUS_NEW"
DENIED = "ACCOUNT_ACCESS_LEVEL_NO_ACCESS"
READ_ONLY = "ACCOUNT_ACCESS_LEVEL_READ_ONLY"


def _Target(**fields: str) -> dict[str, list[dict[str, str]]]:
    """Change B independently while leaving A accessible with the same name."""

    directory = _Directory(FIRST, SECOND)
    directory["accounts"][1].update(fields)

    return directory


def _Pause(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Observe reconciliation delays without waiting for the provider."""

    pause = Mock()
    monkeypatch.setattr("tksbrokerapi.connectors.tinvest.sandbox_close.sleep", pause)

    return pause


@pytest.mark.parametrize("removed", [True, False])
def test_CloseOnlyExplicitAccount(monkeypatch: pytest.MonkeyPatch, removed: bool) -> None:
    """Verify removal or a closed row while preserving both unrelated accounts across a reorder."""

    before = _Directory(FIRST, SECOND, IMPORTED)
    before["accounts"][2]["accessLevel"] = READ_ONLY
    after = _Directory(IMPORTED, FIRST) if removed else _Directory(IMPORTED, FIRST, SECOND)
    after["accounts"][0]["accessLevel"] = READ_ONLY

    if not removed:
        after["accounts"][2]["status"] = CLOSED

    captured = _Record(monkeypatch, before, {}, after, after)
    credentials = {"TKS_SANDBOX_TOKEN": TOKEN, "TKS_API_TOKEN": LIVE_TOKEN, "TKS_ACCOUNT_ID": LIVE_ID}

    with TInvest(sandbox=True, environ=credentials) as trader:
        trader.CloseSandboxAccount(accountId=SECOND)
        assert trader.Selection is None, "Closing an account selected a portfolio"
        current = trader.GetAccounts()
        assert current.complete and current.environment is Environment.SANDBOX, "Directory scope changed"
        assert {row.account.account_id for row in current.entries if row.is_open} == {FIRST, IMPORTED}, "Wrong survivors"

    assert _Calls(captured) == [LIST, CLOSE, LIST, LIST], "Unexpected request before or after client teardown"


def test_ClosePreservesOtherPortfolio(monkeypatch: pytest.MonkeyPatch) -> None:
    """A bound portfolio must not authorize a different close or lose its session afterward."""

    both = _Directory(FIRST, SECOND)
    portfolio = {"accountId": FIRST, "positions": []}
    captured = _Record(monkeypatch, both, portfolio, both, {}, _Directory(FIRST), portfolio)

    with TInvest(sandbox=True, token=TOKEN, accountId=FIRST) as trader:
        bound = trader.ReadPortfolio().account
        selected = trader.Selection
        assert selected is not None and selected.account == bound, "Expected an explicit binding"
        trader.CloseSandboxAccount(accountId=SECOND)
        assert trader.Selection == selected, "Closing B changed the unrelated selection"
        assert trader.ReadPortfolio().account == bound, "The surviving portfolio was replaced"

    assert _Calls(captured) == [LIST, PORTFOLIO, LIST, CLOSE, LIST, PORTFOLIO], "Unexpected portfolio or mutation"


def test_CloseGuardIsPerAccount(monkeypatch: pytest.MonkeyPatch) -> None:
    """A confirmed closure cannot be replayed or prevent a separate explicit closure of another ID."""

    one = _Directory(FIRST)
    captured = _Record(monkeypatch, _Directory(FIRST, SECOND), {}, one, one, {}, _Directory())

    with TInvest(sandbox=True, token=TOKEN) as trader:
        trader.CloseSandboxAccount(accountId=SECOND)

        with pytest.raises(RuntimeError):
            trader.CloseSandboxAccount(accountId=SECOND)

        trader.CloseSandboxAccount(accountId=FIRST)

    assert _Calls(captured) == [LIST, CLOSE, LIST, LIST, CLOSE_FIRST, LIST], "An old attempt affected a different ID"


@pytest.mark.parametrize("explicit", [False, True])
def test_CloseRetiresSelectedPortfolio(monkeypatch: pytest.MonkeyPatch, explicit: bool) -> None:
    """A new sole survivor must never silently replace the closed explicit or inferred account."""

    remaining = _Directory(SECOND)
    captured = _Record(
        monkeypatch, _Directory(FIRST), {"positions": []}, _Directory(FIRST, SECOND), {}, remaining, remaining, remaining,
    )

    with TInvest(sandbox=True, token=TOKEN, accountId=FIRST if explicit else None) as trader:
        assert trader.ReadPortfolio().account.account_id == FIRST, "The intended account was not selected"
        trader.CloseSandboxAccount(accountId=FIRST)
        assert trader.Selection is not None and trader.Selection.account is None, "A closed account remained selected"
        assert trader.GetAccounts().entries[0].account.account_id == SECOND, "Directory transport was closed"

        with pytest.raises(AccountSelectionError):
            trader.ReadPortfolio()

    assert _Calls(captured) == [LIST, PORTFOLIO, LIST, CLOSE_FIRST, LIST, LIST], "The client rebound after closure"

    with TInvest(sandbox=True, token=TOKEN, accountId=SECOND) as fresh, pytest.raises(RuntimeError, match="verify"):
        fresh.CloseSandboxAccount(accountId=FIRST)

    assert _Calls(captured)[6:] == [LIST], "The stale ID targeted a different account"


def test_UncertainCloseRetiresSelectedPortfolio(monkeypatch: pytest.MonkeyPatch) -> None:
    """A lost response makes the old binding unsafe, even when another accessible account remains."""

    remaining = _Directory(SECOND)
    captured = _Record(monkeypatch, _Directory(FIRST), {"positions": []}, _Target(), None, remaining, remaining)

    with TInvest(sandbox=True, token=TOKEN) as trader:
        trader.ReadPortfolio()

        with pytest.raises(RuntimeError, match="unresolved"):
            trader.CloseSandboxAccount(accountId=FIRST)

        assert trader.Selection is not None and trader.Selection.account is None, "Uncertain binding remained usable"
        assert trader.GetAccounts().complete, "A lost response disabled read-only reconciliation"

        with pytest.raises(AccountSelectionError):
            trader.ReadPortfolio()

    assert _Calls(captured) == [LIST, PORTFOLIO, LIST, CLOSE_FIRST, LIST, LIST], "The client rebound after response loss"


@pytest.mark.parametrize("acknowledged", [False, True])
def test_CleanupFailurePreservesCloseOutcome(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, acknowledged: bool,
) -> None:
    """Retire the real session before simulating an error in local cleanup."""

    release = ConnectorSession.Close
    failed = Mock(side_effect=OSError(DETAIL))

    def Release(session: ConnectorSession) -> None:
        """Release resources normally so the injected error leaves no open files."""

        release(session)
        failed()

    monkeypatch.setattr(ConnectorSession, "Close", Release)
    directory = _Directory(FIRST)
    captured = _Record(monkeypatch, directory, {"positions": []}, directory, {} if acknowledged else None, _Directory())
    diagnostic = "retired" if acknowledged else "unresolved"
    confirmed = False

    with pytest.raises(RuntimeError, match=diagnostic) as failure, TInvest(sandbox=True, token=TOKEN) as trader:
        trader.ReadPortfolio()
        trader.CloseSandboxAccount(accountId=FIRST)
        confirmed = True

    assert confirmed is acknowledged, "Local cleanup replaced the broker outcome"
    assert trader.Selection is not None and trader.Selection.account is None, "The retired binding was retained"

    if not acknowledged:
        assert failure.value.__notes__ == ["Connector cleanup also failed"], "Lost the secondary cleanup failure"

    failed.assert_called_once_with()
    _AssertPrivate(failure.value, caplog)
    assert _Calls(captured) == [LIST, PORTFOLIO, LIST, CLOSE_FIRST, LIST], "Cleanup repeated a broker operation"


@pytest.mark.parametrize("explicit", [False, True])
def test_StaleDirectoryCannotRestoreClosedId(monkeypatch: pytest.MonkeyPatch, explicit: bool) -> None:
    """A delayed stale listing must not bind an already retired ID on the first portfolio read."""

    one = _Directory(FIRST)
    captured = _Record(monkeypatch, one, {}, _Directory(), one)

    with TInvest(sandbox=True, token=TOKEN, accountId=FIRST if explicit else None) as trader:
        trader.CloseSandboxAccount(accountId=FIRST)

        with pytest.raises(AccountSelectionError):
            trader.ReadPortfolio()

    assert _Calls(captured) == [LIST, CLOSE_FIRST, LIST, LIST], "The retired account was used for a portfolio read"


@pytest.mark.parametrize("acknowledged", [False, True])
def test_ClosedIdCannotReceiveAnotherDeposit(monkeypatch: pytest.MonkeyPatch, acknowledged: bool) -> None:
    """Do not fund a retired ID, even when a later directory still advertises full access."""

    both = _Directory(FIRST, SECOND)
    reported = {"currency": "rub", "units": "2500", "nano": 500_000_000}
    captured = _Record(
        monkeypatch, both, {} if acknowledged else None, _Directory(FIRST), both,
        both, {"accountId": SECOND}, {"balance": reported}, {"accountId": SECOND, "money": [reported]},
    )

    with TInvest(sandbox=True, token=TOKEN) as trader:
        if acknowledged:
            trader.CloseSandboxAccount(accountId=SECOND)

        else:
            with pytest.raises(RuntimeError, match="unresolved"):
                trader.CloseSandboxAccount(accountId=SECOND)

        assert len(trader.GetAccounts().entries) == 2

        with pytest.raises(RuntimeError, match="close"):
            trader.SandboxPayIn(accountId=SECOND, amount=Decimal("2500.50"))

    assert _Calls(captured) == [LIST, CLOSE, LIST, LIST]


def test_ContextExitOnlyReleasesLocalResources(monkeypatch: pytest.MonkeyPatch) -> None:
    """Account closure requires an explicit call inside an active context."""

    captured = _Record(monkeypatch, _Directory(FIRST))
    trader = TInvest(sandbox=True, token=TOKEN, accountId=FIRST)

    with pytest.raises(RuntimeError):
        trader.CloseSandboxAccount(accountId=FIRST)

    with trader:
        assert trader.GetAccounts().entries[0].is_open, "Expected an open account"

    with pytest.raises(RuntimeError):
        trader.CloseSandboxAccount(accountId=FIRST)

    assert _Calls(captured) == [LIST], "Local session teardown closed a provider account"


def test_LiveModeNeverCloses(monkeypatch: pytest.MonkeyPatch) -> None:
    """The presence of both credentials must not enable sandbox writes in live mode."""

    captured = _Record(monkeypatch)
    credentials = {"TKS_API_TOKEN": LIVE_TOKEN, "TKS_SANDBOX_TOKEN": TOKEN}

    with TInvest(sandbox=False, environ=credentials) as trader, pytest.raises(ValueError):
        trader.CloseSandboxAccount(accountId=SECOND)

    assert not captured, "Live mode reached the broker"


@pytest.mark.parametrize(("positional", "options"), [
    ((), {}), ((FIRST,), {}), ((), {"account_id": FIRST}),
])
def test_CloseRequiresKeyword(
    monkeypatch: pytest.MonkeyPatch, positional: tuple[Any, ...], options: dict[str, Any],
) -> None:
    """Even an automatically selected account cannot supply the explicit close argument."""

    captured = _Record(monkeypatch, _Directory(FIRST), {"positions": []})

    with TInvest(sandbox=True, token=TOKEN) as trader:
        trader.ReadPortfolio()

        with pytest.raises(TypeError):
            trader.CloseSandboxAccount(*positional, **options)

    assert _Calls(captured) == [LIST, PORTFOLIO], "An implicit target authorized discovery or a write"


@pytest.mark.parametrize("identifier", [
    None, "", " ", " padded", "padded ", "bad\nvalue", "bad\ud800", True, 1, [SECOND],
    AccountRef("t-invest", Environment.LIVE, SECOND), AccountRef("other", Environment.SANDBOX, SECOND),
])
def test_InvalidIdentifierStopsLocally(monkeypatch: pytest.MonkeyPatch, identifier: Any) -> None:
    """Reject malformed IDs and foreign references before any discovery."""

    captured = _Record(monkeypatch)

    with TInvest(sandbox=True, token=TOKEN, accountId=FIRST) as trader, pytest.raises((ValueError, TypeError)):
        trader.CloseSandboxAccount(accountId=identifier)

    assert not captured, "Invalid input reached the transport"


@pytest.mark.parametrize("before", [
    None, 403, 503, {}, _Directory(), _Directory(FIRST), _Directory(SECOND.upper()), _Directory(SECOND, SECOND),
    _Directory(SECOND, FIRST, FIRST), AccountList(SECOND), _Target(status=CLOSED), _Target(status=NEW),
    _Target(accessLevel=DENIED), _Target(accessLevel=READ_ONLY), _Target(closedDate="2021-01-01T00:00:00Z"),
    _Target(provider="other"), _Target(environment="live"), _Target() | {"hasNext": True},
    _Target() | {"error": DETAIL}, _Target() | {"nextPageToken": "more"},
])
def test_FreshWriteAccessRequired(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, before: object,
) -> None:
    """A previous full listing cannot bypass a changed, unreadable or incomplete directory."""

    captured = _Record(monkeypatch, _Directory(FIRST, SECOND), before)

    with TInvest(sandbox=True, token=TOKEN, accountId=SECOND) as trader:
        assert trader.GetAccounts().complete, "The initial control directory was incomplete"

        with pytest.raises(RuntimeError, match="verify") as failure:
            trader.CloseSandboxAccount(accountId=SECOND)

    _AssertPrivate(failure.value, caplog)
    assert _Calls(captured) == [LIST, LIST], "A stale or foreign observation authorized a close"


def test_TransportSetupFailureIsPrivate(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A local transport setup failure cannot reveal private paths or imply a submitted close."""

    captured = _Record(monkeypatch)
    monkeypatch.setattr("tksbrokerapi.tinvest._PortfolioTransport", Mock(side_effect=OSError(DETAIL)))

    with TInvest(sandbox=True, token=TOKEN) as trader, pytest.raises(RuntimeError, match="verify") as failure:
        trader.CloseSandboxAccount(accountId=SECOND)

    _AssertPrivate(failure.value, caplog)
    assert not captured, "A failed transport initialization reached the broker"


@pytest.mark.parametrize("delay", [1, 2])
def test_DelayedDirectoryConverges(monkeypatch: pytest.MonkeyPatch, delay: int) -> None:
    """Allow at most two pauses between fresh observations without replaying the close."""

    both = _Directory(FIRST, SECOND)
    captured = _Record(monkeypatch, both, {}, *([both] * delay), _Directory(FIRST))

    with TInvest(sandbox=True, token=TOKEN) as trader:
        close = trader.CloseSandboxAccount
        pause = _Pause(monkeypatch)
        assert close(accountId=SECOND) is None, "The directory eventually confirmed removal"

    assert _Calls(captured) == [LIST, CLOSE, *([LIST] * (delay + 1))], "A delayed observation replayed a write"
    assert pause.call_count == delay, "Expected a bounded delay only between reads"
    assert all(0 < call.args[0] <= 1 for call in pause.call_args_list), "Unexpected delay budget"


def test_TransientReadFailureDoesNotReplayClose(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resume read-only reconciliation after a lost directory response."""

    captured = _Record(monkeypatch, _Target(), {}, None, _Target(status=CLOSED))

    with TInvest(sandbox=True, token=TOKEN) as trader:
        close = trader.CloseSandboxAccount
        pause = _Pause(monkeypatch)
        close(accountId=SECOND)

    pause.assert_called_once()
    assert _Calls(captured) == [LIST, CLOSE, LIST, LIST], "A failed confirmation caused another mutation"


@pytest.mark.parametrize("after", [
    None, 403, 503, {}, _Directory(), _Directory(IMPORTED), _Directory(FIRST, FIRST), _Target(),
    _Target(status=NEW), _Target(accessLevel=DENIED), _Target(status=CLOSED, accessLevel=DENIED),
    _Target(status=CLOSED, accessLevel=READ_ONLY),
    _Directory(FIRST, status=CLOSED), _Directory(FIRST, accessLevel=READ_ONLY), _Directory(FIRST, accessLevel=DENIED),
    _Directory(FIRST) | {"partial": True}, _Directory(FIRST) | {"error": DETAIL},
])
def test_InsufficientEvidenceRemainsUnresolved(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, after: object,
) -> None:
    """Omitted survivors, inaccessible rows and failed final reads cannot prove a close."""

    captured = _Record(monkeypatch, _Directory(FIRST, SECOND), {}, after, after, after)

    with TInvest(sandbox=True, token=TOKEN) as trader:
        close = trader.CloseSandboxAccount
        _Pause(monkeypatch)

        with pytest.raises(RuntimeError, match="unresolved") as failure:
            close(accountId=SECOND)

        attempts = len(captured)

        with pytest.raises(RuntimeError):
            close(accountId=SECOND)

        assert len(captured) == attempts, "A second attempt reached the broker"

    _AssertPrivate(failure.value, caplog)
    assert "GetAccounts" in str(failure.value), "Missing read-only recovery instructions"
    calls = _Calls(captured)
    assert 3 <= len(calls) <= 5 and calls == [LIST, CLOSE, *([LIST] * (len(calls) - 2))], "Unsafe reconciliation"


@pytest.mark.parametrize("reply", [
    None, 408, 499, 500, 503, b"", b"null", b"[]", b"{", {"message": DETAIL}, {"accountId": SECOND},
    {"error": DETAIL}, {"code": 0}, {"success": True},
])
def test_AmbiguousCloseCannotBeReplayed(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, reply: object,
) -> None:
    """Even removal from the directory cannot prove who acted when the receipt was lost or malformed."""

    captured = _Record(monkeypatch, _Directory(FIRST, SECOND), reply, _Directory(FIRST))

    with TInvest(sandbox=True, token=TOKEN) as trader:
        with pytest.raises(RuntimeError, match="unresolved") as failure:
            trader.CloseSandboxAccount(accountId=SECOND)

        with pytest.raises(RuntimeError):
            trader.CloseSandboxAccount(accountId=SECOND)

    _AssertPrivate(failure.value, caplog)
    assert "GetAccounts" in str(failure.value), "The caller needs a safe follow-up action"
    assert _Calls(captured) == [LIST, CLOSE, LIST], "Expected one write and a single conclusive follow-up read"


@pytest.mark.parametrize(("status", "partial"), [(201, False), (204, False), (206, False), (200, True)])
def test_EmptyObjectRequiresCompleteHttpSuccess(
    monkeypatch: pytest.MonkeyPatch, status: int, partial: bool,
) -> None:
    """An empty JSON object alone is insufficient on a partial or unexpected HTTP status."""

    captured = _Record(monkeypatch, _Directory(SECOND), {}, _Directory())
    send = requests.adapters.HTTPAdapter.send

    def Reply(adapter: requests.adapters.HTTPAdapter, request: requests.PreparedRequest, **options: Any) -> requests.Response:
        """Keep the receipt body identical while varying only the HTTP evidence."""

        response = send(adapter, request, **options)

        if (request.url or "").endswith(CLOSE[0]):
            response.status_code = status

            if partial:
                response.headers["Content-Range"] = "bytes 0-1/4"

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Reply)

    with TInvest(sandbox=True, token=TOKEN) as trader, pytest.raises(RuntimeError, match="unresolved"):
        trader.CloseSandboxAccount(accountId=SECOND)

    assert _Calls(captured) == [LIST, CLOSE, LIST], "An invalid response ended or repeated the mutation"


@pytest.mark.parametrize("status", [400, 401, 403, 404, 409, 429])
def test_DefiniteRejectionPreservesPortfolio(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, status: int,
) -> None:
    """A definitive refusal leaves a selected account open without a second close attempt."""

    account = _Directory(FIRST)
    captured = _Record(monkeypatch, account, {"positions": []}, account, status, {"positions": []})

    with TInvest(sandbox=True, token=TOKEN) as trader:
        selected = trader.ReadPortfolio().account

        with pytest.raises(RuntimeError, match="rejected") as failure:
            trader.CloseSandboxAccount(accountId=FIRST)

        assert trader.ReadPortfolio().account == selected, "A rejected close cleared the portfolio"

    _AssertPrivate(failure.value, caplog)
    assert _Calls(captured) == [LIST, PORTFOLIO, LIST, CLOSE_FIRST, PORTFOLIO], "A rejection retried the operation"


def test_NewIntentAfterDefiniteRefusal(monkeypatch: pytest.MonkeyPatch) -> None:
    """An explicit new attempt after a refusal must independently verify current permissions."""

    both = _Directory(FIRST, SECOND)
    captured = _Record(monkeypatch, both, 403, _Target(accessLevel=READ_ONLY), both, {}, _Directory(FIRST))

    with TInvest(sandbox=True, token=TOKEN) as trader:
        with pytest.raises(RuntimeError, match="rejected"):
            trader.CloseSandboxAccount(accountId=SECOND)

        with pytest.raises(RuntimeError, match="verify"):
            trader.CloseSandboxAccount(accountId=SECOND)

        trader.CloseSandboxAccount(accountId=SECOND)

    assert _Calls(captured) == [LIST, CLOSE, LIST, LIST, CLOSE, LIST], "A refusal bypassed a fresh permissions check"


def test_ClosedAccountCannotResumePositionReads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never rebind a shared read to the sole survivor after explicit closure."""

    positions = {"accountId": FIRST, "limitsLoadingInProgress": False, "money": [], "blocked": []}
    captured = _Record(monkeypatch, _Directory(FIRST), positions, _Directory(FIRST, SECOND), {}, _Directory(SECOND))

    with TInvest(sandbox=True, token=TOKEN, accountId=FIRST) as client:
        assert client.ReadPositions().value is not None, "A complete positions response was lost"
        client.CloseSandboxAccount(accountId=FIRST)

        with pytest.raises(AccountSelectionError):
            client.ReadPositions()

    read = ("SandboxService/GetSandboxPositions", {"accountId": FIRST})
    assert _Calls(captured) == [LIST, read, LIST, CLOSE_FIRST, LIST], "A retired binding performed another read"


def test_RetiredPortfolioDoesNotRecreateTransport(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject reads before recreating the HTTP session and trust bundle."""

    captured = _Record(
        monkeypatch, _Directory(FIRST), {"positions": []}, _Directory(FIRST), {}, _Directory(),
    )

    with TInvest(sandbox=True, token=TOKEN, accountId=FIRST) as client:
        client.ReadPortfolio()
        client.CloseSandboxAccount(accountId=FIRST)
        transport = Mock(side_effect=AssertionError("Retired account reopened its transport"))
        monkeypatch.setattr("tksbrokerapi.tinvest._PortfolioTransport", transport)

        for read in (client.ReadPortfolio, client.ReadPositions):
            with pytest.raises(AccountSelectionError):
                read()

    transport.assert_not_called()
    assert _Calls(captured) == [LIST, PORTFOLIO, LIST, CLOSE_FIRST, LIST], "A retired account dispatched a read"
