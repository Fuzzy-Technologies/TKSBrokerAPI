"""Check the daily functional scenario matrix against the installed CLI and provider evidence."""

import argparse
import sys
from importlib import import_module
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from test_functional_alive_guard import NEW_ACCOUNT

from tksbrokerapi import TKSBrokerAPI as api
from tksbrokerapi._version import __version__

SCRIPTS = Path(__file__).resolve().parents[1] / ".github/scripts"
COMMAND_GROUPS = {
    frozenset(group.split()) for group in (
        "--help -h", "--version --ver", "--list -l", "--list-xlsx -x", "--bonds-xlsx -b", "--search -s",
        "--search-literal", "--info -i", "--calendar -c", "--price", "--prices -p", "--overview -o",
        "--overview-digest", "--overview-positions", "--overview-orders", "--overview-analytics", "--overview-calendar",
        "--deals -d", "--history --get-history -gh", "--load-history -lh", "--render-chart", "--history-auto-updater -hu",
        "--trade", "--buy", "--sell", "--order", "--buy-limit", "--sell-limit", "--buy-stop", "--sell-stop",
        "--close-order --cancel-order", "--close-orders --cancel-orders", "--close-trade --cancel-trade",
        "--close-trades --cancel-trades", "--close-all --cancel-all", "--limits --withdrawal-limits -w", "--user-info -u",
        "--account --accounts -a", "--open-account", "--pay-in", "--close-account", "overview", "bonds",
    )
} | {frozenset({command}) for command in ("orders submit", "orders cancel", "orders state")}
INSTRUMENT = {"figi": "TEST-FIGI", "uid": "fixture-security"}
TRADING_STATUS = {
    "figi": "TEST-FIGI", "instrumentUid": "fixture-security", "tradingStatus": "SECURITY_TRADING_STATUS_NORMAL_TRADING",
    "limitOrderAvailableFlag": True, "marketOrderAvailableFlag": True, "apiTradeAvailableFlag": True, "onlyBestPrice": False,
}


@pytest.fixture(name="scenarios")
def _Scenarios(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Import the CI implementation without adding the whole checkout to the search path."""

    monkeypatch.syspath_prepend(str(SCRIPTS))

    return import_module("functional.scenarios")


def test_InstalledCommandManifestIsExhaustive(scenarios: ModuleType) -> None:
    """Require every installed action spelling and a report row for its scenario."""

    scenarios.CheckCoverage()
    coverage = scenarios.Coverage()
    assert {frozenset(names) for names in coverage.values()} == COMMAND_GROUPS, "An installed CLI action or alias is untested"
    assert set(coverage) <= set(scenarios.Planned()), "A mapped command is missing from the reporting checklist"
    assert len(coverage) == len(COMMAND_GROUPS), "Several scenarios claim the same action group"


@pytest.mark.parametrize("drift", ["new-action", "new-option", "action-alias", "orders-alias", "overview-option", "bonds-option"])
def test_ActualParserDriftFailsBeforeAnySandboxDispatch(
    scenarios: ModuleType, monkeypatch: pytest.MonkeyPatch, drift: str,
) -> None:
    """Inject real argparse changes to ensure coverage is inspected rather than inferred from source text."""

    argument = argparse.ArgumentParser.add_argument
    subcommand = argparse._SubParsersAction.add_parser

    def AddArgument(parser: argparse.ArgumentParser, *args: str, **kwargs: Any) -> argparse.Action:
        """Install one independent modification at the matching parser boundary."""

        if args and args[0] == "--version":
            if drift == "new-action":
                argument(parser, "--fixtures-added", action="store_true", help="Action: a fixture command")

            elif drift == "new-option":
                argument(parser, "--fixtures-option", action="store_true", help="Option: a fixture option")

            elif drift == "action-alias":
                args += ("--fixtures-version",)

        if args == ("snapshot",):
            description = parser.description or ""

            if (drift == "overview-option" and "account snapshot" in description) or (
                drift == "bonds-option" and "bond report" in description
            ):
                argument(parser, "--fixtures-option", action="store_true")

        return argument(parser, *args, **kwargs)

    def AddSubcommand(parser: Any, name: str, **kwargs: Any) -> argparse.ArgumentParser:
        """Simulate a new installed alias for the order-state command."""

        if name == "state" and drift == "orders-alias":
            kwargs["aliases"] = ["fixture-state"]

        return subcommand(parser, name, **kwargs)

    monkeypatch.setattr(argparse.ArgumentParser, "add_argument", AddArgument)
    monkeypatch.setattr(argparse._SubParsersAction, "add_parser", AddSubcommand)

    with pytest.raises(RuntimeError):
        scenarios.CheckCoverage()


def test_ScenarioInvokesRealVersionAndRejectsAnUnexpectedExit(scenarios: ModuleType) -> None:
    """Exercise the installed entry point for a success, a known usage error and an unexpected error."""

    scope = SimpleNamespace(account=NEW_ACCOUNT, calls=[])
    assert __version__ in scenarios.CLI(scope, "--version"), "Scenario did not capture the installed version"
    scenarios.CLI(scope, "--ticker", "SBER", "--buy", "0", expected=2)

    with pytest.raises(RuntimeError):
        scenarios.CLI(scope, "--ticker", "SBER", "--buy", "0")

    assert scope.calls == [], "Local argument validation performed a broker request"


def test_UnexpectedCliStderrIsAFailureWithoutLeakingOutput(scenarios: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject an apparent success when the CLI emits a diagnostic to stderr."""

    def FaultyMain() -> None:
        """Simulate an application that fails to set its exit status on a diagnostic."""

        print("fixture-private-cli-message", file=sys.stderr)
        raise SystemExit(0)

    monkeypatch.setattr(api, "Main", FaultyMain)
    scope = SimpleNamespace(account=NEW_ACCOUNT, calls=[])

    with pytest.raises(RuntimeError) as failure:
        scenarios.CLI(scope, "--version")

    assert "fixture-private-cli-message" not in str(failure.value)


@pytest.mark.parametrize(("amended", "expected"), [
    ({}, ""),
    ({"tradingStatus": "SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING"}, "market-closed"),
    ({"limitOrderAvailableFlag": False}, "orders-unavailable"),
    ({"onlyBestPrice": True}, "orders-unavailable"),
    ({"tradingStatus": "SECURITY_TRADING_STATUS_UNSPECIFIED"}, None),
    ({"tradingStatus": "UNKNOWN_STATUS"}, None),
    ({"marketOrderAvailableFlag": "false"}, None),
    ({"instrumentUid": "fixture-wrong-instrument"}, None),
])
def test_OnlyDocumentedPreconditionsMaySkipTrading(
    scenarios: ModuleType, amended: dict[str, object], expected: str | None,
) -> None:
    """Distinguish a known provider state from malformed or misrouted evidence."""

    client = Mock()
    client.RequestTradingStatus.return_value = TRADING_STATUS | amended
    scope = SimpleNamespace(client=client)

    if expected is None:
        with pytest.raises(RuntimeError):
            scenarios.TradingStatus(scope, INSTRUMENT)

    else:
        assert scenarios.TradingStatus(scope, INSTRUMENT) == expected

    client.RequestTradingStatus.assert_called_once()
