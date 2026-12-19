"""Map synthetic provider child reads into recovery without any transport."""

import socket
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from random import Random
from typing import Any, cast

import pytest

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentRef,
    NativeIdentifier,
)
from tksbrokerapi.domain.money import DecimalInput, Quotation
from tksbrokerapi.domain.records import OrderUpdate
from tksbrokerapi.trailing import Direction, Sample, TrailingState, Transition
from tksbrokerapi.trailing_mapping import (
    ApplyChildObservation,
    ChildOrderObservation,
    MapChildEvidence,
)
from tksbrokerapi.trailing_recovery import ChildState, TrailingExitSimulation

ACCOUNT = AccountRef("synthetic", Environment.SANDBOX, "account")
OTHER_ACCOUNT = AccountRef("synthetic", Environment.SANDBOX, "other")
ASSET = InstrumentRef("synthetic", NativeIdentifier("uid", "share"))
OTHER = InstrumentRef("synthetic", NativeIdentifier("uid", "other"))
NOW = datetime(2026, 1, 2, 12, tzinfo=UTC)


def _Price(value: DecimalInput) -> Quotation:
    """Use one exact native quotation unit."""

    return Quotation(value, "RUB")


def _Simulation(direction: Direction = Direction.LONG) -> TrailingExitSimulation:
    """Create one analytically triggered three-lot recovery checkpoint."""

    trail = TrailingState(ASSET, direction, _Price(100), _Price("0.25"), _Price(2))
    favorable = _Price(105) if direction is Direction.LONG else _Price(95)
    trail, change = trail.Advance(Sample(ASSET, 1, NOW, favorable))
    assert change is Transition.ACTIVATE and trail.stop is not None
    trail, change = trail.Advance(Sample(ASSET, 2, NOW + timedelta(seconds=1), trail.stop))
    assert change is Transition.TRIGGER

    return TrailingExitSimulation("provider-map", ACCOUNT, trail, 3, "stop-1")


def _Order(
    *,
    direction: Direction = Direction.LONG,
    status: str = "partial",
    requested: int | None = 3,
    filled: int | None = 1,
    request: str | None = "stop-request",
    order_id: str = "child-1",
    instrument: InstrumentRef = ASSET,
) -> OrderUpdate[InstrumentRef]:
    """Build one provider-normalized child order row."""

    side = "sell" if direction is Direction.LONG else "buy"

    return OrderUpdate(
        instrument,
        order_id,
        request,
        side,
        status,
        requested,
        filled,
        side.upper(),
        status.upper(),
    )


def _Observation(
    revision: int = 1,
    *,
    direction: Direction = Direction.LONG,
    status: str = "partial",
    requested: int | None = 3,
    filled: int | None = 1,
    working: int = 2,
    request: str | None = "stop-request",
    order_id: str = "child-1",
    parent: str | None = "stop-1",
    account: AccountRef = ACCOUNT,
    instrument: InstrumentRef = ASSET,
) -> ChildOrderObservation:
    """Wrap one synthetic normalized provider read."""

    return ChildOrderObservation(
        account,
        revision,
        parent,
        _Order(
            direction=direction,
            status=status,
            requested=requested,
            filled=filled,
            request=request,
            order_id=order_id,
            instrument=instrument,
        ),
        working,
    )


@pytest.mark.parametrize("direction", [Direction.LONG, Direction.SHORT])
def test_PartialChildMapsExactScopeAndSurvivesRestart(direction: Direction) -> None:
    """Preserve one-of-three fill and two working lots through mapping and replay."""

    simulation = _Simulation(direction)
    observation = _Observation(direction=direction)
    evidence = MapChildEvidence(simulation, observation)

    assert (evidence.account, evidence.instrument) == (ACCOUNT, ASSET)
    assert (evidence.requested_lots, evidence.filled_lots, evidence.working_lots) == (3, 1, 2)
    assert evidence.state is ChildState.PARTIAL and evidence.parent_stop_id == "stop-1"

    simulation, intent = ApplyChildObservation(simulation, observation)
    assert intent is None and simulation.RemainingLots == 2
    restored = replace(simulation)
    replayed, intent = ApplyChildObservation(restored, observation)
    assert replayed == restored and intent is None


def test_ObservationOwnsProviderScopeAndIsRevalidatedAtMapping() -> None:
    """Caller mutation cannot rewrite scope, and tampered observations fail closed."""

    account = AccountRef("synthetic", Environment.SANDBOX, "account")
    instrument = InstrumentRef("synthetic", NativeIdentifier("uid", "share"))
    order = _Order(instrument=instrument)
    observation = ChildOrderObservation(account, 1, "stop-1", order, 2)

    object.__setattr__(account, "account_id", "foreign")
    object.__setattr__(instrument, "provider", "foreign")
    object.__setattr__(order, "filled_lots", 3)
    assert observation.account == ACCOUNT
    assert observation.order.instrument == ASSET
    assert observation.order.filled_lots == 1

    object.__setattr__(observation.order, "filled_lots", True)
    with pytest.raises(ValueError, match="coherent cumulative fills"):
        MapChildEvidence(_Simulation(), observation)


def test_CancelledPartialAndReplacementChildKeepExactRemainder() -> None:
    """Bind every replacement revision after its pending intent is acknowledged."""

    simulation, _ = ApplyChildObservation(_Simulation(), _Observation())
    cancelled = _Observation(2, status="cancelled", filled=1, working=0)
    simulation, intent = ApplyChildObservation(simulation, cancelled)
    assert intent is not None and intent.lots == 2

    replacement = _Observation(
        3,
        status="active",
        requested=2,
        filled=0,
        working=2,
        request=intent.request_id,
        order_id="child-2",
        parent=None,
    )
    simulation, follow_up = ApplyChildObservation(simulation, replacement)
    assert follow_up is None and simulation.pending is None and simulation.RemainingLots == 2

    with pytest.raises(ValueError, match="persisted replacement"):
        MapChildEvidence(
            simulation,
            replace(replacement, revision=4, order=replace(replacement.order, order_id="forged-child")),
        )

    partial = _Observation(
        4,
        status="partial",
        requested=2,
        filled=1,
        working=1,
        request=intent.request_id,
        order_id="child-2",
        parent=None,
    )
    simulation, follow_up = ApplyChildObservation(replace(simulation), partial)
    assert follow_up is None and simulation.RemainingLots == 1

    duplicate, follow_up = ApplyChildObservation(replace(simulation), partial)
    assert duplicate == simulation and follow_up is None

    filled = replace(
        partial,
        revision=5,
        order=replace(partial.order, status="filled", filled_lots=2),
        working_lots=0,
    )
    simulation, follow_up = ApplyChildObservation(replace(simulation), filled)
    assert follow_up is None and simulation.Completed


def test_DuplicateConflictAndOutOfOrderProviderReadsFailClosed() -> None:
    """Accept only exact replay at one revision and reject older or conflicting evidence."""

    observation = _Observation(10)
    simulation, _ = ApplyChildObservation(_Simulation(), observation)
    duplicate, intent = ApplyChildObservation(simulation, observation)
    assert duplicate == simulation and intent is None

    with pytest.raises(ValueError, match="out-of-order"):
        ApplyChildObservation(simulation, replace(observation, revision=9))

    conflicting = replace(observation, order=replace(observation.order, filled_lots=2), working_lots=1)
    with pytest.raises(ValueError, match="out-of-order"):
        ApplyChildObservation(simulation, conflicting)


def test_UnknownStatusIsEvidenceButHaltsRecovery() -> None:
    """Preserve explicit uncertainty without inferring a fill, cancel or replacement."""

    observation = _Observation(status="unknown", filled=1, working=0)
    evidence = MapChildEvidence(_Simulation(), observation)
    assert evidence.state is ChildState.UNKNOWN

    halted, intent = ApplyChildObservation(_Simulation(), observation)
    assert intent is None and halted.failure == "child order state is unresolved"


@pytest.mark.parametrize("observation", [
    _Observation(account=OTHER_ACCOUNT),
    _Observation(instrument=OTHER),
    _Observation(parent="other-stop"),
    _Observation(direction=Direction.SHORT),
])
def test_ForeignScopeDirectionAndParentAreRejected(observation: ChildOrderObservation) -> None:
    """Do not let provider rows cross any recovery identity boundary."""

    with pytest.raises(ValueError, match="another account|another parent|direction"):
        MapChildEvidence(_Simulation(), observation)


@pytest.mark.parametrize("build", [
    lambda: _Observation(status="future"),
    lambda: _Observation(requested=None),
    lambda: _Observation(requested=True),
    lambda: _Observation(filled=None),
    lambda: _Observation(filled=True),
    lambda: _Observation(request=None),
    lambda: _Observation(request=" "),
    lambda: _Observation(order_id=""),
    lambda: _Observation(working=-1),
])
def test_MalformedProviderEvidenceIsRejected(
    build: Callable[[], ChildOrderObservation],
) -> None:
    """Reject missing IDs, unsupported state and ambiguous numeric fields before recovery."""

    with pytest.raises((TypeError, ValueError)):
        MapChildEvidence(_Simulation(), build())


@pytest.mark.parametrize(("status", "filled", "working"), [
    ("active", 1, 2),
    ("partial", 0, 3),
    ("partial", 1, 3),
    ("filled", 3, 1),
    ("cancelled", 1, 2),
])
def test_ContradictoryProviderStatusAndQuantitiesFailClosed(
    status: str,
    filled: int,
    working: int,
) -> None:
    """Do not derive a coherent child from inconsistent provider counters."""

    with pytest.raises(ValueError, match="quantities contradict"):
        MapChildEvidence(_Simulation(), _Observation(status=status, filled=filled, working=working))


def test_UnparentedChildMustMatchThePersistedReplacementIntent() -> None:
    """Reject a spontaneous exchange child or an altered replacement quantity."""

    with pytest.raises(ValueError, match="persisted replacement"):
        MapChildEvidence(_Simulation(), _Observation(parent=None))

    simulation, _ = ApplyChildObservation(_Simulation(), _Observation())
    simulation, intent = ApplyChildObservation(
        simulation,
        _Observation(2, status="cancelled", filled=1, working=0),
    )
    assert intent is not None

    with pytest.raises(ValueError, match="persisted replacement"):
        MapChildEvidence(
            simulation,
            _Observation(
                3,
                status="active",
                requested=3,
                filled=0,
                working=3,
                request=intent.request_id,
                order_id="child-2",
                parent=None,
            ),
        )


@pytest.mark.parametrize(
    ("field", "error"),
    [
        ("requested_lots", "positive requested lots"),
        ("filled_lots", "coherent cumulative fills"),
    ],
)
def test_DynamicLotEqualityCannotRunBeforeReplacementValidation(
    field: str,
    error: str,
) -> None:
    """Reject integer subclasses before replacement linkage invokes their equality."""

    class EqualityTrap(int):
        comparisons = 0

        def __eq__(self, other: object) -> bool:
            type(self).comparisons += 1
            raise AssertionError(f"dynamic equality received {other!r}")

    simulation, _ = ApplyChildObservation(_Simulation(), _Observation())
    simulation, intent = ApplyChildObservation(
        simulation,
        _Observation(2, status="cancelled", filled=1, working=0),
    )
    assert intent is not None
    observation = _Observation(
        3,
        status="active",
        requested=2,
        filled=0,
        working=2,
        request=intent.request_id,
        order_id="child-2",
        parent=None,
    )
    object.__setattr__(
        observation.order,
        field,
        EqualityTrap(2 if field == "requested_lots" else 0),
    )

    with pytest.raises(ValueError, match=error):
        MapChildEvidence(simulation, observation)

    assert EqualityTrap.comparisons == 0


def test_MappingPerformsNoNetworkOrClientOperation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep provider evidence conversion independent from transport and order delivery."""

    def Refuse(*_args: object, **_kwargs: object) -> None:
        """Fail if mapping allocates a socket."""

        raise AssertionError("provider mapping opened a network resource")

    monkeypatch.setattr(socket, "socket", Refuse)
    simulation, intent = ApplyChildObservation(_Simulation(), _Observation())
    assert intent is None and simulation.RemainingLots == 2


def test_PublicBoundariesRejectUntypedAndSubclassObjects() -> None:
    """Do not coerce dictionaries or dynamically dispatched subclasses into evidence."""

    class ForgedObservation(ChildOrderObservation):
        """An observation subclass is not owned normalized evidence."""

    simulation = _Simulation()
    observation = _Observation()
    forged = ForgedObservation(
        observation.account,
        observation.revision,
        observation.parent_stop_id,
        observation.order,
        observation.working_lots,
    )

    with pytest.raises(TypeError, match="child order observation"):
        MapChildEvidence(simulation, cast(Any, {}))

    with pytest.raises(TypeError, match="recovery checkpoint"):
        MapChildEvidence(cast(Any, {}), observation)

    with pytest.raises(TypeError, match="child order observation"):
        MapChildEvidence(simulation, forged)


@pytest.mark.parametrize("direction", [Direction.LONG, Direction.SHORT])
def test_RandomizedRestartsPreserveCumulativeProviderEvidence(direction: Direction) -> None:
    """Keep every prefix and duplicate replay deterministic across restored checkpoints."""

    random = Random(f"provider-evidence-{direction.value}")
    observations = (
        _Observation(1, direction=direction, status="active", filled=0, working=3),
        _Observation(2, direction=direction, status="partial", filled=1, working=2),
        _Observation(3, direction=direction, status="partial", filled=2, working=1),
        _Observation(4, direction=direction, status="filled", filled=3, working=0),
    )

    for _ in range(100):
        simulation = _Simulation(direction)

        for expected_fills, observation in enumerate(observations):
            if random.choice((False, True)):
                simulation = replace(simulation)

            simulation, intent = ApplyChildObservation(simulation, observation)
            assert intent is None and simulation.ExitedLots == expected_fills

            if random.choice((False, True)):
                replayed, intent = ApplyChildObservation(replace(simulation), observation)
                assert replayed == simulation and intent is None

        assert simulation.Completed and simulation.RemainingLots == 0
