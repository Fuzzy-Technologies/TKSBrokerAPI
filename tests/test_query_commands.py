"""Verify real offline query services behind the shared command registry."""

from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from io import StringIO
from typing import cast

from tksbrokerapi.command_cli import RunCommandCLI
from tksbrokerapi.connectors.contract import Capability, Environment
from tksbrokerapi.connectors.discovery import SelectConnector
from tksbrokerapi.presentation.serialization import (
    DeserializeProjection,
    SerializeProjection,
)
from tksbrokerapi.projections import Deal, DealKind, Projection
from tksbrokerapi.query_commands import OfflineQueryCommandRegistry

AT = datetime(2026, 12, 15, 12, tzinfo=UTC)


class Payment:
    """One exact payment accepted by the existing deal projection."""

    amount = Decimal("-10.25")
    currency = "RUB"


def _Snapshot() -> dict[str, object]:
    """Return one normalized valuation with no provider or file dependency."""

    return {
        "provider": "memory",
        "environment": "offline",
        "account_id": "fixture",
        "observed_at": AT,
        "nav": Decimal(0),
        "base_currency": "RUB",
        "source_ids": (),
        "positions": (),
        "conflict": None,
        "orders": (),
        "calendar": (),
    }


def _Render(projection: Projection) -> str:
    """Encode the existing projection without changing its fields."""

    return SerializeProjection(projection.name, projection.data)


def test_OfflineHandlersDelegateToRealServicesOncePerRequest() -> None:
    """Keep Python, batch, text and CLI results equal over real query services."""

    calls: list[tuple[str, object]] = []

    def Overview() -> dict[str, object]:
        calls.append(("overview", ()))

        return _Snapshot()

    def Deals(days: int) -> tuple[Deal, ...]:
        calls.append(("deals", days))

        return (Deal("buy-1", DealKind.BUY, Payment(), posted=True),)

    registry = OfflineQueryCommandRegistry(Overview, Deals)
    capabilities = (Capability.PORTFOLIO, Capability.ACCOUNTS)

    for tokens, expected_call in (
        (("overview",), ("overview", ())),
        (("deals", "30"), ("deals", 30)),
    ):
        invocation = registry.Parse(tokens)
        direct = registry.Invoke(invocation, capabilities)
        batch = registry.DispatchBatch(((tokens[0], *tokens[1:]),), capabilities)[0]
        memory = registry.DispatchText(" ".join(tokens), capabilities)
        stdout, stderr = StringIO(), StringIO()
        code = RunCommandCLI(
            registry, tokens, capabilities, _Render, stdout=stdout, stderr=stderr,
        )
        wire = DeserializeProjection(stdout.getvalue())

        assert code == 0 and not stderr.getvalue()
        assert batch.invocation and memory.invocation
        assert invocation.arguments == batch.invocation.arguments == memory.invocation.arguments
        assert direct == batch.result == memory.result
        cli = Projection(cast("str", wire["name"]), cast("Mapping[str, object]", wire["data"]))
        assert cli == direct
        assert calls[-4:] == [expected_call] * 4


def test_AdmissionPrecedesEveryOfflineSourceRead() -> None:
    """Withhold malformed, ambiguous and unsupported requests before a source call."""

    calls: list[tuple[str, object]] = []

    def Overview() -> dict[str, object]:
        calls.append(("overview", ()))

        return _Snapshot()

    def Deals(days: int) -> tuple[Deal, ...]:
        calls.append(("deals", days))

        return ()

    registry = OfflineQueryCommandRegistry(Overview, Deals)
    profile = SelectConnector("t-invest", Environment.SANDBOX)
    cases = (
        (("deals", "0"), (Capability.ACCOUNTS,), 2),
        (("overview", "deals", "30"), (Capability.PORTFOLIO, Capability.ACCOUNTS), 2),
        (("deals", "30"), profile.capabilities, 255),
    )

    for tokens, capabilities, expected in cases:
        assert RunCommandCLI(
            registry, tokens, capabilities, _Render,
            stdout=StringIO(), stderr=StringIO(),
        ) == expected
        assert calls == []

    assert RunCommandCLI(
        registry, ("overview",), profile.capabilities, _Render,
        stdout=StringIO(), stderr=StringIO(),
    ) == 0
    assert calls == [("overview", ())]


def test_OfflineFactoryIsLazyAndHostSurvivesInvalidSource() -> None:
    """Do no construction read and sanitize one rejected snapshot before recovery."""

    reads = 0

    def Overview() -> dict[str, object]:
        nonlocal reads
        reads += 1

        return {} if reads == 1 else _Snapshot()

    registry = OfflineQueryCommandRegistry(Overview, lambda _: ())
    assert reads == 0
    failed = registry.Dispatch(("overview",), (Capability.PORTFOLIO,))
    valid = registry.Dispatch(("overview",), (Capability.PORTFOLIO,))

    assert failed.status.value == "failed" and failed.error == "command failed: ValueError"
    assert valid.result and valid.result.name == "overview"
    assert reads == 2
