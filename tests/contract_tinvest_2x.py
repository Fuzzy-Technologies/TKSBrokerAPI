"""Cross-check assembled 2.x T-Invest components at the prepared HTTP boundary."""

from decimal import Decimal

import pytest
from tinvest_fixtures import ACCOUNT, SANDBOX, AssertRequest, Payload, Record
from tksbrokerapi.connectors.contract import (
    LIST_ACCOUNTS,
    READ_PORTFOLIO,
    AccountRef,
    Environment,
    InstrumentKind,
    SessionConfig,
    UnsupportedOperation,
)
from tksbrokerapi.connectors.tinvest.mapping import BindTInvest, Capabilities
from tksbrokerapi.connectors.tinvest.portfolio import OpenTInvestPortfolio
from tksbrokerapi.http_transport import HTTPTransport
from tksbrokerapi.retry import RETRYABLE_STATUSES, RetryPolicy
from tksbrokerapi.transport_errors import (
    ParseRateLimitHeaders,
    ParseSuccessPayload,
    RateLimitHeaders,
    TransportError,
    TransportErrorKind,
)

_ROUTE = "SandboxService/GetSandboxPortfolio"


def OpenSession():
    """Bind the sandbox route, shared decoder and transport using synthetic credentials."""

    config = SessionConfig(AccountRef("t-invest", Environment.SANDBOX, ACCOUNT["accountId"]), SANDBOX)

    def Decode(response):
        """Keep status and quota data on provider errors without retaining raw content."""

        return ParseSuccessPayload(
            response.content,
            status_code=response.status_code,
            operation=_ROUTE,
            rate_limit=ParseRateLimitHeaders(response.headers),
        )

    def Transport(selected):
        """Use the endpoint supplied by the session and no ambient credentials."""

        return HTTPTransport(selected.endpoint, decode=Decode, headers={"Authorization": "Bearer fixture-token"})

    return OpenTInvestPortfolio(config, Transport)


def test_PortfolioAndOrderIdentity(monkeypatch):
    """Match the connector, position mapper and order mapper on a common security."""

    response = Payload("GetPortfolio")
    captured = Record(monkeypatch, response)
    mapper = BindTInvest()

    with OpenSession() as session:
        snapshot = session.Invoke(READ_PORTFOLIO, None)
        assert snapshot.account == session.Config.account
        assert snapshot.positions == tuple(mapper.Position(session.Config, row) for row in response["positions"])

    AssertRequest(captured, _ROUTE, ACCOUNT)
    security, currency = snapshot.positions
    assert security.kind is InstrumentKind.SHARE
    assert security.instrument.primary.value == "fixture-security"
    assert security.instrument.aliases[0].value == "TEST-FIGI"
    assert security.source_id == "fixture-holding"
    assert security.quantity == Decimal(30) and security.lots == Decimal(3)
    assert currency.quantity == Decimal("-1.000000002") and currency.lots is None
    order = mapper.Order(Payload("GetOrders")["orders"][0])
    assert order.instrument == security.instrument
    assert (order.order_id, order.request_id) == ("fixture-order", "fixture-request")
    assert (order.status, order.requested_lots, order.filled_lots) == ("partial", 2, 1)


def test_UnsupportedCapabilityNeverContactsProvider(monkeypatch):
    """Listing accounts is outside the capabilities of a portfolio-only session."""

    captured = Record(monkeypatch, {})

    with OpenSession() as session:
        assert Capabilities(session) == ("portfolio",)

        with pytest.raises(UnsupportedOperation) as result:
            session.Invoke(LIST_ACCOUNTS, None)

    assert result.value.operation == "list_accounts"
    assert result.value.environment is Environment.SANDBOX
    assert captured == []


@pytest.mark.parametrize(("status", "kind", "delay"), [
    (401, TransportErrorKind.AUTHENTICATION, None),
    (403, TransportErrorKind.AUTHORIZATION, None),
    (429, TransportErrorKind.RATE_LIMIT, 7),
    (503, TransportErrorKind.SERVER, 7),
])
def test_ErrorBudgetForPreparedRoute(monkeypatch, status, kind, delay):
    """Classify failures once and evaluate the observed route under the read retry policy."""

    captured = Record(
        monkeypatch, {"message": "fixture-sensitive"}, status=status,
        headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "5", "Retry-After": "7"},
    )

    with OpenSession() as session, pytest.raises(TransportError) as result:
        session.Invoke(READ_PORTFOLIO, None)

    AssertRequest(captured, _ROUTE, ACCOUNT)
    error = result.value
    assert error.kind is kind and error.status_code == status
    assert error.operation == _ROUTE
    assert "fixture-sensitive" not in str(error)
    assert error.rate_limit == RateLimitHeaders(remaining=0, reset_after=5, retry_after=7)
    policy = RetryPolicy(captured[0].url, retries=1, pause=1)
    assert policy.Delay(1, status in RETRYABLE_STATUSES, error.rate_limit.retry_after) == delay
    assert policy.Delay(2, True) is None


@pytest.mark.parametrize(("response", "error", "reason"), [
    ([], TransportError, "invalid JSON object"),
    ({"positions": {}}, TypeError, "positions list"),
    ({"accountId": "foreign", "positions": []}, ValueError, "account"),
    ({"code": 3, "positions": []}, RuntimeError, "portfolio error"),
    ({"positions": [{"figi": "TEST-FIGI", "quantity": {"units": "1", "nano": -1}}]}, ValueError, "nano"),
])
def test_InvalidPortfolioIsNeverAnEmptySuccess(monkeypatch, response, error, reason):
    """A changed payload, identity mismatch or broker error must stop normalization."""

    captured = Record(monkeypatch, response)

    with OpenSession() as session, pytest.raises(error, match=reason):
        session.Invoke(READ_PORTFOLIO, None)

    AssertRequest(captured, _ROUTE, ACCOUNT)
