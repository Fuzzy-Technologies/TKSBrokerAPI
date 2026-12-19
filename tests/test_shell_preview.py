"""Exercise offline order reviews shared by shell and TUI."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.domain.money import Money, OrderCharges, Quotation
from tksbrokerapi.execution import InstrumentTerms, OrderIntent
from tksbrokerapi.shell_preview import Cancellation, PreviewOrder, ReviewSnapshot

_NOW = datetime(2026, 12, 16, tzinfo=UTC)
_UNTIL = _NOW + timedelta(seconds=10)
_ACCOUNT = AccountRef("fixture", Environment.SANDBOX, "private-123")
_TERMS = InstrumentTerms("bond", 1, Decimal("0.1"), _UNTIL, True)
_ORDER = OrderIntent("request", "bond", 1, 1, "buy", "limit", Decimal("97.5"))
_STOP = OrderIntent("protect", "bond", 1, 1, "sell", "stop", trigger=Decimal("97.5"))
_BOND = ReviewSnapshot(
    _ACCOUNT, "session", 1, _NOW, _UNTIL, True, _TERMS, _ORDER, Quotation("97.5", "percent"),
    OrderCharges(Money("0.1", "RUB"), accrued_interest=Money(2, "RUB")), Money(800, "RUB"), _STOP,
)


def test_PreviewOrder() -> None:
    """Compare two independent host reads against known per-bond and stop values."""

    first = PreviewOrder(_BOND, _NOW)
    assert first.display == PreviewOrder(replace(_BOND), _NOW).display
    values = first.display.data
    assert "private" not in repr(first) and values["account"] == "***123"
    assert (values["clean"], values["estimated_fee"], values["interest"]) == (780, Decimal("0.1"), 2)
    assert values["protection"] == {
        "side": "sell", "kind": "stop", "trigger": Decimal("97.5"), "limit": None,
        "price_unit": "percent", "lots": 1, "expires_at": None,
    }
    first.RequireCurrent(_BOND, _NOW)


def test_RejectChangedReview() -> None:
    """Reject malformed prices, stale terms, incomplete evidence and changed scope."""

    reviewed = PreviewOrder(_BOND, _NOW)

    for changed in (
        replace(_BOND, complete=False), replace(_BOND, action=replace(_ORDER, lots=0)),
        replace(_BOND, action=replace(_ORDER, limit=Decimal("97.51"))),
        replace(_BOND, terms=replace(_TERMS, lot_size=10)), replace(_BOND, charges=None),
        replace(_BOND, protection=replace(_STOP, expires_at=_NOW)), replace(_BOND, valid_until=_NOW),
    ):
        with pytest.raises(ValueError):
            PreviewOrder(changed, _NOW)

    for changed in (replace(_BOND, revision=2), replace(_BOND, session_id="new"), replace(_BOND, protection=None)):
        with pytest.raises(ValueError):
            reviewed.RequireCurrent(changed, _NOW)


def test_CancelAfterFill() -> None:
    """One new fill or a different account retires the prior cancellation."""

    action = Cancellation(_ACCOUNT, "bond", "cancel-key", "order-1", 3, 5)
    snapshot = ReviewSnapshot(_ACCOUNT, "session", 1, _NOW, _UNTIL, True, _TERMS, action)
    reviewed = PreviewOrder(snapshot, _NOW)
    assert reviewed.display.data["remaining_lots"] == 3

    with pytest.raises(ValueError):
        reviewed.RequireCurrent(replace(snapshot, action=replace(action, remaining_lots=2, order_revision=6)), _NOW)

    with pytest.raises(ValueError):
        PreviewOrder(replace(snapshot, account=replace(_ACCOUNT, provider="other")), _NOW)
