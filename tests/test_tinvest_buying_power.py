"""Verify post-fill cash reconciliation against synthetic GetPositions replies."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from unittest.mock import Mock, call

import pytest

from tksbrokerapi.buying_power import BuyingPowerGate, OrderFunding, RateLimited
from tksbrokerapi.execution import (
    ExecutionBatch,
    FillProtectionPolicy,
    FillStatus,
    InstrumentTerms,
    OrderIntent,
    ProtectionStatus,
    Receipt,
)
from tksbrokerapi.tinvest_buying_power import (
    CashLedger,
    CollateralEvidence,
    PositionsEvidence,
    SettlementEvidence,
    TInvestPositionsReader,
)
from tksbrokerapi.transport_errors import ClassifyHTTPError, ParseRateLimitHeaders

_ACCOUNT = "sandbox/account"
_NOW = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)
_TERMS = InstrumentTerms("A", 1, Decimal("0.01"), _NOW + timedelta(hours=1), True)
_ORDER = OrderIntent("entry", "A", 1, 2, "buy", "market")
_NEXT = replace(_ORDER, request_id="next", instrument_id="B")
_NEXT_TERMS = replace(_TERMS, instrument_id="B")
_LEDGER = CashLedger(
    _ACCOUNT, "RUB", 1, 100_000_000_000, (("fill-A", -10_000_000_001),), 2_000_000_001, fees=(("fill-A", 1),),
)
_CASH = {"currency": "rub", "units": "89", "nano": 999_999_999}
_BLOCKED = {"currency": "rub", "units": "2", "nano": 1}
_PAYLOAD = {"money": [_CASH], "blocked": [_BLOCKED], "limitsLoadingInProgress": False}
_OBSERVED = PositionsEvidence(_ACCOUNT, 1, ("fill-A",), _PAYLOAD)
_EXPIRY = _NOW + timedelta(seconds=2)
_CURRENT = replace(_OBSERVED, valid_until=_EXPIRY)
_POSTED = SettlementEvidence(_ACCOUNT, "RUB", 1, (("fill-A", -10_000_000_001),), _EXPIRY, fees=(("fill-A", 1),))
_MARGIN = CollateralEvidence(_ACCOUNT, "RUB", 1, 3_000_000_001, _EXPIRY)
_FUNDING = OrderFunding(_NEXT, _ACCOUNT, 1, "RUB", Decimal("87.999999998"), _EXPIRY)


def _SingleAttemptGate(reader, *, require_funding=False, futures=False):
    """Advance the account interval in virtual time between failed reads and recovery."""

    waits = []

    return BuyingPowerGate(
        _ACCOUNT, reader, require_funding=require_funding, futures=futures,
        attempts=1, clock=lambda: sum(waits), wait=waits.append,
    )


@pytest.mark.parametrize("change", [
    {"hasNext": True}, {"nextPageToken": "more"}, {"hasNext": False, "nextCursor": "more"}, {"nextCursor": None},
    {"accountId": "foreign"}, {"limitsLoadingInProgress": True}, {"limitsLoadingInProgress": 0},
    {"code": 16}, {"error": {}}, {"blocked": None}, {"blocked": []}, {"money": []},
    {"money": [_CASH, _CASH]}, {"money": [dict(_CASH, currency="usd")]},
    {"money": [dict(_CASH, accountId="other")]}, {"blocked": [dict(_BLOCKED, accountId="other")]},
    {"money": [dict(_CASH, units=True)]}, {"money": [dict(_CASH, units=str(2**63))]},
    {"money": [dict(_CASH, nano=999_999_998)]}, {"money": [dict(_CASH, nano=1_000_000_000)]},
    {"blocked": [dict(_BLOCKED, nano=False)]}, {"blocked": [dict(_BLOCKED, nano=0)]},
    {"blocked": [dict(_BLOCKED, nano=-1)]}, {"blocked": [dict(_BLOCKED, currency="")]},
])
def test_IncompleteOrConflictingPositions(change):
    """Neither missing reservations nor a one-nano difference can unlock a second order."""

    source = Mock(return_value=replace(_OBSERVED, payload=_PAYLOAD | change))
    reader = TInvestPositionsReader(_ACCOUNT, "rub", lambda: _LEDGER, source)
    gate = _SingleAttemptGate(reader)
    entry = Receipt("entry", "A", True, "broker", 1, executions=(("fill-A", 1),))
    submit = Mock(side_effect=[entry, Receipt("next", "B", False)])
    batch = ExecutionBatch(submit, lambda: _NOW, gate=gate)
    result = batch.Execute(_ORDER, _TERMS)
    assert result.FilledLots == 1 and batch.Paused, "A partial fill left the previous funds current"

    with pytest.raises(RuntimeError, match="unresolved"):
        batch.Execute(_NEXT, _NEXT_TERMS)

    submit.assert_called_once_with(_ORDER)
    source.return_value = replace(_OBSERVED, payload=dict(_PAYLOAD, nextCursor=""))
    batch.Execute(_NEXT, _NEXT_TERMS)
    assert submit.call_args_list == [call(_ORDER), call(_NEXT)], "The entry was replayed during recovery"
    assert source.call_count == 2, "Each attempt should perform exactly one positions read"


@pytest.mark.parametrize("change", [
    {"account": "other"}, {"revision": True}, {"revision": 2}, {"settled_ids": ()},
    {"settled_ids": ("other",)}, {"settled_ids": ("fill-A", "fill-A")},
])
def test_SettlementIdentityIsIndependentOfBalance(change):
    """A matching balance does not prove which execution is reflected."""

    reader = TInvestPositionsReader(_ACCOUNT, "rub", lambda: _LEDGER, Mock(return_value=replace(_OBSERVED, **change)))
    row = reader(_ACCOUNT, 1, 3)
    assert not row.reconciled and row.available is None and row.blocked is None


def test_OffsettingFillsRequireBothIdentities():
    """Two equal and opposite charges can leave a stale balance numerically correct."""

    ledger = replace(
        _LEDGER, revision=2, opening_nanos=89_999_999_999,
        movements=(("fill-A", -50_000), ("fill-B", 50_000)),
    )
    source = Mock(side_effect=[
        replace(_OBSERVED, revision=2, settled_ids=("fill-A", "fill-A")),
        replace(_OBSERVED, revision=2, settled_ids=("fill-B", "fill-A")),
    ])
    reader = TInvestPositionsReader(_ACCOUNT, "RUB", lambda: ledger, source)
    assert not reader(_ACCOUNT, 2, 1).reconciled, "A duplicate fill replaced a missing execution"

    with localcontext() as context:
        context.prec = 3
        row = reader(_ACCOUNT, 2, 1)

    assert row.reconciled and row.available == Decimal("87.999999998")
    assert row.blocked == Decimal("2.000000001"), "A reservation was rounded or deducted twice"


def test_AcceptedProtectionNeedsFreshReservationEvidence():
    """A stop changes the gate revision without changing the execution ID or cash balance."""

    stop = replace(_ORDER, request_id="guard", kind="stop", side="sell", trigger=Decimal(9))
    source = Mock(return_value=_OBSERVED)
    journal = Mock(return_value=_LEDGER)
    gate = _SingleAttemptGate(TInvestPositionsReader(_ACCOUNT, "RUB", journal, source))
    submit = Mock(side_effect=[
        Receipt("entry", "A", True, "broker", 1, executions=(("fill-A", 1),)), Receipt("guard", "A", True, "stop"),
        Receipt("next", "B", False),
    ])
    batch = ExecutionBatch(submit, lambda: _NOW, gate=gate)
    batch.Execute(_ORDER, _TERMS, protection=stop)

    with pytest.raises(RuntimeError, match="unresolved"):
        batch.Execute(_NEXT, _NEXT_TERMS)

    assert submit.call_count == 2 and gate.Generation == 1, "A pre-stop read unlocked another purchase"
    journal.return_value = replace(_LEDGER, revision=2)
    source.return_value = replace(_OBSERVED, revision=2)
    batch.Execute(_NEXT, _NEXT_TERMS)
    assert submit.call_args_list == [call(_ORDER), call(replace(stop, lots=1)), call(_NEXT)]


def test_CashEvidenceCannotSubstituteForCollateral():
    """A futures gate requires a separate current collateral source."""

    reader = TInvestPositionsReader(_ACCOUNT, "RUB", lambda: _LEDGER, Mock(return_value=_OBSERVED))
    gate = BuyingPowerGate(_ACCOUNT, reader, futures=True, attempts=1)
    gate.Invalidate()
    assert not gate.Refresh() and not gate.Current, "Cash alone authorized futures"


def test_OneRetryOwnerAndNoReadsForForeignAccounts():
    """Keep the original retry budget and avoid passing the gate generation to the source."""

    source = Mock(side_effect=[RateLimited(.5), _OBSERVED])
    reader = TInvestPositionsReader(_ACCOUNT, "RUB", lambda: _LEDGER, source)
    assert not reader("other", 1, 3).reconciled
    source.assert_not_called()
    waits = []
    gate = BuyingPowerGate(_ACCOUNT, reader, clock=lambda: sum(waits), wait=waits.append)
    gate.Invalidate()
    assert gate.Refresh() and waits == [.5], "The reader retried without the shared gate"
    assert source.call_args_list == [call(_ACCOUNT, 3), call(_ACCOUNT, 2.5)]


def _Session(*, posted=_POSTED, margin=None, observed=_CURRENT, futures=False, now=lambda: _NOW):
    """Create a session after one fill, with independent evidence sources."""

    read = Mock(return_value=observed)
    reader = TInvestPositionsReader(
        _ACCOUNT, "rub", lambda: _LEDGER, read,
        settlement=lambda: posted, collateral=None if margin is None else lambda: margin,
    )
    gate = _SingleAttemptGate(reader, require_funding=True, futures=futures)
    gate.Invalidate(account=_ACCOUNT, executions=(("fill-A", 1),))
    send = Mock(return_value=Receipt("next", "B", False))

    return ExecutionBatch(send, now, gate=gate), send, read


@pytest.mark.parametrize("change", [
    {"order": replace(_NEXT)}, {"order": replace(_NEXT, lots=1)}, {"order": replace(_NEXT, instrument_id="A")},
    {"account": "other"}, {"revision": True}, {"revision": 0}, {"revision": 2}, {"currency": "USD"},
    {"cash": Decimal("87.999999999")}, {"cash": Decimal(0)}, {"cash": Decimal("NaN")}, {"cash": 1.0},
    {"collateral": Decimal(1)}, {"valid_until": _NOW}, {"valid_until": _EXPIRY.replace(tzinfo=None)},
])
def test_PurchaseNeedsAnExactAffordableQuote(change):
    """A one-nano excess or a mismatched quote cannot consume the request ID."""

    batch, send, read = _Session()

    with pytest.raises(RuntimeError, match="funding"):
        batch.Execute(_NEXT, _NEXT_TERMS, funding=replace(_FUNDING, **change))

    assert batch.Paused, "A failed purchase check left the batch ready"
    send.assert_not_called()

    with localcontext() as context:
        context.prec = 3
        batch.Execute(_NEXT, _NEXT_TERMS, funding=_FUNDING)

    send.assert_called_once_with(_NEXT)
    assert read.call_count == 2, "Recovery reused the earlier balance"


@pytest.mark.parametrize("posted", [
    None, replace(_POSTED, movements=()), replace(_POSTED, movements=(("fill-B", -10_000_000_001),)),
    replace(_POSTED, movements=(("fill-A",),)), replace(_POSTED, movements=(("fill-A", False),)),
    replace(_POSTED, movements=(("fill-A", -10_000_000_000),)), replace(_POSTED, account="other"),
    replace(_POSTED, revision=True), replace(_POSTED, revision=2), replace(_POSTED, currency="USD"),
    replace(_POSTED, valid_until=_NOW), replace(_POSTED, valid_until=_NOW.replace(tzinfo=None)),
])
def test_SettlementIsIndependentOfTheExpectedJournal(posted):
    """Matching totals and execution IDs alone cannot substitute for posted net amounts."""

    batch, send, _ = _Session(posted=posted)

    with pytest.raises(RuntimeError, match="unresolved"):
        batch.Execute(_NEXT, _NEXT_TERMS, funding=_FUNDING)

    send.assert_not_called()


def test_OffsettingSettlementErrorsKeepTheAccountPaused():
    """A charge assigned to the wrong fill can preserve the entire account balance."""

    ledger = replace(
        _LEDGER, revision=2, opening_nanos=89_999_999_999,
        movements=(("fill-A", -100), ("fill-B", 100)), fees=(("fill-A", 0), ("fill-B", 0)),
    )
    posted = Mock(return_value=replace(
        _POSTED, revision=2, fees=(("fill-A", 0), ("fill-B", 0)), movements=(("fill-A", -101), ("fill-B", 101)),
    ))
    read = Mock(return_value=replace(_CURRENT, revision=2, settled_ids=("fill-A", "fill-B")))
    reader = TInvestPositionsReader(_ACCOUNT, "RUB", lambda: ledger, read, settlement=posted)
    gate = _SingleAttemptGate(reader, require_funding=True)
    gate.Invalidate(account=_ACCOUNT, executions=(("fill-A", 1), ("fill-B", 1)), filled_lots=2)
    send = Mock(return_value=Receipt("next", "B", False))
    batch = ExecutionBatch(send, lambda: _NOW, gate=gate)
    funding = replace(_FUNDING, revision=2)

    with pytest.raises(RuntimeError, match="unresolved"):
        batch.Execute(_NEXT, _NEXT_TERMS, funding=funding)

    send.assert_not_called()
    posted.return_value = replace(posted.return_value, movements=(("fill-B", 100), ("fill-A", -100)))
    batch.Execute(_NEXT, _NEXT_TERMS, funding=funding)
    send.assert_called_once_with(_NEXT)


@pytest.mark.parametrize("margin", [
    None, replace(_MARGIN, account="other"), replace(_MARGIN, revision=True), replace(_MARGIN, revision=0),
    replace(_MARGIN, currency="USD"), replace(_MARGIN, available_nanos=True), replace(_MARGIN, available_nanos=-1),
    replace(_MARGIN, available_nanos=3_000_000_000), replace(_MARGIN, valid_until=_NOW),
])
def test_FuturesNeedSeparateCurrentCollateral(margin):
    """Free cash cannot compensate for a missing or insufficient margin account."""

    batch, send, _ = _Session(futures=True, margin=margin)
    funding = replace(_FUNDING, cash=Decimal("0.001"), collateral=Decimal("3.000000001"))

    with pytest.raises(RuntimeError, match="unresolved"):
        batch.Execute(_NEXT, _NEXT_TERMS, funding=funding)

    send.assert_not_called()


def test_FuturesNeedBothCashAndCollateral():
    """Charges and required margin must independently fit even at the last nano."""

    batch, send, _ = _Session(futures=True, margin=_MARGIN)
    funding = replace(_FUNDING, collateral=Decimal("3.000000001"))

    for bad in (_FUNDING, replace(funding, cash=Decimal("87.999999999")), replace(funding, collateral=Decimal(0))):
        with pytest.raises(RuntimeError, match="funding"):
            batch.Execute(_NEXT, _NEXT_TERMS, funding=bad)

    batch.Execute(_NEXT, _NEXT_TERMS, funding=funding)
    send.assert_called_once_with(_NEXT)


@pytest.mark.parametrize("level", ["envelope", "money", "blocked"])
@pytest.mark.parametrize("invalid", [
    {"accountId": "foreign"}, {"brokerAccountId": "foreign"}, {"brokerAccountId": None},
    {"error": {}}, {"code": 7},
])
def test_ContradictoryPositionsEvidenceCannotFundFutures(level, invalid):
    """Keep the request reusable after a scoped response or consumed cash row fails validation."""

    scope = {"accountId": _ACCOUNT, "brokerAccountId": _ACCOUNT}
    payload = _PAYLOAD | scope | {
        "money": [_CASH | scope], "blocked": [_BLOCKED | scope],
    }

    if level == "envelope":
        corrupted = payload | invalid

    else:
        corrupted = payload | {level: [payload[level][0] | invalid]}

    batch, send, read = _Session(
        futures=True, margin=_MARGIN, observed=replace(_CURRENT, payload=corrupted),
    )
    funding = replace(_FUNDING, collateral=Decimal("3.000000001"))

    with pytest.raises(RuntimeError, match="buying power unresolved"):
        batch.Execute(_NEXT, _NEXT_TERMS, funding=funding)

    send.assert_not_called()
    read.return_value = replace(_CURRENT, payload=payload)
    batch.Execute(_NEXT, _NEXT_TERMS, funding=funding)
    send.assert_called_once_with(_NEXT)


@pytest.mark.parametrize("stale", ["cash", "positions", "settlement", "collateral"])
def test_ExplicitDeadlinesBindTheFillOnlyGate(stale):
    """Selecting the legacy fill barrier cannot extend any supplied source deadline."""

    observation = replace(_CURRENT, valid_until=_NOW) if stale in ("cash", "positions") else _CURRENT
    posted = replace(_POSTED, valid_until=_NOW) if stale == "settlement" else _POSTED
    margin = replace(_MARGIN, valid_until=_NOW) if stale == "collateral" else _MARGIN
    reader = TInvestPositionsReader(
        _ACCOUNT, "RUB", lambda: _LEDGER, Mock(return_value=observation),
        settlement=None if stale == "cash" else lambda: posted,
        collateral=None if stale == "cash" else lambda: margin,
    )
    gate = BuyingPowerGate(_ACCOUNT, reader, futures=stale != "cash", attempts=1)
    gate.Invalidate(account=_ACCOUNT, executions=(("fill-A", 1),))
    send = Mock()
    batch = ExecutionBatch(send, lambda: _NOW, gate=gate)

    with pytest.raises(RuntimeError, match="expired"):
        batch.Execute(_NEXT, _NEXT_TERMS)

    assert batch.Paused, "An expired account snapshot was retained"
    send.assert_not_called()


@pytest.mark.parametrize("first_due", ["positions", "settlement", "collateral"])
def test_BatchPausesWhenAnyReconciledSourceExpires(first_due):
    """Report expired evidence before the next write and allow an explicit read-only refresh."""

    deadline = _NOW + timedelta(seconds=1)
    positions = Mock(return_value=replace(_CURRENT, valid_until=deadline) if first_due == "positions" else _CURRENT)
    settled = Mock(return_value=replace(_POSTED, valid_until=deadline) if first_due == "settlement" else _POSTED)
    margin = Mock(return_value=replace(_MARGIN, valid_until=deadline) if first_due == "collateral" else _MARGIN)
    reader = TInvestPositionsReader(
        _ACCOUNT, "RUB", lambda: _LEDGER, positions, settlement=settled, collateral=margin,
    )
    gate = BuyingPowerGate(_ACCOUNT, reader, require_funding=True, futures=True, attempts=1)
    gate.Invalidate(account=_ACCOUNT, executions=(("fill-A", 1),))
    send = Mock()
    now = Mock(return_value=deadline - timedelta(microseconds=1))
    batch = ExecutionBatch(send, now, gate=gate)
    assert gate.Refresh() and not batch.Paused, "Fresh evidence did not release the batch"
    now.return_value = deadline
    assert batch.Paused, "An expired source left the account ready until the next submission"
    assert not gate.Current and not gate.Halted, "Expiry must allow a fresh read without permanent recovery"
    positions.assert_called_once()
    positions.return_value, settled.return_value, margin.return_value = _CURRENT, _POSTED, _MARGIN
    assert gate.Refresh() and not batch.Paused, "Refreshed evidence did not recover the expired snapshot"
    assert positions.call_count == 2, "Checking the batch polled positions or reused an expired read"
    send.assert_not_called()


def test_FirstPurchaseAndRejectionRequireNewEvidence():
    """Revision zero is a valid starting point only with an independently checked opening balance."""

    ledger = replace(_LEDGER, revision=0, opening_nanos=89_999_999_999, movements=(), fees=())
    posted = replace(_POSTED, revision=0, movements=(), fees=())
    opening = replace(_CURRENT, revision=0, settled_ids=())
    read = Mock(return_value=opening)
    reader = TInvestPositionsReader(_ACCOUNT, "RUB", lambda: ledger, read, settlement=lambda: posted)
    gate = BuyingPowerGate(_ACCOUNT, reader, require_funding=True, attempts=1)
    send = Mock(return_value=Receipt("entry", "A", False))
    batch = ExecutionBatch(send, lambda: _NOW, gate=gate)

    with pytest.raises(RuntimeError, match="funding"):
        batch.Execute(_ORDER, _TERMS)

    send.assert_not_called()
    batch.Execute(_ORDER, _TERMS, funding=replace(_FUNDING, order=_ORDER, revision=0))
    read.return_value = replace(opening, payload=dict(_PAYLOAD, limitsLoadingInProgress=True))

    with pytest.raises(RuntimeError, match="unresolved"):
        batch.Execute(_NEXT, _NEXT_TERMS, funding=replace(_FUNDING, revision=0))

    send.assert_called_once_with(_ORDER)
    assert gate.Generation == 0 and read.call_count == 3, "The second purchase reused an earlier account snapshot"


@pytest.mark.parametrize("futures", [False, True])
def test_ProtectivePurchaseCannotBypassStrictFunding(futures):
    """Reject the pair before entering a sale that cannot be protected under the strict policy."""

    batch, send, read = _Session(futures=futures)
    sale = replace(_NEXT, side="sell")
    stop = replace(_NEXT, request_id="hedge", kind="stop", trigger=Decimal(10))

    with pytest.raises(ValueError, match="protective buy"):
        batch.Execute(sale, _NEXT_TERMS, protection=stop)

    read.assert_not_called()
    send.assert_not_called()


def test_FundingCannotBeSilentlyIgnored():
    """The fill-only barrier and a standalone batch must reject explicit funding."""

    send = Mock()
    reader = TInvestPositionsReader(_ACCOUNT, "RUB", lambda: _LEDGER, Mock(return_value=_CURRENT))

    with pytest.raises(ValueError):
        BuyingPowerGate(_ACCOUNT, reader, require_funding=1)

    with pytest.raises(ValueError, match="settlement"):
        TInvestPositionsReader(_ACCOUNT, "RUB", lambda: _LEDGER, Mock(), collateral=lambda: _MARGIN)

    assert not reader(_ACCOUNT, 0, 3).reconciled, "A legacy reader verified an opening balance"

    for gate in (None, BuyingPowerGate(_ACCOUNT, reader)):
        with pytest.raises(ValueError, match="strict gate"):
            ExecutionBatch(send, lambda: _NOW, gate=gate).Execute(_NEXT, _NEXT_TERMS, funding=_FUNDING)

    strict = _SingleAttemptGate(reader, require_funding=True)
    strict.Invalidate(account=_ACCOUNT, executions=(("fill-A", 1),))
    assert not strict.Refresh(), "A legacy reader bypassed independent settlement checks"

    with pytest.raises(RuntimeError, match="unresolved"):
        ExecutionBatch(send, lambda: _NOW, gate=strict).Execute(_NEXT, _NEXT_TERMS, funding=_FUNDING)

    send.assert_not_called()


@pytest.mark.parametrize("expires", [False, True])
def test_StaleReservationsAfterThrottleKeepTheAccountInterval(expires):
    """Two batches share the polling interval after a 429 and a stale final positions read."""

    waits = []
    movements = (("a", -6_000_000_000), ("b", -4_000_000_001))
    fees = (("a", 0), ("b", 1))
    ledger = replace(_LEDGER, revision=2, movements=movements, fees=fees)
    posted = replace(_POSTED, revision=2, movements=movements[::-1], fees=fees[::-1])
    current = replace(_CURRENT, revision=2, settled_ids=("a", "b"))
    stale = replace(current, payload=dict(_PAYLOAD, blocked=[dict(_BLOCKED, nano=0)]))
    hints = ParseRateLimitHeaders({"Retry-After": "1"})
    read = Mock(side_effect=[ClassifyHTTPError(429, rate_limit=hints), stale, current])
    reader = TInvestPositionsReader(_ACCOUNT, "RUB", lambda: ledger, read, settlement=lambda: posted)
    gate = BuyingPowerGate(_ACCOUNT, reader, require_funding=True, attempts=2, clock=lambda: sum(waits), wait=waits.append)
    gate.Invalidate(account=_ACCOUNT, executions=(("a", 1),))
    gate.Invalidate(account=_ACCOUNT, executions=(("b", 1),))
    send = Mock(return_value=Receipt("next", "B", False))
    first = ExecutionBatch(send, lambda: _NOW + timedelta(seconds=sum(waits)), gate=gate)
    second = ExecutionBatch(send, lambda: _NOW + timedelta(seconds=sum(waits)), gate=gate)
    expiry = _NOW + timedelta(seconds=1.25) if expires else _EXPIRY
    funding = replace(_FUNDING, revision=2, valid_until=expiry)

    with pytest.raises(RuntimeError, match="unresolved"):
        first.Execute(_NEXT, _NEXT_TERMS, funding=funding)

    assert first.Paused and second.Paused and not gate.Current, "One missing blocked nano authorized a buy"
    assert read.call_count == 2 and waits == [1], "The first batch exceeded its positions budget"
    send.assert_not_called()

    if expires:
        with pytest.raises(RuntimeError, match="funding"):
            second.Execute(_NEXT, _NEXT_TERMS, funding=funding)

        send.assert_not_called()

    else:
        second.Execute(_NEXT, _NEXT_TERMS, funding=funding)
        send.assert_called_once_with(_NEXT)

    assert waits == [1, .25], "The second batch queried stale reservations again without waiting"
    assert read.call_args_list == [call(_ACCOUNT, 3), call(_ACCOUNT, 2), call(_ACCOUNT, 2.75)], "Incorrect read budget"


def test_QuoteExpiresDuringSharedRateLimitWait():
    """The quote must still be valid when stale positions and HTTP 429 finally clear."""

    waits = []
    read = Mock(side_effect=[RateLimited(.75), _OBSERVED, _CURRENT])
    reader = TInvestPositionsReader(_ACCOUNT, "RUB", lambda: _LEDGER, read, settlement=lambda: _POSTED)
    gate = BuyingPowerGate(_ACCOUNT, reader, require_funding=True, clock=lambda: sum(waits), wait=waits.append)
    gate.Invalidate(account=_ACCOUNT, executions=(("fill-A", 1),))
    send = Mock()
    batch = ExecutionBatch(send, lambda: _NOW + timedelta(seconds=sum(waits)), gate=gate)

    with pytest.raises(RuntimeError, match="funding"):
        batch.Execute(_NEXT, _NEXT_TERMS, funding=replace(_FUNDING, valid_until=_NOW + timedelta(seconds=1)))

    send.assert_not_called()
    assert waits == [.75, .25] and batch.Paused, "Funding outlived its deadline after the shared retry"
    assert read.call_args_list == [call(_ACCOUNT, 3), call(_ACCOUNT, 2.25), call(_ACCOUNT, 2)]


def _OpeningSession(*receipts, **policy):
    """Start from a reconciled zero-fill balance and injectable later observations."""

    opening = dict(_PAYLOAD, money=[dict(_CASH, units="100", nano=0)])
    read = Mock(return_value=replace(_CURRENT, revision=0, settled_ids=(), payload=opening))
    journal = Mock(return_value=replace(_LEDGER, revision=0, movements=(), fees=()))
    posted = Mock(return_value=replace(_POSTED, revision=0, movements=(), fees=()))
    reader = TInvestPositionsReader(_ACCOUNT, "RUB", journal, read, settlement=posted)
    gate = _SingleAttemptGate(reader, require_funding=True)
    send = Mock(side_effect=receipts)
    batch = ExecutionBatch(send, lambda: _NOW, gate=gate, **policy)

    return batch, gate, send, read, journal, posted


def test_StopRevisionAppliesToFundingAsWellAsPositions():
    """A pre-stop cost estimate cannot authorize an otherwise reconciled purchase."""

    batch, gate, send, read, journal, posted = _OpeningSession(
        Receipt("entry", "A", True, "broker", 1, account=_ACCOUNT, executions=(("fill-A", 1),)),
        Receipt("guard", "A", True, "stop"), Receipt("next", "B", False),
    )
    stop = replace(_ORDER, request_id="guard", kind="stop", side="sell", trigger=Decimal(9))
    result = batch.Execute(_ORDER, _TERMS, protection=stop, funding=replace(_FUNDING, order=_ORDER, revision=0))
    assert result.ProtectedLots == 1 and gate.Generation == 1, "The partial entry was not protected"
    read.return_value = replace(_CURRENT, revision=2)
    journal.return_value = replace(_LEDGER, revision=2)
    posted.return_value = replace(_POSTED, revision=2)

    with pytest.raises(RuntimeError, match="funding"):
        batch.Execute(_NEXT, _NEXT_TERMS, funding=_FUNDING)

    assert send.call_count == 2, "A stale funding revision authorized the next purchase"
    batch.Execute(_NEXT, _NEXT_TERMS, funding=replace(_FUNDING, revision=2))
    assert send.call_args_list == [call(_ORDER), call(replace(stop, lots=1)), call(_NEXT)]


@pytest.mark.parametrize("fault", ["fee-both-missing", "fee-none", "fee-swap", "negative", "alias", "stale"])
def test_SplitFillNeedsEachIdentityAndPostedFee(fault):
    """One receipt covers two matches and one stop. A posted zero is distinct from an absent charge."""

    entry = Receipt("entry", "A", True, "broker", 2, account=_ACCOUNT, executions=(("a", 1), ("b", 1)))
    batch, gate, send, read, journal, posted = _OpeningSession(
        entry, Receipt("guard", "A", True, "guard-id"), Receipt("next", "B", False),
    )
    stop = replace(_ORDER, request_id="guard", kind="stop", side="sell", trigger=Decimal(9))
    result = batch.Execute(_ORDER, _TERMS, protection=stop, funding=replace(_FUNDING, order=_ORDER, revision=0))
    assert result.ProtectedLots == 2 and gate.Generation == 2, "The receipt lost one of its two executions"
    ids = ("a", "b")
    movements = (("a", -6_000_000_000), ("b", -4_000_000_001))
    fees = (("a", 0), ("b", 1))
    journal.return_value = replace(_LEDGER, revision=3, movements=movements, fees=fees)
    posted.return_value = replace(_POSTED, revision=3, movements=movements[::-1], fees=fees[::-1])
    read.return_value = replace(_CURRENT, revision=3, settled_ids=ids)
    funding = replace(_FUNDING, revision=3)
    sources = (journal.return_value, posted.return_value, read.return_value)

    if fault == "fee-both-missing":
        journal.return_value = replace(journal.return_value, fees=())
        posted.return_value = replace(posted.return_value, fees=())

    elif fault == "fee-none":
        posted.return_value = replace(posted.return_value, fees=(("a", None), ("b", 1)))

    elif fault == "fee-swap":
        posted.return_value = replace(posted.return_value, fees=(("a", 1), ("b", 0)))

    elif fault == "negative":
        negative = (("a", -1), ("b", 1))
        journal.return_value = replace(journal.return_value, fees=negative)
        posted.return_value = replace(posted.return_value, fees=negative)

    elif fault == "alias":
        # All three sources agree with each other, but not with the receipt.
        wrong = (("other", -6_000_000_000), movements[1])
        charges = (("other", 0), fees[1])
        journal.return_value = replace(journal.return_value, movements=wrong, fees=charges)
        posted.return_value = replace(posted.return_value, movements=wrong, fees=charges)
        read.return_value = replace(read.return_value, settled_ids=("other", "b"))

    else:
        posted.return_value = replace(posted.return_value, revision=2)

    with pytest.raises(RuntimeError, match="unresolved"):
        batch.Execute(_NEXT, _NEXT_TERMS, funding=funding)

    assert batch.Paused and send.call_count == 2, "An inconsistent statement unlocked the next buy"
    journal.return_value, posted.return_value, read.return_value = sources
    batch.Execute(_NEXT, _NEXT_TERMS, funding=funding)
    assert send.call_args_list == [call(_ORDER), call(stop), call(_NEXT)], "A recovery replayed an earlier write"


@pytest.mark.parametrize("policy", list(FillProtectionPolicy))
@pytest.mark.parametrize("executions", [
    (), (("a",),), (("a", True),), (("a", 1), ("a", 1)), (("a", 3),), (("a", 1),),
    (("entry", 2),), (("broker", 2),), ((" ", 2),), (("a", 0), ("b", 2)),
])
def test_ContradictoryBreakdownPreservesFillWithoutProtection(executions, policy):
    """Halt before protection and keep the original fill exposed under either policy."""

    entry = Receipt("entry", "A", True, "broker", 2, account=_ACCOUNT, executions=executions)
    batch, gate, send, _, _, _ = _OpeningSession(entry, fill_protection_policy=policy)
    stop = replace(_ORDER, request_id="guard", kind="stop", side="sell", trigger=Decimal(9))
    result = batch.Execute(_ORDER, _TERMS, protection=stop, funding=replace(_FUNDING, order=_ORDER, revision=0))
    assert result.entry == entry and result.fill is FillStatus.FILLED, "A breakdown error hid the aggregate fill"
    assert result.protection is ProtectionStatus.NOT_SENT and result.ExposedLots == 2
    assert gate.Halted and batch.Paused and not gate.Refresh() and not gate.Current

    with pytest.raises(RuntimeError, match="paused"):
        batch.Execute(_NEXT, _NEXT_TERMS, funding=_FUNDING)

    send.assert_called_once_with(_ORDER)


def test_MissingDetailAllowsOneProtectiveSaleWithTheStrictFundingGate():
    """Keep the aggregate fill and retire buying power while containment is in flight."""

    entry = Receipt("entry", "A", True, "broker", 1, account=_ACCOUNT)
    stop = replace(_ORDER, request_id="guard", kind="stop", side="sell", trigger=Decimal(9))
    batch, gate, send, _, _, _ = _OpeningSession()

    def Submit(order):
        """Confirm that no positions read can cover the unknown executions before the stop."""

        if order == _ORDER:
            return entry

        assert gate.Generation == 1 and not gate.Current and not gate.Refresh()

        return Receipt("guard", "A", True, "stop")

    send.side_effect = Submit
    result = batch.Execute(_ORDER, _TERMS, protection=stop, funding=replace(_FUNDING, order=_ORDER, revision=0))
    assert result.entry == entry and result.fill is FillStatus.PARTIAL
    assert (result.FilledLots, result.ProtectedLots, result.ExposedLots, result.UnresolvedLots) == (1, 1, 0, 1)
    assert batch.Paused and gate.Halted and not gate.Current
    assert send.call_args_list == [call(_ORDER), call(replace(stop, lots=1))]


@pytest.mark.parametrize("account", [None, "other"])
def test_UnboundAggregateCannotAuthorizeProtection(account):
    """Treat a strict receipt with missing or foreign account identity as unresolved exposure."""

    entry = Receipt("entry", "A", True, "broker", 2, account=account)
    batch, gate, send, _, _, _ = _OpeningSession(entry)
    stop = replace(_ORDER, request_id="guard", kind="stop", side="sell", trigger=Decimal(9))
    result = batch.Execute(_ORDER, _TERMS, protection=stop, funding=replace(_FUNDING, order=_ORDER, revision=0))
    assert result.entry is None and result.fill is FillStatus.UNKNOWN and result.UnresolvedLots == 2
    assert batch.Paused and gate.Halted
    send.assert_called_once_with(_ORDER)


def test_DuplicateAndForeignFillsHaltOnlyTheirOwnGate():
    """A matching ID in a different session does not consume or authorize the local event."""

    first, second = (BuyingPowerGate(account, Mock(), require_funding=True) for account in (_ACCOUNT, "other"))

    for gate in (first, second):
        gate.Invalidate(account=gate.Account, executions=(("fill-A", 1),))
        assert not gate.Halted, "Execution identities escaped their session"

    first.Invalidate(account=_ACCOUNT, executions=(("fill-A", 1),))
    assert first.Halted and not second.Halted, "A duplicate was treated as a fresh execution"
    second.Invalidate(account=_ACCOUNT, executions=(("fill-B", 1),))
    assert second.Halted, "A foreign execution was credited to the selected account"


def test_ForeignChargeCannotBeRecastInTheFundingCurrency():
    """A single-currency account read cannot confirm a known fee in a different currency."""

    entry = Receipt("entry", "A", True, "broker", 1, "USD", account=_ACCOUNT, executions=(("fill-A", 1),))
    batch, gate, send, read, journal, posted = _OpeningSession(entry)
    result = batch.Execute(_ORDER, _TERMS, funding=replace(_FUNDING, order=_ORDER, revision=0))
    read.return_value, journal.return_value, posted.return_value = _CURRENT, _LEDGER, _POSTED
    assert result.FilledLots == 1 and gate.Halted, "A foreign fee did not halt the single-currency session"

    with pytest.raises(RuntimeError, match="paused"):
        batch.Execute(_NEXT, _NEXT_TERMS, funding=_FUNDING)

    send.assert_called_once_with(_ORDER)


@pytest.mark.parametrize("leg", ["entry", "stop"])
def test_NonemptyExecutionsContradictAZeroFill(leg):
    """Neither an apparent rejection nor an accepted stop may conceal an actual fill."""

    entry = Receipt("entry", "A", True, "broker", 1, account=_ACCOUNT, executions=(("a", 1),))
    guard = Receipt("guard", "A", True, "stop", account=_ACCOUNT)

    if leg == "entry":
        entry = replace(entry, accepted=False, filled_lots=0)

    else:
        guard = replace(guard, executions=(("b", 1),))

    batch, gate, send, _, _, _ = _OpeningSession(entry, guard)
    stop = replace(_ORDER, request_id="guard", kind="stop", side="sell", trigger=Decimal(9))
    result = batch.Execute(_ORDER, _TERMS, protection=stop, funding=replace(_FUNDING, order=_ORDER, revision=0))
    assert gate.Halted and result.ProtectedLots == 0, "Contradictory executions implied protection"

    if leg == "entry":
        assert result.fill is FillStatus.UNKNOWN and send.call_count == 1

    else:
        assert result.protection is ProtectionStatus.UNKNOWN and result.ExposedLots == 1


def test_CashSettlementBeforeAvailability():
    """A one-nano mismatch remains blocking even when NAV display rules would hide it."""

    movements = (("a", 123_000_000), ("b", 234_000_000), ("c", 345_000_000), ("d", 4_000_000))
    ledger = replace(_LEDGER, revision=4, opening_nanos=0, movements=movements, fees=(), blocked_nanos=0)
    payload = {"money": [{"currency": "rub", "units": "0", "nano": 706_000_000}], "blocked": [], "limitsLoadingInProgress": False}
    observation = PositionsEvidence(_ACCOUNT, 4, ("d", "b", "c", "a"), payload)
    reader = TInvestPositionsReader(_ACCOUNT, "RUB", lambda: ledger, lambda account, remaining: observation)
    assert reader(_ACCOUNT, 4, 1).available == Decimal("0.706")
    payload["money"][0]["nano"] -= 1
    assert not reader(_ACCOUNT, 4, 1).reconciled
