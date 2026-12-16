"""Exercise the classic CLI boundary over the shared query registry offline."""

import os
import subprocess
import sys
from collections.abc import Mapping
from decimal import Decimal
from io import StringIO
from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest

from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi.command_registry import CommandRegistry, QueryCommandRegistry
from tksbrokerapi.connectors.contract import Capability, Environment
from tksbrokerapi.connectors.discovery import SelectConnector
from tksbrokerapi.presentation.serialization import (
    DeserializeProjection,
    SerializeProjection,
)
from tksbrokerapi.projections import Projection


def _Registry(calls: list[tuple[str, object]]) -> CommandRegistry:
    """Return deterministic handlers whose normalized arguments are observable."""

    def Overview() -> Projection:
        calls.append(("overview", ()))

        return Projection("overview", {"account": "fixture"})

    def Deals(days: int) -> Projection:
        calls.append(("deals", days))

        return Projection("deals", {"days": days})

    return QueryCommandRegistry(Overview, Deals)


def _Render(projection: Projection) -> str:
    """Use the existing stable projection codec at the CLI boundary."""

    return SerializeProjection(projection.name, projection.data)


@pytest.mark.parametrize(("tokens", "capability", "expected"), [
    (("--overview",), Capability.PORTFOLIO, ("overview", ())),
    (("-d", "30"), Capability.ACCOUNTS, ("deals", 30)),
])
def test_ClassicCLIMatchesPythonBatchAndText(
    tokens: tuple[str, ...], capability: Capability, expected: tuple[str, object],
) -> None:
    """Return one equal typed view and normalized call through every host shape."""

    calls: list[tuple[str, object]] = []
    registry = _Registry(calls)
    canonical = ("overview",) if expected[0] == "overview" else ("deals", "30")
    invocation = registry.Parse(canonical)
    python_result = registry.Invoke(invocation, (capability,))
    batch = registry.DispatchBatch((tokens,), (capability,))[0]
    memory = registry.DispatchText(" ".join(tokens), (capability,))
    stdout, stderr = StringIO(), StringIO()
    code = broker.RunCommandCLI(
        registry, tokens, (capability,), _Render, stdout=stdout, stderr=stderr,
    )
    wire = DeserializeProjection(stdout.getvalue())
    cli_result = Projection(cast("str", wire["name"]), cast("Mapping[str, object]", wire["data"]))

    assert code == 0 and not stderr.getvalue()
    assert batch.invocation and memory.invocation
    assert invocation.arguments == batch.invocation.arguments == memory.invocation.arguments
    assert python_result == batch.result == memory.result == cli_result
    assert calls == [expected] * 4, "one adapter changed arguments or invoked a handler more than once"


def test_RejectedCLIRequestsMakeNoCallsAndHostSurvives(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject invalid, ambiguous and unsupported requests before any application read."""

    calls: list[tuple[str, object]] = []
    registry = _Registry(calls)
    profile = SelectConnector("t-invest", Environment.SANDBOX)
    broker_constructor = Mock(side_effect=AssertionError("a registry command constructed the legacy broker"))
    monkeypatch.setattr(broker, "TinkoffBrokerServer", broker_constructor)
    assert Capability.PORTFOLIO in profile.capabilities and Capability.ACCOUNTS not in profile.capabilities

    cases = (
        (("deals", "0"), (Capability.ACCOUNTS,), 2, "days requires a positive integer"),
        (("private-token",), (Capability.PORTFOLIO,), 2, "unknown command"),
        (("--overview", "--deals", "30"), (Capability.PORTFOLIO, Capability.ACCOUNTS), 2,
         "wrong argument count for overview"),
        (("deals", "30"), profile.capabilities, 255, "required capability is unavailable: accounts"),
    )

    for tokens, capabilities, expected_code, expected_error in cases:
        stdout, stderr = StringIO(), StringIO()
        code = broker.RunCommandCLI(
            registry, tokens, capabilities, _Render, stdout=stdout, stderr=stderr,
        )
        assert code == expected_code and not stdout.getvalue()
        assert stderr.getvalue() == expected_error + "\n"
        assert calls == []
        broker_constructor.assert_not_called()

    stdout, stderr = StringIO(), StringIO()
    code = broker.RunCommandCLI(
        registry, ("-o",), profile.capabilities, _Render, stdout=stdout, stderr=stderr,
    )
    assert code == 0 and not stderr.getvalue()
    wire = DeserializeProjection(stdout.getvalue())
    assert wire["name"] == "overview" and wire["data"] == {"account": "fixture"}
    assert calls == [("overview", ())], "a rejected request poisoned the next valid command"


def test_OutputFailuresAreSanitizedAndInterruptionsPropagate() -> None:
    """Keep renderer diagnostics private and leave signal policy to the process host."""

    registry = _Registry([])
    stdout, stderr = StringIO(), StringIO()

    def Broken(_: Projection) -> str:
        raise RuntimeError("private-render-value")

    assert broker.RunCommandCLI(
        registry, ("overview",), (Capability.PORTFOLIO,), Broken, stdout=stdout, stderr=stderr,
    ) == 255
    assert not stdout.getvalue() and stderr.getvalue() == "command output failed: RuntimeError\n"

    def Interrupted() -> Projection:
        raise KeyboardInterrupt("private-signal-value")

    interrupted = QueryCommandRegistry(Interrupted, lambda _: Projection("deals", {}))

    with pytest.raises(KeyboardInterrupt, match="private-signal-value"):
        broker.RunCommandCLI(
            interrupted, ("overview",), (Capability.PORTFOLIO,), _Render,
            stdout=StringIO(), stderr=StringIO(),
        )


_SUBPROCESS = r"""
import sys
from datetime import UTC, datetime
from decimal import Decimal
from tksbrokerapi.TKSBrokerAPI import RunCommandCLI
from tksbrokerapi.connectors.contract import Capability, Environment
from tksbrokerapi.connectors.discovery import SelectConnector
from tksbrokerapi.presentation.serialization import SerializeProjection
from tksbrokerapi.projections import Deal, DealKind
from tksbrokerapi.query_commands import OfflineQueryCommandRegistry

mode, *tokens = sys.argv[1:]
capabilities = (
    SelectConnector("t-invest", Environment.SANDBOX).capabilities
    if mode == "profile" else (Capability.PORTFOLIO, Capability.ACCOUNTS)
)

def Overview():
    return {
        "provider": "memory", "environment": "offline", "account_id": "redirected",
        "observed_at": datetime(2026, 12, 15, 12, tzinfo=UTC), "nav": Decimal(0),
        "base_currency": "RUB", "source_ids": (), "positions": (), "conflict": None,
        "orders": (), "calendar": (),
    }

class Payment:
    amount = Decimal(-30)
    currency = "RUB"

def Deals(days):
    if mode == "profile":
        raise AssertionError("an unavailable command reached its handler")
    assert days == 30
    return (Deal("buy-1", DealKind.BUY, Payment(), posted=True),)

registry = OfflineQueryCommandRegistry(Overview, Deals)
render = lambda result: SerializeProjection(result.name, result.data)
raise SystemExit(RunCommandCLI(registry, tokens, capabilities, render))
"""


@pytest.mark.parametrize(("arguments", "code", "name", "error"), [
    (("all", "-o"), 0, "overview", ""),
    (("all", "--deals", "30"), 0, "deals", ""),
    (("all", "--deals", "0"), 2, None, "days requires a positive integer\n"),
    (("all", "private-token"), 2, None, "unknown command\n"),
    (("all", "--overview", "--deals", "30"), 2, None, "wrong argument count for overview\n"),
    (("profile", "--deals", "30"), 255, None, "required capability is unavailable: accounts\n"),
])
def test_RedirectedSubprocessUsesClassicExitAndOutputBaseline(
    arguments: tuple[str, ...], code: int, name: str | None, error: str,
) -> None:
    """Keep stdout machine-readable and failures on stderr across a real process exit."""

    root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.pop("TKS_API_TOKEN", None)
    environment.pop("TKS_ACCOUNT_ID", None)
    result = subprocess.run(
        [sys.executable, "-c", _SUBPROCESS, *arguments],
        cwd=root,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == code and result.stderr == error

    if name is None:
        assert not result.stdout

    else:
        wire = DeserializeProjection(result.stdout)
        assert wire["name"] == name

        if name == "overview":
            assert wire["data"]["account"]["account_id"] == "redirected"

        else:
            assert wire["data"]["summary"]["buyTotal"] == {"rub": Decimal(-30)}
