"""Keep known, unavailable and invalid placement prices distinct in a single Bonds response."""

from decimal import Decimal
from uuid import UUID

import pytest
from test_bond_terms import _CONFIG, Recorder

from tksbrokerapi.bond_reports import LoadBondReport, RenderBondReport
from tksbrokerapi.connectors.bonds import BondCatalogue
from tksbrokerapi.connectors.tinvest.bond_report import ReadBondReport


@pytest.mark.parametrize("invalid", [
    pytest.param({"currency": "", "units": "0", "nano": 1}, id="unlabelled-nanounit"),
    pytest.param({"currency": "", "nano": 0}, id="missing-units"),
    pytest.param({"currency": "", "units": "0", "nano": 0, "code": 3}, id="extended-zero"),
    pytest.param({"currency": " ", "units": "0", "nano": 0}, id="padded-currency"),
])
def test_MixedPlacementCatalogueSurvivesReplay(invalid: dict[str, object]) -> None:
    """Reject only the malformed row and keep the two other rows distinguishable after saved replay."""

    unavailable = {"currency": "", "units": "0", "nano": 0}
    prices = [unavailable, invalid, unavailable | {"currency": "usd"}]
    listings = [{
        "uid": str(UUID(int=700 + index)), "ticker": f"DEMO{index}", "figi": f"TEST{index:08d}",
        "currency": "rub", "nominal": {"currency": "rub", "units": "1000", "nano": 0},
        "placementPrice": price,
    } for index, price in enumerate(prices)]
    transport = Recorder({"instruments": listings})
    report = ReadBondReport(_CONFIG, lambda _: transport, selection=BondCatalogue(include_all=True))
    assert len(transport.calls) == 1 and transport.closed == 1

    for snapshot in (report, LoadBondReport(RenderBondReport(report, "json"))):
        rows = snapshot.data["rows"]
        assert snapshot.data["issues"] == ({"index": 1, "reason": "invalid_listing"},)
        assert len(rows) == 2
        assert {row["instrument_id"]: (row["placementPrice"], row["placementPriceCurrency"]) for row in rows} == {
            str(UUID(int=700)): (None, None), str(UUID(int=702)): (Decimal(0), "USD"),
        }
