"""Trace native execution identities and posted charges into acquisition books."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
)
from tksbrokerapi.cost_basis import BuildAcquisitionBook
from tksbrokerapi.domain.market import Execution
from tksbrokerapi.domain.money import Money
from tksbrokerapi.execution_evidence import (
    PostingFromExecution,
    PostingsForAccount,
    ScopedPosting,
)
from tksbrokerapi.ledger import Posting, PostingKind, ReconcileLedger

AT = datetime(2026, 12, 15, tzinfo=UTC)
ACCOUNT = AccountRef("memory", Environment.SANDBOX, "demo")


def _Purchase(namespace: str, order: str, payment: str, charge: str) -> tuple[ScopedPosting, ScopedPosting]:
    """Map the native fill and supply an independent broker charge under the same order."""

    instrument = InstrumentRef(ACCOUNT.provider, NativeIdentifier(namespace, "shared"))
    fill = Execution(instrument, order, f"{order}-trade", Decimal(10), Money(payment, "RUB"))
    execution = PostingFromExecution(
        ACCOUNT, fill, operation_id=f"{order}-source", occurred_at=AT, instrument_kind=InstrumentKind.SHARE,
    )
    fee = Posting(
        ACCOUNT.account_id, order, "fee", f"{order}-charge", f"{namespace}:shared",
        AT + timedelta(microseconds=1), PostingKind.FEE, "RUB", Decimal(charge), instrument_namespace=namespace,
    )

    return execution, ScopedPosting(ACCOUNT, fee)


def test_AcquisitionBooksDoNotAggregateEqualRawIdsAcrossNamespaces() -> None:
    """Infer distinct namespaces and preserve trade and fee evidence through the whole replay."""

    first = _Purchase("figi", "A", "-100", "0")
    second = _Purchase("instrument_uid", "B", "-200", "-0.31")
    postings = PostingsForAccount(ACCOUNT, (*first, *second))
    ledger = ReconcileLedger(ACCOUNT.account_id, postings)
    figi = BuildAcquisitionBook(ledger, "figi:shared", "RUB")
    uid = BuildAcquisitionBook(ledger, "instrument_uid:shared", "RUB")

    assert (figi.instrument_namespace, uid.instrument_namespace) == ("figi", "instrument_uid")
    assert (figi.totals.units, figi.totals.clean_cost, figi.totals.fee) == (10, Decimal(100), Decimal(0))
    assert (uid.totals.units, uid.totals.clean_cost, uid.totals.fee) == (10, Decimal(200), Decimal("0.31"))

    for book, order in ((figi, "A"), (uid, "B")):
        layer, = book.slices
        assert layer.acquisition_key == f"{order}-trade", "The operation identifier replaced the trade"
        assert layer.source_ids == (f"{order}-source",), "The original execution source was lost"
        assert layer.fee_source_ids == (f"{order}-charge",), "The fee belongs to another order"


def test_FractionalExecutionsThroughAcquisitionBook():
    """Replay separate executions and fees without changing settlement scale at the ledger boundary."""

    rows = [
        posting for order, amount in enumerate(("-0.123", "-0.234", "-0.345"))
        for posting in _Purchase("figi", str(order), amount, "-0.01")
    ]
    ledger = ReconcileLedger(ACCOUNT.account_id, PostingsForAccount(ACCOUNT, reversed(rows)))
    book = BuildAcquisitionBook(ledger, "figi:shared", "RUB", quantum=Decimal("0.001"))
    assert book.totals.clean_cost == Decimal("0.702") and book.totals.fee == Decimal("0.03")
    assert ledger.totals[0].amount == Decimal("-0.732")
