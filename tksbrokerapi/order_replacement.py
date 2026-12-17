"""Provider-neutral order replacement with a fail-closed fallback.

Native replacement is one adapter call.  Providers without that operation use
cancel, reconcile and submit in that order.  A replacement is never submitted
until the original order is observed in a terminal state.  The caller owns all
transport functions and can persist both idempotency keys from every result.
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import cast


class ReplacementSupport(StrEnum):
    """Declare whether an adapter has an atomic native replace operation."""

    NATIVE = "native"
    CANCEL_REPOST = "cancel_repost"


class CancellationOutcome(StrEnum):
    """Describe only the cancellation request, not the later order state."""

    ACKNOWLEDGED = "acknowledged"
    REJECTED = "rejected"
    UNKNOWN = "unknown"


class OrderStateStatus(StrEnum):
    """States needed to decide whether another live order is safe."""

    WORKING = "working"
    PARTIAL = "partial"
    CANCELLED = "cancelled"
    FILLED = "filled"
    REJECTED = "rejected"
    UNKNOWN = "unknown"


class ReplacementOutcome(StrEnum):
    """Observable result without implying that an accepted order has filled."""

    ACCEPTED = "accepted"
    PARTIAL = "partial"
    COMPLETED = "completed"
    REJECTED = "rejected"
    UNRESOLVED = "unresolved"
    OVERFILLED = "overfilled"


class NativeQuantitySemantics(StrEnum):
    """State what one provider-native replacement quantity means atomically."""

    DESIRED_TOTAL = "desired_total"
    WORKING_REMAINDER = "working_remainder"


@dataclass(frozen=True, slots=True)
class ReplaceRequest:
    """Replace one order while retaining its old and new idempotency keys.

    ``target_lots`` is the desired total confirmed quantity across the original
    and replacement orders, not the quantity of the second order alone.
    """

    original_order_id: str
    original_request_id: str
    replacement_request_id: str
    target_lots: int

    def __post_init__(self) -> None:
        """Reject incomplete identity or an unsafe quantity before callbacks."""

        identifiers = (self.original_order_id, self.original_request_id, self.replacement_request_id)

        if not all(isinstance(value, str) and value and value.strip() == value for value in identifiers):
            raise ValueError("replacement requires explicit order and request IDs")

        if self.original_request_id == self.replacement_request_id:
            raise ValueError("replacement requires a new idempotency key")

        if type(self.target_lots) is not int or not 0 < self.target_lots < 2**63:
            raise ValueError("replacement target must be positive signed 64-bit lots")


@dataclass(frozen=True, slots=True)
class CancellationReceipt:
    """A cancellation request observation, which alone never authorizes repost."""

    order_id: str
    outcome: CancellationOutcome

    def __post_init__(self) -> None:
        """Keep malformed adapter data out of the reconciliation decision."""

        if not isinstance(self.order_id, str) or not self.order_id or self.order_id.strip() != self.order_id:
            raise ValueError("cancellation receipt requires an order ID")

        if not isinstance(self.outcome, CancellationOutcome):
            raise TypeError("cancellation outcome must be explicit")


@dataclass(frozen=True, slots=True)
class OrderState:
    """A reconciled original-order observation with confirmed cumulative fills."""

    order_id: str
    request_id: str
    status: OrderStateStatus
    filled_lots: int

    def __post_init__(self) -> None:
        """Reject ambiguous identities and invalid cumulative quantities."""

        if not all(
            isinstance(value, str) and value and value.strip() == value for value in (self.order_id, self.request_id)
        ):
            raise ValueError("order state requires order and request IDs")

        if not isinstance(self.status, OrderStateStatus):
            raise TypeError("order state status must be explicit")

        if type(self.filled_lots) is not int or not 0 <= self.filled_lots < 2**63:
            raise ValueError("filled lots must be a non-negative signed 64-bit integer")

        if self.status is OrderStateStatus.REJECTED and self.filled_lots:
            raise ValueError("a rejected original order cannot contain confirmed fills")

        if self.status in (OrderStateStatus.PARTIAL, OrderStateStatus.FILLED) and not self.filled_lots:
            raise ValueError("partial and filled order states require confirmed fills")

        if self.status is OrderStateStatus.WORKING and self.filled_lots:
            raise ValueError("a working order state cannot contain confirmed fills")

    @property
    def Terminal(self) -> bool:
        """Return true only when the original order cannot fill again."""

        return self.status in (OrderStateStatus.CANCELLED, OrderStateStatus.FILLED, OrderStateStatus.REJECTED)


@dataclass(frozen=True, slots=True)
class ReplacementReceipt:
    """Adapter acknowledgement for a native replacement or fallback repost."""

    request_id: str
    accepted: bool
    order_id: str | None = None

    def __post_init__(self) -> None:
        """Require a provider order ID exactly when the mutation was accepted."""

        if not isinstance(self.request_id, str) or not self.request_id or self.request_id.strip() != self.request_id:
            raise ValueError("replacement receipt requires a request ID")

        if type(self.accepted) is not bool:
            raise TypeError("replacement acceptance must be a boolean")

        valid_order_id = (
            isinstance(self.order_id, str)
            and bool(self.order_id)
            and self.order_id.strip() == self.order_id
        )

        if self.accepted and not valid_order_id:
            raise ValueError("accepted replacement requires exactly one provider order ID")

        if not self.accepted and self.order_id is not None:
            raise ValueError("rejected replacement cannot contain a provider order ID")


@dataclass(frozen=True, slots=True)
class NativeReplacementEvidence:
    """Evidence returned by one provider-native replacement attempt.

    ``accounted_filled_lots`` is the original-order quantity that the provider
    atomically accounted for when applying ``wire_lots``.  A read performed
    before the mutation is not sufficient evidence because another fill can
    arrive between the read and replacement.
    """

    request: ReplaceRequest
    semantics: NativeQuantitySemantics
    accounted_filled_lots: int
    wire_lots: int
    mutation_attempted: bool
    replacement: ReplacementReceipt | None = None

    def __post_init__(self) -> None:
        """Reject guessed fills, ambiguous wire quantities and false replies."""

        if not isinstance(self.request, ReplaceRequest):
            raise TypeError("native replacement evidence requires a ReplaceRequest")

        if not isinstance(self.semantics, NativeQuantitySemantics):
            raise TypeError("native replacement quantity semantics must be explicit")

        if type(self.accounted_filled_lots) is not int or not 0 <= self.accounted_filled_lots < 2**63:
            raise ValueError("accounted native fills must be non-negative signed 64-bit lots")

        if type(self.wire_lots) is not int or not 0 <= self.wire_lots < 2**63:
            raise ValueError("native wire quantity must be non-negative signed 64-bit lots")

        if type(self.mutation_attempted) is not bool:
            raise TypeError("native mutation attempt must be explicit")

        if self.replacement is not None and not isinstance(self.replacement, ReplacementReceipt):
            raise TypeError("native acknowledgement must be a ReplacementReceipt")

        remaining = max(0, self.request.target_lots - self.accounted_filled_lots)
        expected = self.request.target_lots if self.semantics is NativeQuantitySemantics.DESIRED_TOTAL else remaining

        if self.mutation_attempted:
            if not remaining or self.wire_lots != expected:
                raise ValueError("native wire quantity contradicts its atomic fill semantics")
        elif self.wire_lots or self.replacement is not None or remaining:
            raise ValueError("a skipped native mutation requires a satisfied or overfilled target")

        if self.replacement is not None and self.replacement.request_id != self.request.replacement_request_id:
            raise ValueError("native acknowledgement belongs to another request")


@dataclass(frozen=True, slots=True)
class ReplacementResult:
    """Preserve every observation needed to reconcile a partial replace later."""

    request: ReplaceRequest
    support: ReplacementSupport
    outcome: ReplacementOutcome
    filled_lots: int
    replacement_lots: int
    cancellation: CancellationReceipt | None = None
    original_state: OrderState | None = None
    replacement: ReplacementReceipt | None = None
    native_evidence: NativeReplacementEvidence | None = None

    def __post_init__(self) -> None:
        """Reject contradictory result evidence at the public boundary."""

        if not isinstance(self.request, ReplaceRequest):
            raise TypeError("replacement result requires a ReplaceRequest")

        if not isinstance(self.support, ReplacementSupport) or not isinstance(self.outcome, ReplacementOutcome):
            raise TypeError("replacement result requires explicit support and outcome")

        if any(type(value) is not int or not 0 <= value < 2**63 for value in (
            self.filled_lots, self.replacement_lots,
        )):
            raise ValueError("replacement result lots must be non-negative signed 64-bit integers")

        if self.replacement_lots > max(0, self.request.target_lots - self.filled_lots):
            raise ValueError("replacement quantity exceeds the unresolved target")

        if self.cancellation is not None and not isinstance(self.cancellation, CancellationReceipt):
            raise TypeError("replacement cancellation evidence must be a CancellationReceipt")

        if self.original_state is not None and not isinstance(self.original_state, OrderState):
            raise TypeError("replacement order evidence must be an OrderState")

        if self.replacement is not None and not isinstance(self.replacement, ReplacementReceipt):
            raise TypeError("replacement acknowledgement must be a ReplacementReceipt")

        if self.native_evidence is not None and not isinstance(self.native_evidence, NativeReplacementEvidence):
            raise TypeError("native evidence must be NativeReplacementEvidence")

        if self.cancellation is not None and self.cancellation.order_id != self.request.original_order_id:
            raise ValueError("cancellation evidence belongs to another order")

        if self.original_state is not None and (
            self.original_state.order_id != self.request.original_order_id
            or self.original_state.request_id != self.request.original_request_id
            or self.original_state.filled_lots != self.filled_lots
        ):
            raise ValueError("reconciled evidence does not match the replacement result")

        if (
            self.support is ReplacementSupport.CANCEL_REPOST
            and self.filled_lots
            and self.original_state is None
        ):
            raise ValueError("confirmed fills require exact reconciled original-order evidence")

        if self.replacement is not None and self.replacement.request_id != self.request.replacement_request_id:
            raise ValueError("replacement acknowledgement belongs to another request")

        if self.support is ReplacementSupport.NATIVE and (
            self.cancellation is not None or self.original_state is not None
        ):
            raise ValueError("native replacement cannot contain fallback evidence")

        if (
            self.support is ReplacementSupport.NATIVE
            and self.native_evidence is None
            and not (
                self.outcome is ReplacementOutcome.UNRESOLVED
                and not self.filled_lots
                and self.replacement_lots == self.request.target_lots
                and self.replacement is None
            )
        ):
            raise ValueError("resolved native replacement requires atomic quantity evidence")

        if self.support is ReplacementSupport.NATIVE and self.native_evidence is not None and (
            self.native_evidence.request != self.request
            or self.native_evidence.accounted_filled_lots != self.filled_lots
            or self.native_evidence.replacement != self.replacement
        ):
            raise ValueError("native replacement result contradicts its atomic evidence")

        if self.support is ReplacementSupport.NATIVE and self.replacement_lots != self.RemainingLots:
            raise ValueError("native replacement must retain the complete requested target")

        if self.support is ReplacementSupport.NATIVE and self.outcome in (
            ReplacementOutcome.COMPLETED, ReplacementOutcome.OVERFILLED,
        ):
            raise ValueError("native terminal outcome requires terminal original-order evidence")

        if self.support is ReplacementSupport.CANCEL_REPOST and self.native_evidence is not None:
            raise ValueError("fallback replacement cannot contain native evidence")

        if self.support is ReplacementSupport.CANCEL_REPOST and self.outcome is not ReplacementOutcome.UNRESOLVED and (
            self.cancellation is None or self.original_state is None or not self.original_state.Terminal
        ):
            raise ValueError("resolved fallback replacement requires terminal cancellation evidence")

        if (
            self.support is ReplacementSupport.CANCEL_REPOST
            and self.outcome is ReplacementOutcome.UNRESOLVED
            and self.replacement_lots
            and (
                self.cancellation is None
                or self.original_state is None
                or not self.original_state.Terminal
                or self.replacement_lots != self.RemainingLots
            )
        ):
            raise ValueError("submitted fallback remainder requires exact terminal cancellation evidence")

        if self.outcome is ReplacementOutcome.COMPLETED and (
            self.filled_lots != self.request.target_lots
            or self.replacement_lots
            or self.replacement is not None
        ):
            raise ValueError("completed replacement must be satisfied by confirmed original fills")

        if self.outcome is ReplacementOutcome.OVERFILLED and (
            self.filled_lots <= self.request.target_lots
            or self.replacement_lots
            or self.replacement is not None
        ):
            raise ValueError("overfilled replacement requires excess confirmed fills and no new order")

        acknowledged = self.outcome in (
            ReplacementOutcome.ACCEPTED, ReplacementOutcome.PARTIAL, ReplacementOutcome.REJECTED,
        )

        if acknowledged and (
            self.replacement is None
            or not self.replacement_lots
            or self.replacement_lots != self.RemainingLots
            or self.replacement.accepted != (self.outcome is not ReplacementOutcome.REJECTED)
        ):
            raise ValueError("replacement outcome contradicts its acknowledgement")

        if self.outcome in (ReplacementOutcome.COMPLETED, ReplacementOutcome.OVERFILLED) and (
            self.support is ReplacementSupport.CANCEL_REPOST
            and (self.original_state is None or not self.original_state.Terminal)
        ):
            raise ValueError("terminal replacement outcome requires terminal original-order evidence")

        if self.outcome is ReplacementOutcome.ACCEPTED and self.filled_lots:
            raise ValueError("confirmed original fills require a partial replacement outcome")

        if self.outcome is ReplacementOutcome.PARTIAL and not self.filled_lots:
            raise ValueError("partial replacement requires confirmed original fills")

        if self.outcome is ReplacementOutcome.UNRESOLVED and self.replacement is not None:
            raise ValueError("unresolved replacement cannot contain a trusted acknowledgement")

    @property
    def RemainingLots(self) -> int:
        """Return unfilled target lots without hiding an overfill."""

        return max(0, self.request.target_lots - self.filled_lots)


class ReplacementService:
    """Execute a declared native or cancel/repost replacement exactly once."""

    def __init__(
        self,
        support: ReplacementSupport,
        *,
        native: Callable[[ReplaceRequest], NativeReplacementEvidence] | None = None,
        cancel: Callable[[str], CancellationReceipt] | None = None,
        reconcile: Callable[[str], OrderState] | None = None,
        submit: Callable[[ReplaceRequest, int], ReplacementReceipt] | None = None,
    ) -> None:
        """Bind only the callbacks required by the adapter's declared support."""

        if not isinstance(support, ReplacementSupport):
            raise TypeError("replacement support must be explicit")

        if support is ReplacementSupport.NATIVE:
            if not callable(native) or any(callback is not None for callback in (cancel, reconcile, submit)):
                raise ValueError("native replacement requires only a native callback")

        elif native is not None or not all(callable(callback) for callback in (cancel, reconcile, submit)):
            raise ValueError("fallback replacement requires cancel, reconcile and submit callbacks")

        self._support = support
        self._native = native
        self._cancel = cancel
        self._reconcile = reconcile
        self._submit = submit

    @property
    def Support(self) -> ReplacementSupport:
        """Expose native replacement support without transport access."""

        return self._support

    def Replace(self, request: ReplaceRequest) -> ReplacementResult:
        """Replace once, withholding a fallback repost until terminal evidence."""

        if not isinstance(request, ReplaceRequest):
            raise TypeError("replacement requires a ReplaceRequest")

        return self._Native(request) if self._support is ReplacementSupport.NATIVE else self._Fallback(request)

    def _Native(self, request: ReplaceRequest) -> ReplacementResult:
        """Invoke the provider's atomic operation once and retain both keys."""

        native = cast(Callable[[ReplaceRequest], NativeReplacementEvidence], self._native)

        try:
            evidence = native(request)

        except Exception:  # noqa: BLE001 - every ordinary adapter failure is an unresolved mutation.
            evidence = None

        if not isinstance(evidence, NativeReplacementEvidence) or evidence.request != request:
            return ReplacementResult(
                request, self._support, ReplacementOutcome.UNRESOLVED, 0, request.target_lots,
            )

        filled = evidence.accounted_filled_lots
        remaining = max(0, request.target_lots - filled)
        receipt = evidence.replacement

        if not evidence.mutation_attempted:
            # Accounted fills alone do not prove that the original order is
            # terminal.  It may still be working and fill beyond the target.
            outcome = ReplacementOutcome.UNRESOLVED
        elif not isinstance(receipt, ReplacementReceipt) or not self._ValidReceipt(receipt, request):
            outcome = ReplacementOutcome.UNRESOLVED
        elif not receipt.accepted:
            outcome = ReplacementOutcome.REJECTED
        elif filled:
            outcome = ReplacementOutcome.PARTIAL
        else:
            outcome = ReplacementOutcome.ACCEPTED

        return ReplacementResult(
            request, self._support, outcome, filled, remaining,
            replacement=receipt if outcome is not ReplacementOutcome.UNRESOLVED else None,
            native_evidence=evidence,
        )

    def _Fallback(self, request: ReplaceRequest) -> ReplacementResult:
        """Cancel, reconcile cumulative fills and submit only a safe remainder."""

        cancel = cast(Callable[[str], CancellationReceipt], self._cancel)
        reconcile = cast(Callable[[str], OrderState], self._reconcile)
        submit = cast(Callable[[ReplaceRequest, int], ReplacementReceipt], self._submit)

        try:
            cancellation = cancel(request.original_order_id)

        except Exception:  # noqa: BLE001 - cancellation adapters can expose provider-specific failures.
            cancellation = None

        try:
            state = reconcile(request.original_order_id)

        except Exception:  # noqa: BLE001 - state adapters can expose provider-specific failures.
            state = None

        valid_cancellation = (
            isinstance(cancellation, CancellationReceipt) and self._ValidCancellation(cancellation, request)
        )
        valid_state = isinstance(state, OrderState) and self._ValidState(state, request)
        preserved_state = state if valid_state and isinstance(state, OrderState) else None

        if not valid_cancellation or not valid_state:
            return ReplacementResult(
                request, self._support, ReplacementOutcome.UNRESOLVED,
                preserved_state.filled_lots if preserved_state is not None else 0, 0,
                cancellation=cancellation if valid_cancellation else None,
                original_state=preserved_state,
            )

        cancellation = cast(CancellationReceipt, cancellation)
        state = cast(OrderState, state)

        if not state.Terminal:
            return ReplacementResult(
                request, self._support, ReplacementOutcome.UNRESOLVED, state.filled_lots, 0,
                cancellation=cancellation, original_state=state,
            )

        if state.filled_lots > request.target_lots:
            return ReplacementResult(
                request, self._support, ReplacementOutcome.OVERFILLED, state.filled_lots, 0,
                cancellation=cancellation, original_state=state,
            )

        remaining = request.target_lots - state.filled_lots

        if not remaining:
            return ReplacementResult(
                request, self._support, ReplacementOutcome.COMPLETED, state.filled_lots, 0,
                cancellation=cancellation, original_state=state,
            )

        try:
            receipt = submit(request, remaining)

        except Exception:  # noqa: BLE001 - every ordinary adapter failure is an unresolved mutation.
            receipt = None

        if not isinstance(receipt, ReplacementReceipt) or not self._ValidReceipt(receipt, request):
            return ReplacementResult(
                request, self._support, ReplacementOutcome.UNRESOLVED, state.filled_lots, remaining,
                cancellation=cancellation, original_state=state,
            )

        if not receipt.accepted:
            outcome = ReplacementOutcome.REJECTED

        elif state.filled_lots:
            outcome = ReplacementOutcome.PARTIAL

        else:
            outcome = ReplacementOutcome.ACCEPTED

        return ReplacementResult(
            request, self._support, outcome, state.filled_lots, remaining,
            cancellation=cancellation, original_state=state, replacement=receipt,
        )

    @staticmethod
    def _ValidCancellation(receipt: object, request: ReplaceRequest) -> bool:
        """Require a typed acknowledgement for the exact original order."""

        return isinstance(receipt, CancellationReceipt) and receipt.order_id == request.original_order_id

    @staticmethod
    def _ValidState(state: object, request: ReplaceRequest) -> bool:
        """Require a typed state for both original provider identities."""

        return (
            isinstance(state, OrderState)
            and state.order_id == request.original_order_id
            and state.request_id == request.original_request_id
        )

    @staticmethod
    def _ValidReceipt(receipt: object, request: ReplaceRequest) -> bool:
        """Require a typed acknowledgement for the new idempotency key."""

        return isinstance(receipt, ReplacementReceipt) and receipt.request_id == request.replacement_request_id
