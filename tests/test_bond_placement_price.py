"""Exercise the T-Invest Bond placement MoneyValue through the public report and saved replay."""

import sys
from decimal import Decimal
from pathlib import Path

import pytest
from test_bond_terms import _CONFIG, Recorder

from tksbrokerapi import TKSBrokerAPI
from tksbrokerapi.bond_reports import LoadBondReport, RenderBondReport
from tksbrokerapi.connectors.bonds import BondCatalogue
from tksbrokerapi.connectors.tinvest.bond_report import ReadBondReport

_UID = "ec01d42e-1200-4bdb-869a-2ef1458b0646"
_LISTING = {
    "uid": _UID, "figi": "TEST00000746", "ticker": "DEMO746", "currency": "rub",
    "nominal": {"currency": "rub", "units": "1000", "nano": 0},
}
_ROUTE = "https://example.test/rest/tinkoff.public.invest.api.contract.v1.InstrumentsService/Bonds"
_EMPTY_PLACEMENT = {"currency": "", "units": "0", "nano": 0}


@pytest.mark.parametrize(("fields", "price", "currency"), [
    pytest.param({}, None, None, id="missing"),
    pytest.param({"placementPrice": _EMPTY_PLACEMENT}, None, None, id="zero-with-empty-currency"),
    pytest.param({"placementPrice": _EMPTY_PLACEMENT | {"currency": "usd"}}, Decimal(0), "USD", id="known-zero"),
    pytest.param({"placementPrice": {"currency": "usd", "units": "971", "nano": 1}},
                 Decimal("971.000000001"), "USD", id="known-nonzero"),
])
def test_PlacementPriceSurvivesBondReportAndReplay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fields: dict[str, object],
    price: Decimal | None, currency: str | None,
) -> None:
    """Keep the selected bond and preserve price availability and actual denomination through replay."""

    transport = Recorder({"instruments": [_LISTING | fields]})
    report = ReadBondReport(_CONFIG, lambda _: transport, selection=BondCatalogue(include_all=True), instruments=_UID)

    assert transport.calls == [(_ROUTE, {"instrumentStatus": "INSTRUMENT_STATUS_ALL"})] and transport.closed == 1, (
        "A selected listing must use the requested catalogue once and release its transport"
    )
    assert not report.data["issues"], "A bond with unavailable optional placement terms must remain usable"
    row, = report.data["rows"]
    assert row["instrument_id"] == _UID and row["currency"] == "RUB", "Listing or settlement identity changed"
    assert (row["placementPrice"], row["placementPriceCurrency"]) == (price, currency), (
        "The report supplied a missing price or changed the provider's stated placement denomination"
    )
    assert row["nominal"] == Decimal(1000) and row["nominalCurrency"] == "RUB", "Placement terms changed the par value"
    source, target = tmp_path / "bonds.json", tmp_path / "selected-bond.json"
    source.write_text(RenderBondReport(report, "json"), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "tksbrokerapi", "bonds", str(source), "--instrument-id", _UID, "--format", "json", "--output", str(target),
    ])

    with pytest.raises(SystemExit) as result:
        TKSBrokerAPI.Main()

    assert result.value.code == 0, "The saved CLI could not replay the selected bond"
    assert LoadBondReport(target.read_text(encoding="utf-8")).data["rows"] == (row,), (
        "Saved replay changed the selected listing or its price availability"
    )


@pytest.mark.parametrize("fields", [
    pytest.param({"placementPrice": {"currency": "", "units": "1", "nano": 0}}, id="nonzero-empty-currency"),
    pytest.param({"placementPrice": {"units": "0", "nano": 1}}, id="nanounit-without-currency"),
    pytest.param({"placementPrice": {"currency": "usd", "units": "bad", "nano": 0}}, id="malformed-with-currency"),
    pytest.param({"placementPrice": _EMPTY_PLACEMENT | {"units": False}}, id="boolean-units"),
    pytest.param({"placementPrice": _EMPTY_PLACEMENT | {"nano": False}}, id="boolean-nano"),
    pytest.param({"placementPrice": _EMPTY_PLACEMENT | {"currency": 0}}, id="malformed-currency"),
    pytest.param({"placementPrice": {"units": "0", "currency": ""}}, id="incomplete-price"),
    pytest.param({"nominal": _EMPTY_PLACEMENT}, id="same-value-in-nominal"),
    pytest.param({"aciValue": _EMPTY_PLACEMENT}, id="same-value-in-accrued-interest"),
])
def test_PlacementCompatibilityKeepsInvalidMoneyOutOfReport(fields: dict[str, object]) -> None:
    """Reject invalid placement observations and preserve monetary validation for other bond terms."""

    transport = Recorder({"instruments": [_LISTING | fields]})
    report = ReadBondReport(_CONFIG, lambda _: transport, instruments=_UID)

    assert report.data["rows"] == (), "Invalid money produced a usable listing"
    assert report.data["issues"] == ({"index": 0, "reason": "invalid_listing"},), "The bad row was not diagnosed"
    assert transport.calls == [(_ROUTE, {"instrumentStatus": "INSTRUMENT_STATUS_BASE"})] and transport.closed == 1, (
        "Invalid money caused another request or left the report transport open"
    )
