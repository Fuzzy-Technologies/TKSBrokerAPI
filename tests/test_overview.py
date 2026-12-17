"""Use independent fixture values to check composable offline account views."""

from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from tksbrokerapi.overview import Allocation, Main, Positions, QueryOverview, Totals


class Result(NamedTuple):
    """Provide an application projection without importing any presentation modules."""

    name: str
    data: Mapping[str, Any]


def Position(
    identity: str, currency: str, units: int, amount: int, country: str | None,
    *, asset: str = "cash", reserved: int = 0,
) -> dict[str, Any]:
    """Describe a normalized valuation independent of the grouping algorithm."""

    return {
        "source_id": identity,
        "instrument_id": "id-" + identity,
        "currency": currency,
        "quantity": Decimal(units),
        "reserved_units": Decimal(reserved),
        "value": Decimal(amount),
        "asset": asset,
        "country": country,
        "metadata_resolved": country is not None,
        "sector": "cash" if asset == "cash" else "industry",
    }


def Snapshot(nav: int, *positions: dict[str, Any]) -> dict[str, Any]:
    """Build one timestamped account observation with separate order and calendar blocks."""

    return {
        "account_id": "9007199254740993",
        "provider": "fixture",
        "environment": "sandbox",
        "observed_at": datetime(2026, 12, 12, tzinfo=UTC),
        "nav": Decimal(nav),
        "base_currency": "RUB",
        "source_ids": tuple(row["source_id"] for row in positions),
        "positions": positions,
        "orders": ({"order_id": "pending", "quantity": Decimal(1)},),
        "calendar": ({"payment_id": "coupon", "amount": Decimal(20)},),
    }


def CashSnapshot() -> dict[str, Any]:
    """Four currencies have balances and two catalogue records are missing."""

    return Snapshot(
        990,
        Position("R", "RUB", 500, 500, "RU"),
        Position("U", "USD", 2, 160, None, reserved=1),
        Position("E", "EUR", 3, 270, None),
        Position("C", "CNY", 5, 60, "CN"),
    )


def OffsetSnapshot() -> dict[str, Any]:
    """Duplicating RUB cash would exactly compensate for dropping both foreign rows."""

    return Snapshot(
        1000,
        Position("S", "RUB", 1, 800, "ru", asset="share"),
        Position("R", "RUB", 100, 100, "RU"),
        Position("U", "USD", 1, 60, None, reserved=1),
        Position("E", "EUR", 1, 40, None),
    )


def test_FourCashRowsAndOptionalMetadata() -> None:
    """Preserve each missing currency's own identities, units, reserve and value."""

    result = QueryOverview(CashSnapshot(), Result)
    assert result.name == "overview", "a renderer received the wrong view name"
    data = result.data
    rows = data["positions"]
    expected = (
        ("R", "id-R", "RUB", 500, 0, 500, True),
        ("U", "id-U", "USD", 2, 1, 160, False),
        ("E", "id-E", "EUR", 3, 0, 270, False),
        ("C", "id-C", "CNY", 5, 0, 60, True),
    )
    fields = ("source_id", "instrument_id", "currency", "quantity", "reserved_units", "value", "metadata_resolved")
    assert tuple(tuple(row[key] for key in fields) for row in rows) == expected, "cash details differ from the source"
    assert data["totals"]["known_value"] == data["totals"]["nav"] == 990, "the enriched total lost foreign cash"
    assert data["orders"][0]["order_id"] == "pending", "the order block was dropped"
    assert data["calendar"][0]["amount"] == 20, "the bond calendar changed"
    unknown = data["allocation"]["country"]["unknown"]
    assert unknown["value"] == 430 and unknown["sources"] == ("U", "E"), "wrong unknown-country exposure"


def test_OffsettingErrorsCannotPassOnTotalsAlone() -> None:
    """Check independent identities and amounts before comparing the dimension totals."""

    source = OffsetSnapshot()

    with localcontext() as context:
        context.prec = 1
        data = QueryOverview(source, Result).data

    assert data["allocation"]["currency"] == {
        "RUB": {"value": 900, "percent": 90, "sources": ("S", "R")},
        "USD": {"value": 60, "percent": 6, "sources": ("U",)},
        "EUR": {"value": 40, "percent": 4, "sources": ("E",)},
    }, "the currency breakdown passed a compensating error"
    assert data["allocation"]["country"] == {
        "RU": {"value": 900, "percent": 90, "sources": ("S", "R")},
        "unknown": {"value": 100, "percent": 10, "sources": ("U", "E")},
    }, "country codes or unresolved contributors changed"

    for dimension, groups in data["allocation"].items():
        observed = Counter(source_id for bucket in groups.values() for source_id in bucket["sources"])
        assert observed == Counter(("S", "R", "U", "E")), f"{dimension} miscounted source positions"
        assert sum(bucket["value"] for bucket in groups.values()) == 1000, f"{dimension} used a different NAV"
        assert sum(bucket["percent"] for bucket in groups.values()) == 100, f"{dimension} lost weight"


def test_IndependentNavAndUnpricedExposure() -> None:
    """Do not redistribute omitted value or invent a weight for unknown observations."""

    source = Snapshot(1000, Position("R", "RUB", 900, 900, "RU"))
    positions = Positions(source)
    assert Totals(positions, Decimal(1000), "RUB")["complete"] is False, "a partial portfolio appeared complete"
    assert Allocation(positions, "currency", Decimal(1000)) == {
        "RUB": {"value": 900, "percent": 90, "sources": ("R",)},
    }, "the valuation denominator silently shrank"
    unknown = Position("N", "RUB", 1, 100, None, asset="note") | {"value": None}
    data = QueryOverview(Snapshot(1000, *source["positions"], unknown), Result).data
    assert data["allocation"]["country"]["unknown"]["percent"] is None, "a missing mark became zero"
    zero = QueryOverview(Snapshot(0, Position("R", "RUB", 0, 0, "RU")), Result)
    assert zero.data["allocation"]["currency"]["RUB"]["percent"] is None, "zero NAV produced a weight"


def test_ShortAndUnpricedHoldingAtMatchingNav() -> None:
    """A short offsets cash, but a matching net value cannot price an unmarked note."""

    source = Snapshot(
        1000,
        Position("R", "RUB", 1200, 1200, "RU"),
        Position("S", "USD", -2, -200, "US", asset="share"),
        Position("N", "RUB", 1, 0, "RU", asset="note") | {"value": None},
    )
    data = QueryOverview(source, Result).data
    assert data["totals"]["known_value"] == 1000, "The short must reduce net account value"
    assert data["totals"]["complete"] is False, "Matching NAV concealed a missing mark"
    currencies = data["allocation"]["currency"]
    assert currencies["USD"] == {
        "value": -200, "percent": -20, "sources": ("S",),
    }, "The short became a positive currency exposure"
    assert currencies["RUB"] == {
        "value": None, "percent": None, "sources": ("R", "N"),
    }, "The priced cash balance became a valuation of the entire RUB bucket"


def test_MissingAndDuplicateIdentitiesFail() -> None:
    """Reject missing or doubled rows even before the total is examined."""

    source = OffsetSnapshot()
    positions = source["positions"]

    for invalid in (positions[:-1], positions[:2] * 2):
        with pytest.raises(ValueError, match="holding identity"):
            QueryOverview(source | {"positions": invalid}, Result)


def test_OfflineCommand(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Run the same composed query for the console and an explicit file target."""

    class Reports:
        """Record output selections without depending on a particular renderer."""

        def Render(self, projection: Result, format: str) -> str:
            """Check output fields independently of the Python query tests."""

            return f"{format} {projection.data['allocation']['currency']['USD']['percent']}"

        def Save(self, projection: Result, format: str, path: Path) -> None:
            """Save only to the caller's explicit path."""

            path.write_text(self.Render(projection, format), encoding="utf-8")

    def Decode(text: str) -> dict[str, object]:
        """Simulate a validated application codec receiving one original snapshot."""

        assert text == "fixture", "the input snapshot changed during export"

        return {"name": "overview_snapshot", "data": OffsetSnapshot()}

    source = tmp_path / "source.json"
    source.write_text("fixture", encoding="utf-8")
    outputs = Reports()
    assert Main([str(source)], deserialize=Decode, project=Result, outputs=outputs) == 0, "the console command failed"
    assert capsys.readouterr().out == "console 6\n", "the CLI computed the wrong USD percentage"
    assert list(tmp_path.iterdir()) == [source], "a silent export appeared on disk"
    target = tmp_path / "report.md"
    args = [str(source), "--format", "markdown", "--output", str(target)]
    assert Main(args, deserialize=Decode, project=Result, outputs=outputs) == 0, "explicit export failed"
    assert target.read_text(encoding="utf-8") == "markdown 6", "the file output diverged from the CLI"

    with pytest.raises(SystemExit) as failure:
        Main([str(source), "--output", str(source)], deserialize=Decode, project=Result, outputs=outputs)

    assert failure.value.code == 2 and source.read_text(encoding="utf-8") == "fixture", "input protection failed"


def test_MixedHoldingsIncludeTheBondAccrualOnce() -> None:
    """Track four cash balances and the marked securities through a single valuation."""

    source = Snapshot(
        10000,
        Position("R", "RUB", 3699, 3699, "RU"),
        Position("U", "USD", 1, 53, None, reserved=1),
        Position("E", "EUR", 1, 41, None),
        Position("C", "CNY", 1, 5, "CN"),
        Position("S", "RUB", 1, 3400, "RU", asset="share"),
        Position("B", "RUB", 1, 1980 + 20, "RU", asset="bond"),
        Position("F", "RUB", 1, 802, "RU", asset="fund"),
    )
    data = QueryOverview(source, Result).data
    actual = data["allocation"]
    expected = {"RUB": "99.01", "USD": "0.53", "EUR": "0.41", "CNY": "0.05"}

    for code, weight in expected.items():
        assert actual["currency"][code]["percent"] == Decimal(weight), f"incorrect {code} share"

    assert actual["country"]["unknown"]["value"] == 94, "the unresolved currency amount was lost"
    assert actual["asset"]["bond"]["value"] == 2000, "bond accrued interest was dropped or counted twice"
    assert sum(group["value"] for group in actual["sector"].values()) == 10000, "sector NAV diverged"


def test_UnknownValuesAndUnobservedBlocksRemainDistinct() -> None:
    """Keep unknown reservations, missing order evidence and a confirmed empty calendar separate."""

    row = Position("R", "RUB", 100, 100, "RU") | {"reserved_units": None}
    source = Snapshot(100, row) | {"orders": None, "calendar": [], "conflict": "different_revisions"}
    view = QueryOverview(source, Result).data
    assert view["positions"][0]["reserved_units"] is None, "missing custody evidence became a confirmed zero"
    assert view["conflict"] == "different_revisions", "the inventory conflict disappeared"
    assert view["orders"] is None and view["calendar"] == (), "unavailable and empty results collapsed"

    with pytest.raises(ValueError, match="finite Decimal"):
        QueryOverview(source | {"nav": 100.0}, Result)


@pytest.mark.parametrize("code", ["u\u017fd", "\u212aZT", "U\u0405D", "U S D"])
def test_RejectAmbiguousCurrenciesBeforeUppercasing(code: str) -> None:
    """Reject deceptive source codes before they can merge into another currency bucket."""

    row = Position("U", code, 1, 60, None)

    with pytest.raises(ValueError, match="ASCII code"):
        QueryOverview(Snapshot(60, row), Result)

    with pytest.raises(ValueError, match="ASCII code"):
        QueryOverview(OffsetSnapshot() | {"base_currency": code}, Result)
