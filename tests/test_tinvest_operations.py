"""Verify offline cursor replay with a separate account journal and no order submission."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext

import pytest

from tksbrokerapi.connectors.tinvest.operations import ReconcileTInvestOperations
from tksbrokerapi.ledger import LotPeriod, Posting, PostingKind, UnresolvedHistory
from tksbrokerapi.projections import QueryLedgerDeals

CHANGE = datetime(2026, 3, 1, tzinfo=UTC)
FILL = Posting(
    "demo", "order", "fill", "first", "instrument_uid:bond-uid", CHANGE - timedelta(seconds=1),
    PostingKind.BUY, "RUB", Decimal(-101), units=10, accrued_interest=Decimal(1), accrued_in_payment=True,
    instrument_namespace="instrument_uid",
)
FEE = Posting(
    "demo", "order", "charge", "first", "instrument_uid:bond-uid", CHANGE,
    PostingKind.FEE, "RUB", Decimal(0), instrument_namespace="instrument_uid",
)


def _Money(units, nano=0):
    """Provide an independent signed currency amount as it appears in REST."""

    return {"currency": "rub", "units": str(units), "nano": nano}


def _Buy(**overrides):
    """Describe a single operation. Its order date cannot establish an execution time."""

    return {
        "state": "OPERATION_STATE_EXECUTED", "type": "OPERATION_TYPE_BUY", "brokerAccountId": "demo",
        "instrumentUid": "bond-uid", "instrumentType": "bond", "id": "first", "payment": _Money(-101),
        "commission": _Money(-5), "quantityDone": "10", "accruedInt": _Money(1),
        "date": "2026-02-28T15:00:00Z", **overrides,
    }


def _Page(*rows):
    """Return one complete response chain for a scoped window."""

    return [(None, {"items": list(rows), "hasNext": False})]


def _Charge(nano=0):
    """Provide an explicitly posted fee with a potentially shared operation ID."""

    return {
        "state": "OPERATION_STATE_EXECUTED", "type": "OPERATION_TYPE_BROKER_FEE", "brokerAccountId": "demo",
        "id": "first", "instrumentUid": "bond-uid", "payment": _Money(0, nano),
    }


@pytest.mark.parametrize("nano", [0, -1])
def test_StableEvidenceAcrossOverlapsAndChangedIds(nano):
    """Keep distinct equal fills and one charge when both IDs change across pages."""

    second = replace(FILL, event_key="other", occurred_at=CHANGE)
    fee = replace(FEE, payment=Decimal(f"{nano}e-9"))
    evidence = (FILL, second, fee)
    history = (
        LotPeriod(
            "instrument_uid:bond-uid", CHANGE - timedelta(days=1), CHANGE, 10,
            "instrument_uid",
        ),
        LotPeriod(
            "instrument_uid:bond-uid", CHANGE, CHANGE + timedelta(days=1), 1,
            "instrument_uid",
        ),
    )
    buy = _Buy(
        quantityDone="20", payment=_Money(-202), accruedInt=_Money(2),
        instrumentKind="INSTRUMENT_TYPE_BOND", tradesInfo={"trades": [
            {"num": "foreign-a", "quantity": "10", "date": "2026-03-01T03:00:00+03:00"},
            {"num": "foreign-b", "quantity": "10", "date": "2026-02-28T23:59:59Z"},
        ]},
    )
    charge = _Charge(nano)
    revised = [dict(row, id="second") for row in (buy, charge)]
    pages = [
        (None, {"items": [buy, charge], "hasNext": True, "nextCursor": "next"}),
        ("next", {"items": [charge, *revised], "hasNext": False}),
    ]
    original = deepcopy(pages)
    aliases = [replace(row, operation_id="second") for row in evidence]

    with localcontext() as context:
        context.prec = 1
        ledger = ReconcileTInvestOperations("demo", iter(pages), evidence=(*evidence, *aliases), lot_history=history)
        summary = QueryLedgerDeals(ledger).data["summary"]

    assert pages == original, "The read-only query changed its inputs"
    assert summary["buyTotal"] == {"rub": Decimal(-202)}, "Debits or accrued interest counted twice"
    assert summary["brokerCom"] == {"rub": fee.payment}, "Estimated commission replaced an actual posting"
    assert summary["opsCount"] == 2, "Equal quantity and payment collapsed distinct fills"
    assert all(row.source_ids == ("first", "second") for row in ledger.movements), "Operation ID history lost"
    fills = [row for row in ledger.movements if row.posting.kind is PostingKind.BUY]
    assert [row.Lots for row in fills] == [1, 10], "An order date or current lot replaced fill-time evidence"


def test_SeparateAccrualAndUnconfirmedCommission():
    """Retain sale consideration independently of the unposted commission field."""

    sale = replace(FILL, kind=PostingKind.SELL, payment=Decimal(100), accrued_in_payment=False)
    row = _Buy(type="OPERATION_TYPE_SELL", payment=_Money(100), quantity="12", quantityRest="2", instrumentKind=1)
    ledger = ReconcileTInvestOperations("demo", _Page(row), evidence=[sale])
    total, = ledger.totals
    assert total.amount == 101 and total.posted_fees is None, "Missing commission became zero or coupon vanished"
    assert ledger.movements[0].Lots is None, "Current terms rewrote history"
    assert ReconcileTInvestOperations("demo", _Page(), evidence=[]).movements == (), "Empty result acquired fills"


def test_RawOperationInstrumentRequiresAnInstrumentUidIdentity() -> None:
    """Never bind a raw T-Invest UID to an unrelated namespaced primary value."""

    primary = replace(
        FILL,
        instrument_id="instrument_uid:bond-uid",
        instrument_namespace="instrument_uid",
    )
    alias = replace(
        FILL,
        instrument_id="figi:shared",
        instrument_namespace="figi",
        instrument_aliases=(("instrument_uid", "bond-uid"),),
    )
    unrelated = replace(
        FILL,
        instrument_id="figi:bond-uid",
        instrument_namespace="figi",
    )
    unscoped = replace(
        FILL,
        instrument_id="bond-uid",
        instrument_namespace=None,
    )

    for evidence in (primary, alias):
        ledger = ReconcileTInvestOperations("demo", _Page(_Buy()), evidence=[evidence])
        assert ledger.movements[0].posting == evidence

    for evidence in (unrelated, unscoped):
        with pytest.raises(UnresolvedHistory, match="instrument or currency"):
            ReconcileTInvestOperations("demo", _Page(_Buy()), evidence=[evidence])


def test_OperationCannotOverrideAnIndependentlyObservedFigi():
    """The expected UID alone cannot validate a response with a contradictory FIGI."""

    evidence = replace(FILL, instrument_aliases=(("figi", "held-bond"),))
    matched = _Buy(figi="held-bond")
    assert ReconcileTInvestOperations("demo", _Page(matched), evidence=[evidence]).movements[0].posting == evidence

    with pytest.raises(UnresolvedHistory, match="FIGI"):
        ReconcileTInvestOperations("demo", _Page(_Buy(figi="other-bond")), evidence=[evidence])


@pytest.mark.parametrize("figi", [False, " padded "])
def test_MalformedOperationFigiRaisesUnresolvedHistory(figi):
    """Malformed aliases surface as a domain error even when the UID matches."""

    with pytest.raises(UnresolvedHistory):
        ReconcileTInvestOperations("demo", _Page(_Buy(figi=figi)), evidence=[FILL])


@pytest.mark.parametrize("patch", [
    {"brokerAccountId": "foreign"}, {"brokerAccountId": None}, {"accountId": "foreign"},
    {"instrumentUid": "different"}, {"id": "revised"}, {"state": "OPERATION_STATE_CANCELED"},
    {"type": "OPERATION_TYPE_DIVIDEND"}, {"payment": None}, {"payment": _Money(-101, -1)},
    {"payment": dict(_Money(-101), currency="usd")}, {"payment": _Money(True)}, {"quantityDone": "9"},
    {"quantity": "9"}, {"quantity": "11", "quantityRest": "2"},
    {"quantityRest": "2"}, {"error": {}}, {"code": 7}, {"payment": dict(_Money(-101), accountId="other")},
    {"instrumentType": "futures"}, {"instrumentType": "share"},
    {"instrumentKind": "INSTRUMENT_TYPE_SHARE"}, {"instrumentKind": True},
    {"quantityDone": False}, {"quantityDone": None}, {"accruedInt": _Money(2)}, {"accruedInt": False},
    {"tradesInfo": {}}, {"tradesInfo": {"trades": [{"quantity": "9"}]}},
    {"tradesInfo": {"trades": [None]}},
])
def test_RejectUnconfirmedOperation(patch):
    """An aggregate, revised ID or unrelated account cannot establish an execution."""

    with pytest.raises(UnresolvedHistory):
        ReconcileTInvestOperations("demo", _Page(_Buy(**patch)), evidence=[FILL])


@pytest.mark.parametrize("change", [
    {"date": "2026-03-01T00:00:00Z"}, {"date": "2026-02-28T23:59:59.000000001Z"},
    {"date": "2026-02-28T23:59:59"}, {"num": "second"}, {"quantity": "9"},
    {"date": "0001-01-01T00:00:00+05:00"}, {"date": "2026-02-28X23:59:59Z"},
])
def test_TradeEvidenceSurvivesOnlyAtTheOriginalExecutionInstant(change):
    """Detect duplicate identifiers or a change across a lot revision even with identical totals."""

    trades = [
        {"num": "first", "quantity": "10", "date": "2026-02-28T23:59:59Z", **change},
        {"num": "second", "quantity": "10", "date": "2026-03-01T00:00:00Z"},
    ]
    row = _Buy(quantityDone="20", payment=_Money(-202), accruedInt=_Money(2), tradesInfo={"trades": trades})
    evidence = [FILL, replace(FILL, event_key="other", occurred_at=CHANGE)]

    with pytest.raises(UnresolvedHistory):
        ReconcileTInvestOperations("demo", _Page(row), evidence=evidence)


@pytest.mark.parametrize("change", ["price", "number", "alias_price", "allocation", "account", "error", "code"])
def test_RepeatedTradeEvidenceMustAgreeWithinAnOrder(change):
    """Keep the original breakdown even when a replay carries a revised operation ID."""

    trade = {"num": "A", "quantity": "10", "date": FILL.occurred_at.isoformat(), "price": _Money(10)}
    row = _Buy(tradesInfo={"trades": [trade]})
    replay = deepcopy(row)
    repeated = replay["tradesInfo"]["trades"][0]
    evidence = [FILL]

    if change in ("alias_price", "allocation"):
        replay["id"] = "revised"
        event = FILL.event_key if change == "alias_price" else "other"
        evidence.append(replace(FILL, operation_id="revised", event_key=event))

    if change in ("price", "alias_price"):
        repeated["price"] = _Money(11)

    elif change == "number":
        repeated["num"] = "B"

    elif change == "account":
        repeated["brokerAccountId"] = "foreign"

    elif change == "error":
        replay["tradesInfo"]["error"] = {}

    elif change == "code":
        repeated["code"] = 7

    with pytest.raises(UnresolvedHistory):
        ReconcileTInvestOperations("demo", _Page(row, replay), evidence=evidence)


@pytest.mark.parametrize("extra", [{"accruedInt": _Money(1)}, {"tradesInfo": {"trades": [{"quantity": "1"}]}}])
def test_FeeCannotCarryExecutionEvidence(extra):
    """A posted commission cannot confirm a fill or a coupon."""

    with pytest.raises(UnresolvedHistory):
        ReconcileTInvestOperations("demo", _Page(dict(_Charge(), **extra)), evidence=[FEE])


@pytest.mark.parametrize("price", [10, 11])
def test_TradeValueSurvivesRevisedIdentifiers(price):
    """Revisions can change both external identifiers without changing the execution."""

    trade = {"num": "A", "quantity": "10", "date": FILL.occurred_at.isoformat(), "price": _Money(10)}
    original = _Buy(tradesInfo={"trades": [trade]})
    replay = _Buy(id="revised", tradesInfo={"trades": [dict(trade, num="B", price=_Money(price))]})
    evidence = [FILL, replace(FILL, operation_id="revised")]

    if price == 10:
        ledger = ReconcileTInvestOperations("demo", _Page(original, replay), evidence=evidence)
        assert len(ledger.movements) == 1, "The same execution was paid twice"

    else:
        with pytest.raises(UnresolvedHistory):
            ReconcileTInvestOperations("demo", _Page(original, replay), evidence=evidence)


@pytest.mark.parametrize("price", [10, 11])
@pytest.mark.parametrize("reverse", [False, True])
def test_TradePriceCannotChangeWhenReplayRegroupsExecutions(price, reverse):
    """Compare one identifiable fill across overlapping operation groups."""

    other = replace(FILL, event_key="other", occurred_at=CHANGE)
    trade = {"num": "A", "quantity": "10", "date": FILL.occurred_at.isoformat(), "price": _Money(10)}
    original = _Buy(
        quantityDone="20", payment=_Money(-202), accruedInt=_Money(2),
        tradesInfo={"trades": [trade, dict(trade, num="B", date=other.occurred_at.isoformat())]},
    )
    replay = _Buy(id="revised", tradesInfo={"trades": [dict(trade, num="C", price=_Money(price))]})
    evidence = [FILL, other, replace(FILL, operation_id="revised")]
    first, second = (replay, original) if reverse else (original, replay)
    pages = [
        (None, {"items": [first], "hasNext": True, "nextCursor": "next"}),
        ("next", {"items": [second], "hasNext": False}),
    ]

    if price == 11:
        with pytest.raises(UnresolvedHistory, match="trade values changed"):
            ReconcileTInvestOperations("demo", pages, evidence=evidence)

    else:
        ledger = ReconcileTInvestOperations("demo", pages, evidence=evidence)
        assert len(ledger.movements) == 2, "Regrouped fills must still be counted once"
        assert ledger.totals[0].amount == -202, "The replay changed booked cash"


@pytest.mark.parametrize("price", [10, 11])
def test_TradePricesForIdenticalExecutionTimesAndUnits(price):
    """A partial replay needs prices that can be attributed to individual fills."""

    other = replace(FILL, event_key="other")
    trade = {"num": "A", "quantity": "10", "date": FILL.occurred_at.isoformat(), "price": _Money(10)}
    original = _Buy(
        quantityDone="20", payment=_Money(-202), accruedInt=_Money(2),
        tradesInfo={"trades": [trade, dict(trade, num="B", price=_Money(price))]},
    )
    replay = _Buy(id="revised", tradesInfo={"trades": [dict(trade, num="C")]})
    evidence = [FILL, other, replace(FILL, operation_id="revised")]

    if price == 11:
        with pytest.raises(UnresolvedHistory, match="ambiguous trade price"):
            ReconcileTInvestOperations("demo", _Page(original, replay), evidence=evidence)

    else:
        ledger = ReconcileTInvestOperations("demo", _Page(original, replay), evidence=evidence)
        assert ledger.totals[0].amount == -202, "Uniform trade prices must permit the same executions to be regrouped"


@pytest.mark.parametrize("change", ["compatible", "different_fill", "duplicate_fill"])
@pytest.mark.parametrize("reverse", [False, True])
def test_RegroupedTradeNumbersCanNarrowButCannotContradictAllocations(change, reverse):
    """Keep distinct trade numbers consistent when their reported group is refined."""

    other = replace(FILL, event_key="other")
    trade = {"num": "A", "quantity": "10", "date": FILL.occurred_at.isoformat(), "price": _Money(10)}
    original = _Buy(
        quantityDone="20", payment=_Money(-202), accruedInt=_Money(2),
        tradesInfo={"trades": [trade, dict(trade, num="B")]},
    )
    first = _Buy(id="first-only", tradesInfo={"trades": [trade]})
    number = "A" if change == "different_fill" else "B"
    second = _Buy(id="second-only", tradesInfo={"trades": [dict(trade, num=number)]})
    second_fill = FILL if change == "duplicate_fill" else other
    evidence = [FILL, other, replace(FILL, operation_id="first-only"), replace(second_fill, operation_id="second-only")]
    rows = (second, first, original) if reverse else (original, first, second)

    if change == "compatible":
        ledger = ReconcileTInvestOperations("demo", _Page(*rows), evidence=evidence)
        assert len(ledger.movements) == 2, "Regrouped trade numbers changed the number of executions"
        assert ledger.totals[0].amount == -202, "Narrowed trade numbers changed booked cash"

    else:
        with pytest.raises(UnresolvedHistory, match="distinct allocations"):
            ReconcileTInvestOperations("demo", _Page(*rows), evidence=evidence)


def test_NarrowedTradeGroupsMustHaveEnoughDistinctCandidates():
    """Reject three co-occurring trades narrowed to only two possible executions."""

    other = replace(FILL, event_key="other")
    third = replace(FILL, event_key="third")
    trade = {"num": "A", "quantity": "10", "date": FILL.occurred_at.isoformat(), "price": _Money(10)}
    pair = [trade, dict(trade, num="B")]
    original = _Buy(
        quantityDone="30", payment=_Money(-303), accruedInt=_Money(3),
        tradesInfo={"trades": [*pair, dict(trade, num="C")]},
    )
    narrowed = _Buy(
        id="first-two", quantityDone="20", payment=_Money(-202), accruedInt=_Money(2), tradesInfo={"trades": pair},
    )
    last = _Buy(id="single", tradesInfo={"trades": [dict(trade, num="C")]})
    evidence = [FILL, other, third, replace(FILL, operation_id="first-two"), replace(other, operation_id="first-two")]

    with pytest.raises(UnresolvedHistory, match="distinct allocations"):
        ReconcileTInvestOperations(
            "demo", _Page(original, narrowed, last), evidence=[*evidence, replace(FILL, operation_id="single")],
        )

    ledger = ReconcileTInvestOperations(
        "demo", _Page(original, narrowed, last), evidence=[*evidence, replace(third, operation_id="single")],
    )
    assert ledger.totals[0].amount == -303, "A feasible matching changed the executed cash"


@pytest.mark.parametrize("parent", ["first", "other", "outside"])
def test_PostedFeeMustAgreeWithKnownParent(parent):
    """A parent available later in the same window cannot identify a different order."""

    other = replace(FILL, order_key="second", operation_id="other")
    evidence = [FILL, other, replace(FEE, operation_id="receipt")]
    fee = dict(_Charge(), id="receipt", parentOperationId=parent)
    pages = _Page(fee, _Buy(), _Buy(id="other"))

    if parent == "other":
        with pytest.raises(UnresolvedHistory):
            ReconcileTInvestOperations("demo", pages, evidence=evidence)

    else:
        ledger = ReconcileTInvestOperations("demo", pages, evidence=evidence)
        assert len(ledger.movements) == 3, "The parent ID replaced the independent posting evidence"


@pytest.mark.parametrize("pages", [
    [], [(None, {})], [(None, {"items": [], "hasNext": 0})], [(None, {"items": [], "hasNext": True})],
    [(None, {"items": [], "hasNext": True, "nextCursor": "lost"})], [("middle", {"items": [], "hasNext": False})],
    [(None, {"items": [], "hasNext": False, "code": 7})], _Page() * 2,
    [(None, {"items": [], "hasNext": False, "accountId": "other"})],
    [(None, {"items": [], "hasNext": True, "nextCursor": "n"}), ("wrong", {"items": [], "hasNext": False})],
    [(None, {"items": [], "hasNext": True, "nextCursor": "n"}), ("n", {"items": [], "hasNext": True, "nextCursor": "n"})],
])
def test_IncompleteOrUntrustedPageIsNotEmptyHistory(pages):
    """Require the response for every sent cursor exactly up to the terminal page."""

    with pytest.raises(UnresolvedHistory):
        ReconcileTInvestOperations("demo", pages, evidence=())


@pytest.mark.parametrize("marker", [
    {"isPartial": True}, {"partial": None}, {"isConsistent": False},
    {"nextPageToken": "more"},
])
def test_ContradictoryPageCannotValidateAnOperationsWindow(marker):
    """Even matching execution evidence cannot establish a complete cursor page."""

    page = {"items": [_Buy()], "hasNext": False, **marker}

    with pytest.raises(UnresolvedHistory, match="incomplete"):
        ReconcileTInvestOperations("demo", [(None, page)], evidence=[FILL])


def test_OfflineCursorWindowStopsAtExplicitLastPage():
    """A terminal cursor value does not reopen a supplied observation window."""

    terminal = {"items": [_Buy(figi="")], "hasNext": False, "nextCursor": "terminal"}
    ledger = ReconcileTInvestOperations("demo", [(None, terminal)], evidence=[FILL])
    assert ledger.movements[0].posting == FILL

    with pytest.raises(UnresolvedHistory, match="cursor"):
        ReconcileTInvestOperations("demo", [(None, terminal), ("terminal", terminal)], evidence=[FILL])


@pytest.mark.parametrize("target", ["payment", "trade_price"])
def test_IncompleteNestedOperationEvidenceRaisesUnresolvedHistory(target):
    """Numeric amounts that reconcile still require complete nested evidence."""

    trade = {"num": "A", "date": FILL.occurred_at.isoformat(), "quantity": "10", "price": _Money(10)}
    row = _Buy(tradesInfo={"trades": [trade]})
    value = row["payment"] if target == "payment" else trade["price"]
    value["isConsistent"] = False

    with pytest.raises(UnresolvedHistory, match="incomplete"):
        ReconcileTInvestOperations("demo", _Page(row), evidence=[FILL])


def test_EvidenceMustCoverExactlyTheSelectedWindow():
    """Never infer order identity, fee allocations or accrued interest treatment from totals."""

    with pytest.raises(UnresolvedHistory):
        ReconcileTInvestOperations("demo", _Page(), evidence=[FILL])

    with pytest.raises(UnresolvedHistory):
        ReconcileTInvestOperations("demo", _Page(_Buy()), evidence=[FILL, replace(FILL, order_key="unrelated")])

    with pytest.raises(UnresolvedHistory):
        split = _Buy(quantityDone="20", payment=_Money(-202), accruedInt=_Money(2))
        ReconcileTInvestOperations("demo", _Page(split), evidence=[FILL, replace(FILL, event_key="other")])

    with pytest.raises(UnresolvedHistory):
        ReconcileTInvestOperations("demo", _Page(_Charge()), evidence=[FEE, replace(FEE, event_key="unrelated")])

    with pytest.raises(UnresolvedHistory):
        unknown = replace(FILL, accrued_interest=Decimal(0), accrued_in_payment=None)
        ReconcileTInvestOperations("demo", _Page(_Buy(accruedInt=_Money(0))), evidence=[unknown])


@pytest.mark.parametrize("operation_id", ["first", "revision"])
@pytest.mark.parametrize("price", [_Money(10, 1), dict(_Money(10), currency="usd")])
def test_OperationPriceConflictCannotHideBehindAnEqualPayment(operation_id, price):
    """The same independently identified fills cannot carry two reported operation prices."""

    evidence = [FILL, replace(FILL, operation_id=operation_id)]
    first = _Buy(price=_Money(10))
    replay = _Buy(id=operation_id, price=price)

    for original, revised in ((first, replay), (replay, first)):
        with pytest.raises(UnresolvedHistory, match="operation price"):
            ReconcileTInvestOperations("demo", _Page(original, revised), evidence=evidence)


@pytest.mark.parametrize("price", [
    None, dict(_Money(10), nano=True), dict(_Money(10), accountId="other"), dict(_Money(10), error={}),
])
def test_RejectMalformedOperationPrice(price):
    """A supplied execution price must be an unambiguous money value for this account."""

    with pytest.raises(UnresolvedHistory):
        ReconcileTInvestOperations("demo", _Page(_Buy(price=price)), evidence=[FILL])


def test_OperationPriceIsScopedToTheOrderAndItsExactFillSet():
    """Regrouping changes the reported operation price without changing the booked payments."""

    later = replace(FILL, event_key="other", occurred_at=CHANGE, payment=Decimal(-121))
    separate = replace(FILL, order_key="second", operation_id="another", payment=Decimal(-91))
    trade = {"num": "A", "date": FILL.occurred_at.isoformat(), "quantity": "10", "price": _Money(10)}
    pair = _Buy(
        price=_Money(11), payment=_Money(-222), quantityDone="20", accruedInt=_Money(2),
        tradesInfo={"trades": [trade, dict(trade, num="B", date=CHANGE.isoformat(), price=_Money(12))]},
    )
    single = _Buy(id="single", price=_Money(10), tradesInfo={"trades": [trade]})
    other = _Buy(id="another", price=_Money(9), payment=_Money(-91))
    evidence = [FILL, later, replace(FILL, operation_id="single"), separate]
    replay = dict(pair, price=dict(_Money(11), currency="RUB"))
    unpriced = dict(pair)
    del unpriced["price"]
    ledger = ReconcileTInvestOperations("demo", _Page(pair, single, unpriced, other, replay), evidence=evidence)
    total, = ledger.totals
    assert (total.clean, total.accrued, total.amount) == (-310, -3, -313), "Prices rewrote signed consideration"
