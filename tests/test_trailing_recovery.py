"""Verify trailing child recovery and idempotence without broker I/O."""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from tksbrokerapi import trailing_recovery as recovery
from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentRef,
    NativeIdentifier,
)
from tksbrokerapi.domain.money import DecimalInput, Quotation
from tksbrokerapi.trailing import (
    AdaptiveWindow,
    Direction,
    Estimate,
    Sample,
    TrailingState,
    Transition,
)
from tksbrokerapi.trailing_recovery import (
    ChildEvidence,
    ChildState,
    ExitIntent,
    TrailingExitSimulation,
)

ACCOUNT = AccountRef("synthetic", Environment.SANDBOX, "account")
ASSET = InstrumentRef("synthetic", NativeIdentifier("uid", "share"))
OTHER = InstrumentRef("synthetic", NativeIdentifier("uid", "other"))
NOW = datetime(2026, 1, 2, 12, tzinfo=UTC)


def _Price(value: DecimalInput) -> Quotation:
    """Use one exact native quotation unit."""

    return Quotation(value, "RUB")


def _Triggered(*, adaptive: bool = False) -> TrailingState:
    """Produce the #425 analytical trigger without implying an execution."""

    window = AdaptiveWindow(2, timedelta(minutes=5))
    offset = window if adaptive else _Price(2)
    state = TrailingState(ASSET, Direction.LONG, _Price(100), _Price("0.25"), offset)
    estimate = Estimate(ASSET, window, NOW, _Price(2)) if adaptive else None
    state, change = state.Advance(Sample(ASSET, 1, NOW, _Price(105), estimate))
    assert change is Transition.ACTIVATE and state.stop == _Price(103)
    state, change = state.Advance(Sample(
        ASSET, 2, NOW + timedelta(seconds=1), _Price(103), estimate,
    ))
    assert change is Transition.TRIGGER
    return state


def _Evidence(
    revision: int, state: ChildState, *, request: str = "stop-request", order: str = "child-1",
    parent: str | None = "stop-1", requested: int = 3, filled: int = 1, working: int = 2,
    account: AccountRef = ACCOUNT, instrument: InstrumentRef = ASSET,
) -> ChildEvidence:
    """Build one exact provider revision."""

    return ChildEvidence(
        account, instrument, revision, request, order, parent, requested, filled, working, state,
    )


def test_RestartPreservesPartialLinkedChildWithoutReplacement() -> None:
    """One of three filled and two working remains one child after restart and replay."""

    simulation = TrailingExitSimulation("trail", ACCOUNT, _Triggered(), 3, "stop-1")
    partial = _Evidence(10, ChildState.PARTIAL)
    simulation, intent = simulation.Recover(partial)
    assert intent is None and simulation.ExitedLots == 1 and simulation.RemainingLots == 2
    assert simulation.pending is None and not simulation.Completed

    restored = replace(simulation)
    replayed, intent = restored.Recover(partial)
    assert replayed == restored and intent is None, "duplicate evidence proposed a second exit"


def test_RecoveryOwnsCallerScopeAndProviderEvidence() -> None:
    """Later caller mutation cannot rewrite a checkpoint, fill or recovery scope."""

    account = AccountRef("synthetic", Environment.SANDBOX, "owned-account")
    trail = _Triggered()
    simulation = TrailingExitSimulation("owned", account, trail, 3, "stop-1")

    object.__setattr__(account, "account_id", "foreign-account")
    object.__setattr__(trail, "instrument", OTHER)
    assert simulation.account.account_id == "owned-account"
    assert simulation.trail.instrument == ASSET

    evidence = _Evidence(
        10,
        ChildState.PARTIAL,
        account=AccountRef("synthetic", Environment.SANDBOX, "owned-account"),
    )
    recovered, intent = simulation.Recover(evidence)
    assert intent is None and recovered.evidence is not None

    object.__setattr__(evidence, "filled_lots", 3)
    object.__setattr__(evidence.instrument, "provider", "foreign")
    assert recovered.evidence.filled_lots == 1
    assert recovered.evidence.instrument == ASSET

    invalid = _Evidence(
        11,
        ChildState.PARTIAL,
        account=AccountRef("synthetic", Environment.SANDBOX, "owned-account"),
    )
    object.__setattr__(invalid, "filled_lots", 4)
    with pytest.raises(ValueError, match="invalid child-order state"):
        recovered.Recover(invalid)


def test_CancelledChildReplacesExactlyTheUnfilledLotsOnce() -> None:
    """Terminal cancellation after a partial fill proposes two lots under one stable key."""

    simulation = TrailingExitSimulation("trail", ACCOUNT, _Triggered(), 3, "stop-1")
    simulation, _ = simulation.Recover(_Evidence(10, ChildState.PARTIAL))
    cancelled = _Evidence(11, ChildState.CANCELLED, working=0)
    simulation, intent = simulation.Recover(cancelled)
    assert intent is not None and intent.lots == 2 and intent.request_id.startswith("trailing-exit:")
    assert (intent.account, intent.instrument, intent.direction) == (ACCOUNT, ASSET, Direction.LONG)
    assert simulation.pending == intent and simulation.ExitedLots == 1
    replayed, duplicate = replace(simulation).Recover(cancelled)
    assert replayed == simulation and duplicate is None and replayed.pending == intent


@pytest.mark.parametrize(("later", "error"), [
    (_Evidence(12, ChildState.WORKING, filled=0, working=3), "cumulative fill changed"),
    (_Evidence(12, ChildState.PARTIAL, filled=1, working=2), "state regressed"),
    (_Evidence(12, ChildState.FILLED, filled=3, working=0), "state regressed"),
])
def test_TerminalCancellationCannotRegressAfterReplacement(
    later: ChildEvidence,
    error: str,
) -> None:
    """Do not revive a cancelled child after its remainder has an exit intent."""

    simulation = TrailingExitSimulation("terminal", ACCOUNT, _Triggered(), 3, "stop-1")
    simulation, _ = simulation.Recover(_Evidence(10, ChildState.PARTIAL))
    cancelled = _Evidence(11, ChildState.CANCELLED, working=0)
    simulation, intent = simulation.Recover(cancelled)
    assert intent is not None and intent.lots == 2

    with pytest.raises(ValueError, match=error):
        simulation.Recover(later)

    assert simulation.evidence == cancelled and simulation.pending == intent
    replacement = _Evidence(
        13,
        ChildState.WORKING,
        request=intent.request_id,
        order="child-2",
        parent=None,
        requested=2,
        filled=0,
        working=2,
    )
    resumed, follow_up = replace(simulation).Recover(replacement)
    assert follow_up is None and resumed.pending is None and resumed.RemainingLots == 2


def test_LaterCancellationRevisionKeepsTheSinglePendingIntent() -> None:
    """Accept a monotonic terminal reread without issuing or changing an exit."""

    simulation = TrailingExitSimulation("terminal-replay", ACCOUNT, _Triggered(), 3, "stop-1")
    simulation, _ = simulation.Recover(_Evidence(10, ChildState.PARTIAL))
    simulation, intent = simulation.Recover(_Evidence(11, ChildState.CANCELLED, working=0))
    assert intent is not None

    repeated = _Evidence(12, ChildState.CANCELLED, working=0)
    replayed, follow_up = replace(simulation).Recover(repeated)
    assert follow_up is None and replayed.pending == intent
    assert replayed.evidence == repeated and replayed.intents == (intent,)


def test_ReplacementAcknowledgementAndFillCompleteTheOriginalExposure() -> None:
    """The exact pending two-lot request may become a new unparented child once."""

    simulation = TrailingExitSimulation("trail", ACCOUNT, _Triggered(), 3, "stop-1")
    simulation, _ = simulation.Recover(_Evidence(10, ChildState.PARTIAL))
    simulation, intent = simulation.Recover(_Evidence(11, ChildState.CANCELLED, working=0))
    assert intent is not None
    working = _Evidence(12, ChildState.WORKING, request=intent.request_id, order="child-2", parent=None,
                        requested=2, filled=0, working=2)
    simulation, follow_up = simulation.Recover(working)
    assert follow_up is None and simulation.pending is None and simulation.RemainingLots == 2
    filled = replace(working, revision=13, filled_lots=2, working_lots=0, state=ChildState.FILLED)
    simulation, follow_up = simulation.Recover(filled)
    assert follow_up is None and simulation.Completed and simulation.ExitedLots == 3


def test_UnknownAndAmbiguousLinksFailClosed() -> None:
    """Unknown state or the wrong parent creates no replacement intent."""

    simulation = TrailingExitSimulation("unknown", ACCOUNT, _Triggered(), 3, "stop-1")
    halted, intent = simulation.Recover(_Evidence(1, ChildState.UNKNOWN, working=0))
    assert intent is None and halted.failure == "child order state is unresolved"

    with pytest.raises(ValueError, match="unknown child evidence"):
        replace(halted, failure=None)

    simulation = TrailingExitSimulation("foreign", ACCOUNT, _Triggered(), 3, "stop-1")
    foreign = _Evidence(1, ChildState.PARTIAL, parent="stop-2")
    halted, intent = simulation.Recover(foreign)
    assert intent is None and halted.failure == "child order is linked to another stop"
    with pytest.raises(RuntimeError, match="halted"):
        halted.Recover(replace(foreign, revision=2))


def test_UnlinkedFirstChildFailsClosed() -> None:
    """An order cannot enter recovery without its triggered parent."""

    simulation = TrailingExitSimulation("unlinked", ACCOUNT, _Triggered(), 3, "stop-1")
    halted, intent = simulation.Recover(_Evidence(1, ChildState.PARTIAL, parent=None))
    assert intent is None and halted.failure == "first child is not linked to the triggered stop"


def test_RejectScopeRevisionQuantityAndFillRegressions() -> None:
    """Contradictory recovery data never changes the last valid checkpoint."""

    simulation = TrailingExitSimulation("guard", ACCOUNT, _Triggered(), 3, "stop-1")
    partial = _Evidence(10, ChildState.PARTIAL)
    simulation, _ = simulation.Recover(partial)
    with pytest.raises(ValueError, match="another account or instrument"):
        simulation.Recover(replace(partial, revision=11, instrument=OTHER))
    with pytest.raises(ValueError, match="out-of-order"):
        simulation.Recover(replace(partial, order_id="changed"))
    with pytest.raises(ValueError, match="cumulative fill changed"):
        simulation.Recover(replace(
            partial, revision=11, filled_lots=0, working_lots=3, state=ChildState.WORKING,
        ))
    with pytest.raises(ValueError, match="identity, quantity"):
        simulation.Recover(_Evidence(11, ChildState.CANCELLED, requested=2, filled=1, working=0))


def test_NewOrderCannotReplaceAWorkingChild() -> None:
    """A second identity cannot hide the still-working remainder of the first child."""

    simulation = TrailingExitSimulation("parallel", ACCOUNT, _Triggered(), 3, "stop-1")
    simulation, _ = simulation.Recover(_Evidence(1, ChildState.PARTIAL))
    second = _Evidence(2, ChildState.WORKING, order="child-2", filled=0, working=3)
    halted, intent = simulation.Recover(second)
    assert intent is None and halted.failure == "a new child appeared before the previous child became terminal"


def test_AdaptiveAnalyticalTriggerUsesTheSameRecoveryBoundary() -> None:
    """The offset policy cannot weaken execution linkage or idempotence."""

    simulation = TrailingExitSimulation("adaptive", ACCOUNT, _Triggered(adaptive=True), 3, "stop-1")
    simulation, intent = simulation.Recover(_Evidence(1, ChildState.PARTIAL))
    assert intent is None and simulation.RemainingLots == 2


@pytest.mark.parametrize("factory", [
    lambda: _Evidence(1, ChildState.PARTIAL, filled=1, working=3),
    lambda: _Evidence(1, ChildState.FILLED, filled=3, working=1),
    lambda: _Evidence(1, ChildState.CANCELLED, filled=1, working=1),
])
def test_RejectContradictoryChildShapes(factory: Callable[[], ChildEvidence]) -> None:
    """Malformed quantities cannot masquerade as working or terminal evidence."""

    with pytest.raises(ValueError, match="quantities"):
        factory()


def test_RecoveryRequiresAnAnalyticalTrigger() -> None:
    """A configured or merely active level is not execution evidence."""

    trail = TrailingState(ASSET, Direction.LONG, _Price(100), _Price("0.25"), _Price(2))
    with pytest.raises(ValueError, match="analytically triggered"):
        TrailingExitSimulation("early", ACCOUNT, trail, 3, "stop-1")


def test_RestoredCheckpointRejectsCorruptFillsAndPendingIntent() -> None:
    """Persisted private state receives the same identity and quantity checks as new evidence."""

    with pytest.raises(ValueError, match="fill request ID"):
        recovery._Fill("", "child", "stop-1", 3, 1)

    with pytest.raises(ValueError, match="exceeds"):
        recovery._Fill("request", "child", "stop-1", 3, 4)

    simulation = TrailingExitSimulation("restore", ACCOUNT, _Triggered(), 3, "stop-1")
    simulation, _ = simulation.Recover(_Evidence(1, ChildState.PARTIAL))

    with pytest.raises(ValueError, match="persisted exit intent"):
        replace(
            simulation, intents=(ExitIntent("wrong-key", ACCOUNT, ASSET, Direction.LONG, 2),),
            pending=ExitIntent("wrong-key", ACCOUNT, ASSET, Direction.LONG, 2), generation=1,
        )

    with pytest.raises(ValueError, match="pending exit"):
        key = recovery._RequestId("restore", ACCOUNT, ASSET, Direction.LONG, 1)
        wrong = ExitIntent(key, ACCOUNT, ASSET, Direction.LONG, 3)
        replace(simulation, intents=(wrong,), pending=wrong, generation=1)

    with pytest.raises(ValueError, match="first persisted child"):
        replace(simulation, fills=(recovery._Fill("request", "child-2", None, 3, 0),))

    bad_second = recovery._Fill("second", "child-2", None, 3, 0)
    with pytest.raises(ValueError, match="persisted child quantity"):
        replace(simulation, fills=(*simulation.fills, bad_second))


def test_IntentKeyScopesAccountInstrumentDirectionAndGeneration() -> None:
    """The same workflow label cannot collide across any execution scope component."""

    other_account = AccountRef("synthetic", Environment.SANDBOX, "other-account")
    base = recovery._RequestId("same", ACCOUNT, ASSET, Direction.LONG, 1)
    variants = {
        recovery._RequestId("same", other_account, ASSET, Direction.LONG, 1),
        recovery._RequestId("same", ACCOUNT, OTHER, Direction.LONG, 1),
        recovery._RequestId("same", ACCOUNT, ASSET, Direction.SHORT, 1),
        recovery._RequestId("same", ACCOUNT, ASSET, Direction.LONG, 2),
    }
    assert len(variants) == 4 and base not in variants
    assert base == recovery._RequestId("same", ACCOUNT, ASSET, Direction.LONG, 1)


def test_RestoredGenerationAndLatestEvidenceMustMatchHistory() -> None:
    """A forged counter or stale historical child cannot become the current checkpoint."""

    simulation = TrailingExitSimulation("history", ACCOUNT, _Triggered(), 3, "stop-1")
    partial = _Evidence(10, ChildState.PARTIAL)
    simulation, _ = simulation.Recover(partial)
    simulation, intent = simulation.Recover(_Evidence(11, ChildState.CANCELLED, working=0))
    assert intent is not None
    working = _Evidence(
        12, ChildState.WORKING, request=intent.request_id, order="child-2", parent=None,
        requested=2, filled=0, working=2,
    )
    simulation, _ = simulation.Recover(working)

    with pytest.raises(ValueError, match="generation"):
        replace(simulation, generation=99)

    with pytest.raises(ValueError, match="latest evidence"):
        replace(simulation, evidence=partial)


def test_RestoredCheckpointCannotDropAnUnacknowledgedIntent() -> None:
    """Removing pending state cannot make the same cancellation emit a second exit."""

    simulation = TrailingExitSimulation("pending", ACCOUNT, _Triggered(), 3, "stop-1")
    simulation, _ = simulation.Recover(_Evidence(10, ChildState.PARTIAL))
    simulation, intent = simulation.Recover(_Evidence(11, ChildState.CANCELLED, working=0))
    assert intent is not None and simulation.pending == intent

    with pytest.raises(ValueError, match="must remain pending"):
        replace(simulation, pending=None)

    with pytest.raises(ValueError, match="cancellation"):
        replace(simulation, pending=None, intents=(), generation=0)

    with pytest.raises(ValueError, match="cancellation"):
        replace(simulation, evidence=_Evidence(11, ChildState.PARTIAL))


def test_LostRevisionCannotAuthorizeAnOlderCancellation() -> None:
    """Keep the last observation attached to its fills across construction and restart."""

    initial = TrailingExitSimulation("revision", ACCOUNT, _Triggered(), 3, "stop-1")
    partial, _ = initial.Recover(_Evidence(10, ChildState.PARTIAL))

    with pytest.raises(ValueError, match="latest evidence"):
        replace(partial, evidence=None)

    # A deserializer can restore frozen slots without running the constructor.
    object.__setattr__(partial, "evidence", None)

    with pytest.raises(ValueError, match="latest evidence"):
        partial.Recover(_Evidence(9, ChildState.CANCELLED, working=0))


def test_CancellationHistorySurvivesAnImmediateReplacementCancellation() -> None:
    """A newly acknowledged cancellation must replace its predecessor exactly once."""

    initial = TrailingExitSimulation("chain", ACCOUNT, _Triggered(), 3, "stop-1")
    first, intent = initial.Recover(_Evidence(1, ChildState.CANCELLED, working=0))
    assert intent is not None and intent.lots == 2, "the first cancellation must preserve the two remaining lots"
    cancelled = _Evidence(
        2, ChildState.CANCELLED, request=intent.request_id, order="child-2", parent=None,
        requested=2, filled=0, working=0,
    )
    second, next_intent = replace(first).Recover(cancelled)
    assert next_intent is not None and next_intent.lots == 2, "the unfilled replacement must retain both lots"
    assert second.intents == (intent, next_intent) and second.pending == next_intent, "lost the replacement sequence"
    assert replace(second).Recover(cancelled) == (second, None), "a duplicate cancellation proposed another exit"

    with pytest.raises(ValueError, match="cancellation"):
        replace(second, pending=None, intents=(intent,), generation=1)

    halted, _ = second.Recover(replace(cancelled, revision=3, order_id="other", request_id="unknown"))
    assert halted.failure and halted.pending is None, "a foreign order must halt pending recovery"

    with pytest.raises(ValueError, match="cancellation"):
        replace(halted, failure=None, intents=(intent,), generation=1)
