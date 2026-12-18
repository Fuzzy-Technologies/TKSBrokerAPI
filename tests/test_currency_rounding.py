"""Exercise ADR 0015 with independent arithmetic, source evidence and offline replay."""

from datetime import UTC, datetime
from decimal import ROUND_UP, Decimal, Inexact, localcontext
from itertools import permutations

import pytest

from tksbrokerapi.domain.money import Money
from tksbrokerapi.domain.rounding import POLICY_VERSION, CurrencyRule, MonetaryResult
from tksbrokerapi.overview import QueryOverview, ReadOverview
from tksbrokerapi.presentation.serialization import (
    DeserializeProjection,
    SerializeProjection,
)
from tksbrokerapi.projections import Deal, DealKind, Projection, QueryDeals


def _Snapshot(code: str, *values: str | None) -> dict:
    """Assign each independent price to a distinct holding with optional metadata."""

    rows = [
        {
            "source_id": str(index), "instrument_id": f"id-{index}", "asset": "share",
            "quantity": Decimal(1), "reserved_units": None, "metadata_resolved": False,
            "currency": "USD", "value": Decimal(value) if value is not None else None,
        }
        for index, value in enumerate(values)
    ]

    return {
        "base_currency": code, "account_id": "test", "provider": "fixture", "environment": "sandbox",
        "positions": rows, "source_ids": [row["source_id"] for row in rows], "nav": Decimal("100.00"),
        "observed_at": datetime(2026, 12, 18, tzinfo=UTC), "currency_policy_version": POLICY_VERSION,
    }


@pytest.mark.parametrize("code", ["RUB", "EUR", "USD"])
@pytest.mark.parametrize(("known", "delta", "state"), [
    ("100", "0", "exact"),
    ("99.990001", "0.009999", "below_minor_unit"),
    ("100.009999", "-0.009999", "below_minor_unit"),
    ("99.990000", "0.010000", "mismatch"),
    ("100.010000", "-0.010000", "mismatch"),
    ("99.989999", "0.010001", "mismatch"),
    ("100.010001", "-0.010001", "mismatch"),
    ("100.003640", "-0.003640", "below_minor_unit"),
    ("100.005740", "-0.005740", "below_minor_unit"),
    ("99.998568", "0.001432", "below_minor_unit"),
    ("100.0000000001", "-0.0000000001", "below_minor_unit"),
])
def test_ExactDeltaBeforeDisplay(code, known, delta, state):
    """Exercise signed boundaries before and after snapshot and report serialization."""

    snapshot = _Snapshot(code, known)
    direct = QueryOverview(snapshot, Projection)
    replay = ReadOverview(SerializeProjection("overview_snapshot", snapshot))
    assert replay == direct
    totals = direct.data["totals"]
    assert totals["nav"] == Decimal("100.00") and totals["known_value"] == Decimal(known)
    assert totals["data_complete"] is True and totals["complete"] is (state == "exact")
    assert totals["delta"] == Decimal(delta) and totals["nav_reconciliation"] == state
    assert totals["currency_rule"]["currency"] == code
    assert totals["currency_rule"]["minor_unit"] == Decimal("0.01")

    if known == "100.005740":
        assert str(totals["rounded_known_value"]) == "100.01" and str(totals["rounded_nav"]) == "100.00"

    for kind in ("json", "xml", "yaml", "csv"):
        output = SerializeProjection(direct.name, direct.data, format=kind)
        assert DeserializeProjection(output, format=kind)["data"]["totals"] == totals


@pytest.mark.parametrize(("code", "known", "state", "rounded"), [
    ("JPY", "100.50", "below_minor_unit", "100"),
    ("JPY", "99", "mismatch", "99"),
    ("KWD", "100.0005", "below_minor_unit", "100.000"),
    ("KWD", "99.999", "mismatch", "99.999"),
    ("CLF", "99.99995", "below_minor_unit", "100.0000"),
    ("XAU", "100", "unverifiable", None),
    ("ZZZ", "100.01", "unverifiable", None),
])
def test_ReportingUnit(code, known, state, rounded):
    """Use reporting units even when all instrument denominations differ."""

    data = QueryOverview(_Snapshot(code, known), Projection).data["totals"]
    assert data["nav_reconciliation"] == state and data["data_complete"] is True
    assert data["delta"] == Decimal(100) - Decimal(known)

    if rounded is None:
        assert data["currency_rule"]["status"] == "unknown_minor_unit"
        assert data["rounded_nav"] is data["rounded_known_value"] is None
        assert data["known_value"] == Decimal(known)

    else:
        assert str(data["rounded_known_value"]) == rounded


def test_MissingEvidenceAndMixedScope():
    """Incomplete inputs, unsupported policies and incompatible revisions cannot authorize equality."""

    partial = QueryOverview(_Snapshot("RUB", "100", None), Projection).data["totals"]
    assert partial["nav"] == partial["known_value"]
    assert not partial["data_complete"] and not partial["complete"]
    assert partial["nav_reconciliation"] == "unverifiable" and partial["delta"] is None
    mixed = _Snapshot("RUB", "100") | {"conflict": "different_revisions"}
    totals = QueryOverview(mixed, Projection).data["totals"]
    assert totals["complete"] and totals["data_complete"]
    assert totals["nav_reconciliation"] == "unverifiable" and totals["delta"] is None
    mixed["currency_policy_version"] = "future"

    with pytest.raises(ValueError, match="version"):
        ReadOverview(SerializeProjection("overview_snapshot", mixed))


def test_ExactAggregationAndHostileContext():
    """Two displayed zeros contribute a kopeck without changing prices, reservations or percentages."""

    source = _Snapshot("rub", "99.992", "0.004", "0.004")

    with localcontext() as context:
        context.prec = 2
        context.rounding = ROUND_UP
        context.traps[Inexact] = True
        report = QueryOverview(source, Projection).data
        rule = CurrencyRule("RUB")
        assert rule.Round(Decimal("1.005")) == Decimal("1.00")
        assert rule.Round(Decimal("-1.015")) == Decimal("-1.02")
        assert str(rule.Round(Decimal("-0.001"))) == "0.00"
        assert rule.Round(Decimal("999999999999999999999.995")) == Decimal("1000000000000000000000.00")

    assert report["totals"]["nav_reconciliation"] == "exact"
    assert report["rounded"]["allocation"]["asset"]["share"] == Decimal("100.00")
    assert sum(row["value"] for row in report["rounded"]["positions"]) == Decimal("99.99")
    assert report["positions"][1]["value"] == source["positions"][1]["value"] == Decimal("0.004")
    assert report["allocation"]["asset"]["share"]["percent"] == 100


def test_SettledCashRemainsExact():
    """Apply the shared policy to final sums, never to individual ledger postings."""

    deals = [
        Deal(str(index), DealKind.DIVIDEND, Money(value, code), True)
        for index, (code, value) in enumerate([("USD", "0.004"), ("USD", "0.004"), ("JPY", "1.5")])
    ]
    report = QueryDeals(deals).data
    assert report["operations"][0]["amount"] == Decimal("0.004")
    assert report["summary"]["divs"]["usd"] == Decimal("0.008")
    assert report["rounded_summary"]["usd"]["values"]["divs"] == Decimal("0.01")
    assert report["rounded_summary"]["jpy"]["values"]["divs"] == Decimal(2)


def test_NoBrokerTotal():
    """A complete set of marks cannot manufacture a missing NAV or percentage."""

    source = _Snapshot("RUB", "100") | {"nav": None}
    report = ReadOverview(SerializeProjection("overview_snapshot", source)).data
    totals = report["totals"]
    assert totals["nav"] is totals["delta"] is totals["rounded_nav"] is None
    assert totals["data_complete"] and not totals["complete"]
    assert totals["nav_reconciliation"] == "unverifiable"
    assert report["allocation"]["asset"]["share"]["percent"] is None


def test_MeanDoesNotRoundTwice():
    """A tiny positive residual over a tie must survive intermediate precision limits."""

    policy = CurrencyRule("RUB")
    assert policy.RoundMean(Decimal("3.015"), 3) == Decimal("1.00")
    assert policy.RoundMean(Decimal("3.015000000000000000000000000000000000001"), 3) == Decimal("1.01")
    assert policy.RoundMean(Decimal("-3.045"), 3) == Decimal("-1.02")


def test_FinalMoneyKeepsTheOriginal():
    """Never infer the unit from price precision or silently round an unknown currency."""

    source = Money("10.00051", "KWD")
    result = MonetaryResult(source)
    assert source.amount == result["exact"] == Decimal("10.00051")
    assert result["rounded"] == Decimal("10.001") and result["rule"]["minor_unit"] == Decimal("0.001")
    unknown = MonetaryResult(Money("10.00051", "XXX"))
    assert unknown["rounded"] is None and unknown["exact"] == source.amount
    assert unknown["rule"]["status"] == "unknown_minor_unit"

    with pytest.raises(ValueError):
        CurrencyRule("RUB").Round(Decimal("NaN"))

    with pytest.raises(ValueError):
        CurrencyRule("RUB").Round(Decimal("1e999999999"))


def test_AggregateBeforeRounding():
    """Detect both a rounded row and a rounded subtotal with Tim's independent RUB controls."""

    rule = CurrencyRule("RUB")
    parts = ("0.123", "0.234", "0.345")

    for order in permutations(parts):
        snapshot = _Snapshot("RUB", *order)
        report = QueryOverview(snapshot, Projection).data
        subtotal = report["totals"]["known_value"]
        assert subtotal == Decimal("0.702") and str(report["totals"]["rounded_known_value"]) == "0.70"
        assert sum(row["value"] for row in report["rounded"]["positions"]) == Decimal("0.69")
        assert rule.Round(subtotal + Decimal("0.004")) == Decimal("0.71")
        assert rule.Round(report["totals"]["rounded_known_value"] + Decimal("0.004")) == Decimal("0.70")

        for cut in (1, 2, 3):
            values = (*order, "0.004")
            pages = [_Snapshot("RUB", *page) for page in (values[:cut], values[cut:])]
            groups = [QueryOverview(page, Projection).data["totals"]["known_value"] for page in pages]
            combined = QueryOverview(_Snapshot("RUB", *map(str, groups)), Projection).data["totals"]
            assert combined["known_value"] == Decimal("0.706")
            assert str(combined["rounded_known_value"]) == "0.71"


@pytest.mark.parametrize(("kind", "category", "sign"), [
    (DealKind.SELL, "sellTotal", 1), (DealKind.BUY, "buyTotal", -1),
    (DealKind.COUPON, "coupons", 1), (DealKind.DIVIDEND, "divs", 1),
    (DealKind.TAX, "allTaxes", -1), (DealKind.BROKER_FEE, "brokerCom", -1),
    (DealKind.SERVICE_FEE, "serviceCom", -1), (DealKind.MARGIN_FEE, "marginCom", -1),
])
def test_DealCategoriesKeepPostedAmounts(kind, category, sign):
    """Preserve signed postings independently of the cash-flow summary and its projection."""

    amounts = [sign * Decimal(part) for part in ("0.123", "0.234", "0.345", "0.004")]
    deals = [Deal(str(index), kind, Money(value, "RUB"), True) for index, value in enumerate(amounts)]

    for rows, total, display in [(deals[:3], "0.702", "0.70"), (deals[::-1], "0.706", "0.71")]:
        result = QueryDeals(rows).data
        assert result["summary"][category]["rub"] == sign * Decimal(total)
        assert result["rounded_summary"]["rub"]["values"][category] == sign * Decimal(display)
        assert sum(row["amount"] for row in result["operations"]) == sign * Decimal(total)


def test_DisplayValuesCannotChangeFinancialEvidence(monkeypatch):
    """Replace display results with a sentinel and verify exact fields in public projections."""

    snapshot = _Snapshot("RUB", "0.123", "0.234", "0.345", "0.004") | {"nav": Decimal("0.71")}
    fees = [Deal(str(index), DealKind.BROKER_FEE, Money("-0.01", "RUB"), True) for index in range(3)]
    sentinel = Decimal("999.99")
    monkeypatch.setattr(CurrencyRule, "Round", lambda self, value: sentinel)
    view = QueryOverview(snapshot, Projection).data
    assert view["totals"]["rounded_known_value"] == sentinel
    assert view["totals"]["delta"] == Decimal("0.004")
    assert view["totals"]["nav_reconciliation"] == "below_minor_unit"
    assert view["allocation"]["asset"]["share"]["value"] == Decimal("0.706")
    assert sum(row["value"] for row in view["positions"]) == Decimal("0.706")
    cash = QueryDeals(fees).data
    assert cash["rounded_summary"]["rub"]["values"]["brokerCom"] == sentinel
    assert cash["summary"]["brokerCom"]["rub"] == Decimal("-0.03")
