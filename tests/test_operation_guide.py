"""Exercise the installed guide without credentials, network traffic or order submission."""

import json
import runpy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock

import pytest

from tksbrokerapi import guide
from tksbrokerapi.client import BrokerClient
from tksbrokerapi.connectors.bonds import (
    LIST_BONDS,
    READ_BOND,
    READ_BOND_ASSET,
    BondSnapshot,
    ReadBonds,
)
from tksbrokerapi.connectors.contract import (
    LIST_ACCOUNTS,
    READ_PORTFOLIO,
    AccountRef,
    ConnectorSession,
    Environment,
    InstrumentRef,
    NativeIdentifier,
    Operation,
    PortfolioSnapshot,
    SessionConfig,
    UnsupportedOperation,
)
from tksbrokerapi.connectors.discovery import (
    ConnectorDescriptor,
    ConnectorProfile,
    SelectConnector,
)
from tksbrokerapi.connectors.history import READ_HISTORY_PAGE
from tksbrokerapi.connectors.options import READ_OPTION
from tksbrokerapi.connectors.order_book import READ_ORDER_BOOK
from tksbrokerapi.connectors.schedules import (
    READ_TRADING_SCHEDULE,
    TradingScheduleRequest,
)
from tksbrokerapi.connectors.streams import Channel, OpenStreams, Topic
from tksbrokerapi.domain.bonds import BondTerms
from tksbrokerapi.domain.market import Observation
from tksbrokerapi.domain.money import Money
from tksbrokerapi.domain.options import OptionSide, OptionTerms
from tksbrokerapi.domain.records import TradingCalendar
from tksbrokerapi.guide import GuideStatus, OperationIndex
from tksbrokerapi.guide_cli import RunGuide
from tksbrokerapi.tinvest import TInvest


@pytest.mark.parametrize("mode", list(Environment))
def test_GuideMatchesConnectorAndDistinguishesEffects(mode, monkeypatch, capsys):
    """Require each factory binding exactly once, independent of account permissions and facade actions."""

    monkeypatch.setattr(TInvest, "__init__", Mock(side_effect=AssertionError("guide opened a client")))
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", "private-input")
    index = OperationIndex("t-invest", mode)
    assert index["schema_version"] == 1 and index["package_version"].startswith("2.")
    assert index["account_permissions"] == "unknown" and "private-input" not in json.dumps(index)
    entries = {item["operation"]: item for item in index["entries"]}
    assert len(entries) == len(index["entries"]), "Duplicate task in guide"
    assert tuple(name for name, item in entries.items() if item["connector_support"]) == SelectConnector(
        "t-invest", mode,
    ).operations, "An operation was dropped or advertised without a concrete binding"
    assert entries["clean_bond_value"]["effect"] == "local_computation"
    assert entries["clean_bond_value"]["defaults"] == {"units": 1}
    assert entries["list_bonds"]["defaults"] == {"selection": {"include_all": False, "exchange": None}, "snapshot": None}
    assert entries["read_portfolio"]["capability"] == "portfolio"
    assert entries["read_portfolio"]["effect"] == "broker_read"
    assert entries["read_portfolio"]["result_fields"] == ["account", "observed_at", "positions"]
    assert entries["post_order_async"]["scope"] == "facade"
    assert entries["post_order_async"]["connector_support"] is None
    sandbox = mode is Environment.SANDBOX
    assert entries["post_order_async"]["effect"] == ("sandbox_mutation" if sandbox else "live_order_submission")
    assert ("--sandbox" in entries["post_order_async"]["cli"]) == sandbox
    assert ("sandbox_pay_in" in entries) == sandbox

    for name, item in entries.items():
        assert OperationIndex("t-invest", mode, item["task"]) == OperationIndex("t-invest", mode, name)
        assert item["units"] and item["errors"] and item["signature"] and item["imports"]

    args = ["--provider", "t-invest", f"--{mode.value}"]
    assert RunGuide(args) == 0
    assert json.loads(capsys.readouterr().out) == index
    assert RunGuide([*args, "portfolio", "--text"]) == 0
    text = capsys.readouterr().out
    assert entries["read_portfolio"]["signature"] in text and f"sandbox={sandbox}" in text
    assert "post_order_async" not in text and "private-input" not in text


@pytest.mark.parametrize(("provider", "topic", "status"), [
    ("t-invest", "read_order_book", GuideStatus.UNSUPPORTED),
    ("t-invest", "list_accounts", GuideStatus.UNSUPPORTED),
    ("t-invest", "read_history_page", GuideStatus.UNSUPPORTED),
    ("t-invest", "funding", GuideStatus.UNSUPPORTED),
    ("t-invest", "private-input", GuideStatus.UNKNOWN_OPERATION),
    ("private-input", "portfolio", GuideStatus.UNKNOWN_PROVIDER),
])
def test_NegativeGuideLookup(provider, topic, status, capsys):
    """Preserve typed explanations on a valid lookup without trying another scope."""

    result = OperationIndex(provider, Environment.LIVE, topic)
    assert result["status"] is status and result["reason"] and not result["entries"]
    assert RunGuide(["--provider", provider, "--live", topic]) == 0
    streams = capsys.readouterr()
    assert json.loads(streams.out) == result and not streams.err and "private-input" not in streams.out


def test_OperationIdentityAndEnvironment(monkeypatch):
    """A matching operation name in a different binding must not grant support."""

    other = Operation(READ_PORTFOLIO.name, READ_PORTFOLIO.capability)
    descriptor = ConnectorDescriptor("t-invest", (ConnectorProfile(Environment.LIVE, (other,)),))
    monkeypatch.setattr(guide, "AvailableConnectors", lambda: (descriptor,))

    for mode in Environment:
        assert OperationIndex("t-invest", mode, "portfolio")["status"] is GuideStatus.UNSUPPORTED


def test_NeutralGuideUsesOnlyDeclaredBindings(monkeypatch, tmp_path):
    """An independent connector can expose the same keys without implementing the T-Invest facade."""

    mode = Environment.SANDBOX
    descriptor = ConnectorDescriptor("memory", (ConnectorProfile(mode, (READ_PORTFOLIO, LIST_ACCOUNTS)),))
    monkeypatch.setattr(guide, "AvailableConnectors", lambda: (descriptor,))
    index = OperationIndex("memory", mode)
    entries = [item for item in index["entries"] if item["scope"] == "connector"]
    assert tuple(item["operation"] for item in entries) == descriptor.Discover(mode).operations
    assert "tinvest" not in json.dumps(index).lower()
    assert "t-invest" not in json.dumps(index).lower()
    account = AccountRef("memory", mode, "fixture")
    snapshot = PortfolioSnapshot(account, datetime(2026, 1, 15, tzinfo=UTC), ())
    bindings = (READ_PORTFOLIO.Bind(lambda _: snapshot), LIST_ACCOUNTS.Bind(lambda _: (account,)))

    with ConnectorSession(SessionConfig(account, "memory://guide"), bindings) as session:
        for item, result in zip(entries, (snapshot, (account,)), strict=True):
            for topic in (item["task"], item["operation"]):
                entry = OperationIndex("memory", mode, topic)
                assert entry["status"] is GuideStatus.AVAILABLE and entry["entries"] == [item]

            assert item["signature"].startswith("ConnectorSession.Invoke(") and item["connector_support"]
            script = tmp_path / f"{item['operation']}.py"
            script.write_text("\n".join([*item["imports"], item["example"]]), encoding="utf-8")
            outputs = runpy.run_path(str(script), init_globals={"session": session})
            assert result in outputs.values()

    for topic in ("order", "funding", "read_order_book", "read_history_page", "bond"):
        assert OperationIndex("memory", mode, topic)["status"] is GuideStatus.UNSUPPORTED

    assert OperationIndex("memory", mode, "unknown")["status"] is GuideStatus.UNKNOWN_OPERATION


def test_OptionalOperationsRequireTheirOwnKeys(monkeypatch):
    """Shared capability groups and a default catalogue selection cannot enable other operations."""

    mode = Environment.SANDBOX
    profile = ConnectorProfile(mode, (READ_HISTORY_PAGE, READ_ORDER_BOOK, READ_BOND))
    monkeypatch.setattr(guide, "AvailableConnectors", lambda: (ConnectorDescriptor("memory", (profile,)),))

    entries = OperationIndex("memory", mode)["entries"]
    assert tuple(item["operation"] for item in entries if item["connector_support"]) == profile.Discover("memory").operations

    assert OperationIndex("memory", mode, "list_bonds")["status"] is GuideStatus.UNSUPPORTED
    bond = OperationIndex("memory", mode, "bond")["entries"][0]
    assert "InstrumentRef" in bond["units"] and "list_bonds" in bond["units"]
    account = AccountRef("memory", mode, "fixture")

    with ConnectorSession(SessionConfig(account, "memory://guide"), (READ_BOND.Bind(Mock()),)) as session:
        with pytest.raises(UnsupportedOperation) as failure:
            ReadBonds(session)

        assert failure.value.operation == LIST_BONDS.name


@pytest.mark.parametrize("mode", list(Environment))
def test_GuideReportsMissingCredentialBeforeDispatch(mode, monkeypatch, tmp_path):
    """Every example opening a T-Invest client includes the public credential exception."""

    for variable in ("TKS_SANDBOX_TOKEN", "TKS_API_TOKEN"):
        monkeypatch.delenv(variable, raising=False)

    monkeypatch.setattr(BrokerClient, "Invoke", Mock(side_effect=AssertionError("unexpected dispatch")))
    topics = ("portfolio", "order", "funding") if mode is Environment.SANDBOX else ("portfolio", "order")

    for topic in topics:
        item = OperationIndex("t-invest", mode, topic)["entries"][0]
        script = tmp_path / f"{topic}.py"
        script.write_text("\n".join([*item["imports"], item["example"]]), encoding="utf-8")

        with pytest.raises(RuntimeError, match="TKS_"):
            runpy.run_path(str(script), init_globals={"account_id": "fixture"})

        assert "RuntimeError" in item["errors"]
        assert all(not name.startswith("_") for name in item["errors"])


@pytest.mark.parametrize("args", [
    [], ["--provider", "t-invest"], ["--provider", "t-invest", "--live", "--sandbox"],
    ["--provider", "t-invest", "--live", "--live"], ["--provider", "t-invest", "--live", "--buy"],
    ["--provider", "t-invest", "--provider", "private-input", "--sandbox"],
    ["--provider", "t-invest", "--sandbox", "--token", "private-input"],
])
def test_InvalidGuideArguments(args, capsys):
    """Keep ambiguous selection, credentials and executable actions outside the guide."""

    with pytest.raises(SystemExit) as failure:
        RunGuide(args)

    streams = capsys.readouterr()
    assert failure.value.code == 2 and not streams.out and streams.err.startswith("2 PLATFORM_USAGE ")
    assert "private-input" not in streams.err, "Argument values escaped into the guide diagnostic"


def test_ExerciseGuideExamples(monkeypatch, tmp_path):
    """Execute the package's own snippets with in-memory bindings and an intercepted facade boundary."""

    mode = Environment.SANDBOX
    account = AccountRef("t-invest", mode, "fixture")
    instrument = InstrumentRef("t-invest", NativeIdentifier("uid", "fixture"))
    now = datetime(2026, 1, 15, tzinfo=UTC)
    request = TradingScheduleRequest("MOEX", now, now + timedelta(days=1), UTC)
    calendar = TradingCalendar("t-invest", "MOEX", UTC, (), request.starts_at, request.ends_at)
    option = OptionTerms(
        instrument=instrument, underlying=InstrumentRef("t-invest", NativeIdentifier("uid", "base")),
        side=OptionSide.CALL, strike=Money(100, "RUB"), expires_at=now,
    )
    bindings = (
        LIST_BONDS.Bind(lambda key: BondSnapshot(account, "fixture", now, (), selection=key)),
        READ_BOND.Bind(lambda key: BondSnapshot(account, "fixture", now, (BondTerms(instrument=key),), selection=key)),
        READ_BOND_ASSET.Bind(lambda key: BondSnapshot(account, "fixture", now, (), selection=key)),
        READ_OPTION.Bind(lambda _: Observation(account, "fixture", now, (option,))),
        READ_TRADING_SCHEDULE.Bind(lambda _: calendar),
    )
    dispatch = Mock(return_value=PortfolioSnapshot(account, now, ()))
    monkeypatch.setattr(BrokerClient, "Invoke", dispatch)
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", "fixture")
    stopped = Mock()

    with OpenStreams(
        SessionConfig(account, "memory://guide"), supports=lambda _: True,
        start=lambda _: stopped, close=lambda: None, operations=bindings,
    ) as session:
        for item in OperationIndex("t-invest", mode)["entries"]:
            inputs = {
                "session": session, "instrument": instrument, "asset_id": "asset", "request": request,
                "account_id": "fixture", "topic": Topic(account, Channel.PORTFOLIO), "amount": Decimal(1),
                "request_id": "11111111-1111-4111-8111-111111111111", "instrument_id": "ABCDEFGHIJKL", "lots": 1,
            }
            script = tmp_path / f"{item['operation']}.py"
            snippet = item["example"]

            if item["operation"] == "clean_bond_value":
                snippet = "value = " + snippet

            script.write_text("\n".join([*item["imports"], snippet]), encoding="utf-8")
            result = runpy.run_path(str(script), init_globals=inputs)

            if item["operation"] == "clean_bond_value":
                assert result["value"] == Money(1960, "RUB"), "Example lost bond units or applied interest"

    assert [call.args[0].name for call in dispatch.call_args_list] == ["read_portfolio", "sandbox_pay_in", "post_order_async"]
    stopped.assert_called_once_with()

    for item in OperationIndex("t-invest", mode)["entries"]:
        if item["scope"] == "connector" and item["operation"] != READ_PORTFOLIO.name:
            with pytest.raises(RuntimeError, match="session is closed"):
                runpy.run_path(str(tmp_path / f"{item['operation']}.py"), init_globals=inputs)

            assert "RuntimeError" in item["errors"]
