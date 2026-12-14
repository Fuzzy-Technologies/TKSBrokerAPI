"""Exercise the public portfolio facade at the prepared HTTP boundary without sockets."""

import json
from datetime import timedelta
from decimal import Decimal
from importlib.resources import files
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
import requests
from tinvest_fixtures import ACCOUNT, Payload, Record

from tksbrokerapi import tinvest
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
    monkeypatch.setenv("TKS_ACCOUNT_ID", "ambient-account")
    monkeypatch.setenv("HTTPS_PROXY", "https://ambient.invalid")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/unused/ambient.pem")
    captured = Record(monkeypatch, Payload("GetPortfolio"))
    original_send = requests.Session.send
    original_close = requests.Session.close
    bundles: list[Path] = []
    closed: list[requests.Session] = []

    def Send(session: requests.Session, request: requests.PreparedRequest, **options: Any) -> requests.Response:
        """Inspect the final request policy before forwarding to the recording adapter."""

        bundle = Path(options["verify"])
        default_roots = Path(requests.certs.where()).read_bytes()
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

        with pytest.raises(RuntimeError, match="cannot be nested"), trader:
            pytest.fail("A nested context would prematurely close the active session")

    assert len(closed) == 1, "The owned HTTP session must close once"
    assert len(bundles) == 1 and not bundles[0].parent.exists(), "The session CA directory was not removed"
    assert len(captured) == 1, "The facade must send one portfolio POST per read"
    request = captured[0]
    assert request.method == "POST", "The REST operation requires POST"
    assert request.url == f"{endpoint}/tinkoff.public.invest.api.contract.v1.{route}", "Wrong environment or RPC"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}", "Explicit authentication was not bound"
    assert json.loads(request.body) == ACCOUNT, "The request must carry only the bound account"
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

    assert len(captured) == len(closed) == 1, "A closed facade contacted the broker or closed twice"


def test_OpenFacadesKeepIndependentAccountAndCredentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two simultaneously active facades must keep independently bound sessions."""

    captured = Record(monkeypatch, {"positions": []})

    with TInvest(token=TOKEN, accountId=ACCOUNT_ID, sandbox=True) as first:
        with TInvest(token="other-token", accountId="other-account", sandbox=True) as second:
            assert first.ReadPortfolio().account.account_id == ACCOUNT_ID, "Opening another facade changed scope"
            assert second.ReadPortfolio().account.account_id == "other-account", "The second facade inherited scope"

        assert first.ReadPortfolio().positions == (), "Closing another facade invalidated the active session"

    assert [json.loads(request.body)["accountId"] for request in captured] == [
        ACCOUNT_ID, "other-account", ACCOUNT_ID,
    ], "Account binding leaked between requests"
    assert [request.headers["Authorization"] for request in captured] == [
        f"Bearer {TOKEN}", "Bearer other-token", f"Bearer {TOKEN}",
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

    blocked.assert_not_called()


@pytest.mark.parametrize("missing", ["token", "accountId", "sandbox"])
def test_ScopeAndCredentialAreRequired(missing: str) -> None:
    """Omitting an argument cannot select a default account, credential or environment."""

    options: dict[str, Any] = {"token": TOKEN, "accountId": ACCOUNT_ID, "sandbox": True}
    del options[missing]

    with pytest.raises(TypeError, match=missing):
        TInvest(**options)


@pytest.mark.parametrize("sandbox", [None, 0, 1, "false", "sandbox"])
def test_EnvironmentRejectsNonBooleanValues(sandbox: Any) -> None:
    """Reject coercion that could route a read to a different environment."""

    with pytest.raises(TypeError, match="sandbox must be a boolean"):
        TInvest(token=TOKEN, accountId=ACCOUNT_ID, sandbox=sandbox)


@pytest.mark.parametrize("account_id", [None, "", "  ", 1])
def test_AccountRejectsMissingOrInvalidValues(account_id: Any) -> None:
    """Scope cannot be bound to an empty account or an implicit string conversion."""

    with pytest.raises(ValueError, match="account ID must be non-empty"):
        TInvest(token=TOKEN, accountId=account_id, sandbox=True)


@pytest.mark.parametrize("token", [None, "", "invalid token", "invalid\r\nsecret", "non-ascii-ä"])
def test_InvalidCredentialDoesNotAcquireResources(monkeypatch: pytest.MonkeyPatch, token: Any) -> None:
    """Validate the provided token before creating trust files or opening HTTP resources."""

    monkeypatch.setenv("TKS_API_TOKEN", TOKEN)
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

    assert len(captured) == 1, "Failed read triggered another HTTP request"
    assert captured[0].url.endswith(".SandboxService/GetSandboxPortfolio"), "Failed read changed its route"


def test_ProviderAccountMismatchCannotBecomeAnEmptyPortfolio(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject a valid JSON response for a different account without copying its identity into an error."""

    captured = Record(monkeypatch, {"accountId": "foreign-account", "positions": []})

    with (
        pytest.raises(ValueError, match="^T-Invest portfolio account does not match the session$"),
        TInvest(token=TOKEN, accountId=ACCOUNT_ID, sandbox=True) as trader,
    ):
        trader.ReadPortfolio()

    assert len(captured) == 1, "The mismatched account response triggered another request"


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

    sent = Record(monkeypatch, {"accountId": ACCOUNT_ID, "positions": [], **marker})

    with pytest.raises(expected) as result, TInvest(token=TOKEN, accountId=ACCOUNT_ID, sandbox=True) as trader:
        trader.ReadPortfolio()

    assert len(sent) == 1, "The client retried a rejected snapshot"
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

    with pytest.raises(OSError, match="trust bundle unavailable"), TInvest(token=TOKEN, accountId=ACCOUNT_ID, sandbox=True):
        pytest.fail("A partially written certificate bundle opened a session")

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
    failure = ValueError("caller failed")
    expected_error = ValueError if body_failed else RuntimeError
    expected_message = "caller failed" if body_failed else "Unable to release T-Invest transport resources"

    with (
        pytest.raises(expected_error) as result,
        TInvest(token=TOKEN, accountId=ACCOUNT_ID, sandbox=True),
    ):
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
