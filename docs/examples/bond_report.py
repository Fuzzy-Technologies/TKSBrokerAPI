"""Save a synthetic public bond report for the offline bonds command."""

from datetime import UTC, datetime
from pathlib import Path

from tksbrokerapi.bond_reports import BondTable, LoadBondReport, RenderBondReport
from tksbrokerapi.connectors.bonds import BondCatalogue
from tksbrokerapi.connectors.contract import AccountRef, Environment, SessionConfig
from tksbrokerapi.connectors.tinvest.bond_report import ReadBondReport
from tksbrokerapi.connectors.tinvest.bonds import DecodeBonds


def Main() -> None:
    """Filter two listings that share a ticker, then verify the public snapshot."""

    config = SessionConfig(AccountRef("t-invest", Environment.SANDBOX, "demo"), "https://example.test/rest")
    source = {"instruments": [
        {"uid": "sample-1", "ticker": "SAME", "currency": "rub", "ratings": []},
        {"uid": "sample-2", "ticker": "SAME", "currency": "usd"},
    ]}
    catalogue = DecodeBonds(
        config, BondCatalogue(include_all=True), source,
        observed_at=datetime(2026, 12, 14, 21, 45, tzinfo=UTC),
    )
    report = ReadBondReport(config, catalogue=catalogue, predicate=lambda terms: terms.settlement_currency == "RUB")
    text = RenderBondReport(report, "json")
    assert LoadBondReport(text) == report
    assert list(BondTable(report).index) == [("instrument_uid", "sample-1")]
    with Path("bonds.json").open("x", encoding="utf-8") as output:
        output.write(text)


if __name__ == "__main__":
    Main()
