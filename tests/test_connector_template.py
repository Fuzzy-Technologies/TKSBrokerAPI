"""Qualify the standalone sample-ledger starter against the shared portfolio profile."""

import json
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from unittest.mock import Mock

import pytest
from connector_template.adapter import OpenPortfolio
from connector_template.replay import LoadConfig, Main, Replay
from contracts.connectors import ExerciseRead
from contracts.scorecard import Claim, Gap, PortfolioScorecard

import tksbrokerapi
from tksbrokerapi.connectors.contract import (
    LIST_ACCOUNTS,
    READ_PORTFOLIO,
    AccountRef,
    Capability,
    Environment,
    InstrumentKind,
    NativeIdentifier,
    SessionConfig,
    UnsupportedOperation,
)

CLAIMS: dict[str, Claim] = {
    "portfolio": READ_PORTFOLIO,
    "accounts": Gap.NOT_IMPLEMENTED,
    "instruments": Gap.UNSUPPORTED,
    "market_data": Gap.UNSUPPORTED,
    "costs": Gap.UNSUPPORTED,
    "orders": Gap.UNSUPPORTED,
    "execution": Gap.UNSUPPORTED,
    "sandbox": Gap.UNSUPPORTED,
    "streaming": Gap.UNSUPPORTED,
    "schedules": Gap.UNSUPPORTED,
    "extensions": Gap.UNSUPPORTED,
}


def test_QualifyPortfolio() -> None:
    """Run the mandatory read before emitting a sanitized portfolio-v1 scorecard."""

    config = LoadConfig()
    transport = Replay(config)

    def Factory(selected: SessionConfig) -> Replay:
        """Check configuration identity at the provider boundary."""

        assert selected == config and selected is not config, "The factory must receive an owned equivalent scope"
        assert selected.account is not config.account, "The provider boundary retained caller-owned account state"

        return transport

    with OpenPortfolio(config, Factory) as session, localcontext(prec=2):
        assert session.Capabilities() == (Capability.PORTFOLIO,), "Unexpected capability advertised"
        card = PortfolioScorecard(session, CLAIMS)
        assert card["missing_required"] == [], "The profile requires the shared portfolio operation"
        assert not transport.calls, "Discovery or the scorecard read a ledger"
        snapshot = ExerciseRead(  # type: ignore[no-untyped-call]
            session, supported=READ_PORTFOLIO, unsupported=LIST_ACCOUNTS,
            rejected=UnsupportedOperation, count_sends=lambda: len(transport.calls),
        )

    session.Close()

    with pytest.raises(RuntimeError, match="closed"):
        session.Invoke(READ_PORTFOLIO, None)

    assert transport.closed == 1, "The session must release the transport exactly once"
    assert transport.calls == [(config.endpoint, config.account.account_id)], "The read changed route or account"
    assert snapshot.account == config.account, "Scope was lost in normalization"
    assert snapshot.account is not config.account and session.Config is not config, "Returned scope was not detached"
    assert snapshot.observed_at == datetime(2026, 12, 1, 12, 30, tzinfo=UTC), "Use the provider observation time"
    short, flat, unknown = snapshot.positions
    assert short.instrument.primary == NativeIdentifier("asset_code", "001"), "Preserve leading zeroes"
    assert short.kind is InstrumentKind.SHARE and short.quantity == Decimal("-10.000000001"), "Short holding changed"
    assert short.lots == Decimal("-1.0000000001"), "Reported lots lost precision"
    assert flat.kind is InstrumentKind.FUND and flat.quantity == flat.lots == 0, "A flat row was dropped"
    assert unknown.kind is InstrumentKind.UNKNOWN and unknown.source_kind == "certificate", "Unknown class lost"
    assert unknown.quantity == Decimal("0.75") and unknown.lots is None, "Missing lots became a balance"
    evidence = json.dumps(card, sort_keys=True)
    assert not any(private in evidence for private in (
        config.endpoint, config.account.account_id, "certificate", "asset_code",
    )), "The capability record leaked connection or holding data"
    print(evidence)


def test_StandaloneExample(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Exercise BrokerClient and resolve fixtures relative to the template, independent of the working directory."""

    monkeypatch.chdir(tmp_path)
    Main()
    assert capsys.readouterr().out == "Read 3 positions\n", "Unexpected replay summary"
    assert not list(tmp_path.iterdir()), "Replaying an offline read created local state"


def test_OnboardingRequiresOwnedFactoryScope() -> None:
    """Keep the security-sensitive onboarding contract aligned with the adapter boundary."""

    test_root = Path(__file__).resolve().parent
    project_root = test_root.parent
    package_file = tksbrokerapi.__file__

    if (
        test_root.name != "tests"
        or package_file is None
        or Path(package_file).resolve().parent.parent != project_root
    ):
        pytest.skip("source onboarding guide is not part of the portable template copy")

    path = project_root / "docs" / "connector-onboarding.md"

    if not path.is_file():
        pytest.skip("source onboarding guide is not part of the portable template copy")

    guide = " ".join(path.read_text(encoding="utf-8").split())
    assert "Give the factory its own validated, equivalent" in guide, "The guide omitted factory scope ownership"
    assert "Never pass or retain the caller-owned" in guide, "The guide permitted caller-owned scope shells"
    assert "Give the factory the original `SessionConfig`" not in guide, "The unsafe factory guidance returned"


@pytest.mark.parametrize("setting", [
    'environment="sandbox"\nextra=1',
    'environment="private-marker"',
    'environment="private-marker',
    'environment="sandbox"\naccount_id="private-marker"',
])
def test_UnknownSettingsRejected(tmp_path: Path, setting: str) -> None:
    """Reject ambiguous settings without retaining the configuration in an exception."""

    config = tmp_path / "extra.toml"
    config.write_text(f'provider="sample-ledger"\naccount_id="a"\nendpoint="b"\n{setting}\n', encoding="utf-8")

    with pytest.raises(ValueError, match="configuration fields") as caught:
        LoadConfig(config)

    assert caught.value.__context__ is caught.value.__cause__ is None, "Parser context retained the configuration"
    assert "private-marker" not in str(caught.value), "A configuration value escaped into diagnostics"


def test_RejectScopeBeforeOpening() -> None:
    """Reject alternate routes, environments and identities before creating the transport."""

    config = LoadConfig()
    account = config.account

    for other in (
        replace(config, account=replace(account, provider="other")),
        replace(config, account=replace(account, environment=Environment.LIVE)),
        replace(config, account=replace(account, account_id=" padded")),
        replace(config, account=replace(account, account_id="00\n1")),
        replace(config, account=replace(account, account_id="id\u200b1")),
        replace(config, endpoint="fixture://sample-ledger/live"),
    ):
        with pytest.raises(ValueError, match="configuration"):
            OpenPortfolio(other, lambda _: pytest.fail("Invalid configuration reached the transport"))


def test_OwnSessionScopeBeforeFactoryAndRead() -> None:
    """Keep caller and provider mutations from rewriting the admitted session identity."""

    config = LoadConfig()
    original = AccountRef(config.account.provider, config.account.environment, config.account.account_id)
    transport = Replay(config)

    def Factory(selected: SessionConfig) -> Replay:
        assert selected == config and selected is not config and selected.account is not config.account
        object.__setattr__(selected.account, "account_id", "provider-mutated")
        object.__setattr__(selected, "endpoint", "fixture://provider-mutated")

        return transport

    with OpenPortfolio(config, Factory) as session:
        object.__setattr__(config.account, "account_id", "caller-mutated")
        object.__setattr__(config, "endpoint", "fixture://caller-mutated")
        snapshot = session.Invoke(READ_PORTFOLIO, None)

    assert session.Config.account == original and session.Config.endpoint == "fixture://sample-ledger/sandbox"
    assert snapshot.account == original and snapshot.account is not session.Config.account
    assert transport.calls == [("fixture://sample-ledger/sandbox", "fixture-ledger-01")]


def test_RejectDynamicScopeAndResponseShells() -> None:
    """Reject record and mapping subclasses before their behavior can change between checks."""

    class DynamicConfig(SessionConfig):
        pass

    class DynamicDocument(dict[str, object]):
        pass

    class DynamicText(str):
        pass

    config = LoadConfig()

    with pytest.raises(ValueError, match="configuration"):
        OpenPortfolio(DynamicConfig(config.account, config.endpoint), lambda _: pytest.fail("factory called"))

    transport = Mock(spec=Replay)
    transport.Read.return_value = DynamicDocument(_Document(config))

    with pytest.raises(ValueError, match="ledger response"), OpenPortfolio(config, lambda _: transport) as session:
        session.Invoke(READ_PORTFOLIO, None)

    transport.Read.return_value = {**_Document(config), "provider": DynamicText("sample-ledger")}

    with pytest.raises(ValueError, match="ledger identifier"), OpenPortfolio(config, lambda _: transport) as session:
        session.Invoke(READ_PORTFOLIO, None)


def test_RejectMutatedExactSessionRecords() -> None:
    """Rerun public record invariants instead of trusting a frozen shell."""

    config = LoadConfig()
    object.__setattr__(config.account, "environment", "sandbox")

    with pytest.raises(ValueError, match="environment"):
        OpenPortfolio(config, lambda _: pytest.fail("factory called"))

    account = AccountRef("sample-ledger", Environment.SANDBOX, "fixture-ledger-01")
    config = SessionConfig(account, "fixture://sample-ledger/sandbox")
    object.__setattr__(config.account, "provider", "")

    with pytest.raises(ValueError):
        OpenPortfolio(config, lambda _: pytest.fail("factory called"))


def test_RejectAccountOverrideAndTimeout() -> None:
    """Reject a request-level account locally and propagate a transport error without a retry."""

    config = LoadConfig()
    transport = Mock(spec=Replay)
    transport.Read.side_effect = TimeoutError("synthetic")

    with pytest.raises(TimeoutError), OpenPortfolio(config, lambda _: transport) as session:
        with pytest.raises(TypeError, match="None"):
            session.Invoke(READ_PORTFOLIO, "other")

        transport.Read.assert_not_called()
        session.Invoke(READ_PORTFOLIO, None)

    transport.Read.assert_called_once_with(config.account.account_id)
    transport.Close.assert_called_once_with()


def _Document(config: SessionConfig) -> dict[str, object]:
    """Read an isolated copy for each negative fixture."""

    document = Replay(config).Read(config.account.account_id)
    assert isinstance(document, dict), "The sample response must be a mapping"

    return document


def test_CompleteEmptyPortfolio() -> None:
    """Distinguish a confirmed empty ledger from unavailable evidence."""

    config = LoadConfig()
    transport = Mock(spec=Replay)
    transport.Read.return_value = {**_Document(config), "holdings": []}

    with OpenPortfolio(config, lambda _: transport) as session:
        assert session.Invoke(READ_PORTFOLIO, None).positions == (), "Empty snapshot became a transport failure"


_ROW = {"code": "001", "category": "equity", "units": "1"}


@pytest.mark.parametrize(("field", "value"), [
    ("provider", "other"), ("environment", "live"), ("ledger", "other"),
    ("complete", False), ("complete", 1), ("error", "failed"), ("cursor", "another-page"),
    ("as_of", "2026-12-01T12:30:00"), ("as_of", "invalid"), ("holdings", None),
    ("as_of", "2026-1-1T1:3:0Z"), ("as_of", "2026-02-29T12:30:00Z"),
    ("as_of", "2026-12-01T24:00:00Z"),
    ("as_of", "2026-12-01T12:30:00+00:00"), ("as_of", None),
    ("holdings", [_ROW, _ROW]), ("holdings", [None]), ("holdings", [{**_ROW, "code": " 001"}]),
    ("holdings", [{**_ROW, "code": "00\n1"}]), ("holdings", [{**_ROW, "category": "a\x00b"}]),
    ("holdings", [{**_ROW, "lots": "-1"}]), ("holdings", [{**_ROW, "lots": "0"}]),
    ("holdings", [{**_ROW, "units": "0", "lots": "1"}]), ("holdings", [{**_ROW, "units": "-1", "lots": "1"}]),
    ("holdings", [{**_ROW, "units": True}]), ("holdings", [{**_ROW, "units": 0.1}]),
    ("holdings", [{**_ROW, "units": "NaN"}]), ("holdings", [{**_ROW, "lots": "Infinity"}]),
])
def test_RejectInvalidResponse(field: str, value: object) -> None:
    """Reject foreign, partial or malformed evidence without inventing a position."""

    config = LoadConfig()
    transport = Mock(spec=Replay)
    transport.Read.return_value = {**_Document(config), field: value}

    with pytest.raises(ValueError) as caught, OpenPortfolio(config, lambda _: transport) as session:
        session.Invoke(READ_PORTFOLIO, None)

    assert caught.value.__context__ is caught.value.__cause__ is None, "A parser exception retained private evidence"
    transport.Read.assert_called_once_with(config.account.account_id)
    transport.Close.assert_called_once_with()


@pytest.mark.parametrize(("field", "replacement"), [
    ('"ledger":', '"ledger": "private-marker", "ledger":'),
    ('"complete":', '"complete": false, "complete":'),
    ('"units":', '"units": "999", "units":'),
    ('"lots":', r'"l\u006fts": "999", "lots":'),
    ('"as_of":', '"as_of": "private-marker",'),
])
def test_RejectAmbiguousJson(field: str, replacement: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise the real JSON decoder including escaped keys and an invalid document."""

    config = LoadConfig()
    transport = Replay(config)
    original = json.dumps(_Document(config))
    changed = original.replace(field, replacement, 1)
    assert changed != original, "Negative fixture must alter the document"
    monkeypatch.setattr(Path, "read_text", lambda *args, **kwargs: changed)

    with pytest.raises(ValueError, match="invalid ledger document") as caught, OpenPortfolio(
        config, lambda _: transport,
    ) as session:
        session.Invoke(READ_PORTFOLIO, None)

    assert caught.value.__context__ is caught.value.__cause__ is None, "Parser context retained the document"
    assert transport.closed == 1 and len(transport.calls) == 1, "Invalid JSON must end the read without a retry"
