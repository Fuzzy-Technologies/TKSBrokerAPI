"""Exercise the provider-neutral 2.x reference examples without network access."""

import runpy
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest

from tksbrokerapi.connectors.contract import (
    READ_PORTFOLIO,
    AccountRef,
    ConnectorSession,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
    PortfolioPosition,
    PortfolioSnapshot,
    SessionConfig,
)
from tksbrokerapi.presentation.serialization import DeserializeProjection

EXAMPLE = Path(__file__).resolve().parents[1] / "docs" / "examples" / "PortfolioReport2x.py"


def _Module() -> dict[str, Any]:
    """Load the public example functions without running its entry point."""

    return runpy.run_path(str(EXAMPLE))


def test_PortfolioReportKeepsPerItemFailuresAndClosesSession() -> None:
    """Retain invalid, missing and ambiguous items without another connector read."""

    module = _Module()
    account = AccountRef("memory", Environment.SANDBOX, "scope-A")
    shared = NativeIdentifier("ticker", "DUP")
    positions = (
        PortfolioPosition(
            InstrumentRef("memory", NativeIdentifier("uid", "A"), (NativeIdentifier("ticker", "ONE"), shared)),
            InstrumentKind.SHARE, Decimal("12.5"), None,
        ),
        PortfolioPosition(
            InstrumentRef("memory", NativeIdentifier("uid", "B"), (shared,)),
            InstrumentKind.FUND, Decimal(2), Decimal(1),
        ),
    )
    snapshot = PortfolioSnapshot(account, datetime(2026, 12, 15, 18, tzinfo=UTC), positions)
    reads = []
    closes = []

    def Read(_: None) -> PortfolioSnapshot:
        """Record the only provider-neutral read made by the example."""

        reads.append(READ_PORTFOLIO.name)
        return snapshot

    def Open() -> ConnectorSession:
        """Create a fresh scoped session with observable cleanup."""

        config = SessionConfig(account, "memory://portfolio")
        return ConnectorSession(config, (READ_PORTFOLIO.Bind(Read),), close=lambda: closes.append("closed"))

    text = module["RenderPortfolio"](
        Open,
        ("ticker:ONE", "ticker:MISSING", "ticker:DUP", "ticker", 7),
        format="json",
    )
    data = cast(dict[str, Any], DeserializeProjection(cast(str, text))["data"])
    rows = data["rows"]

    assert [row["status"] for row in rows] == [
        "observed", "unavailable", "ambiguous", "invalid", "invalid",
    ]
    assert rows[0]["units"] == Decimal("12.5") and rows[0]["lots"] is None
    assert rows[1]["reason"] == "not observed"
    assert rows[2]["reason"] == "identity matches several positions"
    assert rows[3]["reason"] == rows[4]["reason"] == "use namespace:value"
    assert reads == [READ_PORTFOLIO.name] and closes == ["closed"]


def test_PortfolioReportRunsAsOfflineDocumentation(capsys: pytest.CaptureFixture[str]) -> None:
    """Run the shipped entry point with only its bounded in-memory connector."""

    runpy.run_path(str(EXAMPLE), run_name="__main__")
    output = capsys.readouterr().out

    assert output.startswith("portfolio\n")
    assert "ticker:DEMO" in output and "observed" in output
    assert "ticker:MISSING" in output and "unavailable" in output


def test_PortfolioReportRejectsMutableRequestCollection() -> None:
    """Do not let a caller mutate selection while a projection is being built."""

    module = _Module()
    session = module["OpenExampleSession"]()
    snapshot = session.Invoke(READ_PORTFOLIO, None)
    session.Close()

    try:
        module["QuerySelectedPortfolio"](snapshot, ["ticker:DEMO"])

    except TypeError as error:
        assert "immutable tuple" in str(error)

    else:
        raise AssertionError("A mutable requested-instrument collection was accepted")
