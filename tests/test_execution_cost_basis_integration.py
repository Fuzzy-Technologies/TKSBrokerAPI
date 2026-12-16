"""Exercise the execution-evidence identity contract when cost basis is available."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from tksbrokerapi.ledger import Posting, PostingKind, ReconcileLedger

AT = datetime(2026, 12, 15, tzinfo=UTC)


def _Posting(
    namespace: str,
    order: str,
    event: str,
    kind: PostingKind,
    payment: str,
) -> Posting:
    """Create one canonical posting for a raw value shared by two namespaces."""

    instrument_id = f"{namespace}:shared"
    return Posting(
        "demo",
        order,
        event,
        f"source-{event}",
        instrument_id,
        AT if kind is not PostingKind.FEE else AT + timedelta(microseconds=1),
        kind,
        "RUB",
        Decimal(payment),
        units=10 if kind is PostingKind.BUY else 0,
        accrued_in_payment=False if kind is PostingKind.BUY else None,
        instrument_namespace=namespace,
    )


def test_AcquisitionBooksDoNotAggregateEqualRawIdsAcrossNamespaces() -> None:
    """A FIGI and instrument UID with equal raw values remain separate books."""

    cost_basis = pytest.importorskip("tksbrokerapi.cost_basis")
    ledger = ReconcileLedger(
        "demo",
        (
            _Posting("figi", "figi-order", "figi-buy", PostingKind.BUY, "-100"),
            _Posting("figi", "figi-order", "figi-fee", PostingKind.FEE, "0"),
            _Posting("instrument_uid", "uid-order", "uid-buy", PostingKind.BUY, "-200"),
            _Posting("instrument_uid", "uid-order", "uid-fee", PostingKind.FEE, "0"),
        ),
    )

    figi = cost_basis.BuildAcquisitionBook(ledger, "figi:shared", "RUB")
    uid = cost_basis.BuildAcquisitionBook(ledger, "instrument_uid:shared", "RUB")

    assert (figi.totals.units, figi.totals.clean_cost) == (10, Decimal(100))
    assert (uid.totals.units, uid.totals.clean_cost) == (10, Decimal(200))
