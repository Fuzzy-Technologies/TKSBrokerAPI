"""Verify the offline execution boundary with an in-memory order sender and clock."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta, tzinfo
from decimal import Decimal, InvalidOperation, localcontext
from inspect import Parameter, signature
from threading import Event
from unittest.mock import Mock, call

import pytest

from tksbrokerapi.buying_power import (
    BuyingPowerGate,
    OrderFunding,
    Positions,
    RateLimited,
)
from tksbrokerapi.execution import (
    ExecutionBatch,
    FeeObservation,
    FeeStatus,
    FillProtectionPolicy,
    FillStatus,
    InstrumentTerms,
    OrderIntent,
    ProtectionStatus,
    Receipt,
    ReconcileFee,
)

NOW = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)
LATER = NOW + timedelta(hours=1)
TERMS = InstrumentTerms("A", 10, Decimal("0.01"), LATER, True)
ORDER = OrderIntent("entry", "A", 10, 3, "buy", "limit", Decimal("19.99"))
STOP = OrderIntent("guard", "A", 10, 3, "sell", "stop", trigger=Decimal(18), expires_at=LATER)
FILL = Receipt("entry", "A", True, "exchange", 3, "RUB", Decimal("0.21"), Decimal(0), 5)
DETAILED_FILL = replace(FILL, executions=(("fill-A", 3),))


class Clock:
    """Control both wall time and the independent fee polling budget."""

    def __init__(self) -> None:
        """Start the clock at the fixture instant."""

        self.seconds = 0.0

    def Now(self) -> datetime:
        """Return the aware timestamp used for expiry validation."""

        return NOW + timedelta(seconds=self.seconds)

    def Read(self) -> float:
        """Read elapsed virtual seconds."""

        return self.seconds

    def Wait(self, seconds: float) -> None:
        """Advance time without sleeping."""

        self.seconds += seconds


@pytest.mark.parametrize("change", [
    {"lots": False}, {"lots": True}, {"lots": None}, {"lots": 0}, {"lots": -1}, {"lots": 1.0},
    {"lots": 1.5}, {"lots": 2**63}, {"lot_size": 1}, {"instrument_id": "B"},
    {"request_id": ""}, {"side": "hold"}, {"kind": "unknown"}, {"kind": "market"}, {"limit": None},
    {"limit": 1.1}, {"limit": Decimal(0)}, {"limit": Decimal("NaN")}, {"limit": Decimal("Infinity")},
    {"limit": Decimal(-10)}, {"limit": Decimal("0.00001")}, {"limit": Decimal("1e999999999")},
    {"trigger": Decimal(20)}, {"expires_at": NOW}, {"expires_at": NOW.replace(tzinfo=None)},
    {"expires_at": "2026-02-31"}, {"kind": "market", "limit": None, "expires_at": LATER},
])
def test_InvalidOrdersNeverReachSender(change):
    """Reject invalid size, identity, side, type, quotation or expiration before dispatch."""

    send = Mock()
    batch = ExecutionBatch(send, Clock().Now)

    with pytest.raises(ValueError):
        batch.Execute(replace(ORDER, **change), TERMS)

    send.assert_not_called()
    assert not batch.Paused, "A rejected input should leave the batch untouched"


def test_MaximumOrderLotsReachSenderExactly():
    """Preserve the largest representable lot count without converting it through a float."""

    order = replace(ORDER, lots=2**63 - 1)
    send = Mock(return_value=Receipt("entry", "A", False))
    ExecutionBatch(send, Clock().Now).Execute(order, TERMS)
    send.assert_called_once_with(order)


@pytest.mark.parametrize("terms", [
    None, replace(TERMS, tradable=False), replace(TERMS, valid_until=NOW),
    replace(TERMS, lot_size=10.0), replace(TERMS, lot_size=100_000), replace(TERMS, instrument_id="B"),
    replace(TERMS, tick=Decimal(0)), replace(TERMS, tick=Decimal("sNaN")),
])
def test_InvalidLookupBlocksSubmission(terms):
    """A missing, stale or mismatched lookup must never be treated as permission to trade."""

    send = Mock()

    with pytest.raises(ValueError):
        ExecutionBatch(send, Clock().Now).Execute(ORDER, terms)

    send.assert_not_called()


@pytest.mark.parametrize("change", [
    {"request_id": "entry"}, {"side": "buy"}, {"instrument_id": "B"}, {"lots": 1}, {"trigger": None},
    {"expires_at": NOW}, {"trigger": Decimal("0.001")}, {"kind": "market", "trigger": None},
])
def test_ValidateProtectionBeforeEntry(change):
    """Do not open an entry with an invalid stop even when the primary order is valid."""

    send = Mock()

    with pytest.raises(ValueError):
        ExecutionBatch(send, Clock().Now).Execute(ORDER, TERMS, protection=replace(STOP, **change))

    send.assert_not_called()


@pytest.mark.parametrize(("reply", "protection", "covered"), [
    (Receipt("guard", "A", False), ProtectionStatus.REJECTED, 0),
    (TimeoutError("lost stop reply"), ProtectionStatus.UNKNOWN, 0),
    (ValueError("invalid stop reply"), ProtectionStatus.UNKNOWN, 0),
    (Receipt("guard", "B", True, "wrong-instrument"), ProtectionStatus.UNKNOWN, 0),
    (Receipt("guard", "A", True, " padded "), ProtectionStatus.UNKNOWN, 0),
    (Receipt("guard", "A", True, "working-stop"), ProtectionStatus.ACCEPTED, 1),
])
def test_PartialFillStopsBatchBeforeNextInstrument(reply, protection, covered):
    """One of three lots fills. Send one opposite stop and never flatten or advance to B."""

    send = Mock(side_effect=[replace(FILL, filled_lots=1), reply])
    batch = ExecutionBatch(send, Clock().Now)
    result = batch.Execute(ORDER, TERMS, protection=STOP)
    assert result.fill is FillStatus.PARTIAL, "A partial fill appeared complete"
    assert result.protection is protection, "The stop outcome is ambiguous"
    assert (result.FilledLots, result.UnresolvedLots) == (1, 2), "The entry lost its unconfirmed balance"
    assert (result.ProtectedLots, result.ExposedLots) == (covered, 1 - covered), "Incorrect uncovered exposure"
    assert batch.Paused, "A partially filled batch cannot advance automatically"

    with pytest.raises(RuntimeError, match="paused"):
        batch.Execute(replace(ORDER, request_id="next", instrument_id="B"), replace(TERMS, instrument_id="B"))

    assert send.call_args_list == [call(ORDER), call(replace(STOP, lots=1))], "Unexpected retry, flatten or next order"


@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize("filled", [1, 3])
@pytest.mark.parametrize(("options", "policy"), [
    ({}, FillProtectionPolicy.PROTECT_THEN_PAUSE),
    ({"fill_protection_policy": "strict_halt"}, FillProtectionPolicy.STRICT_HALT),
])
def test_MissingExecutionsAllowOnlyPolicyBoundProtection(side, filled, options, policy):
    """Reconcile aggregate-only full and partial fills before allowing any further orders."""

    order = replace(ORDER, side=side)
    stop = replace(STOP, side="sell" if side == "buy" else "buy")
    entry = replace(FILL, filled_lots=filled, side=side)
    send = Mock(side_effect=[entry, Receipt("guard", "A", True, "stop", side=stop.side)])
    gate = BuyingPowerGate("sandbox/account", Mock(return_value=Snapshot(1)))
    batch = ExecutionBatch(send, Clock().Now, gate=gate, **options)
    result = batch.Execute(order, TERMS, protection=stop)
    covered = filled if policy is FillProtectionPolicy.PROTECT_THEN_PAUSE else 0
    assert batch.FillProtectionPolicy is policy and batch.Paused and gate.Halted
    assert gate.Generation == 1 and not gate.Current and not gate.Refresh()
    assert result.entry == entry and result.fill is (FillStatus.FILLED if filled == order.lots else FillStatus.PARTIAL)
    assert (result.FilledLots, result.ProtectedLots, result.ExposedLots) == (filled, covered, filled - covered), (
        "Strict halt or aggregate-only coverage changed"
    )
    assert result.protection is (ProtectionStatus.ACCEPTED if covered else ProtectionStatus.NOT_SENT)

    for next_order in (order, replace(order, request_id="next", instrument_id="B")):
        with pytest.raises(RuntimeError, match="paused"):
            batch.Execute(next_order, replace(TERMS, instrument_id=next_order.instrument_id))

    expected = [call(order), call(replace(stop, lots=filled))] if covered else [call(order)]
    assert send.call_args_list == expected, "A paused batch retried, flattened or advanced"


@pytest.mark.parametrize("policy", [None, "C", " strict_halt", [], False])
def test_InvalidFillProtectionPolicyFailsBeforeCallbacks(policy):
    """Reject invalid settings before reading account or instrument evidence."""

    send, clock, read = Mock(), Mock(), Mock()
    gate = BuyingPowerGate("sandbox/account", read)

    with pytest.raises(ValueError):
        ExecutionBatch(send, clock, gate=gate, fill_protection_policy=policy)

    send.assert_not_called()
    clock.assert_not_called()
    read.assert_not_called()


def test_ExecutionBatchFillProtectionPolicySupportsSignatureInspection():
    """Publish the keyword option and its enum type through Python introspection."""

    option = signature(ExecutionBatch).parameters["fill_protection_policy"]
    assert option.kind is Parameter.KEYWORD_ONLY and option.annotation == (FillProtectionPolicy | str)
    assert option.default is FillProtectionPolicy.PROTECT_THEN_PAUSE


@pytest.mark.parametrize("change", [{"account": "other"}, {"order_id": "exchange"}, {"side": "buy"}])
def test_ConflictingProtectionIdentityDoesNotCoverTheFill(change):
    """Reject a protective reply that conflicts with the original order or account even without a gate."""

    entry = replace(DETAILED_FILL, account="sandbox/account")
    guard = replace(Receipt("guard", "A", True, "stop", account=entry.account), **change)
    send = Mock(side_effect=[entry, guard])
    batch = ExecutionBatch(send, Clock().Now)
    result = batch.Execute(ORDER, TERMS, protection=STOP)
    assert result.entry == entry and result.protection is ProtectionStatus.UNKNOWN
    assert (result.FilledLots, result.ProtectedLots, result.ExposedLots) == (3, 0, 3)
    assert batch.Paused and send.call_args_list == [call(ORDER), call(STOP)]


@pytest.mark.parametrize("reply", [
    TimeoutError("lost reply"), ValueError("invalid reply"), None,
    InvalidOperation("invalid decimal amount"), OverflowError("invalid timestamp"),
    replace(FILL, filled_lots=4), replace(FILL, filled_lots=True),
    replace(FILL, request_id="other"), replace(FILL, order_id=""), replace(FILL, order_id=" padded "),
    replace(FILL, accepted=False),
])
def test_AmbiguousEntryPreventsProtectionAndReplay(reply):
    """Only a matching acknowledgement with a valid quantity can trigger protection."""

    send = Mock(side_effect=[reply])
    batch = ExecutionBatch(send, Clock().Now)
    result = batch.Execute(ORDER, TERMS, protection=STOP)
    assert result.fill is FillStatus.UNKNOWN and result.UnresolvedLots == 3, "An uncertain entry became a fill"
    assert result.protection is ProtectionStatus.NOT_SENT, "An unconfirmed position triggered a stop"

    with pytest.raises(RuntimeError):
        batch.Execute(ORDER, TERMS)

    send.assert_called_once_with(ORDER)


def test_StopExpiredWhileWaitingForEntry():
    """Preserve the fill when the planned stop has expired by acknowledgement time."""

    clock = Clock()
    send = Mock(return_value=FILL)
    now = Mock(side_effect=[NOW, clock.Now() + timedelta(seconds=2)])
    batch = ExecutionBatch(send, now)
    result = batch.Execute(ORDER, TERMS, protection=replace(STOP, expires_at=NOW + timedelta(seconds=1)))

    assert result.ExposedLots == 3 and result.protection is ProtectionStatus.NOT_SENT, "Expired protection was accepted"
    assert batch.Paused, "A missed protective order permitted continuation"
    send.assert_called_once_with(ORDER)


def test_RejectedEntryAllowsDifferentInstrumentButNeverSameKey():
    """An explicit rejection leaves no pending balance and cannot be replayed."""

    send = Mock(side_effect=[Receipt("entry", "A", False), Receipt("next", "B", True, "working")])
    batch = ExecutionBatch(send, Clock().Now)
    result = batch.Execute(ORDER, TERMS)
    assert result.fill is FillStatus.REJECTED and not result.UnresolvedLots, "A rejection implies no outstanding fill"
    assert not batch.Paused, "An explicit unfilled rejection should not lock the account"

    with pytest.raises(RuntimeError):
        batch.Execute(ORDER, TERMS)

    other = replace(ORDER, request_id="next", instrument_id="B")
    pending = batch.Execute(other, replace(TERMS, instrument_id="B"))
    assert pending.fill is FillStatus.WORKING and batch.Paused, "Unfilled working order was treated as final"
    assert send.call_args_list == [call(ORDER), call(other)], "The previous instrument or key leaked into the next call"


def test_InFlightOrderBlocksReentry():
    """A synchronous gateway callback cannot submit another order before the first returns."""

    def Send(order):
        """Probe the batch while a request is in flight."""

        with pytest.raises(RuntimeError, match="paused"):
            batch.Execute(replace(order, request_id="nested"), TERMS)

        return FILL

    batch = ExecutionBatch(Send, Clock().Now)
    result = batch.Execute(ORDER, TERMS)
    assert result.fill is FillStatus.FILLED and batch.Paused, "Fill must pause pending a buying-power decision"


@pytest.mark.parametrize("lot_size", [1, 10, 100_000])
def test_ScientificPricePreservedAtLowDecimalPrecision(lot_size):
    """Check exact grid alignment without rounding valid sub-unit prices into zero."""

    terms = replace(TERMS, tick=Decimal("1e-5"), lot_size=lot_size)
    order = replace(ORDER, lot_size=lot_size, limit=Decimal("1e-5"))
    send = Mock(return_value=FILL)

    with localcontext() as context:
        context.prec = 1
        ExecutionBatch(send, Clock().Now).Execute(order, terms)

    send.assert_called_once_with(order)
    assert send.call_args.args[0].limit == Decimal("0.00001"), "The requested price changed before dispatch"


@pytest.mark.parametrize(("reported", "posted"), [
    (None, Decimal("0.20")), (Decimal(0), Decimal("0.21")),
    (Decimal(0), Decimal("0.22")), (Decimal(0), Decimal(0)),
])
def test_FeeTimeoutAndLatePostingPreserveTheFill(reported, posted):
    """Resume after timeout and accept a discount, unchanged fee, increase or confirmed zero."""

    clock = Clock()
    receipt = replace(FILL, reported_fee=reported)
    send = Mock(return_value=receipt)
    batch = ExecutionBatch(send, clock.Now)
    result = batch.Execute(ORDER, TERMS)
    assert result.fee_status is FeeStatus.PENDING and result.fee is None, "A first-read zero was treated as final"
    interim = FeeObservation("exchange", 7, "RUB", Decimal(0), False)
    settled = FeeObservation("exchange", 8, "RUB", posted, True)
    read = Mock(side_effect=[
        interim,
        interim,
        replace(settled, revision=6),
        settled,
    ])
    unresolved = ReconcileFee(result, read, timeout=30, interval=10, clock=clock.Read, wait=clock.Wait)
    assert clock.seconds == 30 and unresolved.fee_status is FeeStatus.UNRESOLVED, "Polling exceeded the deadline"
    assert unresolved.fill is FillStatus.FILLED and unresolved.entry == receipt, "Fee timeout changed the confirmed fill"
    assert unresolved.fee == interim, "An older posted update displaced a newer provisional observation"
    final = ReconcileFee(unresolved, read, timeout=10, interval=1, clock=clock.Read, wait=clock.Wait)
    assert final.fee == settled and final.fee_status is FeeStatus.CONFIRMED, "The late posted amount was lost"
    assert final.entry.estimate == Decimal("0.21"), "Posted commission overwrote the estimate"
    assert ReconcileFee(final, read, timeout=5, interval=1) is final, "A settled bill was read twice"
    assert read.call_args_list == [call("exchange", seconds) for seconds in (30, 20, 10, 10)], "Unexpected read budget"
    assert batch.Paused, "A fee update cannot authorize the next write"
    send.assert_called_once_with(ORDER)


@pytest.mark.parametrize("observation", [
    None,
    TimeoutError("lost order-state response"), InvalidOperation("invalid amount"), OverflowError("invalid timestamp"),
    FeeObservation("exchange", 6, "RUB", None, True),
    FeeObservation("other", 6, "RUB", Decimal(2), True),
    FeeObservation("exchange", 4, "RUB", Decimal(2), True),
    FeeObservation("exchange", 6, "USD", Decimal(2), True),
    FeeObservation("exchange", 6, "RUB", Decimal(2), 1),
    FeeObservation("exchange", 6, "RUB", Decimal("NaN"), True),
    FeeObservation("exchange", 6, "RUB", Decimal(-1), True),
])
def test_IgnoreMissingInvalidOrUnrelatedFees(observation):
    """A missing or mismatched charge leaves a confirmed execution intact."""

    clock = Clock()
    read = Mock(side_effect=[observation])
    result = ExecutionBatch(Mock(return_value=FILL), clock.Now).Execute(ORDER, TERMS)
    pending = ReconcileFee(result, read, timeout=1, interval=10, clock=clock.Read, wait=clock.Wait)
    assert pending.fee is None or pending.fee.amount is None, "A malformed fee became a charge"
    assert pending.fee_status is FeeStatus.UNRESOLVED, "Unreliable evidence settled the fee"
    assert pending.fill is FillStatus.FILLED and pending.FilledLots == 3, "The fee read changed the completed fill"
    assert clock.seconds <= 1, "The last wait exceeded the remaining budget"
    read.assert_called_once_with("exchange", 1)


@pytest.mark.parametrize(("timeout", "interval", "expected"), [
    (0, 0.1, 0), (1, 0.1, 10), (10, 0.1, 100), (1.01, 0.1, 11),
])
def test_FractionalFeeIntervalsRespectReadBudget(timeout, interval, expected):
    """Round-off near the deadline must not create one extra broker read."""

    clock = Clock()
    submit = Mock(return_value=FILL)
    result = ExecutionBatch(submit, clock.Now).Execute(ORDER, TERMS)
    read = Mock(return_value=None)
    pending = ReconcileFee(result, read, timeout=timeout, interval=interval, clock=clock.Read, wait=clock.Wait)

    assert read.call_count == expected, "The reader ran outside the configured polling slots"
    assert clock.seconds == pytest.approx(timeout), "Missing observations overran the deadline"
    assert pending.fee_status is FeeStatus.UNRESOLVED, "A missing fee was confirmed"
    assert pending.entry is FILL and pending.fill is FillStatus.FILLED, "Polling changed the confirmed fill"
    submit.assert_called_once_with(ORDER)


@pytest.mark.parametrize("timeout", [.01, 1e-10])
def test_SourceTimeoutAtNonzeroClockOrigin(timeout):
    """The first source call cannot receive more than the entire timeout."""

    clock = Clock()
    result = ExecutionBatch(Mock(return_value=FILL), clock.Now).Execute(ORDER, TERMS)
    clock.seconds = 1_000_000.
    reader = Mock(return_value=None)
    pending = ReconcileFee(result, reader, timeout=timeout, interval=1, clock=clock.Read, wait=clock.Wait)
    assert pending.entry is FILL, "The original fill changed during reconciliation"
    reader.assert_called_once_with("exchange", timeout)


def test_ConflictingFeeEvidenceDoesNotInvalidateTheFill():
    """Resume after a reader rejects inconsistent evidence without replaying the order."""

    clock = Clock()
    submit = Mock(return_value=FILL)
    result = ExecutionBatch(submit, clock.Now).Execute(ORDER, TERMS)
    interim = FeeObservation("exchange", 7, "RUB", None, False)
    settled = FeeObservation("exchange", 8, "RUB", Decimal("0.22"), True)
    read = Mock(side_effect=[
        interim, ValueError("conflicting charge"), replace(settled, revision=6, amount=Decimal("0.20")), settled,
    ])
    pending = ReconcileFee(result, read, timeout=5, interval=1, clock=clock.Read, wait=clock.Wait)
    assert pending.fee_status is FeeStatus.UNRESOLVED and pending.fee == interim, "Conflicting evidence became a charge"
    assert pending.entry is FILL and pending.fill is FillStatus.FILLED, "A conflict downgraded the fill"
    final = ReconcileFee(pending, read, timeout=2, interval=1, clock=clock.Read, wait=clock.Wait)
    assert final.fee == settled and final.fee_status is FeeStatus.CONFIRMED, "The stale charge was accepted"
    assert read.call_args_list == [call("exchange", seconds) for seconds in (5, 4, 2, 1)], "Unexpected read budget"
    submit.assert_called_once_with(ORDER)


def test_LateResponseAfterDeadlineCannotConfirmFee():
    """Reject a nominally valid update returned after the time budget expired."""

    clock = Clock()

    def Delayed(order_id, remaining):
        """Simulate a reader that overruns its budget."""

        clock.Wait(remaining + 1)

        return FeeObservation(order_id, 6, "RUB", Decimal("0.21"), True)

    result = ExecutionBatch(Mock(return_value=FILL), clock.Now).Execute(ORDER, TERMS)
    pending = ReconcileFee(result, Delayed, timeout=1, interval=1, clock=clock.Read, wait=clock.Wait)
    assert pending.fee_status is FeeStatus.UNRESOLVED, "A late response escaped the reconciliation deadline"


@pytest.mark.parametrize("late", [
    FeeObservation("exchange", 9, "RUB", Decimal(5), True),
    FeeObservation("exchange", 9, "USD", Decimal(5), True),
    FeeObservation("exchange", 9, "RUB", Decimal(5), 1),
])
@pytest.mark.parametrize(("overrun", "confirmed_revision"), [(0, 9), (1, 10)])
def test_LateFeeRetiresStaleAmountsWithoutConsumingTheRevision(late, overrun, confirmed_revision):
    """Keep only the revision from a late order observation and permit a timely reread."""

    clock = Clock()
    send = Mock(return_value=FILL)
    result = ExecutionBatch(send, clock.Now).Execute(ORDER, TERMS)
    interim = FeeObservation("exchange", 7, "RUB", Decimal(1), False)
    stale = FeeObservation("exchange", 8, "RUB", Decimal(2), True)
    confirmed = FeeObservation("exchange", confirmed_revision, "RUB", Decimal(0), True)
    observations = iter((interim, late, stale, confirmed))

    def Read(order_id, remaining):
        """Return the second observation at or after the budget boundary."""

        row = next(observations)

        if row is late:
            clock.Wait(remaining + overrun)

        return row

    result = ReconcileFee(result, Read, timeout=2, interval=1, clock=clock.Read, wait=clock.Wait)
    assert result.fee_status is FeeStatus.UNRESOLVED and result.fee is None, "A late amount remained usable"
    result = ReconcileFee(result, Read, timeout=1, interval=1, clock=clock.Read, wait=clock.Wait)
    assert result.fee_status is FeeStatus.UNRESOLVED and result.fee is None, "An older charge was restored"
    result = ReconcileFee(result, Read, timeout=1, interval=1, clock=clock.Read, wait=clock.Wait)
    assert result.fee_status is FeeStatus.CONFIRMED and result.fee == confirmed, "A fresh confirmation was lost"
    assert result.entry is FILL, "The reconciliation changed the original fill"
    send.assert_called_once_with(ORDER)


@pytest.mark.parametrize("late", [
    FeeObservation("unrelated", 100, "RUB", Decimal(2), True),
    FeeObservation("exchange", 100.0, "RUB", Decimal(2), True),
    FeeObservation("exchange", 4, "RUB", Decimal(2), True),
])
def test_LateForeignOrInvalidRevisionCannotBlockPosting(late):
    """Only newer integer revisions of this order can affect a resumed read."""

    clock = Clock()
    result = ExecutionBatch(Mock(return_value=FILL), clock.Now).Execute(ORDER, TERMS)

    def Delayed(order_id, remaining):
        """Return an unrelated or invalid update as the budget expires."""

        clock.Wait(remaining)

        return late

    pending = ReconcileFee(result, Delayed, timeout=1, interval=1, clock=clock.Read, wait=clock.Wait)
    posted = FeeObservation("exchange", 6, "RUB", Decimal(1), True)
    final = ReconcileFee(pending, Mock(return_value=posted), timeout=1, interval=1, clock=clock.Read, wait=clock.Wait)
    assert final.fee_status is FeeStatus.CONFIRMED and final.fee == posted, "Unrelated revision blocked a charge"


@pytest.mark.parametrize(("timeout", "interval"), [(-1, 1), (float("inf"), 1), (10, 0), (10, float("nan"))])
def test_InvalidFeeBudgetPreventsReads(timeout, interval):
    """Do not start a reconciliation loop with an unbounded or non-progressing budget."""

    result = ExecutionBatch(Mock(return_value=FILL), Clock().Now).Execute(ORDER, TERMS)
    read = Mock()

    with pytest.raises(ValueError):
        ReconcileFee(result, read, timeout=timeout, interval=interval)

    read.assert_not_called()


def test_MissingLatestFeePreventsOlderConfirmationAfterResume():
    """A newer missing observation still advances the order-specific revision."""

    result = ExecutionBatch(Mock(return_value=FILL), Clock().Now).Execute(ORDER, TERMS)
    clock = Clock()
    reader = Mock(side_effect=[
        FeeObservation("exchange", 9, "RUB", None, False),
        FeeObservation("exchange", 8, "RUB", Decimal(1), True),
    ])

    for _ in range(2):
        result = ReconcileFee(result, reader, timeout=1, interval=1, clock=clock.Read, wait=clock.Wait)

    assert result.fee_status is FeeStatus.UNRESOLVED and result.fee.revision == 9, "Stale read confirmed an obsolete fee"


@pytest.mark.parametrize("currency", ["USD", "rub", None])
def test_CurrencyConflictPreventsOlderFeeConfirmation(currency):
    """The latest revision for this order invalidates prior charges even when currency is disputed."""

    clock = Clock()
    submit = Mock(return_value=FILL)
    result = ExecutionBatch(submit, clock.Now).Execute(ORDER, TERMS)
    posted = FeeObservation("exchange", 10, "RUB", Decimal(0), True)
    reader = Mock(side_effect=[
        FeeObservation("exchange", 9, currency, Decimal(1), True),
        replace(posted, revision=8, amount=Decimal(2)),
        replace(posted, revision=9, amount=Decimal(3)),
        replace(posted, order_id="unrelated", revision=100),
        posted,
    ])

    for _ in range(2):
        result = ReconcileFee(result, reader, timeout=1, interval=1, clock=clock.Read, wait=clock.Wait)

    assert result.fee_status is FeeStatus.UNRESOLVED, "A stale fee settled after a newer currency conflict"
    assert result.fee.amount is None and not result.fee.posted, "A contradictory charge remained usable"
    result = ReconcileFee(result, reader, timeout=3, interval=1, clock=clock.Read, wait=clock.Wait)
    assert result.fee_status is FeeStatus.CONFIRMED and result.fee == posted, "A newer confirmed zero was lost"
    assert result.entry is FILL and result.FilledLots == 3, "The fee conflict changed the fill"
    submit.assert_called_once_with(ORDER)


def test_FrozenClockAndNoFillDoNotPollForever():
    """Avoid polling without a fill or a progressing time source."""

    clock = Clock()
    read = Mock(return_value=None)
    pending = ExecutionBatch(Mock(return_value=replace(FILL, filled_lots=0)), clock.Now).Execute(ORDER, TERMS)
    assert ReconcileFee(pending, read, timeout=1, interval=1) is pending, "A pending order must not create a charge"
    read.assert_not_called()
    filled = ExecutionBatch(Mock(return_value=FILL), clock.Now).Execute(ORDER, TERMS)
    result = ReconcileFee(filled, read, timeout=10, interval=1, clock=clock.Read, wait=Mock())

    assert result.fee_status is FeeStatus.UNRESOLVED, "The unchanged clock was treated as positive fee evidence"
    read.assert_called_once_with("exchange", 10)


def test_RequireOrderAndAwareClockBeforeDispatch():
    """Reject missing instructions and clocks whose timezone is unknown."""

    send = Mock()

    with pytest.raises(TypeError):
        ExecutionBatch(send, Clock().Now).Execute(None, TERMS)

    with pytest.raises(ValueError):
        ExecutionBatch(send, Mock(return_value=NOW.replace(tzinfo=None))).Execute(ORDER, TERMS)

    send.assert_not_called()


@pytest.mark.parametrize(("kind", "limit", "trigger", "expiry"), [
    ("market", None, None, None),
    ("limit", Decimal(20), None, LATER),
    ("stop", None, Decimal(18), LATER),
    ("stop_limit", Decimal(18), Decimal(19), LATER),
])
def test_ValidOrderTypesPreserveInputs(kind, limit, trigger, expiry):
    """Preserve quantity, timing and native prices on every supported order kind."""

    send = Mock(return_value=FILL)
    order = replace(ORDER, kind=kind, limit=limit, trigger=trigger, expires_at=expiry)
    result = ExecutionBatch(send, Clock().Now).Execute(order, TERMS)

    assert result.fill is FillStatus.FILLED and result.protection is ProtectionStatus.NOT_REQUESTED, "Unexpected order outcome"
    send.assert_called_once_with(order)


def Snapshot(generation: int) -> Positions:
    """Supply fully reconciled available funds and blocked amounts in one account."""

    return Positions("sandbox/account", generation, Decimal(500), Decimal(30), reconciled=True)


class LegacyGate(BuyingPowerGate):
    """Simulate a fill-only adapter written before per-order funding was introduced."""

    def Commit(self, side, keys):
        """Delegate without accepting new keyword arguments."""

        super().Commit(side, keys)

    def Invalidate(self):
        """Record one notification without receiving execution details."""

        return super().Invalidate()


@pytest.mark.parametrize("stop_fill", [0, 1])
def test_LegacyOverridesPreserveProtectionAfterPartialFill(stop_fill):
    """An old callback must never interrupt the protective dispatch after a confirmed entry."""

    reader = Mock()
    gate = LegacyGate("sandbox/account", reader)
    entry = replace(FILL, filled_lots=1, executions=(("fill-A", 1),))
    send = Mock(side_effect=[entry, Receipt("guard", "A", True, "stop", stop_fill)])
    result = ExecutionBatch(send, Clock().Now, gate=gate).Execute(ORDER, TERMS, protection=STOP)
    assert send.call_args_list == [call(ORDER), call(replace(STOP, lots=1))]
    assert result.fill is FillStatus.PARTIAL and result.ProtectedLots == 1 - stop_fill
    assert gate.Generation == 1 + stop_fill and gate.Halted == bool(stop_fill)
    reader.assert_not_called()


def test_ReplayedExecutionCannotAuthorizeAStopAcrossLegacyBatches():
    """Check shared execution identities independently of funding and stop reservations."""

    gate = LegacyGate("sandbox/account", Mock())
    order_a = replace(ORDER, side="sell")
    order_b = replace(order_a, request_id="entry-b", instrument_id="B")
    stop_b = replace(STOP, request_id="stop-b", instrument_id="B", side="buy")
    fill_b = replace(DETAILED_FILL, request_id="entry-b", instrument_id="B", order_id="exchange-b")
    send = Mock(side_effect=[DETAILED_FILL, fill_b])
    first = ExecutionBatch(send, Clock().Now, gate=gate)
    second = ExecutionBatch(send, Clock().Now, gate=gate)
    assert first.Execute(order_a, TERMS).fill is FillStatus.FILLED and not gate.Halted
    result = second.Execute(order_b, replace(TERMS, instrument_id="B"), protection=stop_b)
    assert result.entry == fill_b and result.protection is ProtectionStatus.NOT_SENT and result.ExposedLots == 3
    assert gate.Generation == 2 and gate.Halted and not gate.Refresh()
    assert first.Paused and second.Paused
    assert send.call_args_list == [call(order_a), call(order_b)]


def test_LegacyCommitHonorsExplicitDeadlinesWithoutConsumingTheRequest():
    """Reject the expired read, then permit a new observation using the same two-argument hook."""

    reader = Mock(side_effect=[replace(Snapshot(1), valid_until=deadline) for deadline in (NOW, LATER)])
    gate = LegacyGate("sandbox/account", reader)
    gate.Invalidate()
    send = Mock(return_value=Receipt("entry", "A", False))
    batch = ExecutionBatch(send, Clock().Now, gate=gate)

    with pytest.raises(RuntimeError, match="expired"):
        batch.Execute(ORDER, TERMS)

    send.assert_not_called()
    assert not gate.Current and not gate.Halted, "A stale read must be retriable without resubmitting an order"
    assert batch.Execute(ORDER, TERMS).fill is FillStatus.REJECTED
    assert reader.call_count == 2, "The expired balance was reused"
    send.assert_called_once_with(ORDER)


def test_BurstFillsAndLaggingPositions():
    """Measure GetPositions requests and time to reconciliation with a fake clock."""

    clock = Clock()
    reader = Mock(side_effect=[
        RateLimited(0.75), Snapshot(1), replace(Snapshot(3), reconciled=False), Snapshot(3),
    ])
    gate = BuyingPowerGate("sandbox/account", reader, clock=clock.Read, wait=clock.Wait)
    send = Mock(side_effect=[DETAILED_FILL, Receipt("next", "B", False)])
    batch = ExecutionBatch(send, clock.Now, gate=gate)
    batch.Execute(ORDER, TERMS)
    gate.Invalidate()
    gate.Invalidate()
    assert gate.Generation == 3 and not gate.Current and batch.Paused
    reader.assert_not_called()
    order = replace(ORDER, request_id="next", instrument_id="B")
    batch.Execute(order, replace(TERMS, instrument_id="B"))
    assert reader.call_args_list == [call("sandbox/account", 3, remaining) for remaining in (3, 2.25, 2, 1.75)]
    assert clock.seconds == 1.25 and gate.Current
    assert send.call_args_list == [call(ORDER), call(order)]

    with pytest.raises(RuntimeError):
        ExecutionBatch(send, clock.Now, gate=gate).Execute(ORDER, TERMS)

    assert send.call_count == 2


@pytest.mark.parametrize("decoder_error", [None, ValueError, TypeError, KeyError, IndexError, InvalidOperation, OverflowError])
def test_LostProtectionHaltsAllBatchesEvenAfterRefresh(decoder_error):
    """A fresh balance cannot repair an unprotected fill or authorize an automatic close."""

    clock = Clock()
    gate = BuyingPowerGate("sandbox/account", Mock(return_value=Snapshot(1)))
    entry = replace(FILL, filled_lots=1, executions=(("fill-A", 1),))

    def Submit(order):
        """Check invalidation before the protective submission."""

        if order.request_id == "entry":
            return entry

        assert gate.Generation == 1 and not gate.Current

        if decoder_error:
            raise decoder_error("invalid stop reply")

        return Receipt("guard", "A", False)

    send = Mock(side_effect=Submit)
    first = ExecutionBatch(send, clock.Now, gate=gate)
    second = ExecutionBatch(send, clock.Now, gate=gate)
    result = first.Execute(ORDER, TERMS, protection=STOP)
    expected = ProtectionStatus.UNKNOWN if decoder_error else ProtectionStatus.REJECTED
    assert result.protection is expected, "An ambiguous reply was confused with an explicit rejection"
    assert result.entry == entry, "Losing a stop reply erased the primary fill"
    assert (result.FilledLots, result.ProtectedLots, result.ExposedLots) == (1, 0, 1)
    assert gate.Refresh() and gate.Current
    assert first.Paused and second.Paused

    with pytest.raises(RuntimeError):
        second.Execute(replace(ORDER, request_id="next", instrument_id="B"), replace(TERMS, instrument_id="B"))

    assert send.call_count == 2


@pytest.mark.parametrize("stop_lots", [1, 2], ids=["partial", "full"])
@pytest.mark.parametrize(("entry_detail", "stop_detail"), [
    pytest.param(True, True, id="both-detailed"),
    pytest.param(False, True, id="missing-entry"),
    pytest.param(True, False, id="missing-stop"),
    pytest.param(False, False, id="aggregate-only"),
])
def test_ImmediateStopFillInvalidatesPowerAndHaltsAccount(stop_lots, entry_detail, stop_detail):
    """A stop execution changes funds again and cannot confirm standing protection."""

    clock = Clock()
    reader = Mock(return_value=Snapshot(2))
    gate = BuyingPowerGate("sandbox/account", reader, attempts=1, clock=clock.Read)
    entry = replace(FILL, filled_lots=2, executions=(("entry-fill", 2),) if entry_detail else None)
    stop_fill = Receipt(
        "guard", "A", True, "stop", filled_lots=stop_lots,
        executions=(("stop-fill", stop_lots),) if stop_detail else None,
    )
    send = Mock(side_effect=[entry, stop_fill])
    batch = ExecutionBatch(send, clock.Now, gate=gate)
    result = batch.Execute(ORDER, TERMS, protection=STOP)

    assert result.stop_receipt == stop_fill, "The stop execution was lost during reconciliation"
    assert result.protection is ProtectionStatus.UNKNOWN and result.ProtectedLots == 0, "A filled stop counted as open"
    assert gate.Generation == 2 and not gate.Current, "The entry and stop must each invalidate buying power"
    reader.assert_not_called()
    complete = entry_detail and stop_detail
    assert gate.Refresh() is complete and gate.Current is complete, "Refresh must require both execution identities"
    assert gate.Halted, "Fresh balances cannot resolve uncertain protection"
    other = ExecutionBatch(send, clock.Now, gate=gate)

    with pytest.raises(RuntimeError, match="account paused"):
        other.Execute(replace(ORDER, request_id="next"), TERMS)

    expected_reads = [call("sandbox/account", 2, 3)] if complete else []
    assert reader.call_args_list == expected_reads, "Missing execution identities cannot be repaired by polling"
    assert send.call_args_list == [call(ORDER), call(replace(STOP, lots=2))], "Wrong stop size or extra submission"


@pytest.mark.parametrize("change", [
    {"account": "other"}, {"generation": 2}, {"generation": True}, {"reconciled": False},
    {"available": None}, {"blocked": None}, {"blocked": Decimal("NaN")}, {"collateral": None},
])
def test_UncertainPositionsKeepPurchasePaused(change):
    """No stale, incomplete or foreign evidence can authorize a purchase."""

    clock = Clock()
    row = replace(Snapshot(1), collateral=Decimal(0))
    reader = Mock(return_value=replace(row, **change))
    gate = BuyingPowerGate("sandbox/account", reader, futures=True, attempts=2, clock=clock.Read, wait=clock.Wait)
    gate.Invalidate()
    send = Mock(return_value=Receipt("entry", "A", False))
    batch = ExecutionBatch(send, clock.Now, gate=gate)

    with pytest.raises(RuntimeError, match="unresolved"):
        batch.Execute(ORDER, TERMS)

    assert batch.Paused and reader.call_count == 2
    send.assert_not_called()
    reader.return_value = row
    batch.Execute(ORDER, TERMS)
    send.assert_called_once_with(ORDER)


def test_RateLimitStopsAtDeadlineAcrossAttempts():
    """Share a long server cooldown without sleeping beyond the read budget."""

    clock = Clock()
    read = Mock(side_effect=RateLimited(8))
    gate = BuyingPowerGate("sandbox/account", read, timeout=1, clock=clock.Read, wait=clock.Wait)
    gate.Invalidate()
    assert not gate.Refresh() and not gate.Refresh()
    assert read.call_count == 1 and clock.seconds == 0


def test_StalePositionsIntervalMustFitTheNextReadBudget():
    """Keep rapid refreshes within the account interval even when the caller has one attempt."""

    clock = Clock()
    read = Mock(side_effect=[Snapshot(0), Snapshot(1)])
    gate = BuyingPowerGate("sandbox/account", read, attempts=1, timeout=.125, clock=clock.Read, wait=clock.Wait)
    gate.Invalidate()
    assert not gate.Refresh() and not gate.Refresh(), "A new budget immediately repeated a stale positions read"
    clock.Wait(.125)
    assert not gate.Refresh(), "The wait would consume the entire remaining budget"
    assert clock.seconds == .125 and read.call_count == 1, "The gate waited or read past its deadline"
    clock.Wait(.0625)
    assert gate.Refresh() and clock.seconds == .25, "Recovery did not honor the remaining interval"
    expected = [call("sandbox/account", 1, remaining) for remaining in (.125, .0625)]
    assert read.call_args_list == expected, "The remaining wait was not deducted from the next read budget"


@pytest.mark.parametrize("expires", ["terms", "stop"])
def test_RevalidateAfterPositionWait(expires):
    """An expiring instrument or protective stop blocks the primary write after refresh."""

    clock = Clock()
    read = Mock(side_effect=[RateLimited(1), Snapshot(1)])
    gate = BuyingPowerGate("sandbox/account", read, clock=clock.Read, wait=clock.Wait)
    gate.Invalidate()
    send = Mock()
    batch = ExecutionBatch(send, clock.Now, gate=gate)
    expiry = NOW + timedelta(seconds=1)
    terms = replace(TERMS, valid_until=expiry) if expires == "terms" else TERMS
    stop = replace(STOP, expires_at=expiry) if expires == "stop" else STOP

    with pytest.raises(ValueError):
        batch.Execute(ORDER, terms, protection=stop)

    send.assert_not_called()


def test_SharedReadCannotPublishAcrossNewFill():
    """A fill arriving during I/O requires another read before either caller succeeds."""

    entered = Event()
    release = Event()
    clock = Clock()

    def Read(account, generation, remaining):
        """Hold the first read across a new account fill."""

        entered.set()
        assert release.wait(2)

        return Snapshot(generation)

    reader = Mock(side_effect=Read)
    gate = BuyingPowerGate("sandbox/account", reader, clock=clock.Read, wait=clock.Wait)
    gate.Invalidate()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(gate.Refresh)
        assert entered.wait(2)
        gate.Invalidate()
        second = pool.submit(gate.Refresh)
        release.set()
        assert first.result(timeout=2) and second.result(timeout=2)

    assert reader.call_args_list == [call("sandbox/account", 1, 3), call("sandbox/account", 2, 2.75)]
    assert gate.Current and gate.Generation == 2


@pytest.mark.parametrize("event", ["in-flight", "halted", "stop-key-used"])
def test_CompetingSaleBlocksPurchaseDuringRefresh(event):
    """A concurrent sale may claim the account or consume the stop key while positions are read."""

    def Read(account, generation, remaining):
        """Advance the competing sale without changing the fill generation."""

        keys = {"guard"} if event == "stop-key-used" else {"sale"}
        gate.Begin("sell", keys)
        gate.Commit("sell", keys)

        if event != "in-flight":
            gate.Finish(halt=event == "halted")

        return Snapshot(1)

    gate = BuyingPowerGate("sandbox/account", Read, attempts=1, clock=Clock().Read)
    gate.Invalidate()
    now = Mock(name="validation_clock", return_value=NOW)
    send = Mock()

    with pytest.raises(RuntimeError, match="account paused or request already submitted"):
        ExecutionBatch(send, now, gate=gate).Execute(ORDER, TERMS, protection=STOP)

    now.assert_called_once_with()
    send.assert_not_called()
    assert gate.Current, "The competing sale should leave the positions snapshot valid"
    assert gate.Halted == (event != "stop-key-used"), "The failed purchase changed the competing sale's lock or halt"


def test_FillAfterRefreshBlocksClaimWithoutConsumingKeys():
    """A fill between a successful refresh and the account claim requires a new snapshot."""

    class FillAfterRefresh(BuyingPowerGate):
        """Deliver a single fill immediately after the first snapshot becomes current."""

        def Refresh(self) -> bool:
            """Keep the original read result even when a later fill retires it."""

            current = super().Refresh()

            if current and self.Generation == 1:
                self.Invalidate()

            return current

    clock = Clock()
    reader = Mock(side_effect=[Snapshot(1), Snapshot(2)])
    gate = FillAfterRefresh("sandbox/account", reader, attempts=1, clock=clock.Read)
    gate.Invalidate()
    send = Mock(return_value=Receipt("entry", "A", False))
    now = Mock(name="validation_clock", return_value=NOW)
    batch = ExecutionBatch(send, now, gate=gate)

    with pytest.raises(RuntimeError, match="buying power changed"):
        batch.Execute(ORDER, TERMS, protection=STOP)

    now.assert_called_once_with()
    send.assert_not_called()
    assert not gate.Current and not gate.Halted, "A stale snapshot must block the purchase without claiming the account"
    batch.Execute(ORDER, TERMS, protection=STOP)
    assert reader.call_args_list == [call("sandbox/account", 1, 3), call("sandbox/account", 2, 3)], "Stale funds reused"
    send.assert_called_once_with(ORDER)


def test_FillDuringFinalValidationBlocksDispatch():
    """A new account fill can invalidate positions while the wall clock is checked."""

    reader = Mock(side_effect=[Snapshot(1), Snapshot(2)])
    gate = BuyingPowerGate("sandbox/account", reader)
    gate.Invalidate()
    times = []

    def Now():
        """Inject a fill exactly after the first refresh and before the primary write."""

        times.append(NOW)

        if len(times) == 2:
            gate.Invalidate()

        return NOW

    send = Mock(return_value=Receipt("entry", "A", False))
    batch = ExecutionBatch(send, Now, gate=gate)

    with pytest.raises(RuntimeError, match="buying power changed"):
        batch.Execute(ORDER, TERMS)

    send.assert_not_called()
    assert batch.Paused
    batch.Execute(ORDER, TERMS)
    send.assert_called_once_with(ORDER)


def test_ExcessiveRetryAfterNeverRetriesEarly():
    """Reject an oversized decimal HTTP delay without converting it to a float."""

    clock = Clock()
    reader = Mock(side_effect=RateLimited(10 ** 400))
    gate = BuyingPowerGate("sandbox/account", reader, clock=clock.Read, wait=clock.Wait)
    gate.Invalidate()
    assert not gate.Refresh() and not gate.Refresh()
    assert reader.call_count == 1


@pytest.mark.parametrize("change", [
    {"reconciled": False, "revision": 2}, {"revision": None}, {"revision": 1}, {"revision": 3},
], ids=["unreconciled", "replayed", "stale", "future"])
def test_StopAcceptanceRetiresEarlierReservations(change):
    """Neither a replay without a revision nor a different reservation revision can authorize a buy."""

    clock = Clock()
    earlier = Snapshot(1)
    reader = Mock(side_effect=[
        earlier, replace(earlier, **change), replace(earlier, available=Decimal(495), blocked=Decimal(35), revision=2),
    ])
    gate = BuyingPowerGate("sandbox/account", reader, attempts=1, clock=clock.Read, wait=clock.Wait)

    def Submit(order):
        """Read the pre-acknowledgement balance before the stop changes reservations."""

        if order == ORDER:
            return DETAILED_FILL

        if order == STOP:
            assert gate.Refresh(), "Read-only inspection must remain possible while the stop is pending"

            return Receipt("guard", "A", True, "stop")

        return Receipt("next", "B", False)

    send = Mock(side_effect=Submit)
    result = ExecutionBatch(send, clock.Now, gate=gate).Execute(ORDER, TERMS, protection=STOP)
    assert result.ProtectedLots == 3 and gate.Generation == 1, "An accepted stop is not a new fill"
    next_batch = ExecutionBatch(send, clock.Now, gate=gate)
    order = replace(ORDER, request_id="next", instrument_id="B")
    terms = replace(TERMS, instrument_id="B")

    with pytest.raises(RuntimeError, match="unresolved"):
        next_batch.Execute(order, terms)

    assert send.call_count == 2, "A purchase used the pre-protection balance"
    next_batch.Execute(order, terms)
    assert send.call_count == reader.call_count == 3, "The fresh reservation must enable exactly one new purchase"


def test_InFlightPositionsCannotCrossStopAcknowledgement():
    """Finishing an earlier read after stop acceptance cannot make it current."""

    entered, release = Event(), Event()

    def Read(account, generation, remaining):
        """Hold an otherwise valid snapshot across the stop acknowledgement."""

        entered.set()
        assert release.wait(2), "The stop did not finish in time"

        return Snapshot(generation)

    gate = BuyingPowerGate("sandbox/account", Read, attempts=1, clock=Clock().Read)
    pending = []

    def Submit(order):
        """Start a positions read while the stop is awaiting its acknowledgement."""

        if order == ORDER:
            return DETAILED_FILL

        pending.append(pool.submit(gate.Refresh))
        assert entered.wait(2), "The concurrent positions read did not start"

        return Receipt("guard", "A", True, "stop")

    with ThreadPoolExecutor(max_workers=1) as pool:
        ExecutionBatch(Submit, Clock().Now, gate=gate).Execute(ORDER, TERMS, protection=STOP)
        release.set()
        assert not pending[0].result(timeout=2), "A late response hid the change in reservations"

    assert not gate.Current, "The old snapshot authorized a new purchase"


def test_ClockCanDeliverFillAtReadCompletion():
    """The injected clock must run outside the gate lock so fill notifications can finish."""

    ready = Event()

    def Read(account, generation, remaining):
        """Schedule one additional fill before the next deadline check."""

        ready.set()

        return Snapshot(generation)

    def Now():
        """An event-driven clock flushes a fill notification before advancing."""

        if ready.is_set():
            ready.clear()
            worker.submit(gate.Invalidate).result(timeout=2)

        return 0.0

    gate = BuyingPowerGate("sandbox/account", Read, clock=Now, attempts=1)
    gate.Invalidate()

    with ThreadPoolExecutor(max_workers=1) as worker:
        assert not gate.Refresh(), "A read must lose authority when a fill reaches the account"

    assert gate.Generation == 2 and not gate.Current, "A fill could not invalidate a pending read"


@pytest.mark.parametrize("clock_read", [NOW.replace(tzinfo=None), TimeoutError("clock unavailable")])
def test_UnknownTimeRetiresOnlyExpiringEvidence(clock_read):
    """Keep legacy checks clock-free but fail closed when a deadline cannot be verified."""

    dated = replace(Snapshot(2), valid_until=LATER)
    read = Mock(side_effect=[Snapshot(1), dated, dated])
    gate = BuyingPowerGate("sandbox/account", read)
    now = Mock(side_effect=[clock_read, NOW])
    batch = ExecutionBatch(Mock(), now, gate=gate)
    gate.Invalidate()
    assert gate.Refresh() and not batch.Paused, "A legacy observation required an extra clock read"
    now.assert_not_called()
    gate.Invalidate()
    assert gate.Refresh() and batch.Paused, "Unverifiable evidence showed the account as ready"
    assert not gate.Current and not gate.Halted, "An uncertain time must permit a later recheck"
    assert gate.Refresh() and not batch.Paused, "A later observation could not restore readiness"


def test_StatusRechecksTheRevisionAfterReadingTheClock():
    """A concurrent fill during the expiry check must suspend the entire account."""

    row = replace(Snapshot(1), valid_until=LATER)
    gate = BuyingPowerGate("sandbox/account", Mock(return_value=row))
    gate.Invalidate()
    assert gate.Refresh(), "The initial observation was not reconciled"

    def Now():
        """Flush one notification while reading the observation clock."""

        worker.submit(gate.Invalidate).result(timeout=2)

        return NOW

    with ThreadPoolExecutor(max_workers=1) as worker:
        assert ExecutionBatch(Mock(), Now, gate=gate).Paused, "A fill was lost during the expiry check"

    assert gate.Generation == 2 and not gate.Current, "The new revision reused prior observation coverage"


def test_ReaderOwnedPositionsCannotChangeFundingAfterReconciliation():
    """Detach external evidence before a later caller mutation can authorize a purchase."""

    row = Positions(
        "sandbox/account", 0, Decimal(0), Decimal(0), reconciled=True, revision=0,
        currency="RUB", valid_until=LATER, verified_ids=frozenset(),
    )
    gate = BuyingPowerGate(
        "sandbox/account", lambda account, generation, remaining: row,
        require_funding=True, attempts=1,
    )
    calls = 0

    def Now() -> datetime:
        """Change the reader-owned instance after refresh but before commit."""

        nonlocal calls
        calls += 1

        if calls == 2:
            object.__setattr__(row, "available", Decimal(100))

        return NOW

    send = Mock(return_value=Receipt("entry", "A", False))
    funding = OrderFunding(ORDER, "sandbox/account", 0, "RUB", Decimal(1), LATER)

    with pytest.raises(RuntimeError, match="funding"):
        ExecutionBatch(send, Now, gate=gate).Execute(ORDER, TERMS, funding=funding)

    assert row.available == 100, "The mutation probe did not run"
    send.assert_not_called()


def test_PositionsRejectCallerControlledScalarSubclasses():
    """Do not let forged equality, numeric or time types cross the funding boundary."""

    class ForgedStr(str):
        """Pretend every account and currency is equal."""

        def __eq__(self, other: object) -> bool:
            return True

        __hash__ = str.__hash__

    class ForgedDecimal(Decimal):
        """Retain a caller-controlled numeric subtype."""

    class ForgedDateTime(datetime):
        """Retain a caller-controlled timestamp subtype."""

    class MutableZone(tzinfo):
        """Expose an offset callback outside the trusted clock boundary."""

        def utcoffset(self, value: datetime | None) -> timedelta:
            return timedelta(0)

        def dst(self, value: datetime | None) -> timedelta:
            return timedelta(0)

        def tzname(self, value: datetime | None) -> str:
            return "mutable"

    rows = (
        Positions(
            ForgedStr("foreign"), 0, Decimal(500), Decimal(0), reconciled=True,
            revision=0, currency=ForgedStr("USD"), valid_until=LATER,
            verified_ids=frozenset(),
        ),
        Positions(
            "sandbox/account", 0, ForgedDecimal(500), Decimal(0), reconciled=True,
            revision=0, currency="RUB", valid_until=LATER, verified_ids=frozenset(),
        ),
        Positions(
            "sandbox/account", 0, Decimal(500), Decimal(0), reconciled=True,
            revision=0, currency="RUB",
            valid_until=ForgedDateTime(2026, 1, 5, 13, tzinfo=UTC),
            verified_ids=frozenset(),
        ),
        Positions(
            "sandbox/account", 0, Decimal(500), Decimal(0), reconciled=True,
            revision=0, currency="RUB",
            valid_until=datetime(2026, 1, 5, 13, tzinfo=MutableZone()),
            verified_ids=frozenset(),
        ),
    )

    for row in rows:
        gate = BuyingPowerGate(
            "sandbox/account", lambda account, generation, remaining, row=row: row,
            require_funding=True, attempts=1,
        )
        assert not gate.Refresh() and not gate.Current


def test_PositionsRejectForgedNestedExecutionIdentity():
    """Require exact immutable strings for every independently settled execution."""

    class ForgedStr(str):
        """Impersonate the expected execution through custom equality."""

        def __eq__(self, other: object) -> bool:
            return True

        __hash__ = str.__hash__

    row = Positions(
        "sandbox/account", 1, Decimal(500), Decimal(0), reconciled=True,
        revision=1, currency="RUB", valid_until=LATER,
        verified_ids=frozenset({ForgedStr("foreign-fill")}),
    )
    gate = BuyingPowerGate(
        "sandbox/account", lambda account, generation, remaining: row,
        require_funding=True, attempts=1,
    )
    gate.Invalidate(account="sandbox/account", executions=(("fill-A", 1),))
    assert not gate.Refresh() and not gate.Current


def test_FailedReaderDoesNotConsumeAnUnsentOrder():
    """A reader exception keeps funds stale but must allow recovery before the first write."""

    reader = Mock(side_effect=[TypeError("invalid positions shape"), Snapshot(1)])
    gate = BuyingPowerGate("sandbox/account", reader)
    gate.Invalidate()
    send = Mock(return_value=Receipt("entry", "A", False))
    batch = ExecutionBatch(send, Clock().Now, gate=gate)

    with pytest.raises(TypeError, match="invalid positions shape"):
        batch.Execute(ORDER, TERMS)

    send.assert_not_called()
    assert batch.Paused and not gate.Current, "The failed read incorrectly authorized buying power"
    assert gate.Refresh(), "A second valid read should reconcile the account"
    batch.Execute(ORDER, TERMS)
    send.assert_called_once_with(ORDER)


def test_InterruptedProtectionPropagatesAndHaltsTheAccount():
    """An interruption during dispatch must remain visible and forbid automatic continuation."""

    gate = BuyingPowerGate("sandbox/account", Mock(return_value=Snapshot(1)))
    send = Mock(side_effect=[DETAILED_FILL, KeyboardInterrupt()])
    batch = ExecutionBatch(send, Clock().Now, gate=gate)

    with pytest.raises(KeyboardInterrupt):
        batch.Execute(ORDER, TERMS, protection=STOP)

    assert gate.Refresh() and gate.Halted and batch.Paused, "Interrupted dispatch was reset by a fresh balance"
    assert send.call_args_list == [call(ORDER), call(STOP)], "Interrupted protection caused another write"
