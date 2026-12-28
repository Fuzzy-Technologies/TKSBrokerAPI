"""Pure recovery simulation for an analytically triggered trailing exit.

This module performs no I/O. It converts complete, scoped child-order evidence
into at most one idempotent exit intent and otherwise fails closed.
"""

import hashlib
import json
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Self

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentRef,
    NativeIdentifier,
)
from tksbrokerapi.trailing import Direction, TrailingState
from tksbrokerapi.trailing_simulation import _State


class ChildState(StrEnum):
    """The provider-reported state of one exchange child order."""

    WORKING = "working"
    PARTIAL = "partial"
    FILLED = "filled"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


_NEXT_CHILD_STATES = {
    ChildState.WORKING: frozenset({
        ChildState.WORKING,
        ChildState.PARTIAL,
        ChildState.FILLED,
        ChildState.CANCELLED,
        ChildState.UNKNOWN,
    }),
    ChildState.PARTIAL: frozenset({
        ChildState.PARTIAL,
        ChildState.FILLED,
        ChildState.CANCELLED,
        ChildState.UNKNOWN,
    }),
    ChildState.FILLED: frozenset({ChildState.FILLED}),
    ChildState.CANCELLED: frozenset({ChildState.CANCELLED}),
    ChildState.UNKNOWN: frozenset(),
}


def _Identifier(value: object, name: str) -> str:
    """Require a stable nonblank provider identifier."""

    if type(value) is not str or not value.strip() or value != value.strip():
        raise ValueError(f"{name} must be an explicit identifier")
    return value


def _Account(value: AccountRef) -> AccountRef:
    """Own one exact provider, environment and account scope."""

    if (
        type(value) is not AccountRef
        or type(value.provider) is not str
        or type(value.environment) is not Environment
        or type(value.account_id) is not str
    ):
        raise TypeError("expected an exact account reference")

    return AccountRef(value.provider, value.environment, value.account_id)


def _Instrument(value: InstrumentRef) -> InstrumentRef:
    """Own one exact instrument identity including all aliases."""

    if (
        type(value) is not InstrumentRef
        or type(value.provider) is not str
        or type(value.primary) is not NativeIdentifier
        or type(value.aliases) is not tuple
    ):
        raise TypeError("expected an exact instrument reference")

    identifiers = (value.primary, *value.aliases)
    if any(
        type(identifier) is not NativeIdentifier
        or type(identifier.namespace) is not str
        or type(identifier.value) is not str
        for identifier in identifiers
    ):
        raise TypeError("expected exact native instrument identifiers")

    owned = tuple(NativeIdentifier(identifier.namespace, identifier.value) for identifier in identifiers)
    return InstrumentRef(value.provider, owned[0], owned[1:])


def _Lots(value: object, *, positive: bool = False) -> int:
    """Keep booleans and negative quantities out of fill arithmetic."""

    if type(value) is not int or value < int(positive):
        raise ValueError("lots must be positive integers" if positive else "lots must be nonnegative integers")
    return value


def _RequestId(
    workflow_id: str, account: AccountRef, instrument: InstrumentRef, direction: Direction, generation: int,
) -> str:
    """Hash the complete credential-free execution scope into a stable key."""

    aliases = [[item.namespace, item.value] for item in instrument.aliases]
    scope = [
        workflow_id, account.provider, account.environment.value, account.account_id,
        instrument.provider, instrument.primary.namespace, instrument.primary.value,
        aliases, direction.value, generation,
    ]
    digest = hashlib.sha256(json.dumps(scope, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()

    return f"trailing-exit:{digest}"


@dataclass(frozen=True, slots=True)
class ChildEvidence:
    """One monotonically revised child-order observation in an exact scope."""

    account: AccountRef
    instrument: InstrumentRef
    revision: int
    request_id: str
    order_id: str
    parent_stop_id: str | None
    requested_lots: int
    filled_lots: int
    working_lots: int
    state: ChildState

    def __post_init__(self) -> None:
        """Reject labels or totals that could conceal unfilled exposure."""

        if type(self.account) is not AccountRef or type(self.instrument) is not InstrumentRef:
            raise TypeError("child evidence requires an account and instrument")
        object.__setattr__(self, "account", _Account(self.account))
        object.__setattr__(self, "instrument", _Instrument(self.instrument))
        if type(self.revision) is not int or self.revision < 0:
            raise ValueError("child evidence requires a nonnegative revision")
        _Identifier(self.request_id, "request ID")
        _Identifier(self.order_id, "order ID")
        if self.parent_stop_id is not None:
            _Identifier(self.parent_stop_id, "parent stop ID")

        requested = _Lots(self.requested_lots, positive=True)
        filled = _Lots(self.filled_lots)
        working = _Lots(self.working_lots)
        if type(self.state) is not ChildState or filled > requested or working > requested:
            raise ValueError("invalid child-order state")

        valid = {
            ChildState.WORKING: filled == 0 and working == requested,
            ChildState.PARTIAL: 0 < filled < requested and filled + working == requested,
            ChildState.FILLED: filled == requested and working == 0,
            ChildState.CANCELLED: filled < requested and working == 0,
            ChildState.UNKNOWN: filled + working <= requested,
        }
        if valid[self.state] is not True:
            raise ValueError("child-order quantities contradict its state")


@dataclass(frozen=True, slots=True)
class ExitIntent:
    """An idempotent proposal to exit exactly the unresolved lots."""

    request_id: str
    account: AccountRef
    instrument: InstrumentRef
    direction: Direction
    lots: int

    def __post_init__(self) -> None:
        """Require a stable key and positive quantity."""

        _Identifier(self.request_id, "exit request ID")
        if type(self.account) is not AccountRef or type(self.instrument) is not InstrumentRef:
            raise TypeError("exit intent requires an account and instrument")
        object.__setattr__(self, "account", _Account(self.account))
        object.__setattr__(self, "instrument", _Instrument(self.instrument))
        if self.account.provider != self.instrument.provider or type(self.direction) is not Direction:
            raise ValueError("exit intent requires one provider scope and direction")
        _Lots(self.lots, positive=True)


@dataclass(frozen=True, slots=True)
class _Fill:
    """Latest cumulative fill for one immutable child identity."""

    request_id: str
    order_id: str
    parent_stop_id: str | None
    requested_lots: int
    filled_lots: int

    def __post_init__(self) -> None:
        """Reject corrupt persisted identities and cumulative quantities."""

        _Identifier(self.request_id, "fill request ID")
        _Identifier(self.order_id, "fill order ID")
        if self.parent_stop_id is not None:
            _Identifier(self.parent_stop_id, "fill parent stop ID")
        requested = _Lots(self.requested_lots, positive=True)
        filled = _Lots(self.filled_lots)
        if filled > requested:
            raise ValueError("confirmed fill exceeds the requested lots")


@dataclass(frozen=True, slots=True)
class TrailingExitSimulation:
    """Immutable restart checkpoint after a `TrailingState` trigger."""

    workflow_id: str
    account: AccountRef
    trail: TrailingState
    position_lots: int
    stop_id: str
    evidence: ChildEvidence | None = None
    fills: tuple[_Fill, ...] = ()
    intents: tuple[ExitIntent, ...] = ()
    pending: ExitIntent | None = None
    generation: int = 0
    failure: str | None = None

    def __post_init__(self) -> None:
        """Reject restored states that could authorize a duplicate exit."""

        _Identifier(self.workflow_id, "workflow ID")
        _Identifier(self.stop_id, "triggered stop ID")
        if type(self.account) is not AccountRef or type(self.trail) is not TrailingState:
            raise TypeError("recovery requires an account and trailing state")
        object.__setattr__(self, "account", _Account(self.account))
        object.__setattr__(self, "trail", _State(self.trail))
        if not self.trail.triggered or self.trail.stop is None:
            raise ValueError("recovery requires an analytically triggered trailing checkpoint")
        if self.account.provider != self.trail.instrument.provider:
            raise ValueError("account and trailing instrument require the same provider")
        _Lots(self.position_lots, positive=True)
        if self.evidence is not None:
            if type(self.evidence) is not ChildEvidence:
                raise TypeError("evidence must be an exact child observation")
            object.__setattr__(self, "evidence", replace(self.evidence))
            self._Scope(self.evidence)
        if type(self.fills) is not tuple or not all(type(item) is _Fill for item in self.fills):
            raise TypeError("fills must be an immutable tuple")
        object.__setattr__(self, "fills", tuple(replace(item) for item in self.fills))
        if len({item.order_id for item in self.fills}) != len(self.fills):
            raise ValueError("child order IDs must be unique")
        if len({item.request_id for item in self.fills}) != len(self.fills):
            raise ValueError("child request IDs must be unique")

        remaining = self.position_lots
        for index, item in enumerate(self.fills):
            if item.requested_lots != remaining:
                raise ValueError("persisted child quantity does not match the unresolved position")
            if index == 0 and item.parent_stop_id != self.stop_id:
                raise ValueError("first persisted child is not linked to the triggered stop")
            if index and item.parent_stop_id is not None:
                raise ValueError("replacement children cannot claim another parent stop")
            remaining -= item.filled_lots
        if self.pending is not None and type(self.pending) is not ExitIntent:
            raise TypeError("pending exit must be an intent")
        if self.pending is not None:
            object.__setattr__(self, "pending", replace(self.pending))
        if type(self.generation) is not int or self.generation < 0:
            raise ValueError("intent generation must be nonnegative")
        if type(self.intents) is not tuple or not all(type(item) is ExitIntent for item in self.intents):
            raise TypeError("intent history must be an immutable tuple")
        object.__setattr__(self, "intents", tuple(replace(item) for item in self.intents))
        if self.generation != len(self.intents) or len({item.request_id for item in self.intents}) != len(self.intents):
            raise ValueError("intent generation does not match the immutable history")
        for generation, intent in enumerate(self.intents, 1):
            if (
                intent.account != self.account
                or intent.instrument != self.trail.instrument
                or intent.direction is not self.trail.direction
                or intent.request_id != _RequestId(
                    self.workflow_id, self.account, self.trail.instrument, self.trail.direction, generation,
                )
            ):
                raise ValueError("persisted exit intent does not match its scope or generation")
        if self.failure is not None and (type(self.failure) is not str or not self.failure.strip()):
            raise ValueError("failure must have a reason")
        if self.failure is not None and self.pending is not None:
            raise ValueError("a halted recovery cannot retain a pending exit")
        if self.pending is not None and (
            not self.intents
            or self.pending != self.intents[-1]
            or self.pending.lots != remaining
        ):
            raise ValueError("pending exit does not match the unresolved checkpoint")
        if self.Completed and self.pending is not None:
            raise ValueError("a completed recovery cannot retain a pending exit")

        if self.fills and self.evidence is None:
            raise ValueError("persisted child fills require their latest evidence")

        if self.evidence is not None:
            latest = self.fills[-1] if self.fills else None
            if latest is None or latest.order_id != self.evidence.order_id or (
                latest.request_id != self.evidence.request_id
                or latest.parent_stop_id != self.evidence.parent_stop_id
                or latest.requested_lots != self.evidence.requested_lots
                or latest.filled_lots != self.evidence.filled_lots
            ):
                raise ValueError("latest evidence does not match the persisted child fill")

        replacements = self.fills[1:]

        for index, fill in enumerate(replacements):
            if (
                index >= len(self.intents)
                or fill.request_id != self.intents[index].request_id
                or fill.requested_lots != self.intents[index].lots
            ):
                raise ValueError("replacement child has no matching persisted exit intent")

        unmatched = self.intents[len(replacements):]

        if self.failure is None:
            expected = () if self.pending is None else (self.pending,)

            if unmatched != expected:
                raise ValueError("unmatched exit intent must remain pending until acknowledged")

            cancelled = self.evidence is not None and self.evidence.state is ChildState.CANCELLED

            if cancelled != (self.pending is not None):
                raise ValueError("only a terminal cancellation requires a pending exit")

            if self.evidence is not None and self.evidence.state is ChildState.UNKNOWN:
                raise ValueError("unknown child evidence must halt recovery")

        elif len(unmatched) > 1:
            raise ValueError("halted recovery retained multiple unacknowledged exit intents")

    @property
    def ExitedLots(self) -> int:
        """Return only cumulative fills confirmed by coherent evidence."""

        return sum(item.filled_lots for item in self.fills)

    @property
    def RemainingLots(self) -> int:
        """Keep unconfirmed and working quantities in the exposure."""

        return self.position_lots - self.ExitedLots

    @property
    def Completed(self) -> bool:
        """Report completion only after every initial lot has a confirmed fill."""

        return self.RemainingLots == 0

    def _Scope(self, evidence: ChildEvidence) -> None:
        """Bind every recovery observation to the original session scope."""

        if evidence.account != self.account or evidence.instrument != self.trail.instrument:
            raise ValueError("child evidence belongs to another account or instrument")

    def _Halt(self, reason: str) -> Self:
        """Remove an unacknowledged intent once continuity is unprovable."""

        return replace(self, pending=None, failure=reason)

    def _Record(self, evidence: ChildEvidence) -> tuple[_Fill, ...]:
        """Advance one cumulative fill without double counting a replay."""

        fills = list(self.fills)
        found = next((index for index, item in enumerate(fills) if item.order_id == evidence.order_id), None)
        if found is None:
            if any(item.request_id == evidence.request_id for item in fills):
                raise ValueError("one request ID identified different child orders")
            if evidence.requested_lots != self.RemainingLots:
                raise ValueError("child quantity does not match the unresolved position")
            fills.append(_Fill(evidence.request_id, evidence.order_id, evidence.parent_stop_id,
                               evidence.requested_lots, evidence.filled_lots))
        else:
            previous = fills[found]
            if (evidence.request_id != previous.request_id
                    or evidence.parent_stop_id != previous.parent_stop_id
                    or evidence.requested_lots != previous.requested_lots
                    or evidence.filled_lots < previous.filled_lots):
                raise ValueError("child identity, quantity or cumulative fill changed")
            fills[found] = replace(previous, filled_lots=evidence.filled_lots)
        return tuple(fills)

    def Recover(self, evidence: ChildEvidence) -> tuple[Self, ExitIntent | None]:
        """Reconcile a provider revision and propose no more than one replacement."""

        if type(self) is not TrailingExitSimulation:
            raise TypeError("expected an exact trailing recovery checkpoint")

        if type(evidence) is not ChildEvidence:
            raise TypeError("expected child-order evidence")

        # Restored frozen slots can bypass __post_init__. Revalidate both inputs before comparing revisions.
        return replace(self)._Recover(replace(evidence))

    def _Recover(self, evidence: ChildEvidence) -> tuple[Self, ExitIntent | None]:
        """Advance an owned checkpoint with one validated child observation."""

        self._Scope(evidence)

        if self.evidence is not None:
            if evidence == self.evidence:
                return self, None

            if evidence.revision <= self.evidence.revision:
                raise ValueError("conflicting or out-of-order child evidence")

        if self.failure is not None:
            raise RuntimeError("trailing recovery is halted")

        previous = self.evidence

        if evidence.parent_stop_id is not None and evidence.parent_stop_id != self.stop_id:
            return self._Halt("child order is linked to another stop"), None

        if previous is None and evidence.parent_stop_id != self.stop_id:
            return self._Halt("first child is not linked to the triggered stop"), None

        known_order = any(item.order_id == evidence.order_id for item in self.fills)

        if evidence.parent_stop_id is None and not known_order and (self.pending is None
                or evidence.request_id != self.pending.request_id
                or evidence.requested_lots != self.pending.lots):
            return self._Halt("replacement child does not match the pending exit"), None

        if (previous is not None and evidence.order_id != previous.order_id
                and previous.state in (ChildState.WORKING, ChildState.PARTIAL, ChildState.UNKNOWN)):
            return self._Halt("a new child appeared before the previous child became terminal"), None

        fills = self._Record(evidence)

        if (
            previous is not None
            and evidence.order_id == previous.order_id
            and evidence.state not in _NEXT_CHILD_STATES[previous.state]
        ):
            raise ValueError("child order state regressed")

        acknowledged = (
            self.pending is not None and evidence.parent_stop_id is None
            and evidence.request_id == self.pending.request_id
        )
        pending = None if acknowledged else self.pending

        if evidence.state is ChildState.UNKNOWN:
            return replace(
                self, fills=fills, evidence=evidence, pending=None, failure="child order state is unresolved",
            ), None

        if evidence.state is not ChildState.CANCELLED or pending is not None:
            return replace(self, fills=fills, evidence=evidence, pending=pending), None

        # Persist cancellation and its proposal together. No restart may observe only one of them.
        generation = self.generation + 1
        intent = ExitIntent(
            _RequestId(self.workflow_id, self.account, self.trail.instrument, self.trail.direction, generation),
            self.account, self.trail.instrument, self.trail.direction, evidence.requested_lots - evidence.filled_lots,
        )

        return replace(
            self, fills=fills, evidence=evidence, intents=(*self.intents, intent), pending=intent, generation=generation,
        ), intent
