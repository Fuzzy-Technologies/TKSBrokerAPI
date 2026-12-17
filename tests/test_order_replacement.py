"""Verify native and fallback replacement without a broker connection."""

from dataclasses import replace
from unittest.mock import Mock, call

import pytest

from tksbrokerapi.order_replacement import (
    CancellationOutcome,
    CancellationReceipt,
    NativeQuantitySemantics,
    NativeReplacementEvidence,
    OrderState,
    OrderStateStatus,
    ReplacementOutcome,
    ReplacementReceipt,
    ReplacementService,
    ReplacementSupport,
    ReplaceRequest,
)

REQUEST = ReplaceRequest("order-old", "request-old", "request-new", 5)
CANCELLED = CancellationReceipt("order-old", CancellationOutcome.ACKNOWLEDGED)
TERMINAL = OrderState("order-old", "request-old", OrderStateStatus.CANCELLED, 3)
ACCEPTED = ReplacementReceipt("request-new", True, "order-new")


def Native(
    *, filled_lots: int = 0, semantics: NativeQuantitySemantics = NativeQuantitySemantics.DESIRED_TOTAL,
    receipt: ReplacementReceipt | None = ACCEPTED, attempted: bool = True,
) -> NativeReplacementEvidence:
    """Build exact atomic provider evidence for the portable target."""

    remaining = max(0, REQUEST.target_lots - filled_lots)
    wire_lots = REQUEST.target_lots if semantics is NativeQuantitySemantics.DESIRED_TOTAL else remaining

    return NativeReplacementEvidence(REQUEST, semantics, filled_lots, wire_lots if attempted else 0, attempted, receipt)


def test_NativeReplacementPreservesBothIdempotencyKeys() -> None:
    """Use one atomic call and retain the superseded and replacement identities."""

    evidence = Native()
    native = Mock(return_value=evidence)
    service = ReplacementService(ReplacementSupport.NATIVE, native=native)
    result = service.Replace(REQUEST)

    assert service.Support is ReplacementSupport.NATIVE
    assert result.outcome is ReplacementOutcome.ACCEPTED and result.replacement is ACCEPTED
    assert result.native_evidence is evidence
    assert (result.request.original_request_id, result.request.replacement_request_id) == (
        "request-old", "request-new",
    )
    assert result.replacement_lots == 5 and result.RemainingLots == 5
    native.assert_called_once_with(REQUEST)


@pytest.mark.parametrize("reply", [
    OSError("lost reply"),
    None,
    object(),
])
def test_AmbiguousNativeReplacementIsNeverRetried(reply: object) -> None:
    """Expose a lost or mismatched native result without a second mutation."""

    native = Mock(side_effect=reply if isinstance(reply, Exception) else None, return_value=reply)
    result = ReplacementService(ReplacementSupport.NATIVE, native=native).Replace(REQUEST)

    assert result.outcome is ReplacementOutcome.UNRESOLVED and result.replacement is None
    native.assert_called_once_with(REQUEST)


@pytest.mark.parametrize("semantics", list(NativeQuantitySemantics))
def test_NativePartialReplacementRetainsAtomicFillsAndWireMeaning(semantics) -> None:
    """Expose the effective remainder without guessing what provider quantity means."""

    evidence = Native(filled_lots=3, semantics=semantics)
    result = ReplacementService(ReplacementSupport.NATIVE, native=Mock(return_value=evidence)).Replace(REQUEST)

    assert result.outcome is ReplacementOutcome.PARTIAL
    assert (result.filled_lots, result.replacement_lots, result.RemainingLots) == (3, 2, 2)
    assert evidence.wire_lots == (5 if semantics is NativeQuantitySemantics.DESIRED_TOTAL else 2)


def test_NativeRejectionRetainsAtomicFillsAndBothRequestKeys() -> None:
    """Keep a confirmed rejection and the provider's accounted fills after one attempt."""

    rejected = ReplacementReceipt("request-new", False)
    evidence = Native(filled_lots=3, semantics=NativeQuantitySemantics.WORKING_REMAINDER, receipt=rejected)
    native = Mock(return_value=evidence)
    result = ReplacementService(ReplacementSupport.NATIVE, native=native).Replace(REQUEST)

    native.assert_called_once_with(REQUEST)
    assert result.outcome is ReplacementOutcome.REJECTED, "The matching native reply explicitly rejected the order"
    assert result.request == REQUEST, "Reconciliation requires both original and replacement request keys"
    assert result.replacement is rejected and result.native_evidence is evidence, "Preserve the exact native reply"
    assert (result.filled_lots, result.replacement_lots, result.RemainingLots) == (3, 2, 2), (
        "Three atomically accounted fills leave two target lots after rejection"
    )


def test_NativeLostAcknowledgementPreservesOnlyAtomicFillEvidence() -> None:
    """Keep accounted fills unresolved without inventing a trusted mutation reply."""

    evidence = Native(filled_lots=3, semantics=NativeQuantitySemantics.WORKING_REMAINDER, receipt=None)
    native = Mock(return_value=evidence)
    result = ReplacementService(ReplacementSupport.NATIVE, native=native).Replace(REQUEST)

    assert result.outcome is ReplacementOutcome.UNRESOLVED and result.replacement is None
    assert (result.filled_lots, result.replacement_lots) == (3, 2)
    native.assert_called_once_with(REQUEST)


@pytest.mark.parametrize("filled_lots", [5, 6])
def test_NativeSkippedMutationWithoutTerminalStateIsUnresolved(filled_lots) -> None:
    """Accounted fills do not prove that the still-live original cannot fill again."""

    evidence = Native(filled_lots=filled_lots, attempted=False, receipt=None)
    result = ReplacementService(ReplacementSupport.NATIVE, native=Mock(return_value=evidence)).Replace(REQUEST)

    assert result.outcome is ReplacementOutcome.UNRESOLVED
    assert result.filled_lots == filled_lots and result.replacement_lots == 0

    for forged in (ReplacementOutcome.COMPLETED, ReplacementOutcome.OVERFILLED):
        with pytest.raises(ValueError, match="terminal original-order evidence"):
            replace(result, outcome=forged)


@pytest.mark.parametrize("change", [
    {"semantics": "desired_total"},
    {"accounted_filled_lots": True},
    {"wire_lots": True},
    {"mutation_attempted": 1},
    {"accounted_filled_lots": 3, "wire_lots": 2},
    {"semantics": NativeQuantitySemantics.WORKING_REMAINDER, "accounted_filled_lots": 3, "wire_lots": 5},
    {"mutation_attempted": False, "wire_lots": 0},
])
def test_NativeEvidenceRejectsGuessedOrContradictoryQuantities(change) -> None:
    """Require exact atomic fill accounting before trusting a native quantity."""

    with pytest.raises((TypeError, ValueError)):
        replace(Native(), **change)


def test_ConfirmedZeroFillRepostsFullTargetOnce() -> None:
    """Use the full target after terminal cancellation confirms zero original fills."""

    terminal = replace(TERMINAL, filled_lots=0)
    adapter = Mock()
    adapter.cancel.return_value = CANCELLED
    adapter.reconcile.return_value = terminal
    adapter.submit.return_value = ACCEPTED
    result = ReplacementService(
        ReplacementSupport.CANCEL_REPOST, cancel=adapter.cancel, reconcile=adapter.reconcile, submit=adapter.submit,
    ).Replace(REQUEST)

    assert adapter.mock_calls == [
        call.cancel("order-old"), call.reconcile("order-old"), call.submit(REQUEST, 5),
    ], "The full target must be reposted once after reconciling the original order"
    assert result.outcome is ReplacementOutcome.ACCEPTED, "The matching repost acknowledgement confirms acceptance"
    assert result.request == REQUEST, "The repost result must retain both request keys and the target"
    assert result.cancellation is CANCELLED and result.original_state is terminal, "Preserve the terminal evidence"
    assert result.replacement is ACCEPTED, "Keep the accepted replacement acknowledgement and its new order ID"
    assert (result.filled_lots, result.replacement_lots, result.RemainingLots) == (0, 5, 5), (
        "An accepted repost confirms zero fills and leaves all five target lots outstanding"
    )


def test_LateFillReducesFallbackReplacementQuantity() -> None:
    """Reconcile a third late fill and submit only two of the five target lots."""

    calls = Mock()
    cancel = Mock(return_value=CANCELLED)
    reconcile = Mock(return_value=TERMINAL)
    submit = Mock(return_value=ACCEPTED)
    calls.attach_mock(cancel, "cancel")
    calls.attach_mock(reconcile, "reconcile")
    calls.attach_mock(submit, "submit")
    service = ReplacementService(
        ReplacementSupport.CANCEL_REPOST, cancel=cancel, reconcile=reconcile, submit=submit,
    )
    result = service.Replace(REQUEST)

    assert result.outcome is ReplacementOutcome.PARTIAL
    assert (result.filled_lots, result.replacement_lots, result.RemainingLots) == (3, 2, 2)
    assert result.cancellation is CANCELLED and result.original_state is TERMINAL
    assert calls.mock_calls == [
        call.cancel("order-old"), call.reconcile("order-old"), call.submit(REQUEST, 2),
    ]


@pytest.mark.parametrize(("status", "filled_lots"), [
    (OrderStateStatus.WORKING, 0),
    (OrderStateStatus.PARTIAL, 3),
    (OrderStateStatus.UNKNOWN, 3),
])
@pytest.mark.parametrize("cancellation", [
    CANCELLED,
    CancellationReceipt("order-old", CancellationOutcome.UNKNOWN),
    CancellationReceipt("order-old", CancellationOutcome.REJECTED),
])
def test_NonterminalOriginalOrderBlocksSecondLiveOrder(status, filled_lots, cancellation) -> None:
    """Never repost while cancellation or the original order can still change."""

    submit = Mock(side_effect=AssertionError("second live order was submitted"))
    state = replace(TERMINAL, status=status, filled_lots=filled_lots)
    result = ReplacementService(
        ReplacementSupport.CANCEL_REPOST,
        cancel=Mock(return_value=cancellation), reconcile=Mock(return_value=state), submit=submit,
    ).Replace(REQUEST)

    assert result.outcome is ReplacementOutcome.UNRESOLVED
    assert result.filled_lots == filled_lots and result.replacement_lots == 0
    submit.assert_not_called()


@pytest.mark.parametrize("state", [
    None,
    replace(TERMINAL, order_id="foreign"),
    replace(TERMINAL, request_id="foreign"),
])
def test_MissingOrForeignReconciliationBlocksRepost(state) -> None:
    """Do not infer a terminal state from a successful cancellation response."""

    submit = Mock()
    result = ReplacementService(
        ReplacementSupport.CANCEL_REPOST,
        cancel=Mock(return_value=CANCELLED), reconcile=Mock(return_value=state), submit=submit,
    ).Replace(REQUEST)

    assert result.outcome is ReplacementOutcome.UNRESOLVED
    submit.assert_not_called()


@pytest.mark.parametrize("cancellation", [None, object()])
def test_MissingCancellationEvidenceBlocksRepostEvenWithTerminalState(cancellation) -> None:
    """Keep exact confirmed fills even when cancellation evidence is unusable."""

    submit = Mock()
    result = ReplacementService(
        ReplacementSupport.CANCEL_REPOST,
        cancel=Mock(return_value=cancellation), reconcile=Mock(return_value=TERMINAL), submit=submit,
    ).Replace(REQUEST)

    assert result.outcome is ReplacementOutcome.UNRESOLVED
    assert result.original_state is TERMINAL and result.filled_lots == 3
    submit.assert_not_called()


def test_FullyFilledOriginalCompletesWithoutReplacement() -> None:
    """A fill observed during cancellation can satisfy the target entirely."""

    submit = Mock()
    state = replace(TERMINAL, status=OrderStateStatus.FILLED, filled_lots=5)
    result = ReplacementService(
        ReplacementSupport.CANCEL_REPOST,
        cancel=Mock(return_value=CANCELLED), reconcile=Mock(return_value=state), submit=submit,
    ).Replace(REQUEST)

    assert result.outcome is ReplacementOutcome.COMPLETED
    assert result.filled_lots == 5 and result.replacement_lots == result.RemainingLots == 0
    submit.assert_not_called()


def test_OverfillIsObservableAndNeverCreatesAnOppositeCorrection() -> None:
    """Report excess fills without automatically submitting another mutation."""

    submit = Mock()
    state = replace(TERMINAL, status=OrderStateStatus.FILLED, filled_lots=6)
    result = ReplacementService(
        ReplacementSupport.CANCEL_REPOST,
        cancel=Mock(return_value=CANCELLED), reconcile=Mock(return_value=state), submit=submit,
    ).Replace(REQUEST)

    assert result.outcome is ReplacementOutcome.OVERFILLED
    assert result.filled_lots == 6 and result.RemainingLots == 0
    submit.assert_not_called()


def test_ExplicitFallbackRejectionRetainsTheReconciledFill() -> None:
    """Distinguish a known provider rejection from a lost replacement reply."""

    rejected = ReplacementReceipt("request-new", False)
    submit = Mock(return_value=rejected)
    result = ReplacementService(
        ReplacementSupport.CANCEL_REPOST,
        cancel=Mock(return_value=CANCELLED), reconcile=Mock(return_value=TERMINAL), submit=submit,
    ).Replace(REQUEST)

    assert result.outcome is ReplacementOutcome.REJECTED
    assert result.replacement is rejected and result.filled_lots == 3 and result.replacement_lots == 2
    submit.assert_called_once_with(REQUEST, 2)


@pytest.mark.parametrize("reply", [
    OSError("lost reply"),
    None,
    ReplacementReceipt("foreign", True, "order-new"),
])
def test_AmbiguousFallbackSubmissionPreservesReconciledPartialResult(reply: object) -> None:
    """Retain confirmed fills and intended remainder when the repost is uncertain."""

    submit = Mock(side_effect=reply if isinstance(reply, Exception) else None, return_value=reply)
    result = ReplacementService(
        ReplacementSupport.CANCEL_REPOST,
        cancel=Mock(return_value=CANCELLED), reconcile=Mock(return_value=TERMINAL), submit=submit,
    ).Replace(REQUEST)

    assert result.outcome is ReplacementOutcome.UNRESOLVED
    assert (result.filled_lots, result.replacement_lots) == (3, 2)
    submit.assert_called_once_with(REQUEST, 2)


class AdapterFailure(Exception):
    """Represent a provider-specific adapter exception outside the built-in set."""


@pytest.mark.parametrize("stage", ["cancel", "reconcile", "submit"])
def test_CustomAdapterFailureIsUnresolvedAndNeverRetried(stage: str) -> None:
    """Convert ordinary custom failures to evidence without repeating a mutation."""

    calls = Mock()
    cancel = Mock(return_value=CANCELLED)
    reconcile = Mock(return_value=TERMINAL)
    submit = Mock(return_value=ACCEPTED)
    {"cancel": cancel, "reconcile": reconcile, "submit": submit}[stage].side_effect = AdapterFailure(stage)
    calls.attach_mock(cancel, "cancel")
    calls.attach_mock(reconcile, "reconcile")
    calls.attach_mock(submit, "submit")
    result = ReplacementService(
        ReplacementSupport.CANCEL_REPOST, cancel=cancel, reconcile=reconcile, submit=submit,
    ).Replace(REQUEST)

    expected = [call.cancel("order-old"), call.reconcile("order-old")]

    if stage == "submit":
        expected.append(call.submit(REQUEST, 2))

    assert calls.mock_calls == expected, f"Failure at {stage} must be reached once without replay"
    assert result.outcome is ReplacementOutcome.UNRESOLVED
    assert result.cancellation == (None if stage == "cancel" else CANCELLED)
    assert result.original_state == (None if stage == "reconcile" else TERMINAL)


@pytest.mark.parametrize("change", [
    {"original_order_id": ""}, {"original_request_id": ""}, {"replacement_request_id": ""},
    {"replacement_request_id": "request-old"}, {"target_lots": 0}, {"target_lots": True},
    {"target_lots": 2**63},
])
def test_InvalidRequestNeverReachesAdapter(change) -> None:
    """Reject invalid identity and quantities before any replacement callback."""

    native = Mock()

    with pytest.raises(ValueError):
        request = replace(REQUEST, **change)
        ReplacementService(ReplacementSupport.NATIVE, native=native).Replace(request)

    native.assert_not_called()


def test_AdapterMustDeclareExactlyOneReplacementStrategy() -> None:
    """Reject an implicit fallback or a mixed native/fallback configuration."""

    callback = Mock()

    with pytest.raises(ValueError):
        ReplacementService(ReplacementSupport.NATIVE, native=callback, cancel=callback)

    with pytest.raises(ValueError):
        ReplacementService(ReplacementSupport.CANCEL_REPOST, cancel=callback, reconcile=callback)


def test_RejectedOriginalStateCannotClaimAConfirmedFill() -> None:
    """Keep contradictory terminal evidence from authorizing a replacement."""

    with pytest.raises(ValueError, match="rejected"):
        replace(TERMINAL, status=OrderStateStatus.REJECTED, filled_lots=1)


@pytest.mark.parametrize(("status", "filled_lots"), [
    (OrderStateStatus.FILLED, 0),
    (OrderStateStatus.PARTIAL, 0),
    (OrderStateStatus.WORKING, 1),
])
def test_InconsistentActiveAndFillStatesCannotAuthorizeRepost(status, filled_lots) -> None:
    """Reject contradictory state at reconciliation and never reach submit."""

    submit = Mock()

    def Reconcile(order_id: str) -> OrderState:
        assert order_id == "order-old"

        return OrderState("order-old", "request-old", status, filled_lots)

    result = ReplacementService(
        ReplacementSupport.CANCEL_REPOST,
        cancel=Mock(return_value=CANCELLED), reconcile=Reconcile, submit=submit,
    ).Replace(REQUEST)

    assert result.outcome is ReplacementOutcome.UNRESOLVED
    submit.assert_not_called()


@pytest.mark.parametrize(("change", "error"), [
    ({"request": object()}, TypeError),
    ({"support": "native"}, TypeError),
    ({"outcome": "accepted"}, TypeError),
    ({"filled_lots": -1}, ValueError),
    ({"filled_lots": True}, ValueError),
    ({"replacement_lots": 6}, ValueError),
    ({"cancellation": object()}, TypeError),
    ({"original_state": object()}, TypeError),
    ({"replacement": object()}, TypeError),
    ({"filled_lots": 2}, ValueError),
    ({"replacement_lots": 1}, ValueError),
    ({"cancellation": None}, ValueError),
    ({"original_state": None}, ValueError),
    ({"outcome": ReplacementOutcome.COMPLETED}, ValueError),
    ({"outcome": ReplacementOutcome.OVERFILLED}, ValueError),
    ({"outcome": ReplacementOutcome.UNRESOLVED}, ValueError),
])
def test_PublicResultRejectsContradictoryEvidence(change, error) -> None:
    """Prevent callers from constructing trusted results with inconsistent fields."""

    valid = ReplacementService(
        ReplacementSupport.CANCEL_REPOST,
        cancel=Mock(return_value=CANCELLED), reconcile=Mock(return_value=TERMINAL),
        submit=Mock(return_value=ACCEPTED),
    ).Replace(REQUEST)

    with pytest.raises(error):
        replace(valid, **change)


def test_PublicResultRejectsUnreachableFallbackUnresolvedStates() -> None:
    """Require exact terminal evidence for an attempted unresolved repost."""

    partial = ReplacementService(
        ReplacementSupport.CANCEL_REPOST,
        cancel=Mock(return_value=CANCELLED), reconcile=Mock(return_value=TERMINAL),
        submit=Mock(return_value=ACCEPTED),
    ).Replace(REQUEST)

    with pytest.raises(ValueError, match="terminal cancellation"):
        replace(
            partial, outcome=ReplacementOutcome.UNRESOLVED, filled_lots=0,
            replacement_lots=5, cancellation=None, original_state=None, replacement=None,
        )

    with pytest.raises(ValueError, match="remainder"):
        replace(partial, outcome=ReplacementOutcome.UNRESOLVED, replacement_lots=1, replacement=None)

    with pytest.raises(ValueError, match="confirmed fills"):
        replace(
            partial, outcome=ReplacementOutcome.UNRESOLVED, replacement_lots=0,
            cancellation=None, original_state=None, replacement=None,
        )


def test_PublicResultRejectsUnmodeledNativeFills() -> None:
    """Keep native results within the evidence its receipt can represent."""

    native = ReplacementService(ReplacementSupport.NATIVE, native=Mock(return_value=Native())).Replace(REQUEST)

    with pytest.raises(ValueError, match="atomic evidence"):
        replace(native, outcome=ReplacementOutcome.PARTIAL, filled_lots=3, replacement_lots=2)

    with pytest.raises(ValueError, match="atomic evidence"):
        replace(
            native, outcome=ReplacementOutcome.UNRESOLVED, filled_lots=3,
            replacement_lots=1, replacement=None,
        )


@pytest.mark.parametrize("replacement_lots", [0, 1, 4])
def test_PublicNativeUnresolvedRetainsTheCompleteTarget(replacement_lots: int) -> None:
    """Reject partial native quantities that the portable receipt cannot explain."""

    native = ReplacementService(ReplacementSupport.NATIVE, native=Mock(return_value=Native())).Replace(REQUEST)

    with pytest.raises(ValueError, match="atomic evidence|complete requested target"):
        replace(
            native, outcome=ReplacementOutcome.UNRESOLVED,
            replacement_lots=replacement_lots, replacement=None,
        )


@pytest.mark.parametrize("order_id", ["", " ", 123, object()])
def test_RejectedReplacementReceiptRequiresAnAbsentOrderId(order_id) -> None:
    """Reject malformed provider IDs instead of treating them as absent."""

    with pytest.raises(ValueError, match="rejected"):
        ReplacementReceipt("request-new", False, order_id)
