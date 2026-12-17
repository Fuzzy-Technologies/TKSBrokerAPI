"""Synthetic sandbox controller scenarios with one private database per test."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from tksbrokerapi.buying_power import RateLimited
from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.domain.money import Money, OrderCharges, Quotation
from tksbrokerapi.execution import InstrumentTerms, OrderIntent
from tksbrokerapi.shell_preview import Cancellation, ReviewSnapshot
from tksbrokerapi.shell_sandbox import FundingEvidence, SandboxDesk, SandboxEvidence

_TIME = datetime(2026, 12, 16, tzinfo=UTC)
_END = _TIME + timedelta(minutes=1)
_ACCOUNT = AccountRef("offline", Environment.SANDBOX, "synthetic")
_ORDER = OrderIntent("key", "bond", 1, 3, "buy", "limit", Decimal(97))
_TERMS = InstrumentTerms("bond", 1, Decimal("0.1"), _END, True)
_STATE = ReviewSnapshot(
    _ACCOUNT, "synthetic-session", 1, _TIME, _END, True, _TERMS, _ORDER,
    Quotation(97, "percent"), OrderCharges(Money(1, "RUB"), accrued_interest=Money(2, "RUB")), Money(800, "RUB"),
)
_FILL = SandboxEvidence(_ACCOUNT, "bond", "native", "key", 1, 1, 0, False, False)


class _Port:
    """Track sends, recovery lookups and balance reads without network access."""

    account = _ACCOUNT
    session_id = _STATE.session_id
    can_write = True
    now = _TIME
    snapshot = _STATE
    sends = reads = 0
    reply: SandboxEvidence | None = None
    covered = 0

    def Current(self) -> ReviewSnapshot:
        """Return operator inputs and the latest terms."""

        return self.snapshot

    def SendSandbox(self, review: ReviewSnapshot) -> SandboxEvidence | None:
        """Record one possible write before simulating a lost acknowledgement."""

        assert review == self.snapshot
        self.sends += 1

        if self.reply is None:
            raise TimeoutError

        return self.reply

    def ByRequest(self, account: AccountRef, request_id: str) -> SandboxEvidence | None:
        """Require the original submission key after restart."""

        assert account == _ACCOUNT and request_id == "key"
        return self.reply

    def ByOrder(self, account: AccountRef, order_id: str) -> SandboxEvidence | None:
        """Cancelled orders are recovered by broker ID."""

        assert account == _ACCOUNT and order_id == "native"
        return self.reply

    def Positions(self, account: AccountRef) -> FundingEvidence:
        """Simulate throttling followed by stale and then current coverage."""

        assert account == self.account
        self.reads += 1

        if self.reads == 1:
            raise RateLimited(2)

        return FundingEvidence(
            self.account, frozenset({("native", self.covered)}), Money(10, "RUB"),
            Money(0, "RUB"), Money(0, "RUB"), True,
        )


def _Desk(port: _Port, path: Path) -> SandboxDesk:
    """Reopen the same test journal, without carrying a confirmation over."""

    return SandboxDesk(port, path / "claims.db", lambda: port.now, collateral_required=True)


def test_ConfirmExactSandboxReview(tmp_path: Path) -> None:
    """Dismissal, stale input, expiry, revoked access and live routes are inert."""

    port = _Port()
    desk = _Desk(port, tmp_path)
    review = desk.Review()
    assert desk.Confirm(review, accepted=False) is None
    assert desk.Confirm(review, accepted=True) is None
    review = desk.Review()
    port.snapshot = replace(_STATE, revision=2)

    with pytest.raises(ValueError):
        desk.Confirm(review, accepted=True)

    review = desk.Review()
    port.now = _END

    with pytest.raises(ValueError):
        desk.Confirm(review, accepted=True)

    port.now = _TIME
    review = desk.Review()
    port.can_write = False

    with pytest.raises(PermissionError):
        desk.Confirm(review, accepted=True)

    port.can_write = True
    review = desk.Review()
    port.account = replace(_ACCOUNT, account_id="second")

    with pytest.raises(PermissionError):
        desk.Confirm(review, accepted=True)

    port.account = replace(_ACCOUNT, environment=Environment.LIVE)

    with pytest.raises(ValueError):
        _Desk(port, tmp_path)

    assert port.sends == 0


def test_RecoverPartialAndRejectProtection(tmp_path: Path) -> None:
    """After a lost reply, the fill survives a rejected stop and a late zero fee."""

    port = _Port()
    stop = OrderIntent("stop", "bond", 1, 3, "sell", "stop", trigger=Decimal(96))
    port.snapshot = replace(_STATE, protection=stop)
    desk = _Desk(port, tmp_path)
    review = desk.Review()
    result = desk.Confirm(review, accepted=True)
    assert result is not None and result.unresolved and desk.Confirm(review, accepted=True) is None
    restarted = _Desk(port, tmp_path)
    assert restarted.Pending() == ("key",) and restarted.Reconcile("key").unresolved
    port.reply = replace(_FILL, protection_failed=True)
    result = restarted.Reconcile("key")
    assert result.protection_failed and (result.filled, result.protected, result.Exposed) == (1, 0, 1)
    port.reply = replace(port.reply, revision=2, posted_fee=Money(0, "RUB"))
    assert restarted.Reconcile("key").posted_fee == Money(0, "RUB")
    assert not restarted.RefreshFunds()
    port.now += timedelta(seconds=2)
    port.covered = 1
    assert restarted.RefreshFunds()

    with pytest.raises(RuntimeError):
        port.snapshot = replace(_STATE, action=replace(_ORDER, request_id="second"))
        restarted.Confirm(restarted.Review(), accepted=True)

    assert port.sends == 1


def test_RefreshAfterBurst(tmp_path: Path) -> None:
    """Three fills require fresh positions. A 429 delays the next eligible read."""

    port = _Port()
    desk = _Desk(port, tmp_path)
    port.reply = _FILL
    desk.Confirm(desk.Review(), accepted=True)

    for count in (2, 3):
        port.reply = replace(_FILL, revision=count, filled=count, final=count == 3)
        assert desk.Reconcile("key").filled == count

    assert not desk.RefreshFunds() and not desk.RefreshFunds() and port.reads == 1
    port.now += timedelta(seconds=2)
    port.covered = 2
    assert not desk.RefreshFunds()
    port.snapshot = replace(_STATE, action=replace(_ORDER, request_id="second"))

    with pytest.raises(RuntimeError):
        desk.Confirm(desk.Review(), accepted=True)

    port.covered = 3
    assert desk.RefreshFunds() and port.reads == 3 and not desk.Pending()
    port.reply = None
    desk.Confirm(desk.Review(), accepted=True)
    assert port.sends == 2


def test_RecoverCancel(tmp_path: Path) -> None:
    """Never replay an unacknowledged cancel, including after process restart."""

    port = _Port()
    action = Cancellation(_ACCOUNT, "bond", "cancel", "native", 3, 1)
    port.snapshot = ReviewSnapshot(_ACCOUNT, _STATE.session_id, 2, _TIME, _END, True, _TERMS, action)
    desk = _Desk(port, tmp_path)
    desk.Confirm(desk.Review(), accepted=True)
    restarted = _Desk(port, tmp_path)
    assert restarted.Reconcile("cancel").unresolved
    port.reply = replace(_FILL, request_id=None, final=True)
    assert restarted.Reconcile("cancel").unresolved
    port.reply = replace(port.reply, revision=2)
    assert not restarted.Reconcile("cancel").unresolved and port.sends == 1


def test_RestartBeforeSend(tmp_path: Path) -> None:
    """Interruption after claiming but before dispatch must never trigger replay."""

    class _Interrupted(_Port):
        """Stop at the final validation boundary."""

        checks = 0

        def Current(self) -> ReviewSnapshot:
            """Interrupt the last read just before invoking the sender."""

            self.checks += 1

            if self.checks == 3:
                raise KeyboardInterrupt

            return self.snapshot

    port = _Interrupted()
    desk = _Desk(port, tmp_path)
    review = desk.Review()

    with pytest.raises(KeyboardInterrupt):
        desk.Confirm(review, accepted=True)

    restarted = _Desk(port, tmp_path)
    assert restarted.Confirm(review, accepted=True) is None
    assert restarted.Pending() == ("key",) and restarted.Reconcile("key").unresolved
    assert not port.sends
