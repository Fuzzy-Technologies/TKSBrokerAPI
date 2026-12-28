"""Map normalized provider child-order reads into pure trailing recovery evidence.

This module performs no provider request or order action. A caller supplies an
already normalized :class:`OrderUpdate`, exact active lots and one immutable
recovery checkpoint. Scope, direction, parent linkage and quantities are
checked before the existing recovery reducer consumes the evidence.
"""

from dataclasses import dataclass

from tksbrokerapi.connectors.contract import AccountRef, InstrumentRef
from tksbrokerapi.domain.records import OrderUpdate
from tksbrokerapi.trailing import Direction
from tksbrokerapi.trailing_recovery import (
    ChildEvidence,
    ChildState,
    ExitIntent,
    TrailingExitSimulation,
    _Account,
    _Instrument,
)


@dataclass(frozen=True, slots=True)
class ChildOrderObservation:
    """One provider-normalized child read with exact active-lot evidence."""

    account: AccountRef
    revision: int
    parent_stop_id: str | None
    order: OrderUpdate[InstrumentRef]
    working_lots: int

    def __post_init__(self) -> None:
        """Reject missing scope and ambiguous provider quantities early."""

        if type(self.account) is not AccountRef or type(self.order) is not OrderUpdate:
            raise TypeError("a child observation requires an account and normalized order")

        if type(self.order.instrument) is not InstrumentRef:
            raise TypeError("a child observation requires an owned instrument reference")

        account = _Account(self.account)
        instrument = _Instrument(self.order.instrument)
        order = self.order
        requested = order.requested_lots
        filled = order.filled_lots
        if type(requested) is not int or requested <= 0:
            raise ValueError("child order requires positive requested lots")
        if type(filled) is not int or not 0 <= filled <= requested:
            raise ValueError("child order requires coherent cumulative fills")
        for value in (
            order.order_id,
            order.request_id,
            order.side,
            order.status,
            order.source_side,
            order.source_status,
        ):
            if value is not None and type(value) is not str:
                raise TypeError("child observation requires exact text fields")
        owned_order = OrderUpdate(
            instrument,
            order.order_id,
            order.request_id,
            order.side,
            order.status,
            requested,
            filled,
            order.source_side,
            order.source_status,
        )
        object.__setattr__(self, "account", account)
        object.__setattr__(self, "order", owned_order)

        if self.account.provider != self.order.instrument.provider:
            raise ValueError("child observation crosses provider scope")

        if type(self.revision) is not int or self.revision < 0:
            raise ValueError("child observation requires a nonnegative revision")

        if self.parent_stop_id is not None and (
            type(self.parent_stop_id) is not str
            or not self.parent_stop_id.strip()
            or self.parent_stop_id != self.parent_stop_id.strip()
        ):
            raise ValueError("parent stop ID must be an explicit identifier")

        if type(self.working_lots) is not int or self.working_lots < 0:
            raise ValueError("working lots must be a nonnegative integer")


_STATES = {
    "active": ChildState.WORKING,
    "partial": ChildState.PARTIAL,
    "filled": ChildState.FILLED,
    "cancelled": ChildState.CANCELLED,
    "unknown": ChildState.UNKNOWN,
}


def MapChildEvidence(
    simulation: TrailingExitSimulation,
    observation: ChildOrderObservation,
) -> ChildEvidence:
    """Bind one normalized provider read to the exact recovery checkpoint.

    Unknown provider states remain explicit ``UNKNOWN`` evidence and therefore
    halt in :meth:`TrailingExitSimulation.Recover`. No status is inferred from
    disappearance or from a partial quantity alone.
    """

    if type(simulation) is not TrailingExitSimulation:
        raise TypeError("provider mapping requires a trailing recovery checkpoint")

    if type(observation) is not ChildOrderObservation:
        raise TypeError("provider mapping requires a child order observation")

    simulation = TrailingExitSimulation(
        simulation.workflow_id,
        simulation.account,
        simulation.trail,
        simulation.position_lots,
        simulation.stop_id,
        simulation.evidence,
        simulation.fills,
        simulation.intents,
        simulation.pending,
        simulation.generation,
        simulation.failure,
    )
    observation = ChildOrderObservation(
        observation.account,
        observation.revision,
        observation.parent_stop_id,
        observation.order,
        observation.working_lots,
    )

    order = observation.order

    if observation.account != simulation.account or order.instrument != simulation.trail.instrument:
        raise ValueError("child observation belongs to another account or instrument")

    expected_side = "sell" if simulation.trail.direction is Direction.LONG else "buy"

    if order.side != expected_side:
        raise ValueError("child order direction contradicts the trailing position")

    if observation.parent_stop_id is not None:
        if observation.parent_stop_id != simulation.stop_id:
            raise ValueError("child order is linked to another parent stop")

    else:
        pending = (
            simulation.pending is not None
            and order.request_id == simulation.pending.request_id
            and order.requested_lots == simulation.pending.lots
        )
        persisted = any(
            fill.parent_stop_id is None
            and fill.request_id == order.request_id
            and fill.order_id == order.order_id
            and fill.requested_lots == order.requested_lots
            for fill in simulation.fills
        )

        if not pending and not persisted:
            raise ValueError("unparented child does not match the persisted replacement")

    if order.status not in _STATES:
        raise ValueError("unsupported normalized child order status")

    if (
        type(order.request_id) is not str
        or not order.request_id.strip()
        or order.request_id != order.request_id.strip()
        or type(order.order_id) is not str
        or not order.order_id.strip()
        or order.order_id != order.order_id.strip()
    ):
        raise ValueError("child order requires explicit request and exchange IDs")

    if type(order.requested_lots) is not int or order.requested_lots <= 0:
        raise ValueError("child order requires positive requested lots")

    if type(order.filled_lots) is not int or not 0 <= order.filled_lots <= order.requested_lots:
        raise ValueError("child order requires coherent cumulative fills")

    return ChildEvidence(
        observation.account,
        order.instrument,
        observation.revision,
        order.request_id,
        order.order_id,
        observation.parent_stop_id,
        order.requested_lots,
        order.filled_lots,
        observation.working_lots,
        _STATES[order.status],
    )


def ApplyChildObservation(
    simulation: TrailingExitSimulation,
    observation: ChildOrderObservation,
) -> tuple[TrailingExitSimulation, ExitIntent | None]:
    """Map and reconcile one provider read without transport or execution I/O."""

    evidence = MapChildEvidence(simulation, observation)

    return TrailingExitSimulation.Recover(simulation, evidence)
