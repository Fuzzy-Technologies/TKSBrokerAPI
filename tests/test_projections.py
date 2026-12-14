"""Verify query values independently of presentation and output side effects."""

from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from typing import NamedTuple, cast

import pytest

from tksbrokerapi.projections import (
    Deal,
    DealKind,
    Projection,
    QueryDeals,
    QueryRows,
    View,
)


class PaymentFixture(NamedTuple):
    """Provide the fields of a normalized ledger payment."""

    amount: Decimal
    currency: str = "RUB"


_BUY = Deal("buy-1", DealKind.BUY, PaymentFixture(Decimal(-100)), posted=True)
_FEE = Deal("charge-1", DealKind.BROKER_FEE, PaymentFixture(Decimal(-1)), posted=True)


def _Summary(projection: Projection) -> Mapping[str, object]:
    """Read the structured summary before invoking any adapter."""

    summary = projection.data["summary"]
    assert isinstance(summary, Mapping), "the query omitted structured statistics"

    return summary


@pytest.mark.parametrize(("console", "file"), [(False, False), (True, False), (False, True), (True, True)])
def test_DealsIndependentOfOutput(
    console: bool, file: bool, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Compare two posted rows in silent, console, file and combined application modes."""

    monkeypatch.chdir(tmp_path)
    projection = QueryDeals(iter((_BUY, _FEE)))
    summary = _Summary(projection)

    assert not list(tmp_path.iterdir()), "the query created an unsolicited output file"
    assert capsys.readouterr() == ("", ""), "the query emitted console output"
    assert summary["buyTotal"] == {"rub": Decimal(-100)}, "the buy total depends on rendering"
    assert summary["brokerCom"] == {"rub": Decimal(-1)}, "an executed fee was omitted or counted twice"
    assert summary["opsCount"] == 1, "the broker commission became a trade"
    assert len(cast(tuple[object, ...], projection.data["operations"])) == 2, "the operation rows were lost"

    report = tmp_path / "report.txt"

    if console:
        print(projection.name, cast(Mapping[str, Decimal], summary["buyTotal"])["rub"])

    if file:
        charges = cast(Mapping[str, Decimal], _Summary(projection)["brokerCom"])
        report.write_text(f"RUB,{charges['rub']}", encoding="utf-8")

    assert capsys.readouterr().out == ("deals -100\n" if console else ""), "wrong console mode"
    assert report.exists() == file, "wrong file mode"

    if file:
        assert report.read_text(encoding="utf-8") == "RUB,-1", "the export used different data"

    assert projection == QueryDeals((_BUY, _FEE)), "output selection changed the reusable projection"


def test_PrecisionPendingFeesAndCurrencies() -> None:
    """Keep unknown fees, confirmed zero and multicurrency totals distinct."""

    operations = (
        _BUY,
        Deal("buy-2", DealKind.BUY, PaymentFixture(Decimal("-0.000000001")), True),
        Deal("buy-3", DealKind.BUY, PaymentFixture(Decimal(-8), "USD"), True),
        Deal("fee-1", DealKind.BROKER_FEE, None, False),
        Deal("fee-2", DealKind.BROKER_FEE, PaymentFixture(Decimal(0), "USD"), True),
        Deal("fee-3", DealKind.BROKER_FEE, PaymentFixture(Decimal(-3)), False),
    )

    with localcontext() as context:
        context.prec = 3
        projection = QueryDeals(operations)

    summary = _Summary(projection)
    rows = cast(tuple[Mapping[str, object], ...], projection.data["operations"])
    assert summary["buyTotal"] == {"rub": Decimal("-100.000000001"), "usd": Decimal(-8)}, "inexact or mixed totals"
    assert summary["brokerCom"] == {"usd": Decimal(0)}, "a pending debit was posted or a confirmed zero was lost"
    assert rows[3]["amount"] is None and rows[4]["amount"] == Decimal(0), "unknown and zero fees became identical"
    assert _Summary(QueryDeals(()))["buyTotal"] == {}, "an empty ledger fabricated cash flows"


def test_MalformedLedgerCannotBecomeReportedCash() -> None:
    """Reject duplicate source identities and incomplete booked amounts."""

    with pytest.raises(ValueError, match="unique"):
        QueryDeals((_BUY, _BUY))

    with pytest.raises(ValueError, match="confirmed payment"):
        QueryDeals((Deal("posted", DealKind.SELL, None, True),))

    with pytest.raises(ValueError, match="exact amount"):
        QueryDeals((Deal("bad", DealKind.SELL, PaymentFixture(Decimal("NaN")), True),))


@pytest.mark.parametrize("view", list(View))
def test_ViewsDetachSelectedRowsFromInputs(view: View) -> None:
    """Consume each selected row once and share only detached, immutable fields."""

    timestamp = datetime(2026, 12, 12, tzinfo=UTC)
    source: list[dict[str, object]] = [{"quantity": Decimal("0.001"), "internal": "private"}, {"quantity": None}]
    context = {"observed_at": timestamp, "keys": ["provider-id"]}
    calls = []

    def Select(row: Mapping[str, object]) -> Mapping[str, object]:
        """Exclude unselected adapter details."""

        calls.append(row)

        return {"quantity": row["quantity"]}

    result = QueryRows(view, iter(source), Select, context=context)
    assert calls == source and result.name == view.value, "the view reread its input or reordered records"
    source[0]["quantity"] = Decimal(99)
    cast(list[str], context["keys"]).clear()
    rows = cast(tuple[dict[str, object], ...], result.data["rows"])

    with pytest.raises(TypeError):
        rows[0]["quantity"] = Decimal(42)

    assert result.data["context"] == {"observed_at": timestamp, "keys": ("provider-id",)}, "mutable context escaped"
    assert rows == ({"quantity": Decimal("0.001")}, {"quantity": None}), "a source or consumer mutated the projection"


def test_UnstableValuesAreRejectedBeforeDispatch() -> None:
    """A view must be portable across consumers before the first renderer runs."""

    with pytest.raises(TypeError, match="normalized"):
        Projection("history", {"price": 0.1})

    with pytest.raises(ValueError, match="time zone"):
        Projection("history", {"at": datetime(2026, 1, 1)})

    with pytest.raises(ValueError, match="keys"):
        Projection("history", {"row": {"$unknown": "invalid"}})


@pytest.mark.parametrize("variant", ["fee ", " fee", "fee\t", "fee\u00a0"])
def test_AmbiguousFeeIdentityCannotDoubleCharge(variant: str) -> None:
    """Reject padded identifiers instead of counting a second copy of the charge."""

    first = Deal("fee", DealKind.BROKER_FEE, PaymentFixture(Decimal(-1)), True)
    duplicate = Deal(variant, DealKind.BROKER_FEE, first.payment, True)

    with pytest.raises(ValueError, match="whitespace"):
        QueryDeals((first, duplicate))


def test_ValidateCurrencyBeforeCaseConversion() -> None:
    """A Kelvin sign must never merge with an ASCII currency code after lowercasing."""

    with pytest.raises(ValueError, match="currency"):
        QueryDeals((Deal("fee", DealKind.BROKER_FEE, PaymentFixture(Decimal(-1), "\u212aZT"), True),))
