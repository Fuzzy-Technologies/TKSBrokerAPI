"""Exercise the public portfolio facade at the prepared HTTP boundary without sockets."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from importlib.resources import files
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
import requests
from tinvest_fixtures import ACCOUNT, AccountList, Payload, Record

from tksbrokerapi import tinvest
from tksbrokerapi.account_discovery import AccountSelectionError, SelectionStatus
from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentKind,
    PortfolioSnapshot,
)
from tksbrokerapi.TKSBrokerAPI import TInvest
from tksbrokerapi.transport_errors import (
    RateLimitHeaders,
    TransportError,
    TransportErrorKind,
)

TOKEN = "fixture-token"
ACCOUNT_ID = ACCOUNT["accountId"]


@pytest.mark.parametrize(("sandbox", "environment", "endpoint", "route"), [
    (True, Environment.SANDBOX, "https://sandbox-invest-public-api.tbank.ru/rest", "SandboxService/GetSandboxPortfolio"),
    (False, Environment.LIVE, "https://invest-public-api.tbank.ru/rest", "OperationsService/GetPortfolio"),
])
def test_PublicFacadeReadsPortfolio(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, sandbox: bool,
    environment: Environment, endpoint: str, route: str,
) -> None:
    """Use explicit scope and credentials, verify TLS roots and keep the result usable after close."""

    monkeypatch.setenv("TKS_API_TOKEN", "ambient-token")
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", "ambient-sandbox-token")
    monkeypatch.setenv("TKS_ACCOUNT_ID", "ambient-account")
    monkeypatch.setenv("HTTPS_PROXY", "https://ambient.invalid")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/unused/ambient.pem")
    captured = Record(monkeypatch, Payload("GetPortfolio"), directory=AccountList(ACCOUNT_ID))
    original_send = requests.Session.send
    original_close = requests.Session.close
    bundles: list[Path] = []
    closed: list[requests.Session] = []

    def Send(session: requests.Session, request: requests.PreparedRequest, **options: Any) -> requests.Response:
        """Inspect the final request policy before forwarding to the recording adapter."""

        bundle = Path(options["verify"])
        default_roots = Path(requests.utils.DEFAULT_CA_BUNDLE_PATH).read_bytes()
        packaged_root = files("tksbrokerapi").joinpath("certs", "russian-trusted-root-ca.pem").read_bytes()
        assert bundle.read_bytes() == default_roots + b"\n" + packaged_root, "Broker TLS roots differ"
        assert session.trust_env is False and options["proxies"] == {}, "Ambient proxy activated"
        assert options["allow_redirects"] is False, "Broker credentials could follow a redirect"
        bundles.append(bundle)

        return original_send(session, request, **options)

    def Close(session: requests.Session) -> None:
        """Record actual Requests resource cleanup."""

        closed.append(session)
        original_close(session)

    monkeypatch.setattr(requests.Session, "send", Send)
    monkeypatch.setattr(requests.Session, "close", Close)

    with TInvest(token=TOKEN, accountId=ACCOUNT_ID, sandbox=sandbox) as trader:
        assert TInvest is tinvest.TInvest, "The public entry point must re-export the facade"
        assert captured == [], "Entering the context must not dispatch portfolio requests"
        assert TOKEN not in repr(trader) and ACCOUNT_ID not in repr(trader), "Facade repr exposes private values"
        portfolio = trader.ReadPortfolio()
        assert trader.Selection is not None and trader.Selection.status is SelectionStatus.SELECTED_EXPLICIT
        assert trader.Selection.account == portfolio.account and not trader.Selection.notice

        with pytest.raises(RuntimeError, match="cannot be nested"), trader:
            pytest.fail("A nested context would prematurely close the active session")

    assert len(closed) == 1, "The owned HTTP session must close once"
    assert trader._access._transport is None and trader._access._session is None
    assert trader._access._token is None and not trader._access._headers
    assert len(set(bundles)) == 1 and not bundles[0].parent.exists(), "The session CA directory was not removed"
    assert len(captured) == 2, "Expected discovery once before the portfolio POST"
    discovery, request = captured
    assert discovery.url == f"{endpoint}/tinkoff.public.invest.api.contract.v1.UsersService/GetAccounts"
    assert discovery.method == "POST" and isinstance(discovery.body, bytes)
    assert json.loads(discovery.body) == {"status": "ACCOUNT_STATUS_ALL"}
    assert discovery.headers["Authorization"] == f"Bearer {TOKEN}"
    assert request.method == "POST", "The REST operation requires POST"
    assert request.url == f"{endpoint}/tinkoff.public.invest.api.contract.v1.{route}", "Wrong environment or RPC"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}", "Explicit authentication was not bound"
    assert isinstance(request.body, bytes) and json.loads(request.body) == ACCOUNT, "Unexpected account request"
    assert TOKEN not in caplog.text and ACCOUNT_ID not in caplog.text, "Diagnostics expose private values"
    assert isinstance(portfolio, PortfolioSnapshot), "Facade returned a provider payload instead of a snapshot"
    assert portfolio.account == AccountRef("t-invest", environment, ACCOUNT_ID), "Snapshot has the wrong scope"
    assert portfolio.observed_at.utcoffset() == timedelta(0), "The portfolio clock must use UTC"
    assert isinstance(portfolio.positions, tuple), "Snapshot positions must be immutable"
    holding, currency = portfolio.positions
    assert holding.kind is InstrumentKind.SHARE, "The stock asset class was lost"
    assert holding.instrument.primary.value == "fixture-security", "The native instrument identity was lost"
    assert holding.quantity == Decimal(30) and holding.lots == Decimal(3), "Holdings units changed"
    assert currency.quantity == Decimal("-1.000000002") and currency.lots is None, "Missing lots must stay unknown"

    with pytest.raises(RuntimeError, match="closed"):
        trader.ReadPortfolio()

    with pytest.raises(RuntimeError), trader:
        pytest.fail("The facade must not reopen a closed connector")

    assert len(captured) == 2 and len(closed) == 1, "A closed facade contacted the broker or closed twice"


def test_OpenFacadesKeepIndependentAccountAndCredentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two simultaneously active facades must keep independently bound sessions."""

    captured = Record(monkeypatch, {"positions": []}, directory=AccountList(ACCOUNT_ID, "other-account"))

    with TInvest(token=TOKEN, accountId=ACCOUNT_ID, sandbox=True) as first:
        with TInvest(token="other-token", accountId="other-account", sandbox=True) as second:
            assert first.ReadPortfolio().account.account_id == ACCOUNT_ID, "Opening another facade changed scope"
            assert second.ReadPortfolio().account.account_id == "other-account", "The second facade inherited scope"

        assert first.ReadPortfolio().positions == (), "Closing another facade invalidated the active session"

    assert [json.loads(request.body).get("accountId") for request in captured if isinstance(request.body, bytes)] == [
        None, ACCOUNT_ID, None, "other-account", ACCOUNT_ID,
    ], "Account binding leaked between requests"
    assert [request.headers["Authorization"] for request in captured] == [
        f"Bearer {TOKEN}", f"Bearer {TOKEN}", "Bearer other-token", "Bearer other-token", f"Bearer {TOKEN}",
    ], "Credential binding leaked between requests"


def test_ConstructionDoesNotOpenFilesOrTransport(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent implicit session, certificate, cache or file opens before entering the context."""

    blocked = Mock(side_effect=AssertionError("The facade cannot perform construction I/O"))

    with monkeypatch.context() as patch:
        patch.setattr(tinvest, "TemporaryDirectory", blocked)
        patch.setattr(requests.Session, "__init__", blocked)
        patch.setattr(Path, "open", blocked)
        patch.setattr("builtins.open", blocked)
        trader = TInvest(token=TOKEN, accountId=ACCOUNT_ID, sandbox=True)

        with pytest.raises(RuntimeError, match="with block before using"):
            trader.ReadPortfolio()

        with trader:
            assert trader.Selection is None, "Entering the context must not discover accounts"

    blocked.assert_not_called()


def test_ExplicitModeIsRequired(monkeypatch: pytest.MonkeyPatch) -> None:
    """The presence of a credential must never select an environment."""

    monkeypatch.setenv("TKS_SANDBOX_TOKEN", TOKEN)
    options: dict[str, Any] = {"token": TOKEN, "accountId": ACCOUNT_ID}

    with pytest.raises(TypeError, match="sandbox"):
        TInvest(**options)


@pytest.mark.parametrize("sandbox", [None, 0, 1, "false", "sandbox"])
def test_EnvironmentRejectsNonBooleanValues(sandbox: Any) -> None:
    """Reject coercion that could route a read to a different environment."""

    with pytest.raises(TypeError, match="sandbox must be a boolean"):
        TInvest(token=TOKEN, accountId=ACCOUNT_ID, sandbox=sandbox)


@pytest.mark.parametrize("account_id", ["", "  ", " padded", "a\x00b", 1])
def test_AccountRejectsMissingOrInvalidValues(account_id: Any) -> None:
    """Scope cannot be bound to an empty account or an implicit string conversion."""

    with pytest.raises(ValueError, match="account ID must be non-empty"):
        TInvest(token=TOKEN, accountId=account_id, sandbox=True)


@pytest.mark.parametrize("token", ["", "invalid token", "invalid\r\nsecret", "non-ascii-ä"])
def test_InvalidCredentialDoesNotAcquireResources(monkeypatch: pytest.MonkeyPatch, token: Any) -> None:
    """Validate the provided token before creating trust files or opening HTTP resources."""

    monkeypatch.setenv("TKS_API_TOKEN", TOKEN)
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", TOKEN)
    blocked = Mock(side_effect=AssertionError("An invalid credential reached resource acquisition"))
    monkeypatch.setattr(tinvest, "TemporaryDirectory", blocked)
    monkeypatch.setattr(requests.Session, "__init__", blocked)

    with (
        pytest.raises(RuntimeError, match="^Unable to resolve connector credentials$") as result,
        TInvest(token=token, accountId=ACCOUNT_ID, sandbox=True),
    ):
        pytest.fail("An invalid credential opened a session")

    assert result.value.__context__ is None, "Credential validation retained its internal exception"
    blocked.assert_not_called()


def test_UnsupportedMethodsCannotDispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unsupported facade operation fails locally inside an otherwise usable session."""

    captured = Record(monkeypatch, Payload("GetPortfolio"))

    with TInvest(token=TOKEN, accountId=ACCOUNT_ID, sandbox=True) as trader:
        for operation in ("SearchByTicker", "GetOrderBook", "Overview", "Invoke"):
            with pytest.raises(AttributeError, match=operation):
                getattr(trader, operation)

    assert captured == [], "A capability outside the facade contacted the broker"


@pytest.mark.parametrize(("status", "body", "headers", "kind"), [
    (200, b'{"positions": [], "positions": ["fixture-token"]}', {}, TransportErrorKind.INVALID_PAYLOAD),
    (401, b'{"message": "fixture-token"}', {}, TransportErrorKind.AUTHENTICATION),
    (429, b'{"message": "fixture-token"}', {"Retry-After": "7"}, TransportErrorKind.RATE_LIMIT),
    (307, b'{}', {"Location": "https://alternate.invalid/fixture-token"}, TransportErrorKind.UNEXPECTED_STATUS),
    (None, b'', {}, TransportErrorKind.NETWORK),
])
def test_FailedReadsAreSafeAndNeverReplayed(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, status: int | None,
    body: bytes, headers: dict[str, str], kind: TransportErrorKind,
) -> None:
    """Sanitize provider and transport failures without redirects, retries or route fallback."""

    captured: list[requests.PreparedRequest] = []

    def Reply(
        adapter: requests.adapters.HTTPAdapter, request: requests.PreparedRequest, **options: Any,
    ) -> requests.Response:
        """Return raw wire bytes or a sensitive exception at the last HTTP boundary."""

        captured.append(request)

        assert request.url is not None

        if request.url.endswith(".UsersService/GetAccounts"):
            directory = requests.Response()
            directory.status_code = 200
            directory.url = request.url
            directory._content = json.dumps(AccountList(ACCOUNT_ID)).encode()
            directory._content_consumed = True

            return directory

        if status is None:
            raise requests.ConnectionError(TOKEN, request=request)

        response = requests.Response()
        response.status_code = status
        response.request = request
        response.url = request.url
        response.headers.update(headers)
        response._content = body
        response._content_consumed = True

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Reply)

    with pytest.raises(TransportError) as result, TInvest(token=TOKEN, accountId=ACCOUNT_ID, sandbox=True) as trader:
        trader.ReadPortfolio()

    error = result.value
    assert error.kind is kind and error.status_code == status, "Strict decoding lost the transport outcome"
    assert TOKEN not in str(error) and TOKEN not in caplog.text, "Transport diagnostics expose private values"
    assert error.__context__ is None and error.__cause__ is None, "Transport retained a private exception chain"

    if status == 429:
        assert error.rate_limit == RateLimitHeaders(retry_after=7), "Rate-limit hints were lost"

    assert len(captured) == 2, "Failed read triggered another HTTP request"
    assert (captured[1].url or "").endswith(".SandboxService/GetSandboxPortfolio"), "Failed read changed its route"


def test_ProviderAccountMismatchCannotBecomeAnEmptyPortfolio(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject a valid JSON response for a different account without copying its identity into an error."""

    captured = Record(monkeypatch, {"accountId": "foreign-account", "positions": []}, directory=AccountList(ACCOUNT_ID))

    with (
        pytest.raises(ValueError, match="^T-Invest portfolio account does not match the session$"),
        TInvest(token=TOKEN, accountId=ACCOUNT_ID, sandbox=True) as trader,
    ):
        trader.ReadPortfolio()

    assert len(captured) == 2, "The mismatched account response triggered another request"


@pytest.mark.parametrize(("marker", "expected"), [
    ({"error": "private-message"}, RuntimeError),
    ({"hasNext": True}, ValueError),
    ({"nextCursor": "private-cursor"}, ValueError),
    ({"brokerAccountId": "foreign"}, ValueError),
    ({"positions": [{"instrumentUid": "private-uid", "accountId": "foreign", "quantity": {"units": "1", "nano": 0}}]}, ValueError),
    ({"positions": [{"instrumentUid": "private-uid", "quantity": {"accountId": "foreign", "units": "1", "nano": 0}}]}, ValueError),
])
def test_RejectIncompleteOrForeignPortfolio(
    monkeypatch: pytest.MonkeyPatch, marker: dict[str, Any], expected: type[Exception],
) -> None:
    """Keep foreign holdings and incomplete pages out of a successful public snapshot."""

    sent = Record(monkeypatch, {"accountId": ACCOUNT_ID, "positions": [], **marker}, directory=AccountList(ACCOUNT_ID))

    with pytest.raises(expected) as result, TInvest(token=TOKEN, accountId=ACCOUNT_ID, sandbox=True) as trader:
        trader.ReadPortfolio()

    assert len(sent) == 2, "The client retried a rejected snapshot"
    assert all(value not in str(result.value) for value in ("private-", "foreign", TOKEN)), "Failure disclosed broker data"


def test_OpenFailureRollsBackPrivateFiles(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Remove a partially written trust bundle when context acquisition fails."""

    def WritePartial(directory: str) -> str:
        """Write part of the private bundle and then simulate a local write failure."""

        Path(directory, "ca.pem").write_bytes(b"partial")

        raise OSError("trust bundle unavailable")

    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    monkeypatch.setattr(tinvest, "WriteBankTrustBundle", WritePartial)
    blocked = Mock(side_effect=AssertionError("Acquisition failed before opening a Requests session"))
    monkeypatch.setattr(requests.Session, "__init__", blocked)

    with pytest.raises(OSError, match="trust bundle unavailable"), TInvest(token=TOKEN, sandbox=True) as trader:
        trader.ReadPortfolio()

    assert list(tmp_path.iterdir()) == [], "Failed acquisition left certificate files behind"
    blocked.assert_not_called()


@pytest.mark.parametrize("body_failed", [False, True])
def test_FailedCleanupRemovesBundleAndKeepsDiagnosticsSafe(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, body_failed: bool,
) -> None:
    """Clean up after a transport close failure and preserve any active caller exception."""

    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    original_close = requests.Session.close
    close_calls = []

    def Close(session: requests.Session) -> None:
        """Close actual resources and simulate a later cleanup failure."""

        close_calls.append(session)
        original_close(session)

        raise RuntimeError(TOKEN)

    monkeypatch.setattr(requests.Session, "close", Close)
    Record(monkeypatch, {"positions": []}, directory=AccountList(ACCOUNT_ID))
    failure = ValueError("caller failed")
    expected_error = ValueError if body_failed else RuntimeError
    expected_message = "caller failed" if body_failed else "Unable to release T-Invest transport resources"

    with (
        pytest.raises(expected_error) as result,
        TInvest(token=TOKEN, accountId=ACCOUNT_ID, sandbox=True) as trader,
    ):
        trader.ReadPortfolio()
        assert len(list(tmp_path.iterdir())) == 1, "Context did not acquire the private CA directory"

        if body_failed:
            raise failure

    assert str(result.value) == expected_message, "Cleanup reported a misleading or private error"
    assert result.value.__context__ is None, "Cleanup retained a private exception chain"

    if body_failed:
        assert result.value is failure, "Cleanup replaced the active exception"
        assert result.value.__notes__ == ["Connector cleanup also failed"], "Cleanup failure was lost or exposed details"

    assert len(close_calls) == 1, "The session was not closed exactly once"
    assert list(tmp_path.iterdir()) == [], "Cleanup failure left certificate files behind"


@pytest.mark.parametrize("configured", [False, True])
def test_TokenOnlyOrInjectedAccount(monkeypatch: pytest.MonkeyPatch, configured: bool) -> None:
    """Resolve the token-visible directory once across concurrent reads, independently of process globals."""

    monkeypatch.setattr("builtins.input", Mock(side_effect=AssertionError("Unexpected prompt")))
    monkeypatch.setenv("TKS_ACCOUNT_ID", "ambient-account")
    environment = {"TKS_ACCOUNT_ID": ACCOUNT_ID} if configured else {}
    directory = AccountList(ACCOUNT_ID, "closed", "blocked")
    directory["accounts"][1]["status"] = "ACCOUNT_STATUS_CLOSED"
    directory["accounts"][2]["accessLevel"] = "ACCOUNT_ACCESS_LEVEL_NO_ACCESS"
    directory["accounts"][0]["name"] = "private display label"
    sent = Record(monkeypatch, {"positions": []}, directory=directory)
    facade = TInvest(token=TOKEN, sandbox=True, environ=environment)
    environment["TKS_ACCOUNT_ID"] = "changed"

    with facade, ThreadPoolExecutor(max_workers=4) as executor:
        assert facade.Selection is None and not sent
        replies = [executor.submit(facade.ReadPortfolio) for _ in range(8)]
        snapshots = [reply.result() for reply in replies]

    selection = facade.Selection
    expected = SelectionStatus.SELECTED_EXPLICIT if configured else SelectionStatus.SELECTED_AUTOMATIC
    assert selection is not None and selection.status is expected
    assert selection.directory is not None and len(selection.directory.entries) == 3
    assert selection.account == AccountRef("t-invest", Environment.SANDBOX, ACCOUNT_ID)
    assert all(snapshot.account is selection.account for snapshot in snapshots)
    assert bool(selection.notice) is not configured
    assert all(value not in repr(selection) + selection.notice for value in (TOKEN, ACCOUNT_ID, "private display label"))
    assert len(sent) == 9 and (sent[0].url or "").endswith(".UsersService/GetAccounts")
    assert all(json.loads(request.body or b"{}") == ACCOUNT for request in sent[1:])


@pytest.mark.parametrize(("directory", "requested", "expected"), [
    (AccountList(), None, SelectionStatus.UNAVAILABLE),
    (AccountList("one", "two"), None, SelectionStatus.SELECTION_REQUIRED),
    (AccountList("other"), ACCOUNT_ID, SelectionStatus.UNAVAILABLE),
    (AccountList(ACCOUNT_ID, ACCOUNT_ID), ACCOUNT_ID, SelectionStatus.UNVERIFIED),
    ({**AccountList(ACCOUNT_ID), "nextCursor": "secret"}, ACCOUNT_ID, SelectionStatus.UNVERIFIED),
    ({"accounts": [{"id": ACCOUNT_ID}]}, None, SelectionStatus.UNVERIFIED),
    ({"error": TOKEN}, None, SelectionStatus.UNVERIFIED),
])
def test_FailedSelectionCannotBindOrRetry(
    monkeypatch: pytest.MonkeyPatch, directory: object, requested: str | None, expected: SelectionStatus,
) -> None:
    """Do not discover twice, bind a fallback, expose provider details or prompt for a choice."""

    sent = Record(monkeypatch, {"positions": []}, directory=directory)
    monkeypatch.setattr(tinvest, "OpenTInvestPortfolio", Mock(side_effect=AssertionError("Bound a rejected account")))
    monkeypatch.setattr("builtins.input", Mock(side_effect=AssertionError("Unexpected prompt")))

    with TInvest(token=TOKEN, accountId=requested, sandbox=False) as trader:
        for _ in range(2):
            with pytest.raises(AccountSelectionError) as failure:
                trader.ReadPortfolio()

            assert failure.value.selection is trader.Selection
            assert failure.value.selection.status is expected and failure.value.selection.account is None
            assert failure.value.__context__ is None and failure.value.__cause__ is None
            assert TOKEN not in str(failure.value) and ACCOUNT_ID not in str(failure.value)

    assert len(sent) == 1 and (sent[0].url or "").endswith(".UsersService/GetAccounts")


@pytest.mark.parametrize("status", [307, 401, 429, 503])
def test_DiscoveryFailureIsUnverified(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    """A plausible body on an error status cannot establish the account's identity."""

    sent = Record(monkeypatch, AccountList(ACCOUNT_ID), status=status)

    with pytest.raises(AccountSelectionError) as failure, TInvest(token=TOKEN, sandbox=True) as trader:
        trader.ReadPortfolio()

    assert failure.value.selection.status is SelectionStatus.UNVERIFIED
    assert failure.value.__context__ is None and len(sent) == 1


@pytest.mark.parametrize("value", ["", " ", None, 42])
def test_InvalidConfiguredIdentityIsNeverOmitted(value: Any) -> None:
    """Invalid injected values cannot enable automatic selection."""

    with pytest.raises(ValueError, match="account ID"):
        TInvest(token=TOKEN, sandbox=True, environ={"TKS_ACCOUNT_ID": value})


def test_ExplicitIdWinsAndWrongConfiguredIdCannotFallBack(monkeypatch: pytest.MonkeyPatch) -> None:
    """Validate the selected ID against this token even when another account is available."""

    directory = AccountList(ACCOUNT_ID, "primary")
    directory["accounts"][1]["accessLevel"] = "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS"
    sent = Record(monkeypatch, {"positions": []}, directory=directory)
    env = {"TKS_ACCOUNT_ID": "primary"}

    with TInvest(token=TOKEN, accountId=ACCOUNT_ID, sandbox=True, environ=env) as trader:
        assert trader.ReadPortfolio().account.account_id == ACCOUNT_ID

    assert len(sent) == 2 and isinstance(sent[1].body, bytes) and json.loads(sent[1].body) == ACCOUNT
    directory["accounts"].pop()

    with pytest.raises(AccountSelectionError) as failure, TInvest(token=TOKEN, sandbox=True, environ=env) as stale:
        stale.ReadPortfolio()

    assert failure.value.selection.status is SelectionStatus.UNAVAILABLE
    assert len(sent) == 3 and (sent[-1].url or "").endswith(".UsersService/GetAccounts")


def test_InterruptedDiscoveryCannotReachHoldings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not retry or disclose the provider error, even after another explicit read."""

    reader = Mock(side_effect=requests.ConnectionError(TOKEN))
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", reader)

    with TInvest(token=TOKEN, sandbox=False) as trader:
        for _ in range(2):
            with pytest.raises(AccountSelectionError) as failure:
                trader.ReadPortfolio()

            assert failure.value.selection.status is SelectionStatus.UNVERIFIED
            assert failure.value.__context__ is None and TOKEN not in str(failure.value)

    reader.assert_called_once()


@pytest.mark.parametrize(("status", "headers"), [
    (206, {}), (200, {"Content-Range": "accounts 0-0/2"}), (201, {}),
])
def test_IncompleteHTTPDirectoryCannotProveUniqueness(
    monkeypatch: pytest.MonkeyPatch, status: int, headers: dict[str, str],
) -> None:
    """A complete-looking body on a partial response must not authorize account selection."""

    sent = Record(monkeypatch, {"positions": []}, directory=AccountList(ACCOUNT_ID), status=status, headers=headers)

    with TInvest(token=TOKEN, sandbox=True) as trader:
        for _ in range(2):
            with pytest.raises(AccountSelectionError) as failure:
                trader.ReadPortfolio()

            assert failure.value.selection.status is SelectionStatus.UNVERIFIED

    assert len(sent) == 1, "A partial directory triggered another request"
    assert trader._access._transport is None and trader._access._session is None
    assert trader._access._token is None and not trader._access._headers
