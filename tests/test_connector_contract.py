"""Verify the connector contract using two providers and no network."""

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from typing import cast

import pytest
from contracts.scorecard import Claim, Gap, PortfolioScorecard

from tksbrokerapi.connectors.contract import (
    LIST_ACCOUNTS,
    READ_PORTFOLIO,
    AccountRef,
    Capability,
    ConnectorSession,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
    Operation,
    PortfolioPosition,
    PortfolioSnapshot,
    SessionConfig,
    UnsupportedOperation,
)
from tksbrokerapi.connectors.tinvest.portfolio import OpenTInvestPortfolio
from tksbrokerapi.TKSEnums import TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL

_TINVEST_POSITION = {
    "instrumentUid": "fixture-instrument",
    "figi": "fixture-figi",
    "positionUid": "fixture-position",
    "instrumentType": "share",
    "quantity": {"units": "20", "nano": 250_000_000},
    "quantityLots": {"units": "2", "nano": 25_000_000},
}


def _PortfolioClaims(provider: str, environment: Environment) -> dict[str, Claim]:
    """Describe these portfolio fixtures only, independently of other provider APIs."""

    if provider not in {"memory", "t-invest"}:
        raise ValueError("A new fixture needs its own capability declaration")

    adapter_gap = Gap.NOT_IMPLEMENTED if provider == "t-invest" else Gap.UNSUPPORTED

    return {
        "portfolio": READ_PORTFOLIO,
        "market_data": adapter_gap,
        "instruments": adapter_gap,
        "accounts": adapter_gap,
        "costs": adapter_gap,
        "orders": adapter_gap,
        "execution": adapter_gap,
        "sandbox": adapter_gap if environment is Environment.SANDBOX else Gap.UNSUPPORTED,
        "streaming": adapter_gap,
        "schedules": adapter_gap,
        "extensions": Gap.UNSUPPORTED,
    }


class FixtureTransport:
    """Record T-Invest requests against an in-memory wire response."""

    def __init__(self, response: Mapping[str, object]) -> None:
        """Store the response and initialize per-session counters."""

        self.response = response
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.closed = 0

    def Post(self, url: str, body: Mapping[str, str]) -> Mapping[str, object]:
        """Record the request and return the fixture."""

        self.calls.append((url, dict(body)))

        return self.response

    def Close(self) -> None:
        """Record resource cleanup without performing I/O."""

        self.closed += 1


def _OpenMemoryPortfolio(config: SessionConfig, transport: FixtureTransport) -> ConnectorSession:
    """Bind the same portfolio operation for a provider using symbols alone."""

    def ReadPortfolio(request: None) -> PortfolioSnapshot:
        """Read holdings from the in-memory ledger for the bound account."""

        transport.Post(config.endpoint, {"account": config.account.account_id})
        instrument = InstrumentRef(config.account.provider, NativeIdentifier("symbol", "DEMO"))
        position = PortfolioPosition(instrument, InstrumentKind.SHARE, Decimal("20.25"), Decimal("2.025"))

        return PortfolioSnapshot(config.account, datetime.now(UTC), (position,))

    return ConnectorSession(config, (READ_PORTFOLIO.Bind(ReadPortfolio),), close=transport.Close)


def _ReadHoldings(connector: ConnectorSession) -> PortfolioSnapshot:
    """Run a provider-neutral portfolio workflow using only the contract."""

    assert connector.Supports(READ_PORTFOLIO), "the workflow requires a portfolio reader"

    return connector.Invoke(READ_PORTFOLIO, None)


@pytest.mark.parametrize(
    ("provider", "environment", "expected_namespace", "expected_aliases", "expected_route"),
    [
        # The live T-Invest route preserves the UID and FIGI from the fixture.
        (
            "t-invest", Environment.LIVE, "instrument_uid", (NativeIdentifier("figi", "fixture-figi"),),
            "/tinkoff.public.invest.api.contract.v1.OperationsService/GetPortfolio",
        ),
        # Sandbox binds its own route with no fallback to live.
        (
            "t-invest", Environment.SANDBOX, "instrument_uid", (NativeIdentifier("figi", "fixture-figi"),),
            "/tinkoff.public.invest.api.contract.v1.SandboxService/GetSandboxPortfolio",
        ),
        # The in-memory provider has no FIGI field or equivalent requirement.
        ("memory", Environment.LIVE, "symbol", (), ""),
    ],
)
def test_PortfolioWorkflow(
    provider: str,
    environment: Environment,
    expected_namespace: str,
    expected_aliases: tuple[NativeIdentifier, ...],
    expected_route: str,
) -> None:
    """Run one read workflow and prove that discovery and rejection stay local."""

    account = AccountRef(provider, environment, "fixture-account")
    endpoint = "https://fixture.invalid" if provider == "t-invest" else "memory://portfolio"
    config = SessionConfig(account, endpoint)
    transport = FixtureTransport({"accountId": account.account_id, "positions": [_TINVEST_POSITION]})

    def OpenTransport(selected_config: SessionConfig) -> FixtureTransport:
        """Check that the adapter configures authentication for the bound scope."""

        assert selected_config is config, "the adapter replaced the session's connection configuration"

        return transport

    connector = (
        OpenTInvestPortfolio(config, OpenTransport)
        if provider == "t-invest"
        else _OpenMemoryPortfolio(config, transport)
    )

    with connector:
        assert connector.contract_version == 1, "the initial connector contract must identify its version"
        assert connector.Config is config, "discovery must keep the original session context"
        assert connector.Capabilities() == (Capability.PORTFOLIO,), "the connector advertised an unbound capability"
        assert not connector.Supports(LIST_ACCOUNTS), "the reader does not have account discovery"

        with pytest.raises(UnsupportedOperation) as caught:
            connector.Invoke(LIST_ACCOUNTS, None)

        error = caught.value
        assert (error.provider, error.environment) == (provider, environment), "rejection lost the provider scope"
        assert error.operation == "list_accounts" and error.capability is Capability.ACCOUNTS, (
            "rejection must identify the unsupported operation"
        )
        assert transport.calls == [], "discovery or an unsupported operation reached the transport"
        snapshot = _ReadHoldings(connector)

    assert snapshot.account == account, "the holdings must stay bound to the selected account"
    assert snapshot.observed_at.tzinfo is UTC, "the snapshot must identify its observation time in UTC"
    position, = snapshot.positions
    assert position.kind is InstrumentKind.SHARE, "the portfolio exposed a provider asset class to the workflow"
    assert position.instrument.primary.namespace == expected_namespace, "the native primary ID namespace was lost"
    assert position.instrument.aliases == expected_aliases, "the provider aliases changed during normalization"
    assert (position.quantity, position.lots) == (Decimal("20.25"), Decimal("2.025")), (
        "the portfolio changed exact quantities or confused instrument units and lots"
    )
    account_key = "accountId" if provider == "t-invest" else "account"
    assert transport.calls == [(endpoint + expected_route, {account_key: account.account_id})], (
        "the portfolio used the wrong route, account, or number of requests"
    )

    connector.Close()

    with pytest.raises(RuntimeError, match="closed"):
        _ReadHoldings(connector)

    card = PortfolioScorecard(connector, _PortfolioClaims(provider, environment))
    assert not card["missing_required"], "The offline portfolio profile lacks its required read"
    assert transport.closed == 1 and len(transport.calls) == 1, "closed sessions must release resources once"
    print("\n" + json.dumps(card, sort_keys=True))


def test_CapabilitiesAreOrderedByContract() -> None:
    """Keep local discovery stable across registration order and operation aliases."""

    account = AccountRef("memory", Environment.LIVE, "fixture-account")
    config = SessionConfig(account, "memory://portfolio")

    def ListAccounts(request: None) -> tuple[AccountRef, ...]:
        """List the account that is available to this in-memory connection."""

        return (account,)

    def ReadPortfolio(request: None) -> PortfolioSnapshot:
        """Return a valid empty snapshot for the selected account."""

        return PortfolioSnapshot(account, datetime.now(UTC), ())

    portfolio = READ_PORTFOLIO.Bind(ReadPortfolio)
    accounts = LIST_ACCOUNTS.Bind(ListAccounts)

    with (
        ConnectorSession(config, (portfolio, accounts)) as forward,
        ConnectorSession(config, (accounts, portfolio)) as reverse,
    ):
        assert forward.Capabilities() == reverse.Capabilities() == (Capability.ACCOUNTS, Capability.PORTFOLIO), (
            "the capability list depends on provider registration order"
        )
        assert forward.Invoke(LIST_ACCOUNTS, None) == (account,), "the bound account operation did not dispatch"
        lookalike = Operation[None, tuple[AccountRef, ...]](LIST_ACCOUNTS.name, LIST_ACCOUNTS.capability)
        assert not forward.Supports(lookalike), "an unrelated operation bypassed discovery"


def test_LiveSessionRejectsSandboxManagement() -> None:
    """Reject a sandbox-only capability when binding a live connector."""

    account = AccountRef("memory", Environment.LIVE, "fixture-account")
    config = SessionConfig(account, "memory://portfolio")
    operation = Operation[None, None]("fund_sandbox", Capability.SANDBOX)

    def FundSandbox(request: None) -> None:
        """Detect any accidental dispatch of a sandbox management operation."""

        pytest.fail("sandbox management reached a live adapter")

    with pytest.raises(ValueError, match="sandbox session"):
        ConnectorSession(config, (operation.Bind(FundSandbox),))


@pytest.mark.parametrize(
    ("position_fields", "kind", "namespace", "value"),
    [
        # Unknown wire classes remain visible and keep legacy FIGI-only holdings.
        ({"instrumentType": "new-asset", "instrumentUid": None}, InstrumentKind.UNKNOWN, "figi", "fixture-figi"),
        # UID-only holdings also remain visible without inventing a FIGI.
        ({"instrumentType": "etf", "figi": None}, InstrumentKind.FUND, "instrument_uid", "fixture-instrument"),
    ],
)
def test_TInvestPreservesSourceIdentity(
    position_fields: dict[str, object], kind: InstrumentKind, namespace: str, value: str
) -> None:
    """Retain native holdings and unrecognized enums through normalization."""

    config = SessionConfig(AccountRef("t-invest", Environment.LIVE, "fixture-account"), "https://fixture.invalid")
    transport = FixtureTransport({"positions": [_TINVEST_POSITION | position_fields]})

    with OpenTInvestPortfolio(config, lambda _: transport) as connector:
        position, = _ReadHoldings(connector).positions

    assert position.kind is kind, "the normalized instrument class is wrong"
    assert position.source_kind == position_fields["instrumentType"], "the original instrument class was lost"
    assert position.instrument.primary == NativeIdentifier(namespace, value), "the original instrument ID was lost"
    assert position.instrument.aliases == (), "missing IDs must stay unavailable"
    assert position.source_id == "fixture-position", "the source position identity was lost"


@pytest.mark.parametrize(
    ("payload", "outcome", "message"),
    [
        # An empty collection is a successful observation.
        ({"positions": []}, None, None),
        # Missing positions could be an error payload and must not become an empty book.
        (cast(Mapping[str, object], []), TypeError, "must be an object"),
        ({}, TypeError, r"^T-Invest portfolio must include a positions list$"),
        # Explicit provider errors take precedence over a seemingly valid position list.
        ({"positions": [], "code": 16, "message": "provider details"}, RuntimeError, r"^T-Invest returned a portfolio error$"),
        ({"positions": [], "error": {}}, RuntimeError, r"^T-Invest returned a portfolio error$"),
        ({"positions": [], "totalAmountPortfolio": {"error": {}}}, RuntimeError, "portfolio error"),
        # A partial page or an ambiguous completion marker cannot establish an empty portfolio.
        ({"positions": [], "hasNext": True}, ValueError, "incomplete"),
        ({"positions": [], "hasNext": 0}, ValueError, "incomplete"),
        ({"positions": [], "nextPageToken": "more"}, ValueError, "incomplete"),
        ({"positions": [], "nextPageToken": False}, ValueError, "incomplete"),
        ({"positions": [], "hasNext": False, "nextCursor": "more"}, ValueError, "incomplete"),
        # An explicit account mismatch must fail without exposing account identifiers.
        ({"positions": [], "accountId": "other-account"}, ValueError, r"^T-Invest portfolio account does not match the session$"),
        ({"positions": [_TINVEST_POSITION | {"figi": None, "instrumentUid": None}]}, ValueError, "UID or FIGI"),
        ({"positions": [_TINVEST_POSITION | {"instrumentUid": " "}]}, ValueError, "must be non-empty"),
        # Opposite signs on the wire do not form a reliable holding.
        (
            {"positions": [_TINVEST_POSITION | {"quantity": {"units": "20", "nano": -1}}]},
            ValueError,
            r"^T-Invest quantity nano must be signed billionths consistent with units$",
        ),
        # Missing nano is invalid under the same wire contract as the quotations codec.
        (
            {"positions": [_TINVEST_POSITION | {"quantity": {"units": "20"}}]},
            ValueError,
            r"^T-Invest quantity nano must be signed billionths consistent with units$",
        ),
    ],
)
def test_TInvestEmptyAndMalformedResponses(
    payload: Mapping[str, object], outcome: type[Exception] | None, message: str | None,
) -> None:
    """Distinguish a valid empty portfolio from invalid provider payloads."""

    config = SessionConfig(AccountRef("t-invest", Environment.LIVE, "fixture-account"), "https://fixture.invalid")
    transport = FixtureTransport(payload)

    with OpenTInvestPortfolio(config, lambda _: transport) as connector:
        if outcome is None:
            assert _ReadHoldings(connector).positions == (), "an empty response fabricated position rows"

        else:
            with pytest.raises(outcome, match=message):
                _ReadHoldings(connector)

    assert len(transport.calls) == transport.closed == 1, "Portfolio handling replayed the read or leaked its transport"


@pytest.mark.parametrize(("fields", "outcome"), [
    ({"accountId": "foreign"}, ValueError), ({"accountId": None}, ValueError),
    ({"brokerAccountId": "foreign"}, ValueError),
    ({"error": {"message": "private"}}, RuntimeError), ({"code": 0}, RuntimeError),
    ({"quantity": {"units": "1", "nano": 0, "accountId": "foreign"}}, ValueError),
    ({"quantityLots": {"units": "1", "nano": 0, "error": {}}}, RuntimeError),
])
def test_TInvestRejectsInvalidPositionScope(fields: dict[str, object], outcome: type[Exception]) -> None:
    """Reject the entire response if a later position contradicts the session or reports an error."""

    account = AccountRef("t-invest", Environment.SANDBOX, "fixture-account")
    config = SessionConfig(account, "https://fixture.invalid")
    row = _TINVEST_POSITION | {"positionUid": "second"} | fields
    transport = FixtureTransport({"accountId": account.account_id, "positions": [_TINVEST_POSITION, row]})
    message = r"^T-Invest portfolio account does not match the session$" if outcome is ValueError else (
        r"^T-Invest returned a portfolio error$"
    )

    with OpenTInvestPortfolio(config, lambda _: transport) as connector, pytest.raises(outcome, match=message):
        _ReadHoldings(connector)

    assert len(transport.calls) == transport.closed == 1, "An invalid position caused another read or leaked the session"


def test_TInvestCompleteAccountPositions() -> None:
    """Accept both explicit and inherited account scope in a complete response."""

    account = AccountRef("t-invest", Environment.SANDBOX, "fixture-account")
    config = SessionConfig(account, "https://fixture.invalid")
    row = _TINVEST_POSITION | {"accountId": account.account_id, "positionUid": "second"}
    transport = FixtureTransport({
        "accountId": account.account_id, "positions": [_TINVEST_POSITION, row],
        "hasNext": False, "nextPageToken": "", "nextCursor": "",
    })

    with OpenTInvestPortfolio(config, lambda _: transport) as connector:
        first, second = _ReadHoldings(connector).positions

    assert first.source_id == "fixture-position" and second.source_id == "second", "A valid position was lost"


def test_UntypedSandboxOperationCannotBypassLiveGuard() -> None:
    """Reject raw values from untyped callers before the environment check."""

    with pytest.raises(TypeError, match="capability"):
        Operation[None, None]("fund_sandbox", cast(Capability, "sandbox"))


def test_RejectedOperationInSupportedGroupDoesNotDispatch() -> None:
    """Never use capability membership alone to choose a handler."""

    account = AccountRef("memory", Environment.LIVE, "fixture-account")
    transport = FixtureTransport({})
    config = SessionConfig(account, "memory://portfolio")
    another = Operation[None, None]("portfolio_history", Capability.PORTFOLIO)

    with _OpenMemoryPortfolio(config, transport) as connector:
        assert Capability.PORTFOLIO in connector.Capabilities(), "the portfolio handler is missing"

        with pytest.raises(UnsupportedOperation, match="portfolio_history"):
            connector.Invoke(another, None)

    assert not transport.calls, "an unsupported request was routed to the available portfolio handler"


@pytest.mark.parametrize(
    "other",
    [
        AccountRef("memory", Environment.LIVE, "second-account"),
        AccountRef("memory", Environment.SANDBOX, "fixture-account"),
        AccountRef("other", Environment.LIVE, "fixture-account"),
    ],
)
def test_CrossSessionSnapshotIsRejected(other: AccountRef) -> None:
    """Refuse a stale account context even when a provider returns a valid record."""

    account = AccountRef("memory", Environment.LIVE, "fixture-account")
    config = SessionConfig(account, "memory://portfolio")
    snapshot = PortfolioSnapshot(other, datetime.now(UTC), ())
    binding = READ_PORTFOLIO.Bind(lambda _: snapshot)

    with ConnectorSession(config, (binding,)) as connector, pytest.raises(ValueError, match="session account"):
        _ReadHoldings(connector)


def test_InvalidPortfolioValues() -> None:
    """Guard exact quantities, scoped identity, and timezone at the adapter boundary."""

    account = AccountRef("memory", Environment.LIVE, "fixture-account")
    instrument = InstrumentRef("other", NativeIdentifier("symbol", "DEMO"))
    position = PortfolioPosition(instrument, InstrumentKind.SHARE, Decimal(1))

    with pytest.raises(ValueError, match="another provider"):
        PortfolioSnapshot(account, datetime.now(UTC), (position,))

    with pytest.raises(ValueError, match="UTC"):
        PortfolioSnapshot(account, datetime(2026, 1, 1), ())

    with pytest.raises(ValueError, match="quantity"):
        PortfolioPosition(instrument, InstrumentKind.SHARE, Decimal("NaN"))

    with pytest.raises(ValueError, match="lots"):
        PortfolioPosition(instrument, InstrumentKind.SHARE, Decimal(1), Decimal("Infinity"))


def test_ExactSignedQuantityWithoutLots() -> None:
    """Retain a short holding without inventing a lot size or truncating billionths."""

    config = SessionConfig(AccountRef("t-invest", Environment.SANDBOX, "fixture-account"), "https://fixture.invalid")
    row = _TINVEST_POSITION | {"quantity": {"units": "-17", "nano": -1}, "quantityLots": None}
    transport = FixtureTransport({"positions": [row]})

    with OpenTInvestPortfolio(config, lambda _: transport) as connector, localcontext() as context:
        context.prec = 2
        position, = _ReadHoldings(connector).positions

    assert position.quantity == Decimal("-17.000000001"), "the active decimal context rounded a signed holding"
    assert position.lots is None, "an unreported lot quantity became an explicit balance"


def test_FailuresCloseTransportWithoutFallback() -> None:
    """Preserve transport errors and close the sandbox session exactly once."""

    class OfflineTransport(FixtureTransport):
        """Simulate a timeout on the selected endpoint."""

        def Post(self, url: str, body: Mapping[str, str]) -> Mapping[str, object]:
            """Record the failed send."""

            super().Post(url, body)

            raise TimeoutError("fixture timeout")

    config = SessionConfig(AccountRef("t-invest", Environment.SANDBOX, "fixture-account"), "https://fixture.invalid")
    transport = OfflineTransport({})

    with (
        pytest.raises(TimeoutError, match="fixture timeout"),
        OpenTInvestPortfolio(config, lambda _: transport) as connector,
    ):
        _ReadHoldings(connector)

    assert len(transport.calls) == 1, "the failed sandbox read was retried or redirected"
    assert "GetSandboxPortfolio" in transport.calls[0][0], "the adapter used a live endpoint"
    assert transport.closed == 1, "exceptional exit leaked or double-closed the transport"


@pytest.mark.parametrize(("environment", "endpoint"), [
    (Environment.SANDBOX, TKS_PRODUCTION_REST_URL),
    (Environment.LIVE, TKS_SANDBOX_REST_URL),
    (Environment.LIVE, TKS_SANDBOX_REST_URL.upper().replace("/REST", ":443/rest")),
    (Environment.SANDBOX, TKS_PRODUCTION_REST_URL.replace("/rest", ":443/rest")),
    (Environment.SANDBOX, TKS_SANDBOX_REST_URL.replace("https:", "http:")),
    (Environment.LIVE, TKS_PRODUCTION_REST_URL.replace("https:", "http:")),
    (Environment.LIVE, TKS_PRODUCTION_REST_URL.replace("/rest", ":8443/rest")),
    (Environment.SANDBOX, TKS_PRODUCTION_REST_URL.replace("/rest", "./rest")),
    (Environment.LIVE, TKS_PRODUCTION_REST_URL.replace("://", "://user@")),
    (Environment.LIVE, TKS_PRODUCTION_REST_URL + "?route=other"),
    (Environment.LIVE, TKS_PRODUCTION_REST_URL + "/extra"),
    (Environment.SANDBOX, TKS_PRODUCTION_REST_URL.replace(".", "%2e", 1)),
    (Environment.SANDBOX, TKS_PRODUCTION_REST_URL.replace(".", "\u3002", 1)),
    (Environment.LIVE, TKS_PRODUCTION_REST_URL + "\n"),
])
def test_RejectOfficialEndpointBeforeAuthentication(environment: Environment, endpoint: str) -> None:
    """Reject ambiguous or cross-environment origins before any credential or transport access."""

    config = SessionConfig(AccountRef("t-invest", environment, "fixture-account"), endpoint)

    def UnexpectedFactory(selected: SessionConfig) -> FixtureTransport:
        """Fail on any attempt to resolve credentials for an invalid endpoint."""

        pytest.fail("The transport factory received an invalid endpoint")

    with pytest.raises(ValueError, match="T-Invest endpoint"):
        OpenTInvestPortfolio(config, UnexpectedFactory)


@pytest.mark.parametrize(("environment", "endpoint", "route"), [
    (Environment.LIVE, TKS_PRODUCTION_REST_URL, "OperationsService/GetPortfolio"),
    (Environment.SANDBOX, TKS_SANDBOX_REST_URL.upper().replace("/REST", ":443/rest/"),
     "SandboxService/GetSandboxPortfolio"),
    (Environment.SANDBOX, "http://fixture.invalid:8123/rest", "SandboxService/GetSandboxPortfolio"),
])
def test_PortfolioEndpointBinding(environment: Environment, endpoint: str, route: str) -> None:
    """Keep legitimate official origins and explicitly configured doubles bound to their own routes."""

    config = SessionConfig(AccountRef("t-invest", environment, "fixture-account"), endpoint)
    transport = FixtureTransport({"positions": []})

    with OpenTInvestPortfolio(config, lambda _: transport) as session:
        _ReadHoldings(session)

    expected = f"{endpoint.rstrip('/')}/tinkoff.public.invest.api.contract.v1.{route}"
    assert transport.calls == [(expected, {"accountId": "fixture-account"})]
